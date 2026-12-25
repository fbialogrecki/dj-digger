"""Refresh saved sets and verify explicit playlist writes against SoundCloud."""
import logging
import re
from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from threading import get_ident
from time import monotonic, sleep
from urllib.parse import urlsplit

from .. import links, soundcloud
from ..crate_models import CrateRecord, track_from_json
from ..models import Cancelled, Crate, Track, check_cancelled, track_key
from ..soundcloud_errors import SoundCloudError
from ..webext.link import PROTOCOL, DispatchCancelled, ExtensionMissing
from .collection import expand_link_hubs
from .opening import soundcloud_track_url

HUB_TIMEOUT = 10.0  # nobody waits for the startup pass, but closing the app waits for a page being read


def _member_ids(data):
    rows, count = data.get('tracks'), data.get('track_count')
    if (not isinstance(rows, list) or type(count) is not int or count != len(rows) or data.get('next_href')
            or not all(isinstance(row, dict) and type(row.get('id')) is int and row['id'] > 0 for row in rows)):
        return None
    return [row['id'] for row in rows]


def saved_set_sources(headers, aliases):
    """Group saved sources by known identity, preferring the persisted alias."""
    alias_ids = {source: int(identifier) for identifier, source in aliases.items() if identifier.isdecimal()}
    groups = defaultdict(list)
    for header in headers:
        source = header.source
        if header.provider != "soundcloud" or not soundcloud.is_soundcloud_url(source):
            continue
        url = urlsplit(source)
        try:
            if url.username is not None or url.password is not None or url.port not in (None, 80, 443):
                continue
        except ValueError:
            continue
        identifier = header.provider_id
        if type(identifier) is not int or identifier <= 0:
            identifier = alias_ids.get(source)
        if identifier or re.fullmatch(r'/[\w-]+/sets/[\w-]+(?:/s-[\w-]+)?/?', url.path, re.ASCII):
            groups[identifier or source].append(source)
    for identity, group in groups.items():
        canonical = aliases.get(str(identity))
        if canonical in group:
            group.remove(canonical)
            group.insert(0, canonical)
    return groups


class SavedSetClient(soundcloud.SoundCloudClient):
    """One isolated, read-only client for the serial startup pass."""
    _refresh_statuses = (401,)
    _discovery_failed = False

    def __init__(self, client, token, check, cancel=None):
        session = soundcloud.create_requests_session(max_retries=0)
        session.trust_env = False
        super().__init__(session=session, config=client.config, oauth_token=token)
        self.check, self.cancel = check, cancel

    @property
    def oauth_token(self):
        return self._oauth_token

    def _discover_client_id(self, *, force=False):
        if self._discovery_failed:
            raise SoundCloudError('SoundCloud client ID unavailable')
        if force:
            self._refresh_statuses = ()
        try:
            return super()._discover_client_id(force=force)
        except SoundCloudError as exc:
            if exc.status_code == 429:
                if force:
                    self._refresh_statuses = (401,)
            elif not force:
                self._discovery_failed = True
            raise

    def _get_response(self, url, **kwargs):
        self.check()
        thread = get_ident()

        def other_threads(_record):
            # urllib3 logs the raw resolve query, including any private share link.
            return get_ident() != thread

        loggers = [logging.getLogger(name) for name in ('urllib3.connectionpool', 'http.cookiejar')]
        for logger in loggers:
            logger.addFilter(other_threads)
        try:
            return super()._get_response(url, **dict(kwargs, allow_redirects=False))
        finally:
            for logger in loggers:
                logger.removeFilter(other_threads)


def refresh_saved_group(client, db, group, identity, groups, confirmed, generations, session_guard, *,
                        accept_empty=False):
    """Read one saved set again; ``confirmed`` gains its ID only when the stored copy now matches SoundCloud."""
    source = group[0]
    before = db.load_crate(source)
    if before is None or generations.get(source, 'initial') != db.crate_generation(source):
        return False
    for lookup in group:
        candidate = before if lookup == source else db.load_crate(lookup)
        if candidate is None or generations.get(lookup, 'initial') != db.crate_generation(lookup):
            continue
        try:
            outcome = _refresh_saved_set(client, db, before, candidate, identity, groups, confirmed,
                                         generations, session_guard, accept_empty)
        except SoundCloudError as exc:
            if exc.status_code == 429 or lookup == group[-1]:
                raise
            continue
        if outcome is not None:
            return outcome
    return False


