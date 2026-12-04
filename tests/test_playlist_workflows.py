import json
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from dj_digger.db import Database
from dj_digger.models import Track
from dj_digger.services import collection
from dj_digger.services.opening import soundcloud_track_url, track_search_url
from dj_digger.services.soundcloud_playlists import write_tracks

OWNER = (7, 'https://soundcloud.com/owner')
DEST = OWNER[1] + '/sets/my-set'
ME = dict(id=OWNER[0], permalink_url=OWNER[1])


def song(i):
    return Track(f'Track {i}', f'https://soundcloud.com/artist/track-{i}', id=i)


def test_track_search_and_direct_links_are_separate():
    for provider, prefix in [('YouTube', 'https://www.youtube.com/results?search_query='),
                             ('YouTube Music', 'https://music.youtube.com/search?q='),
                             ('Bandcamp', 'https://bandcamp.com/search?q='),
                             ('Beatport', 'https://www.beatport.com/search?q='),
                             ('Spotify', 'https://open.spotify.com/search/')]:
        assert track_search_url(provider, 'A & B', 'X/Y').startswith(prefix)
        assert '%26' in track_search_url(provider, 'A & B', 'X/Y')
        assert '%2F' in track_search_url(provider, 'A & B', 'X/Y')
    assert soundcloud_track_url('https://m.soundcloud.com/a/b?tracking=1') == 'https://soundcloud.com/a/b'
    for invalid in ['https://example.org/song', 'https://soundcloud.com.example/a/b',
                    'https://soundcloud.com/you/likes', 'https://soundcloud.com/a/sets/b',
                    'https://soundcloud.com/a/b/s-private', 'https://soundcloud.com/a%2Fb/c']:
        assert soundcloud_track_url(invalid) is None


def test_recommendation_snapshot_requires_every_member_and_keeps_each_day_and_source(tmp_path, monkeypatch):
    target = 'https://soundcloud.com/discover/sets/weekly::listener'
    ids = [2, 1, 2]
    payload = {'data': {'permalink_url': target, 'kind': 'system-playlist',
                        'tracks': [dict(id=i) for i in ids]}, 'hydratable': 'systemPlaylist'}
    class Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, n):
            yield ('<script>window.__sc_hydration = ' + json.dumps([payload]) + ';</script>').encode()

    page = Mock(return_value=Response())
    monkeypatch.setattr('requests.get', page)
    hydrate = Mock(return_value=[song(1), song(2)])
    monkeypatch.setattr(collection.soundcloud.SoundCloudClient, 'hydrate_tracks', hydrate)
    db = Database(tmp_path / 'snap.db')
    service = collection.CollectionService(lambda: db)

    def collect(day):
        return service.collect(target, collection.DigOptions(), db.snapshot_generations(), 'none', None, None, None,
                               snapshot_date=day).record
    try:
        first = collect('2026-11-17')
        assert first.title == 'Weekly Wave — 2026-11-17'
        assert [t.id for t in first.active_tracks] == ids
        assert collect('2026-11-17') == first and page.call_count == 1
        hydrate.return_value = [song(2)]
        with pytest.raises(ValueError, match='Incomplete'):
            collect('2026-11-18')
        assert len(db.list_crate_headers()) == 1
        payload['data']['tracks'] = [dict(id=2)]
        assert collect('2026-11-18').source != first.source
        target = target.replace('listener', 'second-listener')
        payload['data']['permalink_url'] = target
        assert collect('2026-11-18').source != first.source
        assert len(db.list_crate_headers()) == 3
    finally:
        db.close()


def test_soundcloud_write_checks_identity_membership_and_preserves_order(tmp_path):
    tracks = [song(2), song(1)]
    members = []
    created = []
    client = Mock(oauth_token='session')

    def detail():
        return dict(id=11, kind='playlist', user_id=OWNER[0], permalink_url=DEST, title='My set', sharing='private',
                    tracks=[dict(id=i) for i in members], track_count=len(members))

    def submit(command, args):
        assert command == 'playlist.writeTrack' and args['account'] == OWNER[1]
        i = next(t.id for t in tracks if t.permalink_url == args['track'])
        assert i not in members
        members.append(i)
        created.append(args['destination'])
        f = Future()
        f.set_result(dict(destination=DEST))
        return 1, f

    client.resolve.side_effect = lambda url: detail() if url == DEST else None
    client._get.side_effect = lambda path: ME if path == '/me' else detail()
    client.hydrate_tracks.side_effect = lambda ids, cancel: [song(i) for i in ids]
    session = SimpleNamespace(error=None, submit=submit)
    db = Database(tmp_path / 'writes.db')
    try:
        def write(picked, **kwargs):
            return write_tracks(client, session, OWNER, picked, db, db.snapshot_generations(), None,
                                progress=lambda *args: None, **kwargs)
        assert write(tracks, title='My set') == (2, 0)
        assert created == ['', DEST] and members == [2, 1]
        assert write(tracks, identifier=11) == (0, 2)
        assert len(created) == 2
        assert db.load_crate(DEST)['owner_id'] == 7
        client._get.side_effect = lambda path: ME if path == '/me' else dict(detail(), user_id=99)
        with pytest.raises(ValueError, match='owner'):
            write(tracks, identifier=11)
        assert len(created) == 2
    finally:
        db.close()


def test_browser_failure_after_create_is_not_retried():
    track = song(42)
    client = Mock(oauth_token='session')
    client._get.return_value = ME
    client.hydrate_tracks.return_value = [track]
    session = Mock(error=None)
    f = Future()
    f.set_exception(RuntimeError('connection lost'))
    session.submit.return_value = (1, f)
    with pytest.raises(RuntimeError, match='connection lost'):
        write_tracks(client, session, OWNER, [track], Mock(), {}, None, title='Mine', progress=Mock())
    session.submit.assert_called_once()


def test_write_refuses_changed_account_and_excess_tracks_before_mutation():
    client = Mock(oauth_token='session')
    client._get.return_value = dict(id=99, permalink_url='https://soundcloud.com/other')
    session = Mock(error=None)
    with pytest.raises(ValueError, match='account'):
        write_tracks(client, session, OWNER, [song(1)], Mock(), {}, None, title='Mine', progress=Mock())
    with pytest.raises(ValueError, match='500'):
        write_tracks(client, session, OWNER, [song(i) for i in range(1, 502)], Mock(), {}, None, title='Mine', progress=Mock())
    client.hydrate_tracks.assert_not_called()
    session.submit.assert_not_called()


def test_full_destination_is_checked_before_any_form_write():
    client = Mock(oauth_token='session')
    full = dict(id=9, kind='playlist', user_id=OWNER[0], permalink_url=DEST, track_count=500,
                tracks=[dict(id=i) for i in range(1, 501)])
    client._get.side_effect = lambda path: ME if path == '/me' else full
    selected = [song(1), song(501)]
    client.hydrate_tracks.return_value = selected
    session = Mock(error=None)
    with pytest.raises(ValueError, match='500-track limit'):
        write_tracks(client, session, OWNER, selected, Mock(), {}, None, identifier=9, progress=Mock())
    session.submit.assert_not_called()


def test_summary_track_id_must_match_its_canonical_permalink():
    client = Mock(oauth_token='session')
    client._get.return_value = ME
    client.hydrate_tracks.return_value = [Track('Other', OWNER[1] + '/other', id=1)]
    session = Mock(error=None)
    with pytest.raises(ValueError, match='selected track'):
        write_tracks(client, session, OWNER, [song(1)], Mock(), {}, None, title='Mine', progress=Mock())
    session.submit.assert_not_called()