def _read_again(old, new):
    """The new read of a track, with what only the saved copy knows: its file, its analysis and the shops and
    gates found behind a link page that no longer answers."""
    kept = {name: old[name] for name in ('local_path', 'bpm', 'key_signature', 'comment', 'audio_format')
            if old.get(name) and not new[name]}
    held = {url for url, _ in new['extra_links']}
    found = [pair for pair in old.get('extra_links') or () if pair[0] not in held
             and (links.sells_release(pair[0]) or links.store_for_url(pair[0]) == 'gate')]
    return dict(new, **kept, extra_links=[*new['extra_links'], *found])


def _refresh_saved_set(client, db, before, candidate, identity, groups, confirmed, generations, session_guard,
                      accept_empty):
    data = client.resolve(candidate['source'])
    identifier = data.get('id')
    user = data.get('user')
    owner = data.get('user_id') or (user.get('id') if isinstance(user, dict) else None)
    owner = owner if type(owner) is int and owner > 0 else None
    if (data.get('kind') != 'playlist' or type(identifier) is not int or identifier <= 0
            or (isinstance(identity, int) and identifier != identity)):
        return None
    for record in (before, candidate):
        if ((record.get('provider_id') and record['provider_id'] != identifier)
                or (record.get('owner_id') and record['owner_id'] != owner)):
            return None
    if identifier in confirmed or (identifier != identity and identifier in groups):
        return False
    if not (ids := _member_ids(data)) and not (accept_empty and ids == []):
        # A confirmed empty set also retains the copy, as with a manual refresh; only Sync takes it.
        return None
    stored = defaultdict(deque)
    for track in before['tracks']:
        stored[track.get('id')].append(track)
    missing = [i for i in dict.fromkeys(ids) if i not in stored]
    # Tracks saved before the app read release data are read once more; a stored release_artist says it was done.
    outdated = [i for i in dict.fromkeys(ids) if any(row.get('release_artist') is None for row in stored.get(i, ()))]
    fresh = [track for track in client.hydrate_tracks([*missing, *outdated])
             if type(track.id) is int and soundcloud.is_soundcloud_url(track.permalink_url)]
    expand_link_hubs(fresh, timeout=HUB_TIMEOUT, cancel=client.cancel)
    for track in fresh:
        row = asdict(track)
        stored[track.id] = deque([_read_again(old, row) for old in stored.get(track.id, ())] or [row])
    if any(i not in stored for i in missing):
        return None
    tracks = [stored[i].popleft() if len(stored[i]) > 1 else stored[i][0] for i in ids]
    title = data.get('title')
    title = title if isinstance(title, str) and title.strip() and not before.get('renamed') else before['title']
    if (not before.get('partial') and tracks == before['tracks'] and title == before['title']
            and identifier == before.get('provider_id') and owner == before.get('owner_id')):
        confirmed.add(identifier)
        return False
    client.check()
    incoming = dict(before, tracks=tracks, title=title, provider_id=identifier, owner_id=owner, partial=False)
    saved = db.remember_collection(incoming, generations, unchanged=before, session_guard=session_guard)
    if saved is not None:
        confirmed.add(identifier)
    return saved is not None


def account_profile(client):
    me = client._get('/me')
    if (not isinstance(me, dict) or type(me.get('id')) is not int or me['id'] <= 0
            or not re.fullmatch(r'https://soundcloud\.com/[\w-]+', str(me.get('permalink_url')), re.ASCII)):
        raise ValueError('Sign in to SoundCloud to save a playlist')
    return me['id'], me['permalink_url']