def test_pushed_addition_follows_a_later_soundcloud_removal_and_agreed_removals_clear(tmp_path):
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import Crate
    from dj_digger.services.soundcloud_playlists import pending_sync

    members = [1, 3]
    client = Mock(oauth_token='session')
    client._get.side_effect = lambda path: ME if path == '/me' else dict(
        id=11, kind='playlist', user_id=OWNER[0], permalink_url=DEST, title='My set',
        tracks=[dict(id=i) for i in members], track_count=len(members))
    client.hydrate_tracks.side_effect = lambda ids, cancel: [song(i) for i in ids]

    def submit(command, args):
        members.append(int(args['track'].rsplit('-', 1)[1]))
        f = Future()
        f.set_result(dict(destination=DEST))
        return 1, f

    db = Database(tmp_path / 'sync.db')
    try:
        def server(ids):  # what a pull or a confirmed write stores
            incoming = CrateRecord.from_crate(Crate(DEST, [song(i) for i in ids], 'My set')).to_json()
            db.remember_provider_playlist(11, dict(incoming, owner_id=7), db.snapshot_generations())

        server([1, 3])
        db.save_local_playlist(DEST, None, [song(2)])
        db.set_removed_tracks(DEST, db.crate_generation(DEST), ['3'], True)
        adds, removes = pending_sync(db, DEST)
        assert [t.id for t in adds] == [2] and [t.id for t in removes] == [3]
        write_tracks(client, SimpleNamespace(error=None, submit=submit), OWNER, adds, db, db.snapshot_generations(),
                     None, identifier=11, progress=lambda *args: None)
        assert members == [1, 3, 2] and pending_sync(db, DEST)[0] == []  # the confirmed addition is settled
        server([1])  # later on SoundCloud: 2 and 3 removed there
        assert [t.id for t in db.load_local_playlist(DEST, as_record=True).active_tracks] == [1]
        assert db.load_crate(DEST)['removed_track_keys'] == [] and pending_sync(db, DEST) == ([], [])
    finally:
        db.close()


class PlaylistAPI:
    """SoundCloud's playlist read and whole-list save in memory. ``before_put`` runs as the PUT arrives (a change that
    landed after our read), ``after_put`` once it was applied (a change that landed after our write)."""

    def __init__(self, members, *, status=200, fail=None, before_put=None, after_put=None, **fields):
        self.members, self.status, self.fail = list(members), status, fail
        self.before_put, self.after_put, self.fields = before_put, after_put, fields
        self.puts, self.reads, self.oauth_token = [], 0, 'session'

    def _get(self, path, **params):
        if path == '/me':
            return ME
        assert path == '/playlists/11'
        self.reads += 1
        return dict(dict(id=11, kind='playlist', user_id=OWNER[0], permalink_url=DEST, title='My set',
                         tracks=[dict(id=i) for i in self.members], track_count=len(self.members)), **self.fields)

    def hydrate_tracks(self, ids, cancel=None):
        return [song(i) for i in ids]

    def put_playlist_tracks(self, identifier, tracks):
        assert identifier == 11
        self.puts.append(list(tracks))
        if self.before_put:
            self.before_put(self)
        if self.fail:
            raise self.fail
        if 200 <= self.status < 300:
            self.members = list(tracks)
        if self.after_put:
            self.after_put(self)
        return self.status


@pytest.mark.parametrize('becomes_visible', [True, False])
def test_browser_add_waits_for_membership_without_repeating_the_write(becomes_visible, monkeypatch):
    api = PlaylistAPI([3])
    reply = Future()
    reply.set_result({'destination': DEST})
    session = Mock(error=None)
    session.submit.return_value = (1, reply)
    db, progress = Mock(), Mock()
    waits = []

    def wait(delay):
        waits.append(delay)
        if becomes_visible and len(waits) == 2:
            api.members.append(1)

    monkeypatch.setattr('dj_digger.services.soundcloud_playlists.sleep', wait)

    def save():
        return write_tracks(api, session, OWNER, [song(1)], db, {}, None, identifier=11, progress=progress)

    if becomes_visible:
        assert save() == (1, 0)
        assert waits == [1, 2]
        db.remember_provider_playlist.assert_called_once()
        progress.assert_called_once_with(1, 0, 1)
    else:
        with pytest.raises(ValueError, match='check the playlist on SoundCloud'):
            save()
        assert waits == [1, 2, 4]
        db.remember_provider_playlist.assert_not_called()
        progress.assert_not_called()
    session.submit.assert_called_once()
    assert not api.puts


def test_browser_add_stops_if_account_changes_while_waiting(monkeypatch):
    api = PlaylistAPI([])
    reply = Future()
    reply.set_result({'destination': DEST})
    session = Mock(error=None)
    session.submit.return_value = (1, reply)
    db = Mock()
    monkeypatch.setattr('dj_digger.services.soundcloud_playlists.sleep',
                        lambda delay: setattr(api, 'oauth_token', 'other-session'))
    with pytest.raises(ValueError, match='account or browser connection changed'):
        write_tracks(api, session, OWNER, [song(1)], db, {}, None, identifier=11, progress=Mock())
    assert api.reads == 3  # initial list, pre-write check, first post-write check
    session.submit.assert_called_once()
    db.remember_provider_playlist.assert_not_called()


def api_write(api, track_id, add):
    from dj_digger.services.soundcloud_playlists import api_write_track
    return api_write_track(api, OWNER, 11, track_id, add=add)


def test_client_saves_a_playlist_once_the_way_the_web_client_does(monkeypatch):
    from dj_digger import soundcloud
    from dj_digger.soundcloud_errors import SoundCloudLoginRequired

    sent = []

    class Session:
        def put(self, url, **kwargs):
            sent.append((url, kwargs))
            return SimpleNamespace(status_code=401, close=lambda: None)

    monkeypatch.delenv('SOUNDCLOUD_OAUTH_TOKEN', raising=False)
    client = soundcloud.SoundCloudClient(session=Session(), client_id='c' * 32, oauth_token='fixture-token')
    assert client.put_playlist_tracks(11, [3, 2]) == 401  # refused once: no client-ID refresh, no anonymous retry
    assert sent == [('https://api-v2.soundcloud.com/playlists/11', dict(
        params={'client_id': 'c' * 32}, json={'playlist': {'tracks': [3, 2]}},
        headers={'Authorization': 'OAuth fixture-token'}, timeout=20.0, allow_redirects=False))]
    with pytest.raises(ValueError):
        client.put_playlist_tracks(11, [3, '2'])
    monkeypatch.setattr(soundcloud.auth, 'get_stored_token', lambda: None)
    with pytest.raises(SoundCloudLoginRequired):
        soundcloud.SoundCloudClient(session=Session(), client_id='c' * 32).put_playlist_tracks(11, [3])
    assert len(sent) == 1


def test_api_write_changes_exactly_one_track_and_reads_again():
    api = PlaylistAPI([3, 1, 2])
    assert api_write(api, 1, False) == (True, []) and api.puts == [[3, 2]] and api.reads == 2
    assert api_write(api, 7, True) == (True, []) and api.puts[-1] == [3, 2, 7]
    # Already in the wanted state: nothing is written.
    assert api_write(api, 1, False) == (False, []) and api_write(api, 7, True) == (False, [])
    assert len(api.puts) == 2


@pytest.mark.parametrize('fields', [{'track_count': 4}, {'next_href': 'https://api-v2.soundcloud.com/next'},
                                    {'user_id': 99}])
def test_api_write_refuses_a_list_it_cannot_see_whole(fields):
    api = PlaylistAPI([3, 1, 2], **fields)
    with pytest.raises(ValueError, match='confirm'):
        api_write(api, 1, False)
    assert api.puts == []


def test_api_write_refuses_the_500_track_limit_and_duplicate_targets():
    api = PlaylistAPI(range(1, 501))
    with pytest.raises(ValueError, match='500-track limit'):
        api_write(api, 501, True)
    api = PlaylistAPI([3, 1, 1])
    with pytest.raises(ValueError, match='membership'):
        api_write(api, 1, False)
    assert api.puts == []


def test_only_a_refusal_with_the_playlist_unchanged_may_go_to_the_browser():
    from dj_digger.services.soundcloud_playlists import UNCERTAIN_WRITE, WriteRefused
    api = PlaylistAPI([3, 1, 2], status=403)
    with pytest.raises(WriteRefused):
        api_write(api, 1, False)
    # Refused, but the list changed meanwhile: nobody can tell what happened, so no other path tries again.
    api = PlaylistAPI([3, 1, 2], status=422, before_put=lambda a: a.members.append(9))
    with pytest.raises(ValueError, match=UNCERTAIN_WRITE) as error:
        api_write(api, 1, False)
    assert not isinstance(error.value, WriteRefused) and len(api.puts) == 1