def playlist_detail(client, owner, identifier=None, url=None):
    data = client._get(f'/playlists/{identifier}') if identifier else client.resolve(url)
    account_id, profile = owner
    if (not isinstance(data, dict) or data.get('kind') != 'playlist'
            or type(data.get('id')) is not int or data['id'] <= 0
            or (identifier and data['id'] != identifier)
            or type(data.get('user_id')) is not int or data['user_id'] != account_id
            or not re.fullmatch(re.escape(profile) + r'/sets/[\w-]+', str(data.get('permalink_url')), re.ASCII)):
        raise ValueError('SoundCloud could not confirm the playlist and its owner')
    if (ids := _member_ids(data)) is None:
        raise ValueError('SoundCloud could not confirm all playlist members')
    return data, ids


UNCERTAIN_WRITE = 'SoundCloud did not confirm the change; check the playlist on SoundCloud'


class WriteRefused(ValueError):
    """SoundCloud refused the PUT and a fresh read shows the playlist unchanged: the browser may try instead."""


def api_write_track(client, owner, identifier, track_id, *, add, destination=None, check=lambda: None):
    """Add or remove exactly one track through the API, as SoundCloud's own add-to-playlist panel does:
    GET the whole list, PUT it with that one track changed, GET again. Never retried.

    Returns ``(written, missing)``: False when the list already had the wanted state, and the IDs of other
    tracks the pre-write read held that the read after the write lacks (someone else removed them meanwhile,
    or a change we could not see was lost; the caller reports them)."""
    from collections import Counter

    data, before = playlist_detail(client, owner, identifier)
    if destination is not None and data['permalink_url'] != destination:
        raise ValueError('SoundCloud playlist changed before removal')
    count = before.count(track_id)
    if (count > 0) == add:
        return False, []
    if not add and count > 1:
        raise ValueError('Refresh the playlist to verify its SoundCloud membership')
    if len(before) + add > 500:
        raise ValueError('This would exceed SoundCloud’s 500-track limit')
    tracks = [*before, track_id] if add else [i for i in before if i != track_id]
    check()  # nothing but this check between the read and the write keeps the lost-update window short
    try:
        status = client.put_playlist_tracks(identifier, tracks)
    except Exception:
        raise ValueError(UNCERTAIN_WRITE) from None
    if status == 429:
        raise SoundCloudError('SoundCloud rate limited the request', status_code=429)
    try:
        _, after = playlist_detail(client, owner, identifier)
    except Exception:
        raise ValueError(UNCERTAIN_WRITE) from None
    if 400 <= status < 500 and after == before:
        raise WriteRefused('SoundCloud refused the change')
    if not 200 <= status < 300 or after.count(track_id) != add:
        raise ValueError(UNCERTAIN_WRITE)
    missing = Counter(tracks) - Counter(after)
    missing.pop(track_id, None)
    return True, list(missing.elements())


def api_remove_track(client, plan, db, *, session_guard, check):
    """Remove the track ``plan`` verified through the API and commit only that track's local markers.
    Returns the IDs of other tracks SoundCloud stopped listing meanwhile."""
    before = plan.before
    source, identifier = before['source'], before['provider_id']
    if (account_profile(client) != plan.owner or db.crate_generation(source) != plan.generation
            or db.load_crate(source) != before or db.playlist_aliases().get(str(identifier)) != plan.alias):
        raise ValueError('SoundCloud playlist changed before removal')
    _, missing = api_write_track(client, plan.owner, identifier, plan.track_id, add=False,
                                 destination=plan.destination, check=check)
    # Already absent counts as done: the server list no longer holds it either way.
    incoming = dict(before, tracks=[row for row in before['tracks'] if row['id'] != plan.track_id])
    saved = db.remember_collection(incoming, plan.generation, unchanged=before, session_guard=session_guard,
                                   forget_keys=[str(plan.track_id)], expected_alias=plan.alias)
    if saved is None:
        raise ValueError('Removed on SoundCloud; refresh this playlist')
    return missing


def _wait_for_write(future, check):
    deadline = monotonic() + 25
    try:
        while monotonic() < deadline:
            check()
            try:
                return future.result(.25)
            except TimeoutError:
                if future.done():
                    raise
        raise ValueError('SoundCloud did not confirm the change')
    finally:
        if not future.done():
            future.cancel()


def removal_browser(connection):
    """Pin the browser instance, label and processed authorization epoch."""
    if not connection.bounded_transport:
        return None
    snapshot, epoch = connection.hello_snapshot()
    hello = snapshot or {}
    instance, browser = hello.get('instance'), hello.get('browser')
    if (type(hello.get('protocol')) is int and hello['protocol'] == PROTOCOL and hello.get('permissions') is True
            and hello.get('playlistRemove') is True and isinstance(instance, str) and instance
            and isinstance(browser, str) and browser.strip()):
        return instance, browser, epoch
    return None


def pending_sync(db, source):
    """What this owned set still owes SoundCloud, derived from local intent against the last server list:
    SoundCloud tracks added here that the list lacks, and tracks removed here that it still holds."""
    raw = db.load_crate(source)
    if raw is None or raw.get("provider", "soundcloud") != "soundcloud":
        return [], []
    server = {track_key(t) for t in raw.get('tracks', ())}
    removed = set(raw.get('removed_track_keys', ()))
    adds, removes = {}, {}
    for item in db.soundcloud_additions(source):
        key = track_key(item)
        if key not in server and key not in removed:
            adds.setdefault(key, item)
    for item in raw.get('tracks', ()):
        key = track_key(item)
        if key in removed and key.isdecimal():
            removes.setdefault(key, item)
    return [track_from_json(item) for item in adds.values()], [track_from_json(item) for item in removes.values()]


def set_destination(source, permalink):
    """The plain permalink the browser sees for ``source``: itself, or the owner's private share link of it."""
    return source == permalink or source.startswith(permalink + '/s-') and bool(
        re.fullmatch(r'[\w-]+', source[len(permalink) + 3:], re.ASCII))


@dataclass(frozen=True)
class TrackRemoval:
    before: dict
    generation: str
    alias: str | None
    owner: tuple[int, str]
    track_id: int
    track_url: str
    track_label: str
    title: str
    destination: str = ''


def prepare_track_removal(client, db, source, owner_id, track, cancel):
    """Read and verify a track already removed here from an owned set, before any write. No browser session."""
    check_cancelled(cancel)
    generation = db.crate_generation(source)
    before = db.load_crate(source)
    identifier = before.get('provider_id') if before else None
    url = soundcloud_track_url(track.permalink_url)
    if (not before or before.get('source') != source or before.get('partial')
            or type(identifier) is not int or identifier <= 0
            or type(owner_id) is not int or owner_id <= 0 or type(before.get('owner_id')) is not int
            or before.get('provider', 'soundcloud') != 'soundcloud' or track.provider != 'soundcloud'
            or before['owner_id'] != owner_id or not url or track.local_id or type(track.id) is not int or track.id <= 0
            or track.key not in before.get('removed_track_keys', ())):
        raise ValueError('Select one track from a verified owned SoundCloud playlist')
    alias = db.playlist_aliases().get(str(identifier))
    if alias not in (None, source):
        raise ValueError('Select one track from a verified owned SoundCloud playlist')
    members = [row.get('id') for row in before['tracks']]
    if (not all(type(i) is int and i > 0 for i in members) or members.count(track.id) != 1
            or soundcloud_track_url(before['tracks'][members.index(track.id)].get('permalink_url')) != url):
        raise ValueError('Refresh the playlist to verify its SoundCloud membership')
    owner = account_profile(client)
    if owner[0] != owner_id:
        raise ValueError('SoundCloud account changed')
    check_cancelled(cancel)
    # Ordinary hydration indexes replies by ID, which can hide conflicting rows.
    hydrated = client._get('/tracks', ids=str(track.id))
    if (not isinstance(hydrated, list) or len(hydrated) != 1 or not isinstance(hydrated[0], dict)
            or type(hydrated[0].get('id')) is not int
            or (hydrated[0]['id'], hydrated[0].get('permalink_url')) != (track.id, url)):
        raise ValueError('SoundCloud could not confirm the selected track')
    verified = Track.from_api(hydrated[0])
    data, ordered = playlist_detail(client, owner, identifier)
    title = data.get('title')
    # Other tracks may have changed on SoundCloud meanwhile; only the target's membership matters, and a track
    # already gone there needs no write.
    if (not set_destination(source, data['permalink_url']) or ordered.count(track.id) > 1
            or not isinstance(title, str) or not title.strip()):
        raise ValueError('Refresh the playlist to verify its SoundCloud membership')
    check_cancelled(cancel)
    return TrackRemoval(before, generation, alias, owner, track.id, url, verified.label, title, data['permalink_url'])