@pytest.mark.parametrize('outcome', ['timeout', 'connection', 'server-error', 'redirect', 'ignored'])
def test_an_uncertain_write_is_reported_and_never_retried(outcome):
    import requests

    from dj_digger.services.soundcloud_playlists import UNCERTAIN_WRITE, WriteRefused
    api = PlaylistAPI([3, 1, 2], fail={'timeout': requests.ReadTimeout('fixture'),
                                       'connection': requests.ConnectionError('fixture')}.get(outcome),
                      status={'server-error': 502, 'redirect': 302}.get(outcome, 200))
    if outcome == 'ignored':  # 200, yet SoundCloud still lists the track
        api.after_put = lambda a: a.members.insert(1, 1)
    with pytest.raises(ValueError, match=UNCERTAIN_WRITE) as error:
        api_write(api, 1, False)
    assert not isinstance(error.value, WriteRefused) and api.puts == [[3, 2]]


def test_a_rate_limited_write_is_neither_retried_nor_sent_to_the_browser():
    from dj_digger.services.soundcloud_playlists import WriteRefused
    from dj_digger.soundcloud_errors import SoundCloudError
    api = PlaylistAPI([3, 1, 2], status=429)
    with pytest.raises(SoundCloudError) as error:
        api_write(api, 1, False)
    assert error.value.status_code == 429 and not isinstance(error.value, WriteRefused) and len(api.puts) == 1


def test_changes_after_the_write_are_kept_and_a_vanished_track_is_reported():
    api = PlaylistAPI([3, 1, 2], after_put=lambda a: a.members.append(9))  # added on the phone after our PUT
    assert api_write(api, 1, False) == (True, []) and api.members == [3, 2, 9]
    api = PlaylistAPI([3, 1, 2], after_put=lambda a: a.members.remove(3))  # gone after our PUT: reported, not restored
    assert api_write(api, 1, False) == (True, [3]) and api.members == [2] and len(api.puts) == 1


def test_an_add_erased_between_the_read_and_the_write_cannot_be_seen():
    """The limit of a whole-list PUT without If-Match: a track added after our read and before our write is
    overwritten, and the read afterwards looks exactly like a write nobody raced. Only the window is kept short."""
    api = PlaylistAPI([3, 1, 2], before_put=lambda a: a.members.append(9))
    assert api_write(api, 1, False) == (True, []) and api.members == [3, 2]


def test_api_additions_go_one_track_at_a_time_and_store_the_server_list(tmp_path):
    from dj_digger.services.soundcloud_playlists import WriteRefused
    api = PlaylistAPI([1, 3])
    db = Database(tmp_path / 'api.db')
    try:
        lost = []
        assert write_tracks(api, None, OWNER, [song(2), song(3), song(4)], db, db.snapshot_generations(), None,
                            identifier=11, progress=lambda *args: None, lost=lost) == (2, 1)
        assert api.puts == [[1, 3, 2], [1, 3, 2, 4]] and lost == []
        assert [t['id'] for t in db.load_crate(DEST)['tracks']] == [1, 3, 2, 4]
        api.status = 403
        with pytest.raises(WriteRefused):
            write_tracks(api, None, OWNER, [song(5)], db, db.snapshot_generations(), None,
                         identifier=11, progress=lambda *args: None)
        assert [t['id'] for t in db.load_crate(DEST)['tracks']] == [1, 3, 2, 4]
    finally:
        db.close()


def test_the_real_api_session_never_retries_a_put():
    from dj_digger import soundcloud
    retry = soundcloud.create_requests_session().get_adapter(soundcloud.API_ROOT).max_retries
    assert retry.is_retry('GET', 503)  # reads still back off
    assert not retry.is_retry('PUT', 503) and not retry.is_retry('PUT', 429)
    assert not retry._is_method_retryable('PUT')  # a read error after sending is raised, not resent