def remove_track(client, connection, browser, plan, db, *, session_guard, dispatch_guard, check_view, cancel):
    """Revalidate approval, send one request, and commit only exact confirmed membership."""
    before = plan.before
    source, identifier = before['source'], before['provider_id']

    def check_browser():
        if browser is None or removal_browser(connection) != browser:
            raise ValueError('SoundCloud browser connection changed')

    with session_guard():
        check_view()
        check_browser()
    if account_profile(client) != plan.owner:
        raise ValueError('SoundCloud account changed')
    data, members = playlist_detail(client, plan.owner, identifier)
    if (data['permalink_url'] != plan.destination or data.get('title') != plan.title or members.count(plan.track_id) != 1
            or db.crate_generation(source) != plan.generation or db.load_crate(source) != before
            or db.playlist_aliases().get(str(identifier)) != plan.alias):
        raise ValueError('SoundCloud playlist changed before removal')

    with session_guard():
        check_view()
        check_browser()
        session = connection.session()
        try:
            check_browser()
            if session.error:
                raise session.error
        except Exception:
            session.close()
            raise
    try:
        _, future = session.submit('playlist.removeTrack', dict(track=plan.track_url,
                                   account=plan.owner[1], destination=plan.destination),
                                   required_hello=dict(protocol=PROTOCOL, instance=browser[0], browser=browser[1],
                                                       permissions=True, playlistRemove=True),
                                   hello_epoch=browser[2], cancel_before_send=cancel,
                                   dispatch_guard=dispatch_guard, check_view=check_view)
    except (DispatchCancelled, Cancelled):
        session.close()
        raise Cancelled() from None
    except ExtensionMissing:
        session.close()
        raise ValueError('SoundCloud browser connection changed') from None
    except Exception:
        session.close()
        raise ValueError('Could not confirm the removal on SoundCloud') from None

    def check_session():
        check_browser()
        if session.error:
            raise session.error

    @contextmanager
    def commit_guard():
        with session_guard() as validate:
            def check():
                validate()
                with dispatch_guard() as current:  # reentrant under the credential guard
                    if not current:
                        raise Cancelled()
                    check_session()
            check()
            yield check

    try:
        def check_wait():
            with commit_guard():
                pass

        reply = _wait_for_write(future, check_wait)
        check_wait()
        if reply != {'destination': plan.destination}:
            raise ValueError('Unconfirmed browser reply')
        data, ordered = playlist_detail(client, plan.owner, identifier)
        if data['permalink_url'] != plan.destination or plan.track_id in ordered:
            raise ValueError('Unconfirmed SoundCloud membership')
        incoming = dict(before, tracks=[row for row in before['tracks'] if row['id'] != plan.track_id])
        saved = db.remember_collection(incoming, plan.generation, unchanged=before, session_guard=commit_guard,
                                       forget_keys=[str(plan.track_id)], expected_alias=plan.alias)
    except Exception:
        raise ValueError('Could not confirm the removal on SoundCloud') from None
    finally:
        session.close()
    if saved is None:
        raise ValueError('Removed on SoundCloud; refresh this playlist')


def write_tracks(client, session, owner, tracks, db, generations, cancel, *, identifier=None, title='', sharing='private',
                 progress, lost=None):
    """Add tracks one at a time and store the confirmed server list. ``session`` None writes an existing playlist
    through the API (``api_write_track``); IDs of other tracks SoundCloud stopped listing meanwhile go to ``lost``."""
    account_id, profile = owner
    token = client.oauth_token
    assert session is not None or identifier, 'only an existing playlist is written through the API'

    def check():
        check_cancelled(cancel)
        if client.oauth_token != token or session is not None and session.error:
            raise ValueError('SoundCloud account or browser connection changed')

    unique = {}
    for track in tracks:
        url = soundcloud_track_url(track.permalink_url)
        if track.provider != "soundcloud" or not url or type(track.id) is not int or track.id <= 0:
            raise ValueError('Select tracks with a confirmed SoundCloud identity')
        if track.id in unique and unique[track.id] != url:
            raise ValueError('SoundCloud could not confirm a selected track')
        unique[track.id] = url
    if (not unique or len(unique) > 500 or
            (not identifier and (not 0 < len(title.strip()) <= 200 or sharing not in ('private', 'public')))):
        raise ValueError('Check the playlist title and the 500-track limit')
    check()
    if account_profile(client) != owner:
        raise ValueError('SoundCloud account or browser connection changed')
    identities = {track.id: track.permalink_url for track in client.hydrate_tracks(list(unique), cancel=cancel)}
    if identities != unique:
        raise ValueError('SoundCloud could not confirm a selected track')
    check()
    data, members = playlist_detail(client, owner, identifier) if identifier else ({}, [])
    if len(members) + len(unique.keys() - members) > 500:
        raise ValueError('This would exceed SoundCloud’s 500-track limit')
    added = skipped = 0
    for track_id, url in unique.items():
        check()
        if session is None:
            written, missing = api_write_track(client, owner, identifier, track_id, add=True, check=check)
            if lost is not None:
                lost.extend(missing)
            added, skipped = added + written, skipped + (not written)
            progress(added, skipped, len(unique))
            continue
        if identifier:
            data, members = playlist_detail(client, owner, identifier)
        if track_id in members:
            skipped += 1
        else:
            if len(members) >= 500:
                raise ValueError('SoundCloud playlist is full')
            check()
            _, future = session.submit('playlist.writeTrack', dict(
                track=url, account=profile, destination=data.get('permalink_url', ''), title=title, sharing=sharing))
            result = _wait_for_write(future, lambda: check_cancelled(cancel))
            check()
            dest = result.get('destination') if isinstance(result, dict) else None
            if not isinstance(dest, str) or not re.fullmatch(re.escape(profile) + r'/sets/[\w-]+', dest, re.ASCII):
                raise ValueError('The browser could not confirm the destination')
            # The browser can show the addition before the API lists the track.
            read_id = identifier
            wait = cancel.wait if cancel is not None else sleep
            for delay in (0, 1, 2, 4):
                if delay:
                    wait(delay)
                check()
                data, members = playlist_detail(client, owner, read_id, dest)
                check()
                if data['permalink_url'] != dest:
                    raise ValueError('The browser could not confirm the destination')
                if not identifier and (data.get('sharing') != sharing or data.get('title') != title):
                    raise ValueError('Check the new playlist and its visibility on SoundCloud')
                if track_id in members:
                    break
                read_id = data['id']
            else:
                raise ValueError(UNCERTAIN_WRITE)
            identifier = data['id']
            added += 1
        progress(added, skipped, len(unique))
    # Bring the server-confirmed playlist into the sidebar, retaining the local copy separately.
    check()
    if session is None:
        data, members = playlist_detail(client, owner, identifier)
    hydrated = {t.id: t for t in client.hydrate_tracks(list(dict.fromkeys(members)), cancel=cancel)}
    if any(i not in hydrated for i in members):
        raise ValueError('SoundCloud saved the changes but the local view could not be refreshed')
    record = CrateRecord.from_crate(Crate(data['permalink_url'], [hydrated[i] for i in members], data['title']))
    incoming = dict(record.to_json(), owner_id=account_id, provider_id=identifier, preserve_order=True)
    check()
    db.remember_collection(incoming, generations)
    return added, skipped
