"""Desktop orchestration. Qt receives detached values, never service objects."""
import asyncio
import json
import logging
import os
import re
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager, suppress
from copy import deepcopy
from dataclasses import replace
from datetime import date
from pathlib import Path
from time import monotonic
from uuid import uuid4

from .. import links, volumes
from ..analysis import key_names
from ..cart_models import CartCancelled
from ..config import PLAYLIST_SYNC_MODES, real_name
from ..diagnostics import log_safe_text
from ..media import MediaError
from ..models import GOT, NEW, SKIP, Cancelled, Crate, check_cancelled, is_cancelled
from ..paths import playlist_download_directory
from ..services.collection import DigOptions
from ..services.downloads import acquisition_download_link
from ..services.local_library import (
    LocalLibrary,
    matches_record,
    media_tracks,
    resolved_bpm,
    verified_sources,
)
from ..services.opening import soundcloud_track_url
from ..services.operations import OperationBusy
from ..services.playback import PlaybackQueue
from ..services.runtime import ApplicationServices
from ..services.soundcloud_playlists import SavedSetClient, refresh_saved_group, saved_set_sources
from ..services.youtube import YouTubeSession
from ..soundcloud import is_soundcloud_url
from ..soundcloud_errors import SoundCloudError
from . import desktop_startup
from .provider_imports import ProviderImports, playback_identity, provider_host, provider_url
from .store_search import StoreSearch
from .unshare import RepostReview
from .volume_folders import VolumeFolders, binding_key

LOGGER = logging.getLogger(__name__)
# Opening or downloading more tracks than this asks first.
CONFIRM_ABOVE = 10
# How long a browser opened for the SoundCloud sign-in gets to start and connect its extension.
BROWSER_START_TIMEOUT = 20.0
# The browser extension's panel sends at most one player.state per this many seconds.
BROWSER_DEBOUNCE = .2
# While a track plays, its position alone goes to the panel this rarely; the panel runs its own clock.
BROWSER_POSITION_EVERY = 5.0
# A SoundCloud page saw the user change a playlist: pull it after this much quiet, at most once per gap.
CHANGED_QUIET = 5.0
CHANGED_GAP = 60.0
SYNC_LISTED = 30  # track names listed per side in Sync with SoundCloud
# SoundCloud links the browser extension may hand over for an import (backend.import_target).
IMPORT_HOSTS = frozenset({'soundcloud.com', 'www.soundcloud.com', 'm.soundcloud.com'})
PROFILE_TABS = frozenset({'sets', 'tracks', 'albums', 'popular-tracks', 'reposts'})
NOT_TRACKS = frozenset({'likes', 'followers', 'following', 'comments', 'spotlight'})  # /<user>/<this> is no track
SYSTEM_SET = re.compile(r'discover/sets/(new-for-you|weekly)(?::|%3[aA])(?::|%3[aA])([A-Za-z0-9_-]+)')
SOUNDCLOUD_PAGES = frozenset({
    'discover', 'feed', 'stream', 'you', 'search', 'upload', 'charts', 'settings', 'messages',
    'notifications', 'pages', 'signin', 'logout', 'people', 'tags', 'terms-of-use', 'pro', 'mobile', 'jobs', 'imprint',
})


def cover_hash(text):
    """``cover.hash`` in Main.qml (32-bit multiply-add over UTF-16 units, then its magnitude):
    the browser panel draws the same record from it without ever seeing the track key."""
    value = 7
    for unit in memoryview(text.encode('utf-16-le')).cast('H'):
        value = (value * 31 + unit) & 0xFFFFFFFF
    return abs(value - (1 << 32) if value & 0x80000000 else value)


class Dismissed(Cancelled):
    """A dialog of no running job closed with Cancel or Escape: nothing was cancelled."""


class _SourceChanged(Exception):
    """The file binding changed while the source was being prepared."""


class Backend(ProviderImports, StoreSearch):
    def __init__(self, emit, services_factory=ApplicationServices, connect_browser=False, check_updates=False,
                 refresh_playlists=False, watch_volumes=False):
        self.emit = emit
        self.provider_revision = 0
        self.youtube = YouTubeSession(lambda: self.submit("youtube_disconnected"))
        self.factory = services_factory
        # Only the desktop, holding the instance lock, opens the extension channel.
        self.connect_browser_link = connect_browser
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name='gui-backend')
        self.ready = threading.Event()
        self.closing = False
        self.tasks = set()
        self.update_timer = None
        self.schedule_updates = check_updates
        self.checking_update = False
        self.pending_update = None
        self.questions = {}
        self.login_expired_asked = False
        self.rows = []
        self.record = None
        self.folder = None
        self.folder_request = None
        self.folder_open_ticket = 0
        self.volumes = VolumeFolders(self, watch_volumes)
        self.offset = 0
        self.generation = 0
        self.store_lock = asyncio.Lock()
        self.reset_stores()
        self.folder_cancel = threading.Event()
        self.folder_probe_lock = asyncio.Lock()
        self.play_generation = 0
        self.play_seq = 0
        self.started_at = 0
        self.play_stopped = 0
        self.playback = None
        self.playback_id = None
        self.play_loading = False
        self.play_queue = None
        self.queue_token = None
        self.media_epoch = 0
        self.media = {}
        self.prepared = None
        self.prefetch_task = None
        self.prefetch_attempt = None
        self.undo = []
        self.last_export = None
        self.owned_pending = None
        self.provisional_scope = ""
        # Title-only scan matches: local preview only, never ownership, download or export.
        self.preview_paths = {}
        # The playlist being imported, listed in the sidebar before it is saved.
        self.importing = None
        self.saved_playlists = []
        self.sidebar_payload = None
        self.refresh_claimed = set() if refresh_playlists else None
        self.refresh_started = False
        self.refresh_cancel = threading.Event()
        self.refresh_deadline = 0.0
        self.refresh_lock = asyncio.Lock()
        self.changed_due = {}  # playlist URL -> earliest next pull after a page hint
        self.playlist_owner = None
        self.playlist_sync_lock = asyncio.Lock()
        self.mark_lock = asyncio.Lock()
        self.player_lock = asyncio.Lock()
        self.ticker_wake = asyncio.Event()
        self.waveform_lock = asyncio.Lock()
        self.waveform_cancel = threading.Event()
        # Seeks arriving faster than the decoder can honor them collapse into the latest.
        self.seek_request = None
        self.seeking = False
        self.seeks = 0
        # The browser extension's panel (webext player.state): the window's colours and theme,
        # the details last shown, the small cover for the loaded key, and what was last queued.
        self.browser_look = {}
        self.now_playing = {}
        self.now_playing_track = None
        self.browser_artwork = ('', '')
        self.browser_default_art = ''
        self.browser_state = None
        self.skipped_token = None
        self.browser_timer = None
        # What changed the panel last (its state with no position, the seeks served) and when it went.
        self.browser_key = None
        self.browser_sent = 0.0
        self.browser_publish_lock = asyncio.Lock()
        self.progress_timer = None
        self.operation_progress = None
        self.browser_ready = not connect_browser
        self.browser_imports = {}
        self.gates_waiting = None
        # Store Adds of this desktop session that a combined run must never repeat (services/acquire.py).
        self.acquire_ledger = None
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.ready.set()
        self.loop.run_forever()
        self.loop.run_until_complete(self.loop.shutdown_asyncgens())
        self.loop.run_until_complete(self.loop.shutdown_default_executor())
        self.loop.close()
        self.send('closed', {})

    def send(self, kind, values, copy=True):
        # copy=False only for payloads built in the call from immutable values.
        detached = deepcopy(values) if copy else values
        if kind in {'error', 'message'} and 'text' in detached:
            detached['text'] = log_safe_text(detached['text'])
        self.emit(kind, detached)

    def _post(self, callback, *args):
        # A queued Qt event can outlive the worker, even during startup.
        try:
            self.loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:
            if not self.loop.is_closed():
                raise

    def submit(self, action, values=None):
        self.ready.wait()
        self._post(self._start, action, deepcopy(values or {}))

    def _start(self, action, values):
        if self.closing or self.pending_update:
            return
        task = self.loop.create_task(self.dispatch(action, values))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def answer(self, ident, values):
        def deliver():
            future = self.questions.get(ident)
            if future is not None and not future.done():
                future.set_result(deepcopy(values))
        self._post(deliver)

    async def ask(self, title, body='', fields=(), cancel=None, ok='', error='', dismiss='', opened=None,
                  categories=False, focus=''):
        """``dismiss`` names the Cancel button; answering with it raises Cancelled, or Dismissed for a
        dialog of no running job (no ``cancel``). ``opened`` is told the question's id once it is asked.
        ``categories`` lists the sections at the side and shows one at a time; ``focus`` names the field to open with focus."""
        payload = dict(title=title, body=body, fields=list(fields), ok=ok, error=error, cancel=dismiss,
                       categories=categories, focus=focus)
        return await self.request_answer('question', payload, cancel, opened)

    async def request_answer(self, kind, payload, cancel, opened=None, current=None):
        ident = uuid4().hex
        future = self.loop.create_future()
        self.questions[ident] = future
        self.send(kind, dict(payload, id=ident))
        if opened:
            opened(ident)
        try:
            while not future.done():
                if self.closing or is_cancelled(cancel) or (current and not current()):
                    raise Cancelled()
                await asyncio.wait({future}, timeout=.1)
            answer = future.result()
            if answer is None:
                raise Cancelled() if cancel is not None else Dismissed()
            check_cancelled(cancel)
            return answer
        finally:
            self.questions.pop(ident, None)
            self.send('dismiss', {'id': ident})

    async def form(self, title, body, fields, validate, cancel=None, ok='', dismiss='', categories=False):
        """Re-open the same dialog with the entered values until validation passes; a FieldError's field gets the focus."""
        error = focus = ''
        shown = {f['name'] for f in fields if f['kind'] in DISPLAY_KINDS}
        while True:
            answer = await self.ask(title, body, fields, cancel, ok, error, dismiss, categories=categories, focus=focus)
            # Read-only rows and section headers are not answers.
            answer = {name: value for name, value in answer.items() if name not in shown}
            try:
                return validate(answer)
            except ValueError as exc:
                error, focus = str(exc), getattr(exc, 'field', '')
                fields = [f if f['name'] in shown else dict(f, value=answer.get(f['name'], f['value'])) for f in fields]

    async def io(self, function, *args, **kwargs):
        return await self.services.io(function, *args, **kwargs)

    async def dispatch(self, action, values):
        try:
            if action == 'start':
                with desktop_startup('services'):
                    await self.start_services()
                return
            if not hasattr(self, 'services'):
                return
            if action == 'cancel':
                if handle := self.services.operations.visible:
                    if values.get('id', handle.id) == handle.id and self.services.operations.cancel(handle):
                        self.show_progress()
                return
            if action in {"summary", "track_link", "cart", "acquire", "download", "open"}:
                keys = set(values.get("keys", ()))
                if any(isinstance(key, str) and key.startswith("youtube:api:") for key in keys):
                    return self.import_event("youtube", "blocked")
            handler = getattr(self, 'action_' + action, None)
            if handler is None:
                raise ValueError('Unknown desktop action')
            if action in {"store_review", "store_search", "store_decide"}:
                if self.store_lock.locked() or self.services.operations.active():
                    return self.store_results("busy")
                async with self.store_lock:
                    await handler(values)
            elif action in {'mark', 'undo', 'reset_global', 'detach_file'}:
                async with self.mark_lock:
                    await handler(values)
            else:
                await handler(values)
        except Dismissed:
            pass  # a dialog closed, nothing was running: no "Cancelled"
        except (Cancelled, CartCancelled, asyncio.CancelledError):
            self.send('message', {'text': 'Cancelled'})
        except volumes.VolumeUnavailable as exc:
            self.send('error', {'text': str(exc)})
        except Exception as exc:
            if action != 'start':
                LOGGER.exception('Desktop action failed: %s', action)
            self.send('error', {'text': log_safe_text(exc)})

    async def start_services(self):
        self.services = self.factory()
        # Construct lazy resources in their owning orchestration thread.
        self.services.state
        self.services.config
        self.services.library
        self.services.downloads
        self.services.accounts
        self.services.opening
        self.services.on_token_rejected = lambda: self.submit('login_expired')
        if self.connect_browser_link:
            try:
                await self.io(self.services.connect_browser)
                # The panel's commands arrive checked on a connection thread and take the window's path.
                self.services.browser_link.on_player_command = lambda command: self.submit('remote', command)
            except Exception as exc:
                LOGGER.warning('Browser extension channel unavailable: %s', log_safe_text(exc))
        self.local = LocalLibrary(self.services.state.db, state=self.services.state)
        from ..export import recover
        messages = await self.io(recover, self.services.state.db)
        await self.sidebar()
        self.volumes.start()
        if messages:
            self.send('message', {'text': '\n'.join(messages)})
        config = self.services.config
        # The window asks for Welcome (action_welcome) once it is up: first start, or nothing imported yet.
        await self.refresh_default_art()
        welcome = not config.onboarded and (config.first_run or not self.saved_playlists)
        # An install from before Welcome asked (or that kept the placeholder) is asked once for the name gates submit.
        self.send("youtubeState", {"connected": False})
        self.send('ready', {'volume': config.volume, 'welcome': welcome,
                            'askName': not welcome and not config.name_asked and not real_name(config.user_name)})
        if self.refresh_claimed is not None:
            self._start('refresh_saved_playlists', {})
        if self.connect_browser_link and getattr(self.services, 'browser_link', None) is not None:
            self.services.browser_link.on_desktop_request = lambda request, reply: self.submit(
                'remote', dict(request, reply=reply))
            self.services.browser_link.on_playlist_changed = lambda url: self.submit('playlist_changed', {'url': url})
            self.browser_ready = True
            self.publish_browser()
        await self.action_account({})
        from .. import __version__
        from .updates import newer_stable, update_result
        available = config.available_update_version
        self.send('updateAvailable', {'version': available if newer_stable(available, __version__) else ''})
        if outcome := await self.io(update_result, __version__):
            self.send(*outcome)
        self.plan_update_check()

    async def sidebar(self, *, quiet=False):
        headers, self.playlist_owner = await self.provider_read(lambda: (self.provider_headers(), self.soundcloud_account()[2]))
        self.saved_playlists = [
            dict(title=h.title, source=h.source, count=h.count, mediaCount=h.media_count, provider=h.provider,
                 youtubeApi=h.youtube_api, csv=h.source.startswith("csv:"),
                 refreshable=h.youtube_api or h.provider == "soundcloud" and not h.source.startswith("sc-snapshot:"),
                 owned=bool(h.provider == "soundcloud" and self.playlist_owner and h.owner_id == self.playlist_owner and h.provider_id
                            and soundcloud_set_source(h.source)),
                 verifyOwner=bool(h.provider == "soundcloud" and self.playlist_owner and h.owner_id in (None, self.playlist_owner)
                                  and (not h.owner_id or not h.provider_id)
                                  and import_target(h.source) == ('set', h.source)))
            for h in headers
        ]
        self.send_sidebar(quiet=quiet)

    def send_sidebar(self, *, quiet=False):
        pending = [dict(self.importing)] if self.importing else []
        config = vars(self.services.config).copy()
        values = {'items': pending + [item for item in self.saved_playlists
                                     if not pending or item['source'] != pending[0]['source']],
                  'pinned': list(config['pinned_directories']),
                  'hidden': list(config['hidden_directories']),
                  **self.volumes.sidebar(config['pinned_directories'], config['pinned_volumes'])}
        if not quiet or values != self.sidebar_payload:
            self.sidebar_payload = values
            self.send('sidebar', values)
            self.withdraw_stale_folder()

    async def action_refresh_volumes(self, values):
        await self.volumes.refresh()

    def withdraw_stale_folder(self):
        if not self.folder_request:
            return
        try:
            self.volumes.route(self.folder_request)
        except volumes.VolumeUnavailable:
            self.new_view()
            if self.folder is not None:
                self.clear_folder_view()

    def clear_folder_view(self):
        self.folder, self.rows = None, []
        self.send('folder', dict(path='', offset=0, total=0, directories=[]))
        self.send('view', dict(generation=self.generation, title='', rows=[], local=False))

    async def action_refresh_saved_playlists(self, values):
        if self.refresh_claimed is None or self.refresh_started:
            return
        self.refresh_started = True
        changed = False
        try:
            db = self.services.state.db
            generations = db.snapshot_generations()
            headers = await self.io(self.services.library.headers)
            aliases = await self.io(db.playlist_aliases)
            groups = saved_set_sources(headers, aliases)
            if not groups:
                return
            client = self.services.client
            token = await self.io(lambda: client.oauth_token)

            def check():
                check_cancelled(self.refresh_cancel)
                if self.services.client is not client or client.oauth_token != token:
                    raise Cancelled()

            def session_guard():
                return self.services.guard_soundcloud_session(client, token, self.refresh_cancel)

            confirmed = set()
            async def refresh(handle):
                nonlocal changed
                handle.report('', 0, len(groups), 'playlists')
                for position, (identity, group) in enumerate(groups.items(), 1):
                    for attempt in range(2):
                        await self.wait_for_refresh_cooldown(self.refresh_cancel)
                        try:
                            async with self.refresh_lock:
                                if not self.refresh_claimed.isdisjoint(group):
                                    break
                                changed |= await self.io(refresh_saved_group, reader, db, group, identity, groups,
                                                         confirmed, generations, session_guard)
                        except Cancelled:
                            raise
                        except Exception as exc:
                            status = exc.status_code if isinstance(exc, SoundCloudError) else None
                            LOGGER.debug('Saved playlist refresh failed: item=%d type=%s status=%s',
                                         position, type(exc).__name__, status)
                            if status == 429:
                                delay = exc.retry_after if exc.retry_after is not None else 30
                                self.refresh_deadline = max(self.refresh_deadline, monotonic() + delay)
                                if attempt == 0:
                                    continue
                        break
                    handle.report('', position, len(groups), 'playlists')

            with SavedSetClient(client, token, check) as reader:
                await self.job('Collecting tracks', refresh, lane='refresh', cancellable=False)
        except Cancelled:
            pass
        except Exception as exc:
            LOGGER.debug('Saved playlist refresh stopped: type=%s', type(exc).__name__)
        finally:
            self.refresh_claimed = None
            if changed and not self.closing:
                try:
                    await self.sidebar(quiet=True)
                except Exception as exc:
                    LOGGER.debug('Saved playlist sidebar refresh failed: type=%s', type(exc).__name__)

    async def action_playlist_changed(self, values):
        """The extension saw the user change one of their playlists on a SoundCloud page. The hint is page-forgeable,
        so it only pulls that saved set through the startup compare-and-swap path; it never writes to SoundCloud."""
        url = values.get('url')
        if not isinstance(url, str) or url in self.changed_due and self.changed_due[url] is None:
            return  # a pull for it is already waiting and will see this change too
        due = monotonic() + max(CHANGED_QUIET, (self.changed_due.get(url) or 0) - monotonic())
        self.changed_due[url] = None
        try:
            await self.wait_on_loop(lambda: due)
        finally:
            gap_over = self.changed_due[url] = monotonic() + CHANGED_GAP
            # Forget the entry once its gap is over, so hints never pile up; a newer wait or gap keeps its own.
            self.loop.call_later(CHANGED_GAP, lambda: self.changed_due.get(url) == gap_over and self.changed_due.pop(url))
        if self.closing or self.refresh_cancel.is_set() or self.refresh_claimed is not None:
            return  # the startup pass is still to run or running, and reads every saved set
        await self.pull_saved_set(url)

    async def pull_saved_set(self, url, *, accept_empty=False):
        """Read one saved SoundCloud set again through the startup pass's compare-and-swap path (read-only).
        True only when SoundCloud confirmed the stored copy: a failed, skipped or lost read keeps the copy unchecked."""
        confirmed = set()
        try:
            db = self.services.state.db
            generations = db.snapshot_generations()
            headers = await self.io(self.services.library.headers)
            groups = saved_set_sources(headers, await self.io(db.playlist_aliases))
            matching = [(identity, group) for identity, group in groups.items() if url in group]
            if not matching:
                return False
            client = self.services.client
            token = await self.io(lambda: client.oauth_token)

            def check():
                check_cancelled(self.refresh_cancel)
                if self.services.client is not client or client.oauth_token != token:
                    raise Cancelled()

            def session_guard():
                return self.services.guard_soundcloud_session(client, token, self.refresh_cancel)

            changed = False
            with SavedSetClient(client, token, check) as reader:
                for identity, group in matching:
                    while True:
                        await self.wait_on_loop(lambda: self.refresh_deadline)
                        check_cancelled(self.refresh_cancel)
                        async with self.refresh_lock:
                            # A read queued ahead of this one may have met a 429 and set a new pause meanwhile.
                            if self.refresh_deadline <= monotonic():
                                async def pull(handle):
                                    handle.report('', 0, 1, 'playlists')
                                    updated = await self.io(refresh_saved_group, reader, db, group, identity, groups,
                                                            confirmed, generations, session_guard,
                                                            accept_empty=accept_empty)
                                    handle.report('', 1, 1, 'playlists')
                                    return updated
                                changed |= await self.job('Collecting tracks', pull, lane='refresh', cancellable=False)
                                break
        except Cancelled:
            return False
        except Exception as exc:
            status = exc.status_code if isinstance(exc, SoundCloudError) else None
            LOGGER.debug('Changed playlist pull failed: type=%s status=%s', type(exc).__name__, status)
            if status == 429:
                delay = exc.retry_after if exc.retry_after is not None else 30
                self.refresh_deadline = max(self.refresh_deadline, monotonic() + delay)
            return False
        if changed and not self.closing:
            await self.sidebar(quiet=True)
        # The read refreshes the group's canonical record; another saved copy of the same set stays unchecked.
        return bool(confirmed) and any(group[0] == url for _, group in matching)

    async def wait_on_loop(self, until):
        """Wait on the event loop, holding no worker thread, until monotonic() reaches until() or close starts."""
        while not self.refresh_cancel.is_set() and (delay := until() - monotonic()) > 0:
            await asyncio.sleep(min(delay, .1))  # short steps notice close and a deadline that moved

    async def wait_for_refresh_cooldown(self, cancel):
        while (delay := self.refresh_deadline - monotonic()) > 0:
            await self.io(cancel.wait, min(delay, threading.TIMEOUT_MAX))
            check_cancelled(cancel)
        check_cancelled(cancel)

    @asynccontextmanager
    async def manual_collection_slot(self, cancel):
        if self.refresh_claimed is None:
            await self.wait_for_refresh_cooldown(cancel)
            yield
            return
        while True:
            await self.wait_for_refresh_cooldown(cancel)
            # Keep the lock reservation in order while allowing Cancel to leave the queue.
            reservation = self.loop.create_task(self.refresh_lock.acquire())
            try:
                while not reservation.done():
                    check_cancelled(cancel)
                    await asyncio.wait((reservation,), timeout=.1)
                check_cancelled(cancel)
                # The read ahead of us may have received a 429 before releasing the lock.
                if self.refresh_deadline <= monotonic():
                    yield
                    return
            finally:
                if reservation.done() and not reservation.cancelled():
                    self.refresh_lock.release()
                else:
                    reservation.cancel()

    @staticmethod
    def source_positions(record):
        """Pop source positions in occurrence order, even when new tracks appear first."""
        positions = defaultdict(list)
        if record:
            for i in reversed(range(len(record.tracks))):
                positions[record.tracks[i].key].append(i)
        return positions

    async def publish(self, tracks, title, generation):
        from ..rows import Row
        if generation != self.generation:
            return
        source = self.store_source()
        revision = self.services.state.db.store_revision(source)
        if tracks:
            await self.overlay_stores(tracks)
            if generation != self.generation:
                return
        self.store_context = generation, source, revision
        source_tracks = self.record.tracks if self.record else tracks
        in_order = len(tracks) == len(source_tracks) and all(t is s for t, s in zip(tracks, source_tracks))
        positions = None if in_order else self.source_positions(self.record)
        self.rows = [Row(stack.pop() if positions and (stack := positions.get(t.key)) else i, t, links.categorise(t))
                     for i, t in enumerate(tracks)]
        local_playlist = source.startswith('local-playlist:')
        has_streams = any(not track.local_id for track in tracks)
        refreshable, syncable = self.record.playlist_actions() if self.record else (False, False)
        self.send('view', {'generation': generation, 'title': title, 'source': source,
                          'provider': self.record.provider if self.record else 'local',
                          'youtubeApi': bool(self.record and self.record.youtube_api), 'csv': source.startswith("csv:"),
                          'refreshable': refreshable,
                          'syncable': syncable and self.record.owner_id == self.playlist_owner,
                          'localPlaylist': local_playlist,
                          'mixedPlaylist': self.record is not None and (has_streams or not local_playlist)
                                           and any(track.local_id for track in tracks),
                          'local': self.folder is not None or (local_playlist and not has_streams),
                          'rows': [self.row_value(r) for r in self.rows]}, copy=False)

    def view_scope(self):
        return self.record.scope if self.record else self.provisional_scope

    def unskipped(self, values):
        scope = self.view_scope()
        return [r for r in self.targets(values) if self.services.state.get(r.track.key, scope) != SKIP]

    def file_fields(self, row):
        track = row.track
        local = bool(track.local_path)
        key = track.key
        path = track.local_path or self.preview_path(key)
        return dict(assigned=bool(not track.local_id and track.local_path),
                    manual=self.services.state.is_manual(key),
                    playable=bool(path or track.provider == "soundcloud" and track.id),
                    analyzable=local, exportable=local,
                    downloadable=track.free_download or bool(acquisition_download_link(track, row.records)),
                    local=local, path=path)

    def effective_bpm(self, track):
        return resolved_bpm(track, getattr(self.services, 'config', None))

    def refresh_analysis_values(self):
        """Reapply saved preferences to in-memory rows and the independent player."""
        if self.closing:
            return
        if self.rows:
            self.send_rows(self.generation)
        player = self.services.current_player
        loaded = player.loaded if player else None
        if loaded:
            # A later edit or analysis may have replaced the row since playback began.
            track = self.now_playing_track
            self.publish_now_playing(track if track and track.key == loaded.track.key else loaded.track)

    def row_value(self, row):
        t = row.track
        classic, camelot = key_names(t.key_signature) or ('', '')
        key = t.key
        openable = bool(provider_url(t))
        return dict(key=key, position=row.position + 1, title=t.title, artist=t.artist, genre=t.genre_label,
                    bpm=self.effective_bpm(t) or '', keySignature=t.key_signature, classicKey=classic, camelot=camelot, year=t.release_year or '',
                    label=t.label_name, duration=t.duration, status=self.services.state.get(key, self.view_scope()),
                    format=t.audio_format, comment=t.comment,
                    stores=', '.join(row.categories), storeNames=', '.join(row.names), url=t.permalink_url,
                    media=bool(t.local_id), publishable=openable and _has_soundcloud_id(t), provider=t.provider, **self.file_fields(row),
                    storeSearch=self.store_allowed(t), storeSaved=t.store_saved,
                    youtubeApi=t.youtube_api, openable=openable, search=row.haystack)

    async def refresh_rows(self):
        original = self.rows
        self.row_refresh = ticket = object()
        generation = self.generation
        source = self.store_source()
        revision = self.services.state.db.store_revision(source)
        rows = await self.reloaded(original, self.record)
        if generation == self.generation and self.rows is original and ticket is self.row_refresh:
            if self.store_context and (revision != self.store_context[2] or any(
                (a.track.key, a.track.title, a.track.artist, a.track.version, a.track.duration, a.track.isrc)
                != (b.track.key, b.track.title, b.track.artist, b.track.version, b.track.duration, b.track.isrc)
                for a, b in zip(self.rows, rows)
            )):
                self.reset_stores()
                self.store_context = generation, source, revision
            self.rows = rows
            self.send('rows', {'generation': generation, 'rows': [self.row_value(r) for r in rows]}, copy=False)
            player = self.services.current_player
            # Analysis or an edit may have given the playing track its BPM or key.
            if player and player.loaded and (row := next((r for r in rows if r.track.key == player.loaded.track.key), None)):
                self.publish_now_playing(row.track)

    async def reloaded(self, rows, record):
        """Copies of ``rows`` with the saved metadata of ``record`` and their current local files."""
        from ..rows import Row

        fresh = await self.provider_read(self.load_with_providers, record.source) if record else None
        # Match the nth occurrence of each key against the original playlist,
        # even if the request contains only a subset or the saved order changed.
        updated = {}
        if fresh:
            positions = self.source_positions(record)
            for track in fresh.active_tracks:
                if stack := positions.get(track.key):
                    updated[stack.pop()] = track
        local_ids = [r.track.local_id for r in rows if r.track.local_id and r.position not in updated]
        rows = [Row(r.position, t, []) if (t := updated.get(r.position)) and t.key == r.track.key
                else deepcopy(r) for r in rows]
        local = await self.io(media_tracks, self.services.state.db, local_ids) if local_ids else {}
        for row in rows:
            if row.track.local_id:
                row.track = local.get(row.track.local_id, row.track)
            elif path := self.services.state.local_file(row.track.key):
                row.track.local_path = path
        if rows and (record or self.folder):
            await self.overlay_stores([r.track for r in rows])
            for row in rows:
                row.records = links.categorise(row.track)
        return rows

    def targets(self, values, *, snapshot=True):
        """Only synchronous readers may borrow rows before their first await."""
        if values.get('generation') != self.generation:
            raise Cancelled()
        keys = set(values.get('keys', []))
        rows = [row for row in self.rows if row.track.key in keys]
        rows = [r if self.services.state.current_source(r.track)
                else replace(r, track=replace(r.track, local_path=None)) for r in rows]
        return deepcopy(rows) if snapshot else rows

    def new_view(self):
        self.reset_stores()
        self.owned_pending = None
        self.provisional_scope = ""
        self.folder_request = None
        self.folder_open_ticket += 1
        self.folder_cancel.set()
        self.folder_cancel = threading.Event()
        self.generation += 1

    async def action_load(self, values):
        self.new_view()
        generation = self.generation
        record = await self.provider_read(self.load_with_providers, values['source'])
        if generation != self.generation or record is None:
            return
        self.record, self.folder = record, None
        await self.publish(record.active_tracks, record.title, generation)

    async def action_folder(self, values):
        self.folder_open_ticket += 1
        ticket = self.folder_open_ticket
        requested = {'path': volumes.absolute(values['path']), 'token': values.get('token', '')}
        access = await self.volumes.guard(requested)
        if ticket != self.folder_open_ticket:
            return
        previous = self.folder_request
        self.new_view()
        if self.folder and previous and previous.get('token') and previous != requested:
            self.clear_folder_view()
        self.folder_request = requested
        generation = self.generation
        folder = Path(requested['path'])
        offset = max(0, int(values.get('offset', 0)))
        cancel = self.folder_cancel
        try:
            tracks, directories, total, failures = await self.folder_io(
                self.local.page, folder, offset, access=access, cancel=cancel)
        except Cancelled:
            if cancel.is_set():
                return
            raise
        if generation != self.generation:
            return
        self.record, self.folder, self.offset = None, folder, offset
        await self.publish(tracks, str(folder), generation)
        self.send('folder', dict(path=str(folder), token=requested['token'], offset=offset, total=total,
                                directories=[str(folder / name) for name in directories[:1000]]))
        # Metadata hydration uses private copies and cannot overwrite a later view. Only files
        # never probed are inspected; an indexed file already carries its tags and duration.
        # ponytail: duration 0 stands for "never probed"; a file ffprobe reads as 0 s is retried per visit.
        if not any(track.duration == 0 for track in tracks):
            return
        # One decoder for folder tags, even when the user switches pages mid-probe.
        pending = {}
        last_flush = 0.0
        def flush():
            nonlocal last_flush
            if generation == self.generation and pending:
                # The analysis range may change between probing and this delayed flush.
                patches = {}
                for index, track in pending.items():
                    if index < len(self.rows) and self.rows[index].track is track:
                        fields = self.row_value(self.rows[index])
                        patches[track.key] = {k: fields[k] for k in (
                            'artist', 'genre', 'bpm', 'keySignature', 'classicKey', 'camelot', 'year',
                            'label', 'duration', 'format', 'comment', 'search')}
                if patches:
                    self.send('rowPatch', dict(generation=generation, patches=patches), copy=False)
            pending.clear()
            last_flush = time.monotonic()

        async with self.folder_probe_lock:
            timer = None
            try:
                for index, original in enumerate(tracks):
                    if cancel.is_set() or generation != self.generation:
                        return
                    if original.duration:
                        continue
                    try:
                        def inspect():
                            path = Path(original.local_path)
                            if access:
                                access.directory(path.parent)
                            return self.local.register(path, inspect=True, cancel=cancel)
                        track = await self.io(inspect)
                    except Cancelled:
                        return
                    except (OSError, ValueError, RuntimeError) as exc:
                        if access:
                            return
                        LOGGER.info('Metadata unavailable: %s', log_safe_text(exc))
                        continue
                    if generation != self.generation or cancel.is_set():
                        return
                    if index >= len(self.rows):
                        continue
                    row = self.rows[index]
                    if row.track is not original or track.local_id != original.local_id:
                        continue  # A newer edit, refresh or replacement owns the row.
                    row.track = track
                    pending[index] = track
                    if time.monotonic() - last_flush >= .1:
                        if timer:
                            timer.cancel()
                        flush()
                    else:
                        if timer:
                            timer.cancel()
                        timer = self.loop.call_at(self.loop.time() + max(0, .1 - (time.monotonic() - last_flush)), flush)
            finally:
                if timer:
                    timer.cancel()
                flush()

    def show_progress(self, final=None):
        """Sample worker counters on the loop, bypassing the timer for lifecycle changes."""
        snapshot = self.services.operations.snapshot(final)
        if snapshot != self.operation_progress:
            self.operation_progress = snapshot
            self.send('operationProgress', snapshot)
            self.publish_browser()
            if final and self.browser_timer is not None:
                # The idle or restored scan frame must not overwrite this in the debounce window.
                self.browser_timer.cancel()
                self.flush_browser()
        if self.progress_timer is not None:
            self.progress_timer.cancel()
            self.progress_timer = None
        if snapshot['busy']:
            self.progress_timer = self.loop.call_later(.1, self.show_progress)

    async def job(self, name, work, lane='main', *, operation=None, cancellable=True):
        operations = self.services.operations
        handle = operations.start(name, lane=lane, cancellable=cancellable)
        started, op = time.monotonic(), handle.id[:8]
        operation = operation or name
        LOGGER.info('Operation started: op=%s name=%s lane=%s', op, operation, lane)
        outcome, failure = 'returned', ''
        try:
            if operations.visible is handle:
                if lane != 'refresh':
                    self.send('busy', {'value': True, 'text': name})
                self.show_progress()
            return await work(handle)
        except (Cancelled, CartCancelled, asyncio.CancelledError) as exc:
            outcome, failure = 'cancelled', f' type={type(exc).__name__}'
            raise
        except BaseException as exc:
            outcome, failure = 'raised', f' type={type(exc).__name__}'
            raise
        finally:
            if outcome == 'returned' and handle.cancel.is_set():
                outcome = 'cancelled'
            visible = operations.visible is handle
            if outcome == 'cancelled':
                handle.cancel.set()
            operations.finish(handle)
            LOGGER.info('Operation ended: op=%s name=%s lane=%s outcome=%s%s elapsed=%.3fs',
                        op, operation, lane, outcome, failure, time.monotonic() - started)
            if visible:
                self.show_progress(handle)
                self.show_progress()
                if lane != 'refresh':
                    current = operations.visible
                    busy = current is not None and current.lane != 'refresh'
                    self.send('busy', {'value': busy, 'text': self.operation_progress['label'] if busy else ''})

    def import_progress(self, handle):
        # Keep the original desktop import events alongside the shared state.
        last = None
        def report(stage, done, total, unit='tracks'):
            nonlocal last
            handle.report(stage, done, total, unit)
            now = time.monotonic()
            if last is None or done == total or now - last >= .1:
                last = now
                self._post(self.send, 'importProgress', dict(stage=stage, done=done, total=total or 0))
        return report

    async def action_dig(self, values):
        target = values.get('target')
        # A refresh keeps its rows until the new ones are in; a new import shows itself at once.
        # ``add`` is a link the browser extension handed over, already checked (action_remote).
        adding = not target or values.get('add')
        if adding:
            target = target or (await self.form('Import playlist from link', '', [
                field('target', 'Paste a playlist link from SoundCloud, YouTube or YouTube Music',
                      hint='Spotify and TIDAL playlists come in as a CSV file; paste their link to see how.')],
                playlist_link('target'), ok='Import'))['target'].strip()
        if not is_soundcloud_url(target):
            return await self.provider_link(target)
        snapshot = {}
        if (parsed := import_target(target)) and parsed[0] == 'system-set':
            target = parsed[1]
            snapshot['snapshot_date'] = values.get('snapshot_date') or date.today().isoformat()
        shown = [0.0]

        async def work(handle):
            if accepted := values.get('accepted'):
                await accepted()
            if adding:
                self.new_view()
                self.record, self.folder = None, None
                self.importing = dict(title=target, source=target, pending=True)
                self.show_import(Crate(source=target, tracks=[], title=target), self.generation)
            generation = self.generation

            from ..services.collection import STAGE_HUBS
            report = self.import_progress(handle)
            def progress(stage, done, total):
                report(stage, done, total, 'links' if stage == STAGE_HUBS else 'tracks')

            def arrived(crate):
                # Each batch rebuilds the table, so only show it again when complete or after a second.
                now = time.monotonic()
                complete = bool(crate.declared_count) and len(crate.tracks) >= crate.declared_count
                if adding and (complete or now - shown[0] >= 1):
                    shown[0] = now
                    self._post(self.show_import, crate, generation)

            try:
                if adding:
                    await self.sidebar()
                async with self.manual_collection_slot(handle.cancel):
                    result = await self.io(self.services.collection.collect, target,
                                           DigOptions(manual_import=not values.get('target')),
                                           self.services.state.db.snapshot_generations(), 'none', None,
                                           handle.cancel, progress, arrived, **snapshot)
                    if (self.refresh_claimed is not None and result.record and not result.record.partial
                            and not handle.cancel.is_set()):
                        self.refresh_claimed.update((target, result.record.source))
                if result.record and (adding or not result.record.partial) and generation == self.generation:
                    self.record, self.folder = result.record, None
                    self.new_view()
                    await self.publish(result.record.active_tracks, result.record.title, self.generation)
                if result.record and not result.record.partial and not handle.cancel.is_set():
                    self.send("playlistImported", {"provider": result.record.provider, "source": result.record.source})
                    if adding:
                        return result.record
            finally:
                if adding and generation == self.generation:
                    # Nothing was saved (failed, cancelled or empty): withdraw the half-filled view.
                    self.new_view()
                    self.rows = []
                    self.send('view', {'generation': self.generation, 'title': '', 'source': '', 'local': False, 'rows': []})
                self.importing = None
                self.send('importProgress', {})
                await self.sidebar()

        imported = await self.job('Collecting tracks', work, operation=None if adding else 'Collection sync')
        if imported:
            await self.store_imported(imported)

    def show_import(self, crate, generation):
        """The tracks of an import so far, shown under its provisional sidebar entry; not saved yet."""
        from ..rows import Row
        if generation != self.generation:
            return
        self.provisional_scope = crate.scope
        self.rows = [Row(i, t, links.categorise(t)) for i, t in enumerate(crate.tracks)]
        self.send('view', {'generation': generation, 'title': crate.title, 'source': crate.source, 'local': False,
                           'rows': [self.row_value(r) for r in self.rows]}, copy=False)
        if self.importing and self.importing['title'] != crate.title:
            self.importing['title'] = crate.title
            self.send_sidebar()

    async def action_refresh(self, values):
        # The sidebar refreshes the playlist it was asked about, shown first.
        source = values.get('source') or (self.record.source if self.record else '')
        if source.startswith(('local-playlist:', 'sc-snapshot:')):
            await self.action_load({'source': source})
            return
        if values.get('source') and not (self.record and self.record.source == source):
            await self.action_load({'source': source})
        if self.record and self.record.source == source:
            if self.record.youtube_api:
                return await self.provider_job(self.record.provider, values, source=source, refresh=True)
            if source.startswith("csv:"):
                return self.import_event(self.record.provider, "csv", source)
            if self.record.provider != "soundcloud":
                await self.action_load({'source': source})
                return
            await self.action_dig({'target': source})
        elif self.folder:
            await self.action_folder(dict(self.folder_request or {'path': str(self.folder)}, offset=self.offset))

    async def action_mark(self, values):
        crate = self.owned_crate()
        rows = self.targets(values, snapshot=False)
        status = values['status']
        if status not in {NEW, GOT, SKIP}:
            raise ValueError('Invalid status')
        changes = [(r.track.key, status) for r in rows]
        decisions = await self.io(self.services.state.set_many, changes, self.view_scope(),
                                  expected_crate=crate)
        self.publish_decisions(decisions)
        if decisions:
            self.send('message', {'text': MARKED[status], 'args': [len(decisions)], 'shortcut': 'Ctrl+Z'})

    def publish_decisions(self, decisions):
        if decisions:
            self.undo.append(decisions)
            self.send_statuses((item.key for item in decisions), self.changed_files(decisions))

    def owned_tracks(self, values):
        return {r.track.key: r.track for r in self.targets(values) if not r.track.local_id}

    def owned_crate(self):
        if self.record:
            source = self.record.source
            return source, self.services.state.db.crate_generation(source)

    def owned_error(self, code):
        self.send('ownedError', {'code': code})

    async def action_assign_file(self, values):
        crate = self.owned_crate()
        tracks = self.owned_tracks(values)
        if len(tracks) != 1:
            return self.owned_error('invalid_selection')
        key = next(iter(tracks))
        if not values.get('path'):
            return self.owned_error('invalid_file')
        revisions = {key: self.services.state.observe_file(key).revision}
        await self.assign_owned(values['generation'], crate, revisions, {key: (Path(values['path']), None)})

    async def action_scan_owned(self, values):
        crate = self.owned_crate()
        tracks = [r.track for r in self.targets(values)]
        if not tracks:
            return self.owned_error('invalid_selection')
        if not values.get('folder'):
            return self.owned_error('invalid_folder')
        generation = self.generation
        self.owned_pending = None

        async def scan(handle):
            try:
                result = await self.io(self.services.library.scan_owned, tracks,
                                       Path(values['folder']), handle.cancel, progress=lambda n, total: handle.report('', n, total))
            except (OSError, ValueError, MediaError):
                return self.owned_error('invalid_folder')
            check_cancelled(handle.cancel)
            if generation != self.generation or crate != self.owned_crate():
                return self.owned_error('stale')
            token = uuid4().hex
            self.owned_pending = token, generation, crate, result
            self.send('ownedMatches', dict(generation=generation, token=token, matched=result.matched,
                                           ambiguous=result.ambiguous, missing=result.missing))

        await self.job('Scanning', scan)

    async def action_discard_owned(self, values):
        if self.owned_pending and self.owned_pending[0] == values.get('token'):
            self.owned_pending = None

    async def action_apply_owned(self, values):
        if not self.owned_pending or self.owned_pending[:2] != (values.get('token'), values.get('generation')):
            return self.owned_error('stale')
        _, generation, crate, result = self.owned_pending
        self.owned_pending = None
        await self.assign_owned(generation, crate, result.revisions, result.files)

    async def assign_owned(self, generation, crate, revisions, files):
        if generation != self.generation or crate != self.owned_crate():
            return self.owned_error('stale')

        async def assign(handle):
            try:
                paths = await self.io(self.services.library.register_owned, files, handle.cancel, progress=handle.files)
            except (OSError, ValueError, MediaError):
                return self.owned_error('invalid_file')
            async with self.mark_lock:
                check_cancelled(handle.cancel)
                if generation != self.generation or crate != self.owned_crate():
                    return self.owned_error('stale')
                decisions = await self.io(self.services.state.set_many, [(key, GOT) for key in revisions],
                                          self.view_scope(), files=paths, revisions=revisions, expected_crate=crate)
                self.publish_decisions(decisions)
                if paths and decisions:
                    await self.refresh_rows()
                if len(decisions) != len(revisions):
                    self.owned_error('stale')
        await self.job('Scanning', assign)

    async def action_detach_file(self, values):
        crate = self.owned_crate()
        tracks = self.owned_tracks(values)
        if not tracks:
            return self.owned_error('invalid_selection')
        self.publish_decisions(await self.io(self.services.state.detach, tracks, self.view_scope(),
                                             expected_crate=crate))
        await self.refresh_rows()

    async def action_reset_global(self, values):
        crate = self.owned_crate()
        keys = [r.track.key for r in self.targets(values, snapshot=False)]
        self.publish_decisions(await self.io(self.services.state.reset_global, keys, self.view_scope(),
                                             expected_crate=crate))

    async def action_undo(self, values):
        if self.undo:
            changes = self.changed_files(self.undo[-1])
            restored = await self.io(self.services.state.undo, self.undo[-1])
            self.undo.pop()
            self.send_statuses((item.key for item in restored), changes)
            if changes and restored:
                await self.refresh_rows()

    async def mark_queue_skip(self, token):
        """One skip per live position token, independent of the current view."""
        async with self.mark_lock:
            if not token or token != self.queue_position_token():
                return False
            queue = self.play_queue
            self.queue_token = None
            key = queue.current[1].key
            if self.services.state.get(key, queue.scope) == SKIP:
                return False
            decisions = await self.io(self.services.state.set_many, [(key, SKIP)], queue.scope,
                                      expected_crate=(queue.source, queue.crate_generation))
            self.publish_decisions(decisions)
            return bool(decisions)

    @staticmethod
    def changed_files(decisions):
        return {item.key for item in decisions if item.previous and
                (item.path, item.manual) != (item.previous.path, item.previous.manual)}

    def send_statuses(self, keys, files=()):
        scope = self.view_scope()
        patches = {key: {'status': self.services.state.get(key, scope)} for key in keys}
        for key in patches.keys() & self.preview_paths.keys():
            if not self.preview_path(key):
                self.preview_paths.pop(key)
                patches[key]['path'] = self.services.state.local_file(key) or ''
        if files:
            for row in self.rows:
                track = row.track
                if track.key in files and track.key in patches and not track.local_id:
                    track.local_path = self.services.state.local_file(track.key)
                    patches[track.key].update(self.file_fields(row))
        self.send('rowPatch', dict(generation=self.generation, patches=patches), copy=False)

    def send_rows(self, generation):
        """Statuses changed but the crate did not: rebuild the row values from memory."""
        if generation == self.generation:
            self.send('rows', {'generation': generation, 'rows': [self.row_value(r) for r in self.rows]}, copy=False)

    async def action_open(self, values):
        scope = self.view_scope()
        rows = self.unskipped(values)
        urls = []
        stores = set(values.get('stores') or ())
        for row in rows:
            # A store filter names stores as the Stores column does, a gate by its site.
            candidates = [record for record, name in zip(row.records, row.names)
                          if (not stores or name in stores) and links.is_openable(record.link_url)]
            if candidates:
                urls.append((row.track.key, candidates[0].link_url))
        async def work(handle):
            if len(urls) > CONFIRM_ABOVE:
                await self.ask('Open in browser', '', [dict(field('count', '', 'Open {0} tabs in the browser?', 'note'), args=[len(urls)]),
                                                       field('urls', '', '\n'.join(url for _, url in urls), 'log')], handle.cancel, ok='Open')
            handle.report('', 0, len(urls), 'links')
            for index, (key, url) in enumerate(urls, 1):
                check_cancelled(handle.cancel)
                await self.io(self.services.opening.open_one, url, key, self.services.config.browser, scope)
                handle.report('', index, len(urls), 'links')
            await self.refresh_rows()
        if urls:
            await self.job('Open links', work)

    async def action_track_link(self, values):
        from ..services.opening import soundcloud_track_url, track_search_url

        rows = self.targets(values)
        if len(rows) != 1:
            raise ValueError('Select one track')
        track = rows[0].track
        provider = values['provider']
        if provider == "SoundCloud" and track.provider != "soundcloud":
            return self.import_event(track.provider, "blocked")
        url = (soundcloud_track_url(track.permalink_url) if provider == 'SoundCloud'
               else track_search_url(provider, track.artist, track.title))
        if not url or not await self.io(self.services.opening.open_one, url, None, self.services.config.browser):
            raise ValueError('Could not open the track link')

    async def create_soundcloud_playlist(self, title, sharing, tracks):
        await self.write_soundcloud_tracks(tracks, title=title, sharing=sharing)

    async def add_to_soundcloud_playlist(self, source, tracks, *, confirm=True):
        raw = await self.io(self.services.state.db.load_crate, source)
        if not raw or raw.get("provider", "soundcloud") != "soundcloud":
            raise ValueError('Refresh the playlist to verify its SoundCloud identity')
        identifier = raw.get('provider_id')
        # A private share link is synced only once its playlist ID is known, so the write lands on that playlist.
        if (not soundcloud_set_source(source) or import_target(source) != ('set', source) and identifier is None
                or identifier is not None and (type(identifier) is not int or identifier <= 0)):
            raise ValueError('Refresh the playlist to verify its SoundCloud identity')
        await self.write_soundcloud_tracks(tracks, title=raw['title'], identifier=identifier, source=source, confirm=confirm)
        if self.record and self.record.source == source:
            await self.action_load({'source': source})

    async def write_soundcloud_tracks(self, tracks, *, title, sharing='private', identifier=None, source=None, confirm=True):
        from ..services.soundcloud_playlists import (
            WriteRefused,
            account_profile,
            playlist_detail,
            set_destination,
            write_tracks,
        )

        async def work(handle):
            client, db = self.services.client, self.services.state.db
            counts = [0, 0]
            update = self.import_progress(handle)
            def progress(added, skipped, total):
                counts[:] = [added, skipped]
                update(handle.name, added + skipped, total)

            destination_id, destination_title, owner = identifier, title, None
            if source:
                owner = await self.io(account_profile, client)
                if owner[0] != self.playlist_owner:
                    raise ValueError('SoundCloud account or browser connection changed')
                data, _ = await self.io(playlist_detail, client, owner, identifier, source)
                if not set_destination(source, data['permalink_url']):
                    raise ValueError('SoundCloud could not confirm the playlist and its owner')
                destination_id, destination_title = data['id'], data['title']
                if confirm:
                    await self.ask('Save on SoundCloud', '', [field('account', 'SoundCloud account', owner[1], 'path'),
                                   field('playlist', 'Playlist', destination_title, 'path'),
                                   field('sharing', 'Visibility', 'Existing playlist', 'note')],
                                   handle.cancel, ok='Save on SoundCloud')
                # An existing playlist is written through SoundCloud's API; the browser only if SoundCloud refuses it.
                lost = []
                try:
                    await self.wait_for_refresh_cooldown(handle.cancel)  # a 429 pause holds writes too
                    async with self.refresh_lock:
                        added, skipped = await self.io(write_tracks, client, None, owner, tracks, db,
                                                       db.snapshot_generations(), handle.cancel,
                                                       identifier=destination_id, progress=progress, lost=lost)
                except WriteRefused:
                    LOGGER.info('SoundCloud refused the playlist API write; trying the browser extension')
                except Exception as exc:
                    if isinstance(exc, SoundCloudError) and exc.status_code == 429:
                        self.refresh_deadline = max(self.refresh_deadline, monotonic() + 30)
                    if counts[0]:
                        self.send('message', {'text': 'Check the playlist on SoundCloud before continuing. Confirmed additions: {0}. Already present: {1}.',
                                              'args': counts})
                    raise
                else:
                    await self.sidebar()
                    self.send('message', {'text': 'SoundCloud: added {0}, already present {1}.', 'args': [added, skipped]})
                    self.report_lost_tracks(lost)
                    return
                finally:
                    self.send('importProgress', {})

            await self.wake_browser('Opening your browser to save on SoundCloud…')
            link = self.services.browser_link
            connections = [c for c in link.connections() if c.compatible and c.hello.get('permissions') is not False] if link else []
            if not connections:
                raise ValueError('Connect the SoundCloud browser extension first')
            connections = [c for c in connections if c.hello.get('playlistWrite') is True]
            if not connections:
                raise ValueError('The extension is out of date: reload it in your browser')
            connection = connections[0]
            if len(connections) > 1 and (confirm or not source):
                options = [[str(i), '{0} ({1})', c.hello.get('browser', ''), str(i + 1)] for i, c in enumerate(connections)]
                answer = await self.form('Choose the SoundCloud browser', '', [field('browser', 'Browser', '0', 'choice', options)],
                                         lambda a: a, handle.cancel)
                connection = connections[int(answer['browser'])]
            elif len(connections) > 1:
                connection = max(connections, key=lambda c: c.last_active)
            session = connection.session()
            try:
                if owner is None:
                    owner = await self.io(account_profile, client)
                    await self.ask('Save on SoundCloud', '', [field('account', 'SoundCloud account', owner[1], 'path'),
                                   field('browser', 'Browser', connection.hello.get('browser', ''), 'note'),
                                   field('playlist', 'Playlist', destination_title, 'path'),
                                   field('sharing', 'Visibility', 'Public' if sharing == 'public' else 'Private', 'note')],
                                   handle.cancel, ok='Save on SoundCloud')
                elif await self.io(account_profile, client) != owner:
                    raise ValueError('SoundCloud account or browser connection changed')
                try:
                    added, skipped = await self.io(write_tracks, client, session, owner, tracks, db,
                                                   db.snapshot_generations(), handle.cancel,
                                                   title=destination_title, sharing=sharing, identifier=destination_id, progress=progress)
                except Cancelled:
                    self.send('message', {'text': 'Check the playlist on SoundCloud before continuing. Confirmed additions: {0}. Already present: {1}.',
                                          'args': counts})
                    raise
                except Exception:
                    detail = dict(field('confirmed', '', 'Check the playlist on SoundCloud before continuing. Confirmed additions: {0}. Already present: {1}.', 'note'),
                                  args=counts)
                    if session.error:
                        await self.ask('Save on SoundCloud', '', [detail], handle.cancel, ok='Close')
                    elif await self.skippable(self.ask('Save on SoundCloud', '', [detail], handle.cancel,
                                                       ok='Open SoundCloud playlists', dismiss='Close'), handle.cancel):
                        await self.io(session.request, 'playlist.review', {})
                    raise
                finally:
                    self.send('importProgress', {})
                await self.sidebar()
                self.send('message', {'text': 'SoundCloud: added {0}, already present {1}.', 'args': [added, skipped]})
            finally:
                session.close()

        await self.job('Saving on SoundCloud', work, operation='SoundCloud playlist sync' if source else None)

    def report_lost_tracks(self, lost):
        """Other tracks the read before a write held and the read after it lacks: removed elsewhere meanwhile, or
        a change SoundCloud's whole-list save could not keep. Never restored automatically."""
        if lost:
            self.send('error', {'text': 'SoundCloud no longer lists {0} other tracks of this playlist. Check it on SoundCloud.',
                                'args': [len(lost)]})

    async def action_unshare(self, values):
        tracks = [r.track for r in self.targets(values) if r.track.provider == "soundcloud"
                  and not r.track.local_id and type(r.track.id) is int and r.track.id > 0]
        if tracks:
            async def work(handle):
                await RepostReview(self, handle, manual=True).finish(tracks)
            await self.job('unshare', work)

    async def action_download(self, values):
        scope = self.view_scope()
        rows = [r for r in self.unskipped(values) if r.track.local_path or r.track.provider == "soundcloud"]
        record = self.record
        if not rows:
            return
        request = await self.download_request(record)
        async def work(handle):
            if len(rows) > CONFIRM_ABOVE:
                await self.ask('Download', '', [dict(field('count', '', 'Download {0} tracks?', 'note'), args=[len(rows)])],
                               handle.cancel, ok='Download')
            review = RepostReview(self, handle)
            workflow, flushing, failed, waiting, settled, browser = self.download_workflow(
                handle, request, rows, values, observe=review.observe)
            if any(not row.track.local_path for row in rows):
                await review.before()
            remote = await self.settle_local(rows, request.directory, handle)
            while remote:
                async with flushing():
                    await self.io(workflow.run_batch, remote)
                await self.refresh_rows()
                # Rows the batch handed on and never settled (more gates than one browser batch takes)
                # are retried with the failed ones.
                left = waiting - settled
                remote = await self.download_results(remote, failed, left, browser[0], handle.cancel, scope)
                for seen in (failed, waiting, settled):
                    seen.clear()
            await self.refresh_rows()
            await review.finish()
        if any(r.track.provider == "soundcloud" and not r.track.local_path for r in rows):
            self.services.client
        await self.job('Downloading', work)

    async def download_request(self, record):
        """The folder and crate generation of ``record``, the playlist the selection was taken from (§3.5).
        Taken before first-run Settings may switch the view; the folder Settings chose still applies."""
        from ..services.downloads import DownloadRequest
        source = record.source if record else ''
        generation = self.services.state.db.crate_generation(source)
        if self.services.config.first_run:
            # Asked once: Skip keeps the defaults and the download goes ahead.
            self.services.config.first_run = False
            if not await self.skippable(self.action_settings({})):
                self.send('message', {'text': 'Downloading to {0}; change the folder in Settings',
                                      'args': [self.services.config.download_directory]})
        directory = playlist_download_directory(self.services.config.download_directory,
                                                record.title if record and not record.youtube_api else '')
        return DownloadRequest(source, generation, directory, 20)

    def download_workflow(self, handle, request, rows, values, *, acquire=False, observe=None):
        """The download workflow with its prerequisite and gate prompts and per-row progress.
        ``observe`` also sees every event, on the thread that sent it."""
        from ..services.downloads import DownloadWorkflow
        labels = {row.track.key: row.track.label for row in rows}
        def prerequisites(profile, auth):
            async def configure():
                # Each step can be skipped on its own; its rows then end in the results with why.
                ready = []
                for items, step, group in ((profile, lambda: self.action_settings({}), 'profile'),
                                           (auth, lambda: self.authenticate(handle.cancel), 'login')):
                    if items and await self.skippable(step(), handle.cancel):
                        ready += items
                    else:
                        for track, _url in items:
                            failed[track.key] = (group, '')
                            put(track.key, -1)
                check_cancelled(handle.cancel)
                return ready
            return asyncio.run_coroutine_threadsafe(configure(), self.loop).result()
        def attend(reasons):
            # Nothing of the browser is shown unless the person asks for it here (plan Z2).
            async def question():
                gates = [['{0}: {1}', labels.get(key, key), gate_reason(reason)] for key, reason in reasons.items()]
                def waiting(ident):
                    # The browser panel shows how many and may answer this question (action_remote).
                    self.gates_waiting = (ident, len(reasons))
                    self.publish_browser()
                try:
                    answer = await self.ask('Gates need you', 'These gates want something only you can do, '
                                            'such as a login or a CAPTCHA.',
                                            [lines_field('gates', '', gates),
                                             field('next', '', 'open', 'buttons',
                                                   [['open', 'Open in browser'], ['skip', 'Skip these']])],
                                            handle.cancel, dismiss='Stop download', opened=waiting)
                except Cancelled:
                    # Stop download ends the whole download, not just this question.
                    self.services.operations.cancel(handle)
                    raise
                finally:
                    self.gates_waiting = None
                    self.publish_browser()
                return answer['next'] == 'open'
            return asyncio.run_coroutine_threadsafe(question(), self.loop).result()
        put, flushing = self.progress_batch(values)
        failed, waiting, settled, browser = {}, set(), set(), [False]
        def emit(event):
            if event.kind == 'progress':
                put(event.key, event.progress)
            elif event.kind == 'waiting':
                waiting.add(event.key)
                put(event.key, .5)  # handed on: the browser pass, a wizard or the next run
            elif event.kind == 'downloaded':
                settled.add(event.key)
                put(event.key, 1.0)
            elif event.kind in {'no_download', 'not_started'}:
                put(event.key, .5)  # only a combined run sends these: on to the store step or a resume
            elif event.kind in {'failed', 'unrecorded', 'cancelled'}:
                settled.add(event.key)
                put(event.key, -1)
                if event.kind != 'cancelled':
                    failed[event.key] = (event.group, event.message)
            elif event.kind == 'browser_started':
                browser[0] = True
                self.send('busy', {'value': True, 'text': 'Downloading gates in the background'})
            elif event.kind == 'browser_finished':
                self.send('busy', {'value': True, 'text': 'Downloading'})
            elif event.kind == 'status':
                self.send('message', {'text': event.message})
            if observe is not None:
                observe(event)
        workflow = DownloadWorkflow(self.services.downloads, request, handle,
                                    client=lambda: self.services.client, config=self.services.config,
                                    emit=emit, prerequisites=prerequisites, attend=attend, acquire=acquire,
                                    progress=handle.report)
        return workflow, flushing, failed, waiting, settled, browser

    async def download_results(self, remote, failed, left, browser_used, cancel, scope=""):
        """What a gate batch could not get, and what to do about it (plan Z3): the items to run again."""
        keys = list(failed) + [key for key in left if key not in failed]
        if not keys or is_cancelled(cancel):  # a cancelled download ends without another question
            return []
        by_key = {track.key: (track, url) for track, url in remote}
        lines, human = [], False
        for key in keys:
            if key in by_key:
                text, needs_person = failure_reason(*failed.get(key, ('left', '')))
                lines.append(by_key[key][0].label + ': ' + text)
                human = human or needs_person
        # The first button is the default: the browser when a person must act, else another try.
        options = [['open', 'Open in browser'], ['retry', 'Retry these']]
        if not human:
            options.reverse()
        if browser_used and not (self.services.browser_link and self.services.browser_link.connections()):
            options.append(['connect', 'Connect browser and retry'])
        # The batch has ended: nothing runs while the results wait for an answer.
        self.send('busy', {'value': False, 'text': ''})
        try:
            answer = await self.ask('Download results', '', [field('results', '', '\n'.join(lines), 'log'),
                                                              field('next', '', options[0][0], 'buttons', options)],
                                    cancel, dismiss='Close')
        except Cancelled:
            if self.closing or is_cancelled(cancel):
                raise
            return []
        chosen = [by_key[key] for key in keys if key in by_key]
        if answer['next'] == 'open':
            for track, url in chosen:
                check_cancelled(cancel)
                await self.io(self.services.opening.open_one, url or track.permalink_url, track.key,
                              self.services.config.browser, scope)
            return []
        if answer['next'] not in {'retry', 'connect'}:
            return []
        self.send('busy', {'value': True, 'text': 'Downloading'})
        if answer['next'] == 'connect':
            await self.connect_browser(cancel)
        return chosen

    def progress_batch(self, values):
        """Download threads `put` progress; inside `flushing()` the loop sends it every 100 ms."""
        pending = {}
        pending_lock = threading.Lock()
        def put(key, progress):
            with pending_lock:
                pending[key] = progress
        @asynccontextmanager
        async def flushing():
            settled = asyncio.Event()
            async def flush():
                while True:
                    with pending_lock:
                        updates = dict(pending)
                        pending.clear()
                    if updates:
                        self.send('progress', {'generation': values['generation'], 'updates': updates})
                    if settled.is_set():
                        return
                    await asyncio.sleep(.1)
            monitor = self.loop.create_task(flush())
            try:
                yield
            finally:
                settled.set()
                await monitor
        return put, flushing

    async def settle_local(self, rows, directory, handle):
        """Copy or mark rows already on disk; return the rest with their gate links."""
        from ..services.downloads import find_gate_url
        remote = []
        total = sum(bool(row.track.local_path) for row in rows)
        done = 0
        if total:
            handle.files(0, total)
        for row in rows:
            check_cancelled(handle.cancel)
            if row.track.local_path:
                state = self.services.state
                track = row.track
                if not state.current_source(track) or (track.local_id and not await self.io(
                        lambda: matches_record(track.local_path, state.db.media(track.local_id)))):
                    raise Cancelled()
                if await self.io(self.services.library.needs_copy, row.track.local_path, directory):
                    await self.io(self.services.downloads.copy, row.track.key, Path(row.track.local_path), directory, handle.cancel)
                else:
                    await self.io(self.services.library.mark_existing, row.track)
                done += 1
                handle.files(done, total)
            else:
                remote.append((row.track, find_gate_url(row.records)))
        return remote

    async def action_analyze(self, values):
        selected = {Path(r.track.local_path): r.track for r in self.targets(values, snapshot=False) if r.track.local_path}
        request = self.folder_request
        if request:
            await self.volumes.guard(request)
        await self.analyze_paths(tuple(selected), sources=selected, request=request, notation=values.get('keyNotation', ''))

    async def analysis_preflight(self, notation, folder=None):
        """The tempo range, key notation and whether to ask, before any analysis; Cancel starts and saves nothing."""
        config = self.services.config
        if not config.ask_before_analysis:
            return False
        notation = notation if notation in dict(KEY_NOTATIONS) else 'camelot'

        def validate(answer):
            if answer.get('keyNotation') not in dict(KEY_NOTATIONS):
                raise FieldError('Key notation', 'keyNotation')
            return (*bpm_bounds(answer), answer['keyNotation'], answer.get('dont_ask') is True)
        low, high, chosen, quiet = await self.form('Analyze BPM / key', ANALYSIS_RANGE_HINT, [
            *bpm_range_fields(config),
            field('keyNotation', 'Key notation', notation, 'choice', KEY_NOTATIONS),
            field('dont_ask', "Don't ask again", False, 'bool', hint='Preferences can turn this question back on.'),
            *([field('folder', 'Folder', str(folder), 'path')] if folder is not None else [])],
            validate, ok='Analyze', dismiss='Cancel')
        changed = (low, high) != (config.analysis_bpm_min, config.analysis_bpm_max)
        values = {**(dict(analysis_bpm_min=low, analysis_bpm_max=high) if changed else {}),
                  **({'ask_before_analysis': False} if quiet else {})}
        if values and not await self.io(self.services.accounts.save_preferences, values):
            raise OSError('Could not save preferences')
        if changed:
            self.refresh_analysis_values()
        if chosen != notation:
            self.send('presentation', {'keyNotation': chosen})
        return True

    async def analyze_paths(self, paths=(), *, sources=None, folder=None, access=None, request=None, notation=''):
        """``request`` was guarded by the caller; it is guarded again when the settings dialog was open in between."""
        from ..analysis import analyze_track
        from ..analysis_report import AnalysisReport
        if await self.analysis_preflight(notation, folder) and request:
            access = await self.volumes.guard(request)
        async def work(handle):
            selected = paths
            if folder is not None:
                selected = await self.folder_io(self.local.selection, folder, access=access, cancel=handle.cancel)
            handle.files(0, len(selected))
            def analyze():
                from importlib.util import find_spec

                from ..media import binary
                if find_spec('librosa') is None:
                    raise ValueError('Install the analyze extra to analyze audio')
                binary('ffmpeg')
                binary('ffprobe')
                with AnalysisReport() as report:
                    for index, path in enumerate(selected, 1):
                        check_cancelled(handle.cancel)
                        try:
                            if sources:
                                source = sources[path]
                                state = self.services.state
                                if not state.current_source(source) or (source.local_id and not matches_record(
                                        path, state.db.media(source.local_id))):
                                    raise Cancelled()
                            track = self.local.register(path, cancel=handle.cancel)
                            report.record(path, analyze_track(self.services.state.db, track, handle.cancel))
                        except Cancelled:
                            raise
                        except Exception as exc:
                            report.record(path, error=exc)
                        handle.files(index, len(selected))
                return dict(report.counts)
            counts = await self.io(analyze)
            self.send('message', {'text': 'Analysis: {0} keys, {1} unresolved, {2} errors', 'args': [counts['keys'], counts['no_key'], counts['errors']]})
            await self.refresh_rows()
        await self.job('Analyzing audio', work)

    async def action_edit(self, values):
        import math
        rows = self.targets(values)
        if len(rows) != 1 or not rows[0].track.local_id:
            return
        track = rows[0].track
        request = self.folder_request
        self.new_view()
        self.folder_request = request
        await self.publish([r.track for r in self.rows], self.record.title if self.record else str(self.folder or ''), self.generation)
        from ..services.local_library import media_analysis_values
        record = await self.io(self.services.state.db.media, track.local_id)
        resolved = await self.io(media_analysis_values, self.services.state.db, record)
        from ..analysis import NOTES, camelot
        KEYS = (*NOTES, *(note + "m" for note in NOTES))
        shown_bpm = self.effective_bpm(track)
        seeded = dict(bpm=f'{shown_bpm:g}' if shown_bpm else '', key=track.key_signature if track.key_signature in KEYS else '')
        def validate(answer):
            # Saving what was shown keeps an estimate or a tag as it is, so a later range change still applies.
            changed = {name: str(answer[name]).strip() for name in seeded if str(answer[name]).strip() != seeded[name]}
            if changed.get('bpm'):
                try:
                    bpm = float(changed['bpm'])
                except ValueError:
                    bpm = math.nan
                if not math.isfinite(bpm) or not 0 < bpm <= 999:
                    raise FieldError('BPM must be between 0 and 999', 'bpm')
                changed['bpm'] = bpm
            return changed
        changed = await self.form('Edit BPM / key', f"BPM: {resolved['bpm'][1]}; Key: {resolved['key'][1]}",
                                  [field('bpm', 'BPM', seeded['bpm'], 'number'),
                                   field('key', 'Key', seeded['key'], 'choice',
                                         [['', ''], *[[k, f'{k} / {camelot(k)}'] for k in KEYS]])], validate, ok='Save')
        if changed:
            await self.update_manual(track.local_id, **changed)
        await self.refresh_rows()

    async def update_manual(self, media_id, **values):
        """Change some manual values of a local file; an empty value goes back to tags or analysis."""
        db = self.services.state.db
        manual = json.loads((await self.io(db.media_values, media_id)).get('manual_json') or '{}')
        for name, value in values.items():
            if value:
                manual[name] = value
            else:
                manual.pop(name, None)
        await self.io(db.set_media_manual, media_id, manual)

    async def action_rename(self, values):
        """Edit a local file's name (renaming it on disk) or its artist, from the table."""
        from ..services.local_library import media_track
        rows = self.targets(values)
        if len(rows) != 1 or not rows[0].track.local_id:
            return
        track, value = rows[0].track, str(values.get('value', ''))
        if values.get('field') == 'title':
            if self.folder_request:
                await self.volumes.guard(self.folder_request)
            await self.io(self.local.rename, track, value)
        elif values.get('field') == 'artist':
            await self.update_manual(track.local_id, artist=value.strip())
        else:
            raise ValueError('Unknown field')
        # A new name can also bring a new artist, read off it until one is set by hand.
        fresh = media_track(self.services.state.db, await self.io(self.services.state.db.media, track.local_id))
        changes = dict(title=fresh.title, artist=fresh.artist, local_path=fresh.local_path)
        for row in self.rows:
            if row.track.key == track.key:
                row.track = replace(row.track, **changes)
                player = self.services.current_player
                if player and player.loaded and player.loaded.track.key == track.key:
                    self.publish_now_playing(row.track)
        self.send_rows(values['generation'])

    async def action_export(self, values):
        from ..export import execute, plan_export

        sidebar = values.get('source')
        folder = None if sidebar else self.folder
        request = None if sidebar else self.folder_request
        source = sidebar or (self.record.source if self.record else '')
        if sidebar and not sidebar.startswith('local-playlist:'):
            raise ValueError('Only local playlists can be exported')
        state = self.services.state
        generation = state.db.crate_generation(source)
        provider_revision = self.provider_revision
        keys = set(values.get('keys', ()))
        if not sidebar and not keys and not values.get('selected'):
            keys.update(values.get('order', ()))

        def current():
            if ((not sidebar and values.get('generation') != self.generation)
                    or source and state.db.crate_generation(source) != generation
                    or self.provider_revision != provider_revision):
                raise Cancelled()

        async def selection():
            current()
            if source:
                record = await self.provider_read(self.load_with_providers, source)
                current()
                if not record:
                    raise Cancelled()
                # Provider metadata is display-only for API imports. Fall back to the local directory.
                name = '' if record.youtube_api and not record.renamed else record.title
                scope = record.scope
                tracks = [t for t in record.active_tracks if sidebar or t.key in keys]
            else:
                name, scope = folder.name if folder else '', self.view_scope()
                tracks = [row.track for row in self.targets(values)]
            selected = [t for t in tracks if t.local_path and state.current_source(t) and state.get(t.key, scope) != SKIP]
            local = {(t.local_id, t.local_path) for t in selected if t.local_id}
            if local and not whole_folder:
                verified = await self.io(verified_sources, state.db, local)
                current()
                selected = [t for t in selected if not t.local_id or (t.local_id, t.local_path) in verified]
            paths = tuple(t.local_path for t in selected)
            return name, paths, len(tracks) - len(paths)

        whole_folder = folder and not values.get('selected')
        snapshot = await selection()
        name, paths, skipped = snapshot
        if not paths and not whole_folder:
            return
        answer = await self.export_form(self.services.config)
        current()
        await self.io(self.services.accounts.save_preferences, {'export_decks': answer['decks']})

        async def work(handle):
            access = await self.volumes.guard(request) if request else None
            current()
            chosen, excluded = paths, skipped
            if whole_folder:
                chosen, excluded = await self.folder_io(self.export_paths, folder, values, answer, handle.cancel, access=access)
            elif snapshot != await selection():
                raise Cancelled()
            check_cancelled(handle.cancel)
            # A replacement plan only falls back to this folder when the sources share no root.
            destination = (Path(answer['folder']).expanduser() if answer['folder']
                           else Path(chosen[0]).parent if chosen else Path())
            if answer['mode'] == 'copy' and await self.io(lambda: destination.exists() and not destination.is_dir()):
                raise ValueError('The destination is a file, not a folder')
            plan = await self.io(plan_export, chosen, destination, decks=answer['decks'], requested_format=answer['format'],
                                 source_name=name, skipped=excluded, mode=answer['mode'],
                                 cancel=handle.cancel, report_progress=handle.report)
            current()
            check_cancelled(handle.cancel)
            await self.review_export(plan, handle.cancel)
            from ..local_audio import LEASE_LOCK, LEASES
            def protected():
                with LEASE_LOCK:
                    return tuple(LEASES)
            if request:
                access = await self.volumes.guard(request)
            if whole_folder:
                latest = await self.folder_io(self.export_paths, folder, values, answer, handle.cancel, access=access)
                if (chosen, excluded) != latest:
                    raise Cancelled()
            elif snapshot != await selection():
                raise Cancelled()
            current()
            check_cancelled(handle.cancel)
            report = await self.io(execute, plan, state.db, cancel=handle.cancel, protected=protected,
                                   report_progress=handle.report)
            await self.io(state.reload_file_paths)
            if plan.mode == 'replace':
                from ..paths import data_dir
                from ..private_json import write_private_json
                await self.io(write_private_json, data_dir() / ('export-' + plan.id + '.json'), report, durable=True)
            self.export_result(report)
            await self.refresh_rows()
        await self.job('Exporting audio', work)

    async def review_export(self, plan, cancel):
        """Counts and problems first, every file under a folded Show details; replacing needs a tick (§3.7)."""
        replace = plan.mode == 'replace'
        summary = plan.summary()
        fields = [lines_field('notes', 'Destination drive', [engine_words(note) for note in plan.notes], 'note')] if plan.notes else []
        fields.append(lines_field('summary', '', export_counts(summary, plan.mode), 'note'))
        if summary['issues']:
            fields.append(issues_field(summary['issues']))
        fields += [lines_field('decks', 'Decks', deck_lines(plan), 'note'),
                   field('folder', 'Files are replaced in' if replace else 'Destination folder', plan.folder, 'path'),
                   dict(field('details', 'Show details', '', 'section'), collapsed=True),
                   lines_field('operations', '', [operation_line(plan, item) for item in plan.items])]
        if replace:
            # A section without a title ends the folded details: the safeguards and the tick stay in view.
            fields += [field('safety', '', '', 'section'),
                       lines_field('safeguards', '', [[line] for line in REPLACE_SAFEGUARDS], 'note'),
                       dict(field('confirm', 'I understand the originals are replaced and cannot be restored', False, 'bool'),
                            danger='true')]

        def confirmed(answer):
            if replace and answer.get('confirm') is not True:
                raise FieldError('Tick the box to replace the originals', 'confirm')
            return answer
        await self.form('Review export', 'Replacing originals permanently removes them after verification.' if replace else '',
                        fields, confirmed, cancel, ok='Replace' if replace else 'Export')

    def export_result(self, report):
        plan = report['plan']
        self.last_export = plan['id'] if plan['mode'] == 'copy' else None
        self.send(*export_notice(report))
        if self.last_export:
            self.send('exportFinished', {'folder': plan['folder']})
        # The result waits for the person without holding the job or its caller (cancel=None).
        task = self.loop.create_task(self.export_summary(report))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def export_summary(self, report):
        """What was exported, what failed and why, then Open folder (a copy) or Resume (one cut short)."""
        plan, summary, status = report['plan'], report['summary'], report['status']
        copy = plan['mode'] == 'copy'
        fields = [lines_field('summary', '', export_counts(summary, plan['mode'], report.get('missing', ())), 'note')]
        if summary['issues']:
            fields.append(issues_field(summary['issues']))
        if copy:
            fields.append(field('folder', 'Destination folder', plan['folder'], 'path'))
        options = [['open', 'Open folder']] if copy and self.last_export == plan['id'] else []
        # Resume only where it can change something: a file planned as an exception fails again.
        missing = set(report.get('missing', ()))
        if copy and any(item['source'] in missing and item['action'] != 'exception' for item in plan['items']):
            options.append(['resume', 'Resume'])
        if options:
            fields.append(field('next', '', options[0][0], 'buttons', options))
        title = {'complete': 'Export finished', 'partial': 'Export finished with problems'}.get(status, 'Export stopped')
        try:
            answer = await self.ask(title, '', fields, ok='' if options else 'Close', dismiss='Close' if options else '')
        except (Dismissed, Cancelled):
            return
        if answer.get('next') == 'resume':
            await self.dispatch('resume', {'id': plan['id']})
        elif answer.get('next') == 'open':
            try:
                await self.action_open_export({'id': plan['id']})
            except Cancelled:
                self.send('error', {'text': 'The export folder changed after the export, so it was not opened'})
            except MediaError as exc:
                self.send('error', {'text': str(exc)})

    async def action_open_export(self, values):
        from ..export import _directory
        operation = values.get('id')
        if not operation or operation != self.last_export:
            raise Cancelled()

        def verified_folder():
            record = self.services.state.db.media_operations().get(operation)
            if not record or record.get('kind') != 'copy':
                raise Cancelled()
            folder = record['plan']['folder']
            identity = _directory(Path(folder))
            if tuple(record.get('folder_identity', identity)) != identity:
                raise Cancelled()
            return folder

        folder = await self.io(verified_folder)
        if operation == self.last_export:
            self.send('exportFolder', dict(path=folder))

    async def export_form(self, config):
        from ..decks import DECK_GROUPS, best_profile
        def validate(answer):
            # Replacing works in place, so only a copy needs somewhere to go.
            answer['folder'] = str(answer['folder']).strip()
            if answer['mode'] == 'copy' and not answer['folder']:
                raise ValueError('This field is required')
            # Only the text here; whether it is a folder is asked off this thread, when the export starts.
            if answer['mode'] == 'copy' and ('\0' in answer['folder'] or not Path(answer['folder']).expanduser().is_absolute()):
                raise FieldError('Enter the full path of a folder', 'folder')
            picked = {str(index) for index in answer.get('decks') or ()}
            decks = [name for index, group in enumerate(DECK_GROUPS) if str(index) in picked for name in group]
            if not decks:
                raise ValueError('Choose at least one deck')
            best_profile(decks, answer['format'])
            # A copy: a retry re-opens the dialog with the ticked groups, not deck names.
            return dict(answer, decks=decks)
        # Mode first: it decides whether a destination is asked for; Replace turns Export red.
        return await self.form(
            'Export audio', '',
            [dict(field('mode', 'Mode', 'copy', 'segment', [['copy', 'Copy'], ['replace', 'Replace originals']]),
                  danger='replace', dangerHint='Overwrites the files in place. This cannot be undone.'),
             dict(field('folder', 'Destination folder', kind='folder'), requires='mode', requiresValue='copy'),
             # A non-breaking hyphen keeps a model name such as OPUS-QUAD on one line.
             field('decks', 'Decks', [str(index) for index, group in enumerate(DECK_GROUPS) if set(group) & set(config.export_decks)],
                   'checks', [(str(index), ', '.join(group).replace('-', '\u2011')) for index, group in enumerate(DECK_GROUPS)]),
             field('format', 'Output format', 'auto', 'choice',
                   [[fmt, fmt.upper() if fmt != 'auto' else 'Auto'] for fmt in ('auto', 'wav', 'aiff', 'flac', 'mp3')],
                   hint='Auto chooses a format supported by every selected deck. Compatible MP3 and AAC files keep their original encoding.'),
             field('recursive', 'Include subfolders', False, 'bool')], validate, ok='Export')

    def export_paths(self, folder, values, answer, cancel, *, access=None):
        """Apply folder filters and Skip across every page in one worker call."""
        from ..rows import Row

        paths = self.local.selection(folder, access=access, recursive=answer['recursive'], cancel=cancel)
        state = self.services.state
        search = values.get('search', '').casefold().split()
        statuses = values.get('statuses')
        low, high = values.get('bpm', (0, 0))
        keys, genre = values.get('keyCodes'), values.get('genre', '').casefold()
        store_filter = set(values.get('stores', ()))
        inspect = bool(search or genre or keys or low or high)
        if store_filter or inspect:
            tracks = []
            for path in paths:
                check_cancelled(cancel)
                tracks.append(self.local.register(path, inspect=inspect, cancel=cancel))
            if store_filter:
                from ..services import store_search
                store_search.apply_decisions(tracks, store_search.decisions(state.db, tracks))
        else:
            resolved = []
            for path in paths:
                check_cancelled(cancel)
                resolved.append(str(path.resolve()))
            known = state.db.media_many(resolved, by_path=True)
        matching, skipped = [], 0
        for index, path in enumerate(paths):
            check_cancelled(cancel)
            if store_filter or inspect:
                track = tracks[index]
                if store_filter and store_filter.isdisjoint(Row(0, track, links.categorise(track)).names):
                    continue
                bpm = self.effective_bpm(track) or 0
                if ((low and bpm < low) or (high and not 0 < bpm <= high)
                        or keys and (key_names(track.key_signature) or ('', ''))[1] not in keys
                        or genre not in track.genre_label.casefold()):
                    continue
                text = Row(0, track, []).haystack.casefold()
                if not all(token in text for token in search):
                    continue
                status = state.get(track.key)
            else:
                record = known.get(resolved[index])
                status = state.get('local:' + record['id']) if record else NEW
            if statuses and status not in statuses:
                continue
            if status == SKIP:
                skipped += 1
            else:
                matching.append(path)
        return tuple(matching), skipped

    def playlist_tracks(self, values):
        selected = {row.track.key: row.track for row in self.targets(values)}
        order = values.get('order', values.get('keys', ()))
        tracks = [selected[key] for key in dict.fromkeys(order) if key in selected]
        if any(track.provider == "soundcloud" and not soundcloud_track_url(track.permalink_url) for track in tracks):
            raise ValueError('Select local files or SoundCloud tracks')
        return tracks

    async def action_save_playlist(self, values):
        tracks = self.playlist_tracks(values)
        if not tracks:
            return
        fields = [field('title', 'Playlist name'), dict(field('count', '', 'Selected tracks: {0}', 'note'), args=[len(tracks)])]
        can_publish = all(soundcloud_playlist_track(track) for track in tracks)
        if can_publish:
            fields.extend([field('soundcloud', 'Also create on SoundCloud', False, 'bool'),
                           dict(field('sharing', 'SoundCloud visibility', 'private', 'choice',
                                      [['private', 'Private'], ['public', 'Public']]), requires='soundcloud')])
        answer = await self.form('New Playlist', '', fields, required('title'), ok='Create')
        title = answer['title'].strip()
        sharing = answer.get('sharing', 'private')
        publish = can_publish and answer.get('soundcloud') is True
        if publish and sharing not in ('private', 'public'):
            raise ValueError('Choose a SoundCloud visibility')
        await self.io(self.services.state.db.save_local_playlist, 'local-playlist:' + uuid4().hex, title, tracks)
        await self.sidebar()
        if publish:
            try:
                await self.create_soundcloud_playlist(title, sharing, tracks)
            except (Dismissed, Cancelled):
                self.send('message', {'text': 'Created local playlist {0}', 'args': [title]})
            except Exception as exc:
                self.send('error', {'text': 'Created local playlist {0}. SoundCloud playlist creation failed: {1}',
                                    'args': [title, log_safe_text(exc)]})

    async def action_add_to_playlist(self, values):
        """Send the visible selection to an existing playlist."""
        source = values['source']
        tracks = self.playlist_tracks(values)
        if not tracks:
            return
        if source.startswith('sc-snapshot:'):
            raise ValueError('Recommendation snapshots are read-only')
        counts = await self.io(self.services.state.db.save_local_playlist, source, None, tracks)
        if not counts:
            raise ValueError('This playlist is no longer in your library')
        self.send('message', {'text': 'Added {0}, already present {1}.', 'args': list(counts)})
        await self.sidebar()
        if self.record and self.record.source == source:
            await self.action_load({'source': source})

        remote_tracks = [track for track in tracks if soundcloud_playlist_track(track)]
        if not remote_tracks or not soundcloud_set_source(source):
            return
        async with self.playlist_sync_lock:
            config = self.services.config
            mode = config.playlist_sync
            if not mode:
                answer = await self.ask('SoundCloud playlist sync',
                                        'Tracks are saved in DJ Digger first. Choose whether to also add SoundCloud tracks to playlists you own on SoundCloud.',
                                        [playlist_sync_field('ask')], ok='Save')
                mode = answer.get('playlist_sync')
                if mode not in PLAYLIST_SYNC_MODES:
                    return
                await self.io(self.services.accounts.save_preferences, {'playlist_sync': mode})
            if mode == 'off':
                return
            target = next((item for item in self.saved_playlists if item['source'] == source), {})
            if not (target.get('owned') or target.get('verifyOwner')):
                self.send('message', {'text': 'Saved in DJ Digger. SoundCloud sync requires a playlist owned by the signed-in account.'})
                return
            try:
                await self.add_to_soundcloud_playlist(source, remote_tracks, confirm=mode == 'ask')
            except Cancelled:
                return  # The local addition is already committed.
            except Exception as exc:
                self.send('error', {'text': 'Saved in DJ Digger. SoundCloud sync failed: {0}', 'args': [log_safe_text(exc)]})

    async def action_rename_playlist(self, values):
        source = values['source']
        headers = await self.io(self.services.library.headers)
        current = next((h.title for h in headers if h.source == source), None)
        if current is None:
            return
        answer = await self.form('Rename playlist', '', [field('title', 'Playlist name', current)], required('title'), ok='Rename')
        await self.io(self.services.state.db.rename_crate, source, answer['title'].strip())
        await self.sidebar()
        if self.record and self.record.source == source:
            await self.action_load({'source': source})

    async def action_duplicate_playlist(self, values):
        """A copy of a local playlist under a new name; the files are shared, not copied."""
        source = values['source']
        if not source.startswith('local-playlist:'):
            raise ValueError('Only local playlists can be duplicated')
        record = await self.io(self.services.library.load, source)
        if record is None:
            return
        answer = await self.form('Duplicate playlist', '', [field('title', 'Playlist name', record.title)], required('title'), ok='Duplicate')
        await self.io(self.services.state.db.save_local_playlist, 'local-playlist:' + uuid4().hex, answer['title'].strip(),
                      record.active_tracks, preserve_duplicates=True)
        await self.sidebar()

    async def action_remove(self, values):
        """One Remove: always here, and on SoundCloud too for the tracks of a set the signed-in account owns that its
        last server list holds. Every other playlist changes only here, and the dialog says which it is."""
        rows = self.targets(values)
        record = self.record
        if record is None or record.source.startswith('sc-snapshot:') or not rows:
            return
        db = self.services.state.db
        generation = db.crate_generation(record.source)
        remote = await self.io(self.removal_sync_candidates, record, rows)
        note = 'Also removed on SoundCloud' if remote else 'Removed only in DJ Digger'
        await self.ask('Remove from playlist', '\n'.join(r.track.label for r in rows),
                       [field('soundcloud', 'SoundCloud', note, 'note')], ok='Remove')
        await self.io(self.services.library.remove_tracks, record.source, generation,
                      [r.track.key for r in rows], removed=True)
        await self.sidebar()
        if self.record is record:
            await self.action_load({'source': record.source})
        if remote:
            try:
                await self.push_soundcloud_removals(record.source, remote)
            except Cancelled:
                return  # The local removal is committed; Sync with SoundCloud offers the rest.
            except Exception as exc:
                self.send('error', {'text': 'Removed in DJ Digger. SoundCloud removal failed: {0}',
                                    'args': [log_safe_text(exc)]})

    def removal_sync_candidates(self, record, rows):
        """Tracks of an owned SoundCloud set that its last server list still holds (blocking: reads SQLite)."""
        if (record.partial or type(record.provider_id) is not int or record.provider_id <= 0
                or not self.playlist_owner or record.owner_id != self.playlist_owner
                or not soundcloud_set_source(record.source)):
            return []
        raw = self.services.state.db.load_crate(record.source) or {}
        server = {str(item.get('id')) for item in raw.get('tracks', ())}
        return [r.track for r in rows if soundcloud_playlist_track(r.track) and r.track.key in server]

    async def removal_connection(self):
        """The most recently active browser that can remove from a SoundCloud playlist, started if none is connected."""
        import sys

        from ..services.soundcloud_playlists import removal_browser
        if sys.platform != 'linux':  # the extension's removal needs the bounded Linux transport (§13.2)
            raise ValueError('SoundCloud refused the change; remove the track on SoundCloud yourself')
        await self.wake_browser('Opening your browser to change the SoundCloud playlist…')
        link = self.services.browser_link
        choices = [(c, b) for c in (link.connections() if link else ()) if (b := removal_browser(c)) is not None]
        if not choices:
            raise ValueError('No connected browser supports SoundCloud playlist removal')
        connection, browser = max(choices, key=lambda choice: choice[0].last_active)
        return link, connection, browser

    async def push_soundcloud_removals(self, source, tracks):
        """Remove tracks already removed here from the owned SoundCloud set, one verified track at a time, through
        SoundCloud's API; only a write SoundCloud refused with the playlist unchanged goes through the browser
        extension instead. The user approved it in the dialog that offered it; a failure stops, and Sync with
        SoundCloud offers the rest."""
        from ..services.soundcloud_playlists import (
            WriteRefused,
            api_remove_track,
            prepare_track_removal,
            remove_track,
        )

        owner_id = self.playlist_owner

        async def work(handle):
            client, db = self.services.client, self.services.state.db
            token = await self.io(lambda: client.oauth_token)
            if not token:
                raise ValueError('Sign in to SoundCloud first')

            def session_guard():
                return self.services.guard_soundcloud_session(client, token, handle.cancel)

            def check():
                with session_guard():
                    pass

            done, lost = 0, []
            handle.report('', 0, len(tracks))
            try:
                for track in tracks:
                    def prepare(track=track):
                        check()
                        plan = prepare_track_removal(client, db, source, owner_id, track, handle.cancel)
                        with session_guard():
                            return plan, self.services.pin_soundcloud_dispatch(client)

                    plan, dispatch_guard = await self.io(prepare)
                    try:
                        await self.wait_for_refresh_cooldown(handle.cancel)  # a 429 pause holds writes too
                        async with self.refresh_lock:
                            lost += await self.io(api_remove_track, client, plan, db, session_guard=session_guard,
                                                  check=check)
                    except SoundCloudError as exc:
                        if exc.status_code == 429:  # the reads that share the pause wait it out too
                            self.refresh_deadline = max(self.refresh_deadline, monotonic() + 30)
                        raise
                    except WriteRefused:
                        link, connection, browser = await self.removal_connection()

                        def check_view(link=link):
                            if self.services.browser_link is not link:
                                raise ValueError('SoundCloud browser connection changed')

                        await self.io(remove_track, client, connection, browser, plan, db, session_guard=session_guard,
                                      dispatch_guard=dispatch_guard, check_view=check_view, cancel=handle.cancel)
                    done += 1
                    handle.report('', done, len(tracks))
            finally:
                if done:
                    await self.sidebar()
                    if self.record and self.record.source == source:
                        await self.action_load({'source': source})
            self.send('message', {'text': 'Removed from SoundCloud: {0}', 'args': [done]})
            self.report_lost_tracks(lost)

        await self.job('Removing from SoundCloud', work)

    async def action_sync_soundcloud(self, values):
        """Show what an owned SoundCloud set and this copy still differ in, then push what the user keeps ticked.
        SoundCloud-side changes come in first; local edits never go out without this dialog or the edit's own."""
        from ..services.soundcloud_playlists import pending_sync

        source = values.get('source')
        entry = next((item for item in self.saved_playlists if item['source'] == source), {})
        if not entry.get('owned'):
            raise ValueError('SoundCloud sync requires a playlist owned by the signed-in account.')
        # Only a confirmed read may say the sides match or propose a write; a cached copy never stands in for it.
        if self.refresh_claimed is not None:
            raise ValueError('SoundCloud playlist operation in progress')  # the startup pass reads it shortly
        if not await self.pull_saved_set(source, accept_empty=True):
            raise ValueError('SoundCloud could not confirm all playlist members')
        adds, removes = await self.io(pending_sync, self.services.state.db, source)
        if not adds and not removes:
            self.send('message', {'text': 'This playlist already matches SoundCloud'})
            return

        def listing(tracks):
            labels = [track.label for track in tracks[:SYNC_LISTED]]
            return '\n'.join(labels + (['…'] if len(tracks) > SYNC_LISTED else []))

        fields = []
        if adds:
            fields += [dict(field('adds_count', '', 'Added here, missing on SoundCloud: {0}', 'note'), args=[len(adds)]),
                       field('adds_list', '', listing(adds), 'note'),
                       field('adds', 'SoundCloud', 'add', 'choice',
                             [['add', 'Add them on SoundCloud'], ['keep', 'Keep them only in DJ Digger for now']])]
        if removes:
            fields += [dict(field('removes_count', '', 'Removed here, still on SoundCloud: {0}', 'note'),
                            args=[len(removes)]),
                       field('removes_list', '', listing(removes), 'note')]
            fields.append(field('removes', 'SoundCloud', 'keep', 'choice',
                                [['keep', 'Keep them on SoundCloud for now'], ['remove', 'Remove them on SoundCloud']]))
        answer = await self.ask('Sync with SoundCloud', entry.get('title', ''), fields, ok='Sync')
        if adds and answer.get('adds') == 'add':
            await self.add_to_soundcloud_playlist(source, adds, confirm=False)
        if removes and answer.get('removes') == 'remove':
            await self.push_soundcloud_removals(source, removes)

    async def action_delete_playlist(self, values):
        selected = set(values.get('sources') or [values.get('source')])
        db = self.services.state.db
        generations = db.snapshot_generations()
        headers = [h for h in await self.io(self.services.library.headers) if h.source in selected]
        if not headers:
            return
        sources = [h.source for h in headers]
        counts = [dict(field('count', '', 'Selected playlists: {0}', 'note'), args=[len(headers)])] if len(headers) > 1 else []
        await self.ask('Delete playlist' if len(headers) == 1 else 'Delete playlists',
                       '\n'.join(h.title for h in headers), counts, ok='Delete')
        if not await self.io(db.delete_crates, sources, generations):
            raise ValueError('Playlist selection changed. Select the playlists again.')
        for header in headers:
            if header.youtube_api:
                self.provider_revision += 1
                self.youtube.forget(header.source)
        await self.sidebar()
        if (self.record and self.record.source not in sources and any(h.youtube_api for h in headers)
                and any(t.youtube_api for t in self.record.tracks)):
            await self.action_load({"source": self.record.source})
        if self.record and self.record.source in sources:
            self.record = None
            self.new_view()
            await self.publish([], '', self.generation)

    async def action_profile(self, values):
        """Import every playlist a profile created; Welcome passes the link it already asked for."""
        from ..paths import data_dir
        from ..private_json import write_private_json
        from ..services.profile_import import import_profile
        from ..soundcloud_errors import SoundCloudError
        if values.get('url'):
            answer = profile_answer(values)
        else:
            answer = await self.form('Import profile playlists', '', [
                field('url', 'Your SoundCloud profile link', hint='For example https://soundcloud.com/your-name'),
                field('private', 'Include private playlists', False, 'bool',
                      hint='Only when you are signed in to SoundCloud as this profile')], profile_answer, ok='Import')
        client = self.services.client
        async def work(handle):
            if accepted := values.get('accepted'):
                await accepted()
            update = self.import_progress(handle)
            def progress(done, total):
                update(handle.name, done, total, 'playlists')
            error = ''
            try:
                report = await self.io(import_profile, client, self.services.state.db, answer['url'],
                                       private=answer['private'], cancel=handle.cancel,
                                       current=lambda: self.services._client is client, progress=progress)
            except SoundCloudError as exc:
                report, error = getattr(exc, 'report', []), str(exc)
            finally:
                self.send('importProgress', {})
                await self.sidebar()
            output = data_dir() / ('profile-import-' + uuid4().hex + '.json')
            await self.io(write_private_json, output, {'profile': answer['url'], 'results': report, 'error': error})
            return report, error, output
        report, error, output = await self.job('Importing playlists', work)
        await self.skippable(self.ask('Profile import', answer['url'], [*profile_summary(report, error),
                                                                        field('report', 'Full report', str(output), 'path')], ok='Close'))

    async def action_settings(self, values):
        config = self.services.config
        shown_pins = list(config.pinned_directories)
        pin_text = '\n'.join(shown_pins)
        from ..config import (
            CART_VERSIONS,
            LOG_LEVELS,
            STORE_SEARCH_MODES,
            UNSHARE_MODES,
            is_real_email,
        )
        connection_actions = ('login', 'logout', 'connect_browser', 'disconnect_browsers')
        presentation_names = {'language', 'theme', 'colors', 'keyNotation', 'vinyl', 'animations', 'previewThirty'}
        appearance = [item for item in values.get('appearance', []) if item['name'] in presentation_names]
        # The notation the table shows sits with the other analysis settings, not under Appearance.
        notation = [item for item in appearance if item['name'] == 'keyNotation']
        appearance = [item for item in appearance if item['name'] != 'keyNotation']
        choices, _ = await self.io(self.services.accounts.browser_choices)
        def validate(answer):
            if answer.get('_connectionAction') in connection_actions:
                return answer
            if 'playlist_sync' in answer and answer['playlist_sync'] not in ('', *PLAYLIST_SYNC_MODES):
                raise FieldError('SoundCloud playlist sync', 'playlist_sync')
            if 'log_level' in answer and answer['log_level'] not in LOG_LEVELS:
                raise FieldError('Log level', 'log_level')
            answer['analysis_bpm_min'], answer['analysis_bpm_max'] = bpm_bounds(answer)
            if 'cart_version' in answer and answer['cart_version'] not in CART_VERSIONS:
                raise FieldError('Track version to add to the cart', 'cart_version')
            if 'store_search' in answer and answer['store_search'] not in STORE_SEARCH_MODES:
                raise FieldError('Search Beatport and Bandcamp after an import', 'store_search')
            if 'unshare' in answer and answer['unshare'] not in UNSHARE_MODES:
                raise FieldError('Undo reposts after downloads', 'unshare')
            if answer['user_email'] and not is_real_email(answer['user_email']):
                raise FieldError('Enter a valid email', 'user_email')
            if not answer['download_directory'].strip():
                raise FieldError('Specify a download folder', 'download_directory')
            answer['default_artwork'] = answer['default_artwork'].strip()
            if answer['default_artwork'] and not Path(answer['default_artwork']).expanduser().is_file():
                raise FieldError('The default cover is not a file', 'default_artwork')
            crop = answer.get('artwork_crop', .5)
            answer['artwork_crop'] = crop if type(crop) in (float, int) and 0 <= crop <= 1 else .5
            for name in ('scan_directories', 'hidden_directories', 'custom_comments'):
                answer[name] = [line.strip() for line in answer[name].splitlines() if line.strip()]
            if answer.get('pinned_directories') == pin_text:
                answer.pop('pinned_directories')
            elif 'pinned_directories' in answer:
                edited = [line if line in shown_pins else line.strip()
                          for line in answer['pinned_directories'].splitlines() if line.strip()]
                if any(pin not in shown_pins and any(volumes.within(volumes.absolute(pin), root)
                           for root in self.volumes.protected) for pin in edited):
                    raise FieldError('Use Add folder to pin a folder on a device', 'pinned_directories')
                answer['pinned_directories'] = edited
            return answer
        browsers = [[value, label] for value, label in choices]
        if config.browser and not any(config.browser == value for value, _ in choices):
            # Kept as saved, not quietly replaced: it may be back on another day or computer.
            browsers.append([config.browser, '{0} (not available on this computer)', config.browser])
        accounts_section = section('section_browser', 'Accounts', collapsed=True)
        browser_status = field('browser_status', 'Browser automation', kind='note')
        fields = [
            *([section('section_appearance', 'Appearance', collapsed=True), *appearance] if appearance else []),
            section('section_player', 'Playback', collapsed=True),
            field('default_artwork', 'Default cover (tracks without artwork)', config.default_artwork, 'image'),
            field('artwork_crop', 'Drag to position the cover', config.artwork_crop, 'crop'),
            field('previewThirty', 'Start previews at 30%', values.get('previewThirty') is True, 'bool'),
            accounts_section,
            # The connection rows carry the extension's state from the note they name.
            field('connections', '', 'browser_status', kind='connections'),
            playlist_sync_field(config.playlist_sync),
            field('mutual_pause', 'Mutual pause with SoundCloud in the browser', config.mutual_pause, 'bool',
                  hint='Starting playback in dj-digger pauses playing SoundCloud tabs, and starting SoundCloud '
                       'pauses dj-digger. Neither resumes on its own.'),
            browser_status,
            field('browser', 'Open links in', config.browser, 'choice', browsers,
                  hint='Store and artist links open here. SoundCloud sign-in, gates and carts open in the browser '
                       'with the dj-digger extension.'),
            section('section_downloads', 'Downloads', collapsed=True),
            field('download_directory', 'Download folder', config.download_directory, 'folder',
                  hint='Each playlist gets its own folder inside it.'),
            section('section_gates', 'Gates and carts',
                    'Gates are free downloads you get for a follow, a like or your email; dj-digger fills them in for you. '
                    'Gates may submit your name and email. Social actions may follow, like, repost or comment, '
                    'and connect Spotify, Deezer or Apple Music, on the accounts logged in to your browser.', collapsed=True),
            field('user_name', 'Name', real_name(config.user_name)),
            field('user_email', 'Email', config.user_email if config.has_real_email() else '',
                  hint='Some gates ask for one before the download.'),
            field('gate_social_actions', 'Allow social actions', config.gate_social_actions, 'bool',
                  hint='Off: gates that want a follow, like, repost or comment are left for you to do in the browser.'),
            field('custom_comments', 'Gate comments (one per line)', '\n'.join(config.custom_comments), 'multiline',
                  hint='One is picked at random when a gate asks for a comment.'),
            field('nyp_price', 'Bandcamp name-your-price items go into the cart at', config.nyp_price, 'choice',
                  [['minimum', 'The minimum price'], ['suggested', 'The price the artist suggests']],
                  hint='Nothing is bought: you pay in the store yourself.'),
            field('cart_version', 'Track version to add to the cart', config.cart_version, 'choice',
                  [['extended', 'Extended Mix'], ['original', 'Original Mix']],
                  hint='Used when a track names no version and its release has both an Original Mix and an Extended Mix.'),
            field('store_search', 'Search Beatport and Bandcamp after an import', config.store_search, 'choice',
                  [['ask', 'Ask each time'], ['always', 'Always'], ['never', 'Never']],
                  hint='Looks up tracks without a store link in your browser, read only. Nothing is added to a cart. '
                       'Find in stores in the track menu searches at any time.'),
            # No gate proves which repost it made yet, so Always still waits for a tick on every new one.
            field('unshare', 'Undo reposts after downloads', config.unshare, 'choice',
                  [['ask', 'Ask after the downloads'], ['always', 'Always, gate-confirmed reposts only'], ['never', 'Never']],
                  hint='Compares your SoundCloud reposts before and after the downloads. No gate confirms its reposts yet, '
                       'so new ones are only undone when you tick them. Reposts you had before stay.'),
            # One path per line underneath, shown as a list with Add folder… and a remove button per row.
            section('section_folders', 'Library folders', collapsed=True),
            field('scan_directories', 'Scan folders', '\n'.join(config.scan_directories), 'folders',
                  hint='Where dj-digger looks for music you already have.'),
            field('pinned_directories', 'Pinned folders', pin_text, 'folders',
                  hint='Listed under Folders in the sidebar.'),
            field('hidden_directories', 'Hidden folders', '\n'.join(config.hidden_directories), 'folders',
                  hint='Left out of the folder tree.'),
            section('section_analysis', 'BPM and key', ANALYSIS_RANGE_HINT, collapsed=True),
            *bpm_range_fields(config),
            *notation,
            field('ask_before_analysis', 'Ask before each analysis', config.ask_before_analysis, 'bool',
                  hint='Shows these settings before tracks or a folder are analyzed.'),
            section('section_diagnostics', 'Updates and diagnostics', collapsed=True),
            field('check_updates', 'Check for desktop updates daily', config.check_updates, 'bool'),
            field('log_level', 'Log level', config.log_level, 'choice', [[name, LOG_LEVEL_LABELS[name]] for name in LOG_LEVELS])]
        await self.action_account({})
        while True:
            status, status_args = self.browser_status()
            browser_status.update(value=status, args=status_args)
            answer = await self.form('Preferences', '', fields, validate, ok='Save', categories=True)
            operation = answer.get('_connectionAction')
            if operation not in connection_actions:
                break
            await self.dispatch(operation, {})
            await self.action_account({})
            accounts_section['expanded'] = True
            for item in fields:
                if item['name'] in answer and item['kind'] not in DISPLAY_KINDS:
                    item['value'] = answer[item['name']]
        presentation = {item['name']: answer[item['name']] for item in fields
                        if item['name'] in presentation_names and item['name'] in answer}
        service_preferences = {item['name']: answer[item['name']] for item in fields
                               if item['name'] not in presentation_names and item['name'] in answer and item['kind'] not in DISPLAY_KINDS}
        bounds = (config.analysis_bpm_min, config.analysis_bpm_max)
        changed_cover = (config.default_artwork, config.artwork_crop) != (service_preferences.get('default_artwork'), service_preferences.get('artwork_crop'))
        # The worker saves, then updates memory and the log level, even if this await is cancelled.
        accounts = self.services.accounts
        if 'pinned_directories' in service_preferences:
            edited = service_preferences.pop('pinned_directories')

            def change(current):
                current_pins = current.pinned_directories
                kept = [pin for pin in edited if pin in current_pins or pin not in shown_pins]
                added = [pin for pin in current_pins if pin not in shown_pins]
                return {**service_preferences, 'pinned_directories': list(dict.fromkeys([*kept, *added]))}

            saved = await self.io(accounts.change_preferences, change)
        else:
            saved = await self.io(accounts.save_preferences, service_preferences)
        if not saved:
            raise OSError('Could not save preferences')
        if 'mutual_pause' in service_preferences:
            self.publish_browser()
        if bounds != (config.analysis_bpm_min, config.analysis_bpm_max):
            self.refresh_analysis_values()
        if changed_cover:
            await self.refresh_default_art()
            player = self.services.current_player
            if player and player.loaded:
                await self.load_artwork(player.loaded, self.waveform_cancel)
            self.publish_browser()
        self.send('presentation', presentation)
        self.services.config.first_run = False
        await self.sidebar()

    async def wake_browser(self, text='Opening your browser for the SoundCloud sign-in…'):
        """A closed browser cannot answer: open it on SoundCloud and give its extension time to say hello."""
        from ..auth import SOUNDCLOUD_URL
        from ..browser import open_url
        from ..webext.link import ExtensionMissing
        browser_link = self.services.browser_link
        if browser_link is None or any(c.compatible for c in browser_link.connections()):
            return
        # shortcut: opens the "Open links in" browser; when the extension lives in another one,
        # the wait runs out and with_extension shows Connect browser as before.
        self.send('message', {'text': text})
        if await self.io(open_url, SOUNDCLOUD_URL, self.services.config.browser):
            with suppress(ExtensionMissing):
                await self.io(browser_link.connection, BROWSER_START_TIMEOUT)

    async def authenticate(self, cancel):
        self.services.accounts.begin_authentication()
        await self.wake_browser()
        result = await self.with_extension(
            lambda: self.io(self.services.accounts.authenticate, 'browser', '', cancel, lambda text: None), cancel)
        if result.error:
            raise ValueError(result.error)
        if result.token:
            await self.io(self.services.adopt_login, result.token)
            await self.action_account({})
        else:
            raise Cancelled()

    async def action_login(self, values):
        await self.job('Signing in', lambda handle: self.authenticate(handle.cancel))

    async def action_login_expired(self, values):
        """SoundCloud refused the saved login (the client already carries on without it): offer a fresh one."""
        if self.login_expired_asked:
            return
        self.login_expired_asked = True
        try:
            await self.action_account({})
            await self.ask('SoundCloud login expired', 'SoundCloud no longer accepts the saved login, so dj-digger '
                           'continues without your account: no private playlists or artist downloads. Refresh the '
                           'login from your browser now? A closed browser is opened on SoundCloud; sign in there '
                           'if it asks.', ok='Refresh login', dismiss='Not now')
        finally:
            self.login_expired_asked = False
        await self.action_login({})

    async def action_logout(self, values):
        await self.ask('Sign out', 'Remove the stored SoundCloud session from this computer. Your browser stays '
                       'signed in to SoundCloud; sign out there too if you want to.', ok='Sign out')
        await self.io(self.services.sign_out)
        await self.action_account({})
        if os.environ.get('SOUNDCLOUD_OAUTH_TOKEN', '').strip():
            self.send('message', {'text': 'Saved login removed. SOUNDCLOUD_OAUTH_TOKEN is still active.'})

    def soundcloud_account(self):
        """Only the current account matching the stored login has a known owner ID."""
        from .. import auth
        token = getattr(self.services.client, 'oauth_token', None)
        info = auth.get_stored_auth_info() if token else {}
        if token and info.get('oauth_token') == token:
            owner = info.get('user_id')
            return True, str(info.get('username') or ''), owner if type(owner) is int and owner > 0 else None
        return bool(token), '', None

    async def action_account(self, values):
        """Who is signed in and which browser is connected, for the Settings menu; never the token."""
        signed_in, name, owner = await self.io(self.soundcloud_account)
        link = self.services.browser_link
        connected = [c for c in link.connections() if c.compatible] if link is not None else []
        browser = str(max(connected, key=lambda c: c.last_active).hello.get('browser') or 'browser').capitalize() if connected else ''
        self.send('account', dict(signedIn=signed_in, name=name, browser=browser), copy=False)
        if owner != self.playlist_owner:
            await self.sidebar()

    async def action_about(self, values):
        from .. import __version__
        from ..paths import data_dir
        await self.ask('About dj-digger', 'Dig purchase and free-download links out of SoundCloud playlists, likes and profiles.',
                       [field('version', 'Version', __version__, 'note'), field('licence', 'Licence', 'Apache License 2.0', 'note'),
                        field('data', 'Data folder', str(data_dir()), 'path')], ok='Close')

    async def action_updates(self, values):
        from .. import __version__
        from . import updates
        if self.checking_update:
            return
        self.checking_update = True
        automatic = values.get('automatic', False)
        try:
            await self.io(self.services.accounts.save_preferences, {'last_update_check': int(time.time())})
            try:
                release = await self.io(updates.latest, __version__)
            except Exception:
                if automatic:
                    return
                raise
            if automatic and not self.services.config.check_updates:
                return
            available = release[0] if release else ''
            if available != self.services.config.available_update_version:
                await self.io(self.services.accounts.save_preferences, {'available_update_version': available})
            self.send('updateAvailable', {'version': available})
            if not release:
                if not automatic:
                    self.send('message', {'text': 'You have the latest desktop version'})
                return
            version, assets = release
            mode, target = await self.io(updates.target, version)
            if mode == 'installer':
                try:
                    asset = updates.installer_asset(version, target, assets)
                except ValueError:
                    if automatic:
                        return
                    raise
            version_note = field('version', 'Version', version, 'note')
            if mode == 'manual':
                await self.ask('Desktop update available',
                               'For pipx, run pipx upgrade dj-sc-digger. For a development checkout, update your checkout and run uv sync. Otherwise use your original installer.',
                               [version_note, field('release', 'Release', target, 'note')], ok='Close')
                return
            await self.ask('Desktop update available', 'Close dj-digger and start the update?', [version_note], ok='Update', dismiss='Later')
            self.require_idle_update()
            if mode == 'uv':
                await self.io(updates.check_pypi, version)
            else:
                async def download(handle):
                    handle.report('', 0, asset[1], 'bytes')
                    return await self.io(updates.installer, target, asset, handle.cancel,
                                         progress=lambda n, size: handle.report('', n, size, 'bytes'))
                target = await self.job('Downloading desktop update', download)
            self.require_idle_update()
            self.pending_update = (mode, target)
            try:
                await self.io(updates.record_expected_version, version)
            except BaseException:
                self.pending_update = None
                raise
            self.send('closeForUpdate', {})
        finally:
            self.checking_update = False
            self.plan_update_check()

    def require_idle_update(self):
        if self.closing:
            raise Cancelled()
        player = getattr(self.services, '_player', None)
        if (self.services.operations.visible or self.questions or any(
                task is not asyncio.current_task() and not task.done() for task in self.tasks)
                or (player and player.playing)):
            raise ValueError('Finish active operations and pause playback before updating')

    def plan_update_check(self):
        if self.update_timer:
            self.update_timer.cancel()
            self.update_timer = None
        config = self.services.config
        if self.schedule_updates and config.check_updates and not self.closing and not self.pending_update:
            elapsed = time.time() - config.last_update_check
            delay = max(0, 86400 - elapsed) if elapsed >= 0 else 0
            self.update_timer = self.loop.call_later(delay, self._start, 'scheduled_updates', {})

    async def action_scheduled_updates(self, values):
        config = self.services.config
        elapsed = time.time() - config.last_update_check
        if self.schedule_updates and config.check_updates and (elapsed < 0 or elapsed >= 86400):
            await self.action_updates({'automatic': True})
        else:
            self.plan_update_check()

    async def player_call(self, function, *args):
        async with self.player_lock:
            return await self.io(function, *args)

    def playback_requested(self, source, requested=None):
        self.play_seq += 1
        LOGGER.info('Playback requested: play=%d source=%s', self.play_seq, source)
        return self.play_seq, time.monotonic() if requested is None else requested

    def playback_started(self, attempt, source, *, replay=False):
        play, requested = attempt
        if self.closing or play <= self.play_stopped:
            return
        now = time.monotonic()
        self.playback = play, now
        self.confirm_start()
        self.queue_token = None
        LOGGER.info('Playback started: play=%d source=%s prepare=%.3fs%s',
                    play, source, now - requested, ' replay=1' if replay else '')
        return True

    def confirm_start(self):
        self.ticker_wake.set()
        # Distinguish even consecutive starts in the same millisecond.
        self.started_at = max(self.started_at + 1, time.time_ns() // 1_000_000)

    def playback_ended(self, reason, failure=''):
        if self.playback is not None:
            play, started = self.playback
            self.playback = None
            self.queue_token = None
            LOGGER.info('Playback ended: play=%d reason=%s%s elapsed=%.3fs',
                        play, reason, failure, time.monotonic() - started)

    def handle_playback_event(self, event):
        if event:
            self.playback_ended(event.kind)
            if event.kind == 'error':
                if self.play_loading:
                    self.play_generation += 1
                    self.play_loading = False
                    self.send('playLoading', {})
                self.send('error', {'text': event.message})
        return event

    def publish_media(self):
        state = {}
        if not self.closing and (self.play_loading or self.playback is not None):
            if not self.media:
                self.media_epoch += 1
            player = self.services.player
            track = self.playback[0] if self.playback is not None else 0
            state = dict(epoch=self.media_epoch, track=track, playing=bool(track and player.playing),
                         next=bool(track and self.step_target(1)),
                         previous=bool(track and self.step_target(-1)))
        if state != self.media:
            self.media = state
            self.send('media', state)

    async def action_media(self, values):
        epoch, command = values['epoch'], values['command']
        if self.closing or epoch != self.media.get('epoch') or not media_allows(self.media, command):
            return
        if command in ('previous', 'next'):
            player = self.services.player
            async with self.player_lock:
                if self.closing or epoch != self.media.get('epoch') or self.playback is None:
                    return
                playing = player.playing
                if player.ended:
                    return
                # The callback queues a decoder error before dropping the playing flag.
                if not playing and self.handle_playback_event(player.take_event()):
                    self.publish_media()
                    await self.io(player.stop)
                    return
            await self.action_step({'direction': -1 if command == 'previous' else 1})
        else:
            await self.action_transport({'operation': command, 'epoch': epoch})

    async def toggle_playback(self, want=None, epoch=None):
        player = self.services.player
        async with self.player_lock:
            if epoch is not None and (self.closing or epoch != self.media.get('epoch')
                                      or self.playback is None or player.ended):
                return
            if not player.loaded:
                return
            if player.playing:
                if want is not True:
                    await self.io(player.pause)
                return
            if want is False:
                return
            if epoch is not None and player.ended:
                return  # let the ticker settle EOF and automatic next
            # Once stopped, the decoder's event is queued. Read it before play creates a generation.
            event = self.handle_playback_event(player.take_event())
            if event and event.kind == 'error':
                if epoch is not None:
                    self.publish_media()
                    await self.io(player.stop)
                    return
            if player.ended:
                self.playback_ended('finished')
            if self.playback is None:
                self.publish_media()
            source = 'local' if player.loaded.track.local_path else 'soundcloud'
            requested = time.monotonic()
            attempt = self.playback_requested(source, requested) if self.playback is None else None
            try:
                replay = await self.io(player.play)
            except BaseException as exc:
                if attempt is None:
                    self.playback_ended('finished' if player.ended else 'error', f' type={type(exc).__name__}')
                else:
                    LOGGER.info('Playback start failed: play=%d type=%s elapsed=%.3fs',
                                attempt[0], type(exc).__name__, time.monotonic() - requested)
                raise
            if attempt is not None:
                self.playback_id = uuid4().hex
                self.playback_started(attempt, source, replay=replay)
            else:
                self.confirm_start()

    def capture_queue(self, values):
        if values.get('generation') != self.generation:
            raise Cancelled()
        keys = values.get('keys')
        if not keys:
            return
        order = values.get('order')
        if order is None:
            order = [row.track.key for row in self.rows]
        index = values.get('position')
        if index is None:
            index = next((i for i, key in enumerate(order) if key == keys[0]), -1)
        if type(index) is not int or not 0 <= index < len(order) or order[index] not in keys:
            return
        positions = values.get('positions')
        if positions is not None:
            by_position = {row.position + 1: row.track for row in self.rows}
            if len(positions) != len(order):
                return
            entries = []
            for key, position in zip(order, positions):
                track = by_position.pop(position, None)
                if track is None or track.key != key:
                    return
                entries.append((position, track))
        else:
            # Legacy key-only callers preserve occurrence order within a key.
            by_key = defaultdict(list)
            for row in reversed(self.rows):
                by_key[row.track.key].append((row.position + 1, row.track))
            entries = []
            for key in order:
                if not by_key[key]:
                    return
                entries.append(by_key[key].pop())
        record = self.record
        source = record.source if record else ''
        scope = self.view_scope()
        revision = self.services.state.db.crate_generation(source) if source else ''
        entries = tuple((position, playback_identity(track)) for position, track in entries)
        return PlaybackQueue(source, scope, revision, self.generation, entries, index)

    def queue_position_token(self):
        """One short-lived capability for the live occurrence and playlist incarnation."""
        queue = self.play_queue
        if (self.closing or self.play_loading or not self.playback or not queue
                or not queue.source or not queue.scope or self.services.player.ended
                or self.services.state.db.crate_generation(queue.source) != queue.crate_generation
                or self.services.state.db.is_skipped(queue.scope, queue.current[1].key)):
            self.queue_token = None
            return
        if not self.queue_token or monotonic() >= self.queue_token[1]:
            self.queue_token = uuid4().hex, monotonic() + 30
        return self.queue_token[0]

    async def action_play(self, values):
        queue = self.capture_queue(values)
        if not queue:
            return
        current = self.play_queue
        if (current and current.generation == queue.generation and current.scope == queue.scope
                and current.current[0] == queue.current[0] and current.current[1].key == queue.current[1].key
                and self.services.player.loaded and not (self.play_loading and self.player_lock.locked())):
            # Re-selecting the loaded occurrence cancels an outstanding replacement.
            if self.play_loading:
                self.play_generation += 1
                self.play_loading = False
                self.send('playLoading', {})
            try:
                await self.toggle_playback()
            finally:
                self.publish_media()
            return
        await self.start_queue(queue)

    async def skip_metadata_gap(self, queue, direction, generation):
        # Only metadata with no possible stream or current file can bypass preparation.
        if self.prepared:
            stale, self.prepared = self.prepared, None
            await self.io(stale.close)
        notices = []
        count = 0
        while queue and generation == self.play_generation and not self.closing:
            position, track = queue.current
            if track.provider == 'soundcloud' or self.playable(track).local_path:
                break
            if count < 2:
                notices.append(dict(key=track.key, position=position))
            count += 1
            queue = queue.step(direction)
            # A timer also gives other threads time to submit Stop or replacement.
            if count == 3 or count % 256 == 0:
                await asyncio.sleep(.001)
        if generation == self.play_generation and not self.closing:
            if count >= 3:
                self.send('queueUnavailable', dict(notices[0], count=count))
            else:
                for notice in notices:
                    self.send('queueUnavailable', notice)
        return queue

    async def start_queue(self, queue, direction=0, *, stop_at_end=False):
        self.play_generation += 1
        generation = self.play_generation
        self.queue_token = None
        self.play_loading = True
        previous = self.play_queue
        retried_index = None
        self.prefetch_attempt = None
        try:
            while queue and generation == self.play_generation and not self.closing:
                position, original = queue.current
                track = self.playable(original)
                self.send('playLoading', {'key': track.key})
                self.publish_media()
                if direction and track.provider != 'soundcloud' and not track.local_path:
                    queue = await self.skip_metadata_gap(queue, direction, generation)
                    continue
                track = deepcopy(track)
                source = 'local' if track.local_path else 'soundcloud'
                attempt = self.playback_requested(source)
                prepared, self.prepared = self.prepared, None
                if prepared and (direction != 1 or prepared.key != track.key
                                 or prepared.track.local_path != track.local_path):
                    await self.io(prepared.close)
                    prepared = None
                if generation != self.play_generation or self.closing:
                    return
                try:
                    if prepared is None:
                        prepared = await self.prepare_track(track)
                    if not await self.prepare_and_play(track, generation, attempt, source, prepared, original):
                        LOGGER.info('Playback start superseded: play=%d elapsed=%.3fs',
                                    attempt[0], time.monotonic() - attempt[1])
                        return
                except Cancelled:
                    raise
                except Exception as exc:
                    LOGGER.info('Playback start failed: play=%d type=%s elapsed=%.3fs',
                                attempt[0], type(exc).__name__, time.monotonic() - attempt[1])
                    if generation != self.play_generation or self.closing:
                        return
                    if isinstance(exc, _SourceChanged):
                        if retried_index != queue.index:
                            retried_index = queue.index
                            continue
                        if not direction:
                            raise Cancelled() from exc
                    # Device and decoder failures end the attempt. Only skip an unavailable source.
                    elif not direction or prepared is not None:
                        raise
                    self.send('queueUnavailable', dict(key=track.key, position=position))
                    queue = queue.step(direction)
                    continue
                self.play_queue = queue
                if (direction and self.generation == queue.generation
                        and queue.source == (self.record.source if self.record else '')
                        and queue.scope == getattr(self.record, 'scope', queue.source)):
                    old_position, old_track = previous.current
                    self.send('queueAdvanced', dict(generation=queue.generation, source=queue.source,
                              previousKey=old_track.key, previousPosition=old_position,
                              key=track.key, position=position))
                break
            else:
                if stop_at_end and not self.closing and generation == self.play_generation:
                    await self.action_transport({'operation': 'stop'})
                return
        finally:
            if generation == self.play_generation:
                self.play_loading = False
                self.send('playLoading', {})
                self.publish_media()
                self.publish_browser()
        if not hasattr(self, 'ticker') or self.ticker.done():
            self.ticker = self.loop.create_task(self.tick())
        if await self.io(self.services.state.mark_played, track.key, queue.scope):
            self.send_statuses([track.key])

    async def prepare_and_play(self, track, generation, attempt, source_kind, prepared, original):
        from ..player import PendingPlaybackError

        player = self.services.player
        if generation != self.play_generation or self.closing:
            await self.io(prepared.close)
            return
        try:
            async with self.player_lock:
                if generation != self.play_generation or self.closing:
                    return
                if self.playable(original).local_path != prepared.track.local_path:
                    raise _SourceChanged()
                event = self.handle_playback_event(player.take_event())
                if event and event.kind == 'error':
                    self.publish_media()
                    await self.io(player.stop)
                    return
                self.waveform_cancel.set()
                self.waveform_cancel = waveform_cancel = threading.Event()
                source = prepared.source
                reason = 'finished' if player.ended else 'replaced'
                session = None if track.local_path else self.services.client.session
                try:
                    loaded = await self.io(
                        player.load, track, prepared.stream, session, source,
                        True,  # Reject a pending outgoing decoder error.
                    )
                except PendingPlaybackError as exc:
                    self.handle_playback_event(exc.event)
                    self.publish_media()
                    await self.io(player.stop)
                    return
                finally:
                    self.playback_ended(reason)
                self.playback_id = uuid4().hex
                prepared.source = None
                self.play_queue = None
                if generation != self.play_generation or self.closing:
                    await self.io(player.unload)
                    return
                # Playback starts now; the waveform and artwork follow once read or computed.
                for work in (self.load_waveform(loaded, source, waveform_cancel), self.load_artwork(loaded, waveform_cancel, getattr(source, "metadata", None))):
                    task = self.loop.create_task(work)
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
                await self.io(player.play)
                if generation != self.play_generation or self.closing:
                    await self.io(player.unload)
                    return
                if not self.playback_started(attempt, source_kind):
                    return
                self.publish_audio()
                self.publish_now_playing()
        finally:
            if prepared.source is not None:
                await self.io(prepared.close)
        return True

    async def load_waveform(self, loaded, source, cancel):
        from ..services.playback import track_waveform
        samples = []
        try:
            async with self.waveform_lock:
                check_cancelled(cancel)
                samples = await self.io(track_waveform, self.services.state.db, loaded.track, source, cancel)
        except (Cancelled, asyncio.CancelledError):
            return
        except Exception as exc:
            LOGGER.warning('Waveform unavailable: %s', log_safe_text(exc))
            if not cancel.is_set():
                self.send('error', {'text': 'The waveform is unavailable. {0}', 'args': [[log_safe_text(exc)]]})
        # Sent even when empty: the window stops waiting for it and shows the track.
        async with self.player_lock:
            if not cancel.is_set() and self.services.player.loaded is loaded:
                self.send('waveform', dict(key=loaded.track.key, samples=samples), copy=False)

    async def refresh_default_art(self):
        from .artwork import BROWSER_PIXELS, default_picture, label_image
        config = self.services.config
        if config.default_artwork:
            self.browser_default_art = await self.io(lambda: label_image(default_picture(config.default_artwork), BROWSER_PIXELS,
                                                                        circle=False, jpeg=True, crop=config.artwork_crop))
        else:
            self.browser_default_art = ''

    async def load_artwork(self, loaded, cancel, metadata=None):
        """The label picture: the track's own artwork, else the default cover from Settings."""
        from ..local_audio import artwork
        from ..services.playback import remote_artwork
        from .artwork import BROWSER_PIXELS, SQUARE_PIXELS, default_picture, label_image
        track, url = loaded.track, loaded.stream.artwork_url
        config = self.services.config
        fallback = (config.default_artwork, config.artwork_crop)
        def picture():
            data = None
            try:
                if track.local_path:
                    data = artwork(track.local_path, cancel, metadata=metadata)
                elif url:
                    data = remote_artwork(self.services.client.session, url)
            except Exception as exc:
                LOGGER.debug('Artwork unavailable: %s', log_safe_text(exc))
            label = label_image(data) if data else ''
            crop = .5
            if not label and fallback[0]:
                path, crop = fallback
                data = default_picture(path)
                label = label_image(data, crop=crop)
            # The record label's circle, the same picture as a plain square, and a small one for the browser.
            if not label:
                return '', '', ''
            return label, label_image(data, SQUARE_PIXELS, circle=False, crop=crop), label_image(data, BROWSER_PIXELS, circle=False, jpeg=True, crop=crop)
        label, square, browser = await self.io(picture)
        async with self.player_lock:
            if not cancel.is_set() and self.services.player.loaded is loaded and fallback == (config.default_artwork, config.artwork_crop):
                self.send('artwork', dict(key=track.key, image=label, square=square), copy=False)
                self.browser_artwork = (track.key, browser)
                self.publish_browser()

    def publish_audio(self):
        # The per-tick snapshot stays small: the waveform travels separately and only when it changes.
        p = self.services.player
        # ``heard`` is the track time reaching the speaker at ``at`` (epoch seconds),
        # so the window can run its clock from there without the delivery delay.
        # ``seeks`` counts the seeks served, so the window tells a jump from a late snapshot.
        snapshot = dict(key=p.loaded.track.key, title=p.loaded.track.label, playing=p.playing, position=p.position,
                        duration=p.duration, heard=p.heard(), at=time.time(), seeks=self.seeks,
                        playbackId=self.playback_id) if p.loaded else {}
        self.send('audio', snapshot)
        self.publish_browser()
        return snapshot

    def publish_browser(self):
        """The browser extension's panel: title, artist, playing, position and duration (seconds,
        read at ``at``), the record's seed, a small cover, the window's colours, the running job and
        how many gates wait for a person, queued when any of them changes (webext player.state).
        While a track plays its position alone goes every BROWSER_POSITION_EVERY seconds; the panel
        runs its own clock from ``at``."""
        if not self.browser_ready or getattr(self.services, 'browser_link', None) is None:
            return
        p = self.services.current_player
        jobs = self.operation_progress or self.services.operations.snapshot()
        state = dict(title='', artist='', playing=False, position=0.0, duration=0.0, seed=cover_hash(''), artwork='',
                     jobs=jobs, needs=self.gates_waiting[1] if self.gates_waiting else 0, **self.browser_look)
        if self.playback and p and p.loaded:
            state.update(mutualPause=self.services.config.mutual_pause is True, startedAt=self.started_at,
                         skipToken=self.queue_position_token() or '')
        if self.skipped_token:
            state['skippedToken'] = self.skipped_token
        if self.browser_default_art:
            state['defaultArtwork'] = self.browser_default_art
        if p and p.loaded:
            if self.playback_id:
                state['playbackId'] = self.playback_id
            track, key = p.loaded.track, p.loaded.track.key
            shown = self.now_playing if self.now_playing.get('key') == key else {}
            state.update(title=shown.get('name') or track.title or track.label, artist=shown.get('artist', track.artist or ''),
                         playing=bool(p.playing), seed=cover_hash(key), position=round(p.position, 1),
                         duration=round(p.duration, 1),
                         artwork=self.browser_artwork[1] if self.browser_artwork[0] == key else '')
        # A seek changes the position on purpose; otherwise the position alone waits its turn.
        changed = dict(state, position=None, seeks=self.seeks)
        now = time.monotonic()
        if changed == self.browser_key and not (state['playing'] and now - self.browser_sent >= BROWSER_POSITION_EVERY):
            return
        self.browser_key, self.browser_sent = changed, now
        self.browser_state = dict(state, at=round(time.time(), 3))
        if self.browser_timer is None:
            self.browser_timer = self.loop.call_later(BROWSER_DEBOUNCE, self.flush_browser)

    def flush_browser(self):
        self.browser_timer = None
        if self.closing:
            return
        async def publish(link, frame):
            async with self.browser_publish_lock:
                await self.io(link.publish_player, frame)
        task = self.loop.create_task(publish(self.services.browser_link, self.browser_state))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def action_look(self, values):
        """The window's colour pair (rest foot, rest top, neon foot, neon top) and theme, for the panel."""
        colors = [c for c in values.get('colors') or [] if isinstance(c, str) and len(c) == 7 and c[0] == '#'
                  and all(x in '0123456789abcdefABCDEF' for x in c[1:])]
        self.browser_look = dict(colors=colors[:4], dark=bool(values.get('dark')))
        self.publish_browser()

    async def action_remote(self, values):
        """The panel's and the context menu's commands (webext player.command, checked by
        ``link.player_command``), each the same step as the window's own."""
        op, player = values.get('op'), self.services.player
        if op == 'activate':
            result = self.loop.create_future()
            def complete(code):
                if not result.done():
                    result.set_result(code)
            self.send('activate', {'done': lambda code: self._post(complete, code)}, copy=False)
            try:
                code = await asyncio.wait_for(result, timeout=3)
            except TimeoutError:
                code = 'unavailable'
            if reply := values.get('reply'):
                await self.io(reply, code)
        elif op == 'cancel':
            await self.dispatch('cancel', {'id': values['operationId']} if 'operationId' in values else {})
        elif op == 'gates':
            # Only the "Gates need you" question on screen (the oldest open one) is answered.
            if self.gates_waiting and next(iter(self.questions), None) == self.gates_waiting[0]:
                self.answer(self.gates_waiting[0], {'next': values['choice']})
        elif op == 'import':
            target = import_target(values['url'])
            reply = values.get('reply')
            if target is None or (target[0] == 'system-set' and reply is None):
                LOGGER.debug('Browser import ignored')  # never the link: it is untrusted
                if reply:
                    await self.io(reply, 'invalid')
                return
            options = {}
            if reply:
                request = values['request']
                identity = (target[1], values['date'])
                if request in self.browser_imports:
                    return await self.io(reply, 'accepted' if self.browser_imports[request] == identity else 'invalid')

                async def accepted():
                    self.browser_imports[request] = identity
                    # ponytail: a bounded in-memory retry window for this desktop instance.
                    if len(self.browser_imports) > 128:
                        del self.browser_imports[next(iter(self.browser_imports))]
                    await self.io(reply, 'accepted')

                options['accepted'] = accepted
            if target[0] == 'system-set':
                options['snapshot_date'] = values['date']
            try:
                if target[0] == 'profile':
                    await self.action_profile({'url': target[1], **options})
                else:
                    await self.action_dig({'target': target[1], 'add': True, **options})
            except OperationBusy:
                if reply is None:
                    raise
                await self.io(reply, 'busy')
        elif not player.loaded:
            return
        elif op == 'pause':
            async with self.player_lock:
                if (self.closing or not self.playback or not player.playing or self.play_loading
                        or self.services.config.mutual_pause is not True
                        or values.get('startedAt') != self.started_at):
                    return
                await self.io(player.pause)
                self.publish_media()
                self.publish_audio()
        elif op == 'skip-track':
            queue, generation, playback = self.play_queue, self.play_generation, self.playback
            if not await self.mark_queue_skip(values.get('token')):
                self.publish_browser()
                return
            self.skipped_token = values['token']
            self.publish_browser()
            # A user selection or EOF can win the race with the database write.
            if (not self.closing and generation == self.play_generation
                    and self.play_queue is queue and self.playback is playback):
                await self.start_queue(queue.step(1), 1, stop_at_end=True)
        elif op == 'toggle':
            await self.action_transport({'operation': 'toggle'})
        elif op in ('prev', 'next'):
            await self.action_step({'direction': -1 if op == 'prev' else 1})
        elif op == 'seek':
            if 'playbackId' in values and (not self.playback_id or values['playbackId'] != self.playback_id):
                return
            await self.action_transport({'operation': 'seek', 'value': values['fraction'] * player.duration})

    def publish_now_playing(self, track=None):
        """Details for the player panel, sent when a track loads or its details
        change; the small audio snapshot stays small."""
        p = self.services.player
        if not p.loaded:
            return
        t = playback_identity(track or p.loaded.track)
        self.now_playing_track = t
        classic, camelot = key_names(t.key_signature) or ('', '')
        self.now_playing = dict(key=p.loaded.track.key, artist=t.artist or '', name=t.title or t.label,
                                bpm=float(self.effective_bpm(t) or 0), classicKey=classic, camelot=camelot)
        self.send('nowPlaying', self.now_playing)
        self.publish_browser()

    def preview_path(self, key):
        preview = self.preview_paths.get(key)
        if preview and self.services.state.observe_file(key).revision == preview[1]:
            return preview[0]
        return ''

    def playable(self, track):
        if track.local_id:
            return track if self.services.state.current_source(track) else replace(track, local_path=None)
        observed = self.services.state.observe_file(track.key)
        path = observed.path or self.preview_path(track.key)
        if path or observed.revision:
            return replace(track, local_path=path or None)
        return track

    async def prepare_track(self, track):
        from ..services.playback import Prepared, resolve_stream
        if track.local_path:
            from ..local_audio import prepare_local
            if track.local_id:
                def prepare_file():
                    from ..local_audio import LEASE_LOCK
                    with LEASE_LOCK:
                        state = self.services.state
                        record = state.db.media(track.local_id)
                        if not state.current_source(track) or not matches_record(track.local_path, record):
                            raise Cancelled()
                        return prepare_local(track, json.loads(record['metadata_json']))
                return await self.io(prepare_file)
            return await self.io(prepare_local, track)
        if track.provider != "soundcloud" or not track.id:
            raise ValueError('No track id, so there is nothing to stream')
        client = self.services.client
        def prepare():
            from ..player import open_source
            stream = resolve_stream(client, track.id)
            return Prepared(track, stream, open_source(client.session, stream.url, stream.protocol))
        return await self.io(prepare)

    async def prefetch(self, track, generation):
        try:
            prepared = await self.prepare_track(track)
        except Exception as exc:
            LOGGER.debug('Prefetch unavailable: %s', log_safe_text(exc))
            return
        if generation != self.play_generation or self.closing or self.prepared is not None:
            await self.io(prepared.close)
        else:
            self.prepared = prepared

    async def tick(self):
        sent_kicks = None
        while not self.closing:
            async with self.player_lock:
                p = self.services.player
                if not p.loaded:
                    break
                # A start after this snapshot (including automatic next) must interrupt idle polling.
                self.ticker_wake.clear()
                snapshot = self.publish_audio()
                if snapshot['playing']:
                    # Kick levels come from decoded audio before the device takes it,
                    # so they reach the window ahead of the speakers.
                    start, step, levels = p.kicks()
                    kicks = dict(key=snapshot['key'], playbackId=snapshot['playbackId'], seeks=snapshot['seeks'],
                                 start=start, step=step, levels=levels)
                    # Forty ticks a second; only new levels are worth crossing to the window.
                    if kicks != sent_kicks:
                        sent_kicks = kicks
                        self.send('kicks', kicks)
                event = self.handle_playback_event(p.take_event())
                if event and event.kind == 'error':
                    self.publish_media()
                    await self.io(p.stop)
            if (snapshot['playing'] and snapshot['duration'] - snapshot['position'] < 15
                    and self.prepared is None and (self.prefetch_task is None or self.prefetch_task.done())
                    and not self.play_loading and (target := self.step_target(1))
                    and self.prefetch_attempt != target.index):
                self.prefetch_attempt = target.index
                track = self.playable(deepcopy(target.current[1]))
                self.prefetch_task = self.loop.create_task(self.prefetch(track, self.play_generation))
                self.tasks.add(self.prefetch_task)
                self.prefetch_task.add_done_callback(self.tasks.discard)
            if event and event.kind != 'error':
                if not self.play_loading:
                    await self.dispatch('step', {'direction': 1})
                self.publish_media()
            if snapshot['playing']:
                await asyncio.sleep(.025)
            elif not self.closing:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.ticker_wake.wait(), .5)

    def step_target(self, direction):
        if self.play_queue:
            return self.play_queue.step(direction)

    async def action_step(self, values):
        direction = int(values.get('direction', 1))
        if target := self.step_target(direction):
            await self.start_queue(target, direction)

    async def action_transport(self, values):
        player = self.services.player
        operation = values['operation']
        if operation == 'stop':
            self.waveform_cancel.set()
            self.play_generation += 1
            self.play_queue = None
            self.play_stopped = self.play_seq
            self.play_loading = False
            self.send('playLoading', {})
            self.playback_ended('stopped')
            self.publish_media()
            async with self.player_lock:
                await self.io(player.unload)
            if self.prepared is not None:
                old, self.prepared = self.prepared, None
                await self.io(old.close)
            self.send('audio', {})
            self.publish_browser()
        elif operation in ('toggle', 'play', 'pause'):
            try:
                await self.toggle_playback({'play': True, 'pause': False}.get(operation), values.get('epoch'))
            finally:
                self.publish_media()
            self.publish_audio()
        elif operation in ('seek', 'nudge'):
            await self.apply_seek(operation, float(values['value']))
        elif operation in ('volume', 'mute'):
            if operation == 'volume':
                await self.player_call(player.set_volume, max(0, min(float(values['value']), 1)))
            else:
                await self.player_call(player.toggle_mute)
            # The player owns the level and mute; the window shows what it reports.
            self.send('volume', dict(volume=player.level, muted=player.muted))

    async def apply_seek(self, operation, value):
        """Serve the newest seek; nudges that pile up behind it add together."""
        player = self.services.player
        loaded, playback_id = player.loaded, self.playback_id
        pending = self.seek_request
        if operation == 'nudge' and pending and pending[2] is loaded and pending[3] == playback_id:
            operation, value = pending[0], pending[1] + value
        self.seek_request = (operation, value, loaded, playback_id)
        if self.seeking:
            return
        self.seeking = True
        try:
            while self.seek_request is not None:
                operation, value, loaded, playback_id = self.seek_request
                self.seek_request = None
                async with self.player_lock:
                    if loaded is not player.loaded or playback_id != self.playback_id:
                        continue
                    if operation == 'seek':
                        await self.io(player.seek, max(0, min(value, player.duration)))
                    else:
                        await self.io(player.nudge, value)
                    self.seeks += 1
                    self.publish_audio()
        finally:
            self.seeking = False

    async def action_logs(self, values):
        from ..logging_setup import diagnostics_snapshot
        path, status, tail = await self.io(diagnostics_snapshot)
        text = '\n'.join(filter(None, (status, tail)))
        await self.ask('Diagnostics', str(path or ''), [field('log', '', text, 'log')], ok='Close')

    async def action_analyze_folder(self, values):
        # The sidebar names the folder it was asked about; the menu bar means the open one.
        folder = Path(volumes.absolute(values['path'])) if values.get('path') else self.folder
        if folder is None:
            return
        request = values if values.get('path') else self.folder_request or {'path': str(folder)}
        access = await self.volumes.guard(request)
        await self.analyze_paths(folder=folder, access=access, request=request, notation=values.get('keyNotation', ''))

    async def action_delete_files(self, values):
        if self.folder is None:
            raise ValueError('Open the folder to delete files')
        request = self.folder_request or {'path': str(self.folder)}
        await self.volumes.guard(request)
        files = await self.io(self.local.delete_targets, [row.track for row in self.targets(values)])
        if not files:
            return
        async def work(handle):
            await self.ask('Permanently delete files', '', [field('files', '', '\n'.join(str(p) for _, p, _ in files), 'log')], handle.cancel, ok='Delete')
            await self.volumes.guard(request)
            try:
                await self.io(self.local.delete_many, files, handle.cancel, progress=handle.files)
            finally:
                await self.io(self.services.state.reload_file_paths)
            if self.folder:
                await self.action_folder(dict(request, offset=self.offset))
        await self.job('Deleting files', work)

    async def action_summary(self, values):
        rows = self.unskipped(values)
        answer = await self.form('Export links', '', [dict(field('path', 'Output file', kind='savefile'), filters=SUMMARY_FILTERS),
                                                     field('format', 'Format', 'json', 'choice', [['json', 'JSON'], ['csv', 'CSV']])],
                                 summary_path, ok='Export')
        path = answer['path']
        if await self.io(path.exists):
            await self.ask('Replace existing file', str(path), ok='Replace')
        await self.io(links.export_records, [record for row in rows for record in row.records], answer['format'], path)

    async def action_import_summary(self, values):
        # A dropped file arrives with its path; the menu asks for one.
        path = values.get('path') or (await self.form('Import saved summary', '', [
            dict(field('path', 'Summary file (JSON or CSV)', kind='file'), filters=SUMMARY_FILTERS)], required('path'), ok='Import'))['path']
        # The open view and its context stay usable until a valid file is read for this same view.
        generation = self.generation
        try:
            records = await self.io(links.load_summary, Path(path).expanduser())
        except (OSError, ValueError) as exc:
            return self.send('error', summary_error(exc))
        if generation != self.generation:
            return
        self.new_view()
        generation = self.generation
        from ..rows import Row
        grouped = {}
        for record in records:
            grouped.setdefault(record.track.key, []).append(record)
        self.record, self.folder = None, None
        self.rows = [Row(i, group[0].track, group) for i, group in enumerate(grouped.values())]
        self.send('view', {'generation': generation, 'title': Path(path).name, 'local': False,
                          'rows': [self.row_value(r) for r in self.rows]}, copy=False)

    async def folder_io(self, operation, *args, access, **kwargs):
        if access is None:
            return await self.io(operation, *args, **kwargs)
        try:
            return await self.io(operation, *args, access=access, **kwargs)
        except OSError:
            raise volumes.VolumeUnavailable() from None

    async def change_folders(self, change):
        if not await self.io(self.services.accounts.change_preferences, change):
            raise OSError('Could not save preferences')
        self.send_sidebar()

    async def pin(self, path, values, *, selected=False):
        binding = await self.volumes.pin_target(path, values, selected=selected)
        replaced = False

        def change(config):
            nonlocal replaced
            pins, bindings = config.pinned_directories, config.pinned_volumes
            if binding is not None and binding in bindings.values():
                return {}
            matching = next((pin for pin in pins if self.same_folder(path, pin)), path)
            if matching in bindings and binding is None:
                raise volumes.VolumeUnavailable()
            replaced = matching in bindings
            return dict(pinned_directories=[*pins, *([] if matching in pins else [matching])],
                        pinned_volumes={**bindings, **({matching: binding} if binding is not None else {})})

        await self.change_folders(change)
        if binding:
            await self.volumes.refresh(wait=True)
        if replaced:
            self.send('message', {'text': 'Replaced the saved device binding for this folder'})
        return binding

    @staticmethod
    def same_folder(first, second):
        return os.path.normcase(volumes.absolute(first)) == os.path.normcase(volumes.absolute(second))

    async def action_hide_folder(self, values):
        """Leave a folder out of the folder tree; Settings lists it to bring it back."""
        await self.volumes.guard(values)
        path = volumes.absolute(values['path'])
        await self.change_folders(lambda config: {
            'hidden_directories': list(dict.fromkeys([*config.hidden_directories, path]))
        })

    async def action_pin(self, values):
        request = values if values.get('path') else self.folder_request
        if request:
            await self.pin(volumes.absolute(request['path']), request)

    async def action_unpin(self, values):
        if token := values.get('token'):
            route = self.volumes.routes.get(token)
            if route is None or not route.pin or not self.same_folder(values['path'], route.path or route.pin):
                raise volumes.VolumeUnavailable()
            def remove(config):
                if binding_key(config.pinned_volumes.get(route.pin)) != route.binding:
                    raise volumes.VolumeUnavailable()
                return {'pinned_directories': [pin for pin in config.pinned_directories if pin != route.pin]}

            await self.change_folders(remove)
        else:
            await self.forget_folder('pinned_directories', values['path'])

    async def action_unhide_folder(self, values):
        await self.forget_folder('hidden_directories', values['path'])

    async def forget_folder(self, preference, path):
        """Take a folder off a saved folder list, however its path was spelled there."""
        await self.change_folders(lambda config: {
            preference: [folder for folder in getattr(config, preference)
                         if (preference == 'pinned_directories' and folder in config.pinned_volumes)
                         or not self.same_folder(folder, path)]
        })

    async def action_add_folder(self, values):
        path = volumes.absolute(values['path'])
        if Path(path).name.startswith('.'):
            raise ValueError('Select a visible folder')
        binding = await self.pin(path, values, selected=True)
        token = next((key for key, route in self.volumes.routes.items()
                      if route.pin and route.mount and self.same_folder(route.path, path)), '')
        if binding and not token:
            raise volumes.VolumeUnavailable()
        await self.action_folder(dict(path=path, token=token))

    async def action_folder_children(self, values):
        children = await self.volumes.guard(values, volumes.directory_children)
        if children is not None:
            self.send('folderChildren', dict(path=values['path'], token=values['token'], children=children))

    async def action_folder_reveal(self, values):
        await self.volumes.guard(values)
        self.send('folderReveal', {'path': values['path'], 'token': values.get('token', '')})

    async def action_folder_rescan(self, values):
        await self.action_folder_children(values)
        if self.folder and self.same_folder(str(self.folder), values['path']):
            await self.action_folder(dict(values, offset=self.offset))

    async def action_restore(self, values):
        if source := values.get('source'):
            if source.startswith('sc-snapshot:'):
                return
            if not self.record or self.record.source != source:
                await self.action_load({'source': source})
                if not self.record or self.record.source != source:
                    return
        if self.record and self.record.removed_track_keys:
            record = self.record
            generation = self.services.state.db.crate_generation(record.source)
            await self.ask('Restore removed tracks', record.title, ok='Restore')
            await self.io(self.services.library.remove_tracks, record.source, generation, record.removed_track_keys, removed=False)
            await self.sidebar()
            if self.record is record:
                await self.action_load({'source': record.source})

    async def action_scan(self, values):
        tracks = deepcopy([r.track for r in self.rows if not r.track.youtube_api])
        observations = {track.key: self.services.state.observe_file(track.key) for track in tracks}

        async def work(handle):
            scanner = self.services.library.scanner(self.services.config.scan_directories)
            handle.files(0)
            await self.io(scanner.scan, cancel=handle.cancel, progress=handle.files)
            check_cancelled(handle.cancel)
            previews = {}
            if tracks:
                await self.io(self.services.library.match_tracks, tracks, scanner, previews=previews,
                              observations=observations, cancel=handle.cancel,
                              progress=lambda n, total: handle.report('', n, total))
            for track in tracks:
                self.preview_paths.pop(track.key, None)
            self.preview_paths.update(previews)
            await self.refresh_rows()
        await self.job('Scanning', work, lane='scan')

    async def action_resume(self, values):
        from ..export import execute, resume_plan
        db = self.services.state.db
        records = await self.io(db.media_operations, unfinished=True)
        # One export per journal: every journal, legacy ones included, is stored under its own plan's id,
        # and the engine resumes only that row, so a row holding another id is never offered.
        copies = {key: r for key, r in records.items() if r.get('kind') == 'copy' and r.get('stage') != 'done'
                  and isinstance(r.get('plan'), dict) and r['plan'].get('id') == key}
        if 'id' in values:  # a result's Resume: exactly that export, or nothing
            record = copies.get(values['id']) if isinstance(values['id'], str) else None
            if not record:
                self.send('message', {'text': 'This export is finished or no longer known, so it cannot be resumed'})
                return
        elif copies:  # the menu: the latest
            record = list(copies.values())[-1]
        else:
            self.send('message', {'text': 'No unfinished folder exports'})
            return
        plan = resume_plan(record)
        # A file counts once, whether a legacy journal holds it or the results table (which wins), and only if planned.
        sources = {item.source for item in plan.items}
        results = {r.get('source'): r for r in record.get('results', ()) if isinstance(r, dict)}
        results.update(await self.io(db.copy_results, plan.id))
        done = sum(source in sources and result.get('status') == 'complete' for source, result in results.items())

        async def work(handle):
            await self.ask('Resume export', plan.folder, [dict(field('progress', '', 'Already exported: {0} of {1}', 'note'),
                                                              args=[done, len(plan.items)])],
                           cancel=handle.cancel, ok='Resume')
            check_cancelled(handle.cancel)
            report = await self.io(execute, plan, self.services.state.db, resume=True, cancel=handle.cancel,
                                   report_progress=handle.report)
            self.export_result(report)
        await self.job('Exporting audio', work)

    async def action_cart(self, values):
        from ..cart_models import CartBatchOutcome, CartResult
        from ..services.acquire import cart_requests
        scope = self.view_scope()
        rows = self.unskipped(values)
        requests = cart_requests(rows, values.get('stores', ()))
        # A ticked track with no store link is reported, never dropped (plan Z5).
        unlinked = tuple(CartResult(r.track.key, r.track.label, '', 'skipped', 'no Bandcamp or Beatport link', 'unavailable')
                         for r in requests if not r.links)
        requests = [r for r in requests if r.links]
        if not requests and not unlinked:
            return
        tracks = {row.track.key: row.track for row in rows}
        links = {(r.track.key, store): url for r in requests for store, url in r.links}
        session = self.services.cart
        record = self.record
        source = record.source if record else ''
        source_generation = self.services.state.db.crate_generation(source)
        def link_for(result):
            track = tracks[result.track_key]
            return (result.url or links.get((result.track_key, result.store))
                    or next((url for (key, _), url in links.items() if key == result.track_key), '')
                    or track.purchase_url or track.permalink_url)
        async def work(handle):
            async def approve(plan):
                return plan  # no review: the cart is not a purchase, its tab is the review (plan Z4)
            async def manual(items):
                await self.ask('Finish in browser', '\n'.join(i.track_label for i in items), cancel=handle.cancel)
                return True
            def progress(update):
                handle.report(update.stage, update.completed, update.total, 'items')
            def batch(requests):
                # manual=None: an uncertain click is offered below, never opened in a window unasked (Z1)
                return self.with_extension(lambda: session.run_batch(requests, handle.cancel, approve=approve, progress=progress,
                                                                     nyp_price=self.services.config.nyp_price, op=handle.id[:8]),
                                           handle.cancel)
            def mark_in_cart(results):
                # A track now in a store's cart was acted on, as an opened link is (§3.3).
                for result in results:
                    if result.status in ('added', 'already_in_cart', 'manual'):
                        self.services.state.mark_opened(result.track_key, scope)
            outcome = await batch(requests) if requests else CartBatchOutcome(())
            while True:
                await self.io(mark_in_cart, outcome.results)
                if source and outcome.beatport_playlist_ready:
                    await self.io(self.services.library.remember_beatport, source, source_generation, outcome)
                results = unlinked + outcome.results
                missed = [r for r in results if r.track_key in tracks and r.status not in ('added', 'already_in_cart')]
                # One footer button per step, the likeliest first and preselected; Close dismisses.
                options = []
                if outcome.retryable_targets:
                    options.append(['retry', 'Retry failed items'])
                if outcome.manual_candidates:
                    options.append(['manual', 'Finish in browser'])
                if outcome.beatport_playlist_ready:
                    options.append(['playlist', 'Send playlist to Soundiiz'])
                if missed:
                    options.append(['links', 'Open links not added'])
                if outcome.cart_stores:
                    options.append(['focus', 'Show carts'])
                counts = dict(field('summary', '', 'Added to the carts: {0}. Not added: {1}.', 'note'),
                              args=[len(results) - len(missed), len(missed)])
                try:
                    answer = await self.ask('Cart results', '',
                                            [counts, lines_field('results', '', [['{0}: {1} {2}', r.track_label, cart_status(r), cart_reason(r.reason)]
                                                                                for r in results]),
                                             field('next', '', options[0][0] if options else '', 'buttons', options)],
                                            handle.cancel, dismiss='Close')
                except Cancelled:
                    if self.closing or is_cancelled(handle.cancel):
                        raise
                    break
                answer = {answer['next']: True}
                if answer.get('focus'):
                    await session.focus_carts()
                if answer.get('links'):
                    for result in missed:
                        check_cancelled(handle.cancel)
                        if url := link_for(result):
                            await self.io(self.services.opening.open_one, url, result.track_key, self.services.config.browser, scope)
                if answer.get('playlist'):
                    from ..services.purchases import prepare_playlist
                    exported = await prepare_playlist(requests, outcome, record.title if record and not record.youtube_api else '',
                                                      Path(self.services.config.download_directory),
                                                      self.services.config.browser, io=self.io)
                    if exported.limit_exceeded:
                        self.send('message', {'text': 'Soundiiz accepts at most 200 tracks; the playlist file was saved to {0}', 'args': [str(exported.path)]})
                    else:
                        self.send('message', {'text': str(exported.path or '') + (' — Soundiiz import failed' if exported.import_failed else '')})
                if answer.get('manual'):
                    results = await session.finish_manually(list(outcome.manual_candidates), manual, handle.cancel, progress=progress)
                    await self.io(mark_in_cart, results)
                    self.send('message', {'text': '\n'.join(r.track_label + ': ' + r.status for r in results)})
                if not answer.get('retry'):
                    if answer.get('links') or not options:
                        break
                    continue
                retry = [replace(request, links=tuple((store, url) for store, url in request.links
                         if (request.track.key, store) in outcome.retryable_targets)) for request in requests]
                outcome = await batch([request for request in retry if request.links])
            await self.refresh_rows()
        await self.job('Adding to store carts', work)

    async def action_acquire(self, values):
        """Download or add to the carts each selected track, in one job with one cumulative report (§3.5)."""
        from ..services.acquire import AcquireLedger, AcquireRun, replayable
        scope = self.view_scope()
        rows, record = self.targets(values), self.record
        if not rows:
            return
        request = await self.download_request(record)
        session, state = self.services.cart, self.services.state
        self.acquire_ledger = self.acquire_ledger or AcquireLedger(state.db.path.with_name('acquire-holds.sqlite3'))
        def status(key):
            return state.get(key, scope)
        run = AcquireRun(rows, order=values.get('order', ()), source=request.source, generation=request.generation,
                         directory=request.directory, status=status, ledger=self.acquire_ledger)
        marked = set()
        async def work(handle):
            if len(rows) > CONFIRM_ABOVE:
                await self.ask('Download or add to carts', '',
                               [dict(field('count', '', 'Download or add {0} tracks to the store carts?', 'note'),
                                     args=[len(rows)])], handle.cancel, ok='Continue')
            review = RepostReview(self, handle)
            def observe(event):
                review.observe(event)
                run.record_download(event)
            workflow, flushing, failed, *_ = self.download_workflow(handle, request, rows, values, acquire=True,
                                                                     observe=observe)
            async def gates(resume):
                items = run.download_items(resume=resume)
                if not items:
                    return
                await review.before()
                self.send('busy', {'value': True, 'text': 'Downloading'})
                try:
                    async with flushing():
                        await self.io(workflow.run_batch, items)
                finally:
                    run.seal_gates()
                check_cancelled(handle.cancel)
            last = None
            def progress(update):
                nonlocal last
                handle.report(update.stage, update.completed, update.total, 'items')
                now = time.monotonic()
                if last is not None and update.completed != update.total and now - last < .1:
                    return
                last = now
                self.send('busy', {'value': True, 'text': 'Adding to store carts: {0} of {1}',
                                   'args': [update.completed, update.total]})
            def mark_in_cart():
                # A track now in a store's cart was acted on, as an opened link is (§3.3).
                for key in run.keys:
                    if run.dispositions[key].kind == 'in_cart' and key not in marked:
                        state.mark_opened(key, scope)
                        marked.add(key)
            async def carts(resume=False, allow_gone=False):
                fresh = await self.reloaded(list(run.rows.values()), record)
                self.send('busy', {'value': True, 'text': 'Adding to store carts'})
                await run.run_cart(session, fresh, handle.cancel, status=status, allow_gone=allow_gone,
                                   resume=resume, progress=progress, nyp_price=self.services.config.nyp_price,
                                   op=handle.id[:8])
                await self.io(mark_in_cart)
                check_cancelled(handle.cancel)
            try:
                await gates(False)
                await carts()
                notice = None
                while True:
                    answer = await self.acquire_report(run, failed, replayable(run), handle.cancel, notice)
                    notice = None
                    if answer == 'handoff':
                        notice = await self.acquire_handoff(run, handle)
                        continue
                    if answer == 'focus':
                        await session.focus_carts()
                        continue
                    if answer == 'gone':
                        await carts(allow_gone=True)
                        continue
                    if answer == 'connect' and not await self.skippable(self.connect_browser(handle.cancel), handle.cancel):
                        continue
                    if answer not in {'resume', 'connect'}:
                        break
                    self.send('busy', {'value': True, 'text': 'Downloading'})
                    handle.report('Downloading')
                    await run.reconcile(session, handle.cancel)
                    check_cancelled(handle.cancel)
                    await gates(True)
                    await carts(resume=True)
                await review.finish()
            finally:
                await self.refresh_rows()
        if any(r.track.provider == "soundcloud" and not r.track.local_path for r in rows):
            self.services.client
        await self.job('Downloading or adding to carts', work)

    async def acquire_report(self, run, failed, resumable, cancel, notice=None):
        """The combined run's one report, one section per outcome in the selection's order; the chosen
        next step or None for Close. ``notice`` is the last handoff's outcome as (template, args)."""
        store = {key for key, row in run.rows.items() if any(r.category in {'bandcamp', 'beatport'} for r in row.records)}
        kinds = [run.dispositions[key].kind for key in run.keys]
        sections = {name: [] for name, _ in ACQUIRE_SECTIONS}
        for key in run.keys:
            disposition, failure = run.dispositions[key], failed.get(key)
            sections[acquire_section(disposition, failure)].append(
                ['{0}: {1}', run.rows[key].track.label, acquire_reason(disposition, failure)])
        options = []
        if resumable or 'cart_uncertain' in kinds:
            options.append(['connect' if run.browser_missing else 'resume',
                            'Connect browser and resume' if run.browser_missing else 'Resume'])
        if any(run.dispositions[key].kind == 'gone' and key in store for key in run.keys):
            options.append(['gone', 'Add tracks with a gone gate to the store carts'])
        urls, left = run.handoff_urls()
        if urls:
            options.append(['handoff', 'Open failed pages in the browser ({0})', len(urls)])
        if run.cart_stores:
            options.append(['focus', 'Show carts'])
        downloaded = kinds.count('downloaded')
        counts = [dict(field('summary', '', 'Downloaded: {0}. In the store carts: {1}. Skipped: {2}. Not downloaded: {3}. '
                             'Not added to a cart: {4}. Held: {5}. Unknown: {6}.', 'note'),
                       args=[downloaded, len(sections['done']) - downloaded,
                             *(len(sections[name]) for name, _ in ACQUIRE_SECTIONS[1:])])]
        if notice:
            counts.insert(0, dict(field('handoff_result', '', notice[0], 'note'), args=notice[1]))
        if left > len(urls):
            counts.append(dict(field('handoff_more', '', 'Failed pages left to open: {0}. Each click opens the next {1}.',
                                     'note'), args=[left, len(urls)]))
        if sections['held']:
            counts.append(field('held', '', 'This action never sends a held track again, even after a restart, because '
                                'an earlier attempt may have reached the gate or store. Check it there yourself; Download '
                                'and Add to store carts still work for it. To clear every hold, quit dj-digger and delete '
                                'acquire-holds.sqlite3 in the data folder.', 'note'))
        logs = [lines_field('results_' + name, label, sections[name])
                for name, label in ACQUIRE_SECTIONS if sections[name]]
        # Nothing runs while the report waits, and Enter never starts more work: only Show carts is preselected.
        self.send('busy', {'value': False, 'text': ''})
        try:
            answer = await self.ask('Download and cart results', '',
                                    [*counts, *logs,
                                     field('next', '', 'focus' if run.cart_stores else '', 'buttons', options)],
                                    cancel, dismiss='Close')
        except Cancelled:
            if self.closing or is_cancelled(cancel):
                raise
            return None
        return answer.get('next') if answer.get('next') in {option[0] for option in options} else None

    async def acquire_handoff(self, run, handle):
        """Hand the report's next failed pages to the browser once, off the UI thread; the outcome as a note.
        Tabs change no row, hold or status, and nothing here retries, reconnects or falls back (§3.5)."""
        from ..automation_errors import AutomationError
        from ..webext import link, page
        from ..webext.link import ExtensionError, ExtensionMissing
        urls, _left = run.handoff_urls()
        handle.report('Opening failed pages in the browser', 0, len(urls), 'links')
        self.send('busy', {'value': True, 'text': 'Opening failed pages in the browser'})
        try:
            result = await self.io(page.hand_off, urls)
        except ValueError:
            run.handoff_consume(urls)  # refused locally before anything was sent: never offered again
            return HANDOFF_NOTES['refused'], [len(urls)]
        except AutomationError as exc:
            if isinstance(exc, ExtensionMissing):
                code = 'site_access' if str(exc) == link.SITE_ACCESS else 'missing'
            else:
                code = exc.code if isinstance(exc, ExtensionError) else ''
            if code not in {'site_access', 'missing', 'unknown_cmd', 'no_window'}:
                # Sent, but delivery is unknown: the whole batch is spent so no page can open twice.
                run.handoff_consume(urls)
                code = 'unconfirmed'
            return HANDOFF_NOTES[code], [len(urls)]
        handle.report('Opening failed pages in the browser', result.opened, len(urls), 'links')
        run.handoff_consume(urls[:result.opened])
        if result.opened < len(urls):
            return HANDOFF_NOTES['partial'], [result.opened, len(urls)]
        return HANDOFF_NOTES['grouped' if result.grouped else 'ungrouped'], [result.opened]

    def browser_status(self):
        """The extension's state as a translatable template and its arguments."""
        link = self.services.browser_link
        connections = link.connections() if link is not None else []
        if not connections:
            return 'Not connected: install the dj-digger extension in your browser', []
        best = max(connections, key=lambda c: (c.compatible, c.last_active))
        if not best.compatible:
            return 'The extension is out of date: reload it in your browser', []
        hello = best.hello
        args = [str(hello.get('browser') or 'browser').capitalize(), str(hello.get('version') or '?')]
        if hello.get('permissions') is False:
            return '{0}, extension {1}: missing site access, allow it in the extension settings', args
        return '{0}, extension {1}: connected', args

    async def connect_browser(self, cancel=None):
        """Explain how to load the extension, then wait for it to say hello after "Check connection"."""
        from ..webext import link, register
        notes, folder = [], ''
        try:
            registration = await self.io(register.register)
            folder, notes = str(registration.extension_dir), registration.notes
        except register.RegistrationError as exc:
            notes = [str(exc)]
        if not folder:
            from ..paths import data_dir
            folder = str(data_dir() / 'browser-extension')
        error = ''
        while True:
            status, args = self.browser_status()
            # Browsers do not let a link open their own extensions page, so its address is there to copy.
            fields = [dict(field('status', 'Status', status, 'note'), args=args),
                      section('section_chrome', 'Chrome, Edge, Brave'),
                      field('chrome_steps', '', 'Install dj-digger from the Chrome Web Store, then click Check connection.',
                            'note', hint='Edge asks to allow extensions from other stores: allow it.'),
                      section('section_firefox', 'Firefox'),
                      field('firefox_steps', '', '1. Open a new tab and go to the address below.\n'
                            '2. Click Load Temporary Add-on.\n'
                            '3. Choose manifest.json in the extension folder below.', 'note'),
                      field('firefox_page', '', 'about:debugging#/runtime/this-firefox', 'copy'),
                      field('folder', 'Extension folder', folder, 'path'),
                      section('section_developer', 'Developer install (Chrome, Edge, Brave)', collapsed=True),
                      field('chrome_steps_developer', '', 'Go to the address below, switch on Developer mode, '
                            'click Load unpacked and choose the extension folder above.', 'note'),
                      field('chrome_page', '', 'chrome://extensions', 'copy'),
                      field('next', '', 'check', 'buttons',
                            [['store', 'Open Chrome Web Store'], ['check', 'Check connection']])]
            if notes:
                fields.insert(1, field('notes', 'Notes', '\n'.join(notes), 'note'))
            answer = await self.ask('Connect browser', 'dj-digger controls your own browser through an extension, so it works with '
                                    'the accounts you are logged in to. SoundCloud sign-in, gates and carts open in the browser where '
                                    'you install the extension - pick the one you are signed in to.', fields, cancel,
                                    error=error, dismiss='Not now')
            if answer.get('next') == 'store':
                from ..browser import open_url
                await self.io(open_url, register.CHROME_STORE_URL, self.services.config.browser)
                error = ''
                continue
            try:
                if self.services.browser_link is None:
                    raise link.ExtensionMissing('No extension channel')
                connection = await self.io(self.services.browser_link.connection, 5)
            except link.ExtensionMissing as exc:
                error = link.SITE_ACCESS if str(exc) == link.SITE_ACCESS else \
                    "The extension still isn't answering. Install/enable it, then click Check connection again."
                continue
            browser = self.connected_browser(connection)
            self.send('message', {'text': 'Connected: {0}. SoundCloud sign-in, gates and carts will open there.',
                                  'args': [browser or 'browser']})
            await self.action_account({})
            return

    def connected_browser(self, connection=None):
        """``Chrome 141`` for the given (else the most recent compatible) extension connection; '' for none."""
        if connection is None:
            link = self.services.browser_link
            usable = [c for c in (link.connections() if link is not None else []) if c.compatible]
            connection = max(usable, key=lambda c: c.last_active) if usable else None
        hello = getattr(connection, 'hello', None) or {}
        name = str(hello.get('browser') or '').capitalize()
        return ' '.join(filter(None, [name, str(hello.get('browserVersion') or '').split('.')[0]])) if name else ''

    async def with_extension(self, call, cancel):
        """Browser automation needs the extension; until it says hello, show how to connect and retry."""
        from ..webext.link import ExtensionMissing
        while True:
            try:
                return await call()
            except ExtensionMissing:
                await self.connect_browser(cancel)

    async def action_connect_browser(self, values):
        await self.connect_browser()

    async def skippable(self, step, cancel=None):
        """Await a step the person may skip: True once done, False when they chose Skip (or Cancel)."""
        try:
            await step
            return True
        except Cancelled:
            if self.closing or is_cancelled(cancel):
                raise
            return False

    async def action_welcome(self, values):
        """First start: import the person's own playlists, then the settings that matter. Every step skips."""
        config = self.services.config
        if config.onboarded:
            return
        signed_in = await self.io(lambda: bool(self.services.client.oauth_token))
        fields = [field('url', 'Your SoundCloud profile link', hint='For example https://soundcloud.com/your-name')]
        if signed_in:  # private playlists come only with the owner's own sign-in
            fields.append(field('private', 'Include private playlists', False, 'bool',
                                hint='Only when you are signed in to SoundCloud as this profile'))
        answer = {}
        async def profile():
            answer.update(await self.form(
                'Welcome to dj-digger', 'dj-digger lists the tracks of your SoundCloud playlists with their free downloads '
                'and store links, so you can preview, download and buy them in one place. Start with your own playlists: '
                'paste your profile link and every playlist you created is imported.', fields, profile_answer,
                ok='Import all my playlists', dismiss='Skip'))
        if await self.skippable(profile()):
            # In the background: the next steps do not wait for it; its summary follows when done.
            self._start('profile', answer)
        await self.skippable(self.gate_profile())
        if not self.connected_browser():
            async def browser():
                await self.ask('Connect your browser', 'SoundCloud sign-in, gates and carts need the dj-digger extension in '
                               'your browser. They open in the browser where it is installed, with the accounts you are '
                               'signed in to there.', ok='Connect browser', dismiss='Skip')
                await self.connect_browser()
            await self.skippable(browser())
        config.first_run = False
        await self.io(self.services.accounts.save_preferences, {'onboarded': True, 'name_asked': True})

    async def gate_profile(self):
        """Welcome's step for the download folder and the name and email gates submit; Skip raises Cancelled."""
        from ..config import is_real_email
        config = self.services.config
        def basics(answer):
            if answer['user_email'] and not is_real_email(answer['user_email']):
                raise ValueError('Enter a valid email')
            if not answer['download_directory'].strip():
                raise ValueError('Specify a download folder')
            return answer
        await self.io(self.services.accounts.save_preferences, await self.form(
            'Downloads and gates', 'Where downloads go, and the name and email that gates (free downloads for a '
            'follow, a like or your email) may submit. Everything else is in Settings.',
            [field('download_directory', 'Download folder', config.download_directory, 'folder',
                   hint='Each playlist gets its own folder inside it.'),
             field('user_name', 'Name', real_name(config.user_name)),
             field('user_email', 'Email', config.user_email if config.has_real_email() else '',
                   hint='Some gates ask for one before the download.')], basics, ok='Save and continue', dismiss='Skip'))

    async def action_gate_name(self, values):
        """Once, at start, while the name is still the placeholder (``askName``): saved or skipped, never again."""
        config = self.services.config
        if config.name_asked or real_name(config.user_name):
            return
        await self.skippable(self.gate_profile())
        await self.io(self.services.accounts.save_preferences, {'name_asked': True})

    async def action_disconnect_browsers(self, values):
        from ..webext import register
        await self.ask('Disconnect browsers', 'Remove dj-digger from the browsers it was registered with. '
                       'The extension stays installed but reports that the app is missing; dj-digger '
                       'registers again the next time it starts.', ok='Disconnect')
        removed = await self.io(register.unregister)
        # A relay already running would keep the menu saying "Connected".
        if self.services.browser_link is not None:
            for connection in self.services.browser_link.connections():
                await self.io(connection.close)
        await self.action_account({})
        self.send('message', {'text': 'Browsers disconnected: {0}', 'args': [len(removed)]})

    def close(self):
        self._post(lambda: self.loop.create_task(self._close()))

    async def _close(self):
        if self.closing:
            return
        self.refresh_cancel.set()
        self.folder_cancel.set()
        self.closing = True
        self.ticker_wake.set()
        self.publish_media()
        self.volumes.close()
        if self.update_timer:
            self.update_timer.cancel()
        self.waveform_cancel.set()
        self.play_generation += 1
        if hasattr(self, 'services'):
            self.services.operations.stop_accepting()
        for future in self.questions.values():
            if not future.done():
                future.set_result(None)
        await asyncio.gather(*tuple(self.tasks), return_exceptions=True)
        self.youtube.close()
        self.record, self.rows = None, []
        self.saved_playlists, self.sidebar_payload = [], None
        if hasattr(self, 'ticker'):
            await self.ticker
        async with self.player_lock:
            self.playback_ended('shutdown')
        if self.prepared is not None:
            await self.io(self.prepared.close)
            self.prepared = None
        if hasattr(self, 'services'):
            if self.services._cart is not None:
                await self.services._cart.close()
            self.services.stop()
        self.loop.stop()


def media_allows(state, command):
    if command == 'stop':
        return bool(state)
    if command in ('next', 'previous'):
        return bool(state.get(command))
    return command in ('toggle', 'play', 'pause') and bool(state.get('track'))


# Engine sentences that carry values, as catalog templates and their values; others are looked up whole (§3.7).
ENGINE_TEMPLATES = (
    (re.compile(r'The destination drive uses (.+?), which (.+) cannot read; FAT32 works on every deck\.'),
     'The destination drive uses {0}, which {1} cannot read; FAT32 works on every deck.'),
    (re.compile(r'(\d+) (?:file sits|files sit) more than (\d+) folders below the drive root, where decks do not show them\.'),
     'Files more than {1} folders below the drive root, where decks do not show them: {0}'),
    (re.compile(r'Compatible (\w+) copy at ([\d.]+) kHz; original kept'), 'Compatible {0} copy at {1} kHz; original kept'),
)
REPLACE_SAFEGUARDS = (
    'Each new file is verified before its original is removed.',
    'Files that already play on every chosen deck stay as they are.',
    'Playing files, symbolic links and hard links are never replaced.',
    'An interrupted replacement is checked at the next start; no file is removed without proof.',
)


def engine_words(text):
    """An engine message as [template, *values] for the bridge to translate."""
    text = log_safe_text(text)
    for pattern, template in ENGINE_TEMPLATES:  # whole: a drive warning can name every deck
        if match := pattern.fullmatch(text):
            return [template, *match.groups()]
    return [text[:300]]


def line_text(line, tr=lambda text: text):
    """[template, *values] as text; a value that is itself a list is translated in turn, the others never."""
    template, *values = line
    text = tr(template)
    return text.format(*(line_text(v, tr) if isinstance(v, list) else v for v in values)) if values else text


def lines_field(name, label, lines, kind='log'):
    """A read-only field the bridge rebuilds in the window's language from ``lines``; ``value`` is the English."""
    return dict(field(name, label, '\n'.join(line_text(line) for line in lines), kind), lines=lines)


def export_counts(summary, mode, missing=None):
    """Copied, converted per output format, skipped and problems; with ``missing`` the result, else the plan."""
    done, replace = missing is not None, mode == 'replace'
    issues = len(summary['issues'])
    lines = [] if replace else [['Copied: {0}' if done else 'Copy unchanged: {0}', summary['copied']]]
    convert = (('Replaced with {0}: {1}' if done else 'Replace with {0}: {1}') if replace
               else 'Converted to {0}: {1}' if done else 'Convert to {0}: {1}')
    lines += ([[convert, fmt.upper(), count] for fmt, count in sorted(summary['formats'].items())]
              or [['Replaced: {0}' if replace else 'Converted: {0}', 0] if done else ['Replace: {0}' if replace else 'Convert: {0}', 0]])
    lines.append(['Skipped: {0}' if done else 'Skip: {0}', summary['skipped'] - issues])
    if issues:
        lines.append(['Failed: {0}' if done else 'Problems: {0}', issues])
    if done and len(missing) > issues:  # cut short: what Resume would still export
        lines.append(['Not started: {0}', len(missing) - issues])
    return lines


def issues_field(issues):
    """Each problem file with its reason; a long list scrolls in its own box."""
    lines = [['{0}: {1}', log_safe_text(Path(issue['source']).name), engine_words(issue['error'])] for issue in issues]
    return lines_field('issues', 'Problems', lines, 'note' if len(lines) <= 5 else 'log')


def deck_lines(plan):
    """The format converted files get, then the chosen decks by whether they play every file."""
    profile, rate = plan.profile, f'{plan.profile.rate / 1000:g}'
    lines = [['Converted files: {0}', ['{0}, 320 kb/s CBR, up to {1} kHz', 'MP3', rate] if profile.format == 'mp3'
              else ['{0}, up to {1}-bit / {2} kHz', profile.format.upper(), profile.bits, rate]]]
    decks = defaultdict(list)
    for deck, state in plan.compatibility().items():
        decks[state].append(deck)
    lines += [[template, ', '.join(decks[state])] for state, template in
              (('compatible', 'Plays on: {0}'), ('unverified', 'Not verified on: {0}'), ('incompatible', 'Does not play on: {0}'))
              if decks[state]]
    return lines


def operation_line(plan, item):
    """One file of the plan: what happens to it and where it goes, below the export folder for a copy."""
    source, target = log_safe_text(item.source), item.destination
    if plan.mode == 'copy':
        with suppress(ValueError):
            target = str(Path(target).relative_to(plan.folder))
    target = log_safe_text(target)
    if item.action == 'exception':
        return ['Problem: {0} ({1})', source, engine_words(item.reason)]
    if item.action == 'copy':
        return ['Keep as is: {0}', source] if plan.mode == 'replace' else ['Copy: {0} → {1}', source, target]
    if item.reason:
        return ['Convert to {2}: {0} → {1} ({3})', source, target, (item.output_format or plan.profile.format).upper(), engine_words(item.reason)]
    return ['Convert to {2}: {0} → {1}', source, target, (item.output_format or plan.profile.format).upper()]


def export_notice(report):
    """The event for a finished export; a partial one names its first failure."""
    args = [[report['status']], len(report.get('missing', []))]  # the status in the window's language
    failed = [result for result in report.get('results', []) if result.get('status') == 'failed']
    if not failed:
        return 'message', {'text': 'Export: {0}; missing files: {1}', 'args': args}
    first = failed[0]
    reason = engine_words(first.get('error', ''))
    if len(failed) > 1:
        reason = ['{0} (+{1})', reason, len(failed) - 1]
    args += [log_safe_text(Path(first['source']).name), reason]
    return ('error' if report['status'] == 'partial' else 'message'), {'text': 'Export: {0}; missing files: {1}; {2}: {3}', 'args': args}


def result_status(result):
    """A cart result's status as the results log shows it: in a store's cart apart from to a playlist."""
    return line_text(cart_status(result))


def cart_status(result):
    """result_status as [template, *values] for the bridge to translate; an unknown status stays as it is."""
    if result.status in ('added', 'already_in_cart'):
        return ['in {0} cart' if result.status == 'added' else 'already in {0} cart', (result.store or 'store').capitalize()]
    return [CART_STATUSES[result.status]] if result.status in CART_STATUSES else ['{0}', result.status]


CART_STATUSES = {'playlist_ready': 'to playlist', 'skipped': 'skipped', 'failed': 'failed', 'manual': 'manual'}
# The cart's identity, price, continuity and hold stops (services/purchases.py, services/acquire.py,
# stores/bandcamp.py), in the person's language. Nothing was sent, except after Add, which is never sent again
# by itself. Any other reason is a store's or a page's own text and is shown as it is.
_LISTED_PRICE = 'Product identity or listed price changed after the product check. Nothing was added'
CART_REASONS = {
    'Store cart changed before Add': 'Store cart changed before Add. Nothing was added',
    'Store cart changed after preflight': 'Store cart changed after the product check. Nothing was added',
    'Store cart changed after Add': 'Store cart changed after Add. '
                                    'The track may be in the cart. Check the cart in the store. It is not added again automatically',
    'Store product ID or identity changed before Add': 'Store product ID or identity changed before Add',
    'Store price or currency changed before Add': 'Store price or currency changed before Add',
    'product identity or price changed after preflight':
        'Product identity or price changed after the product check. Nothing was added',
    'product identity or price changed after cart inspection':
        'Product identity or price changed after the cart check. Nothing was added',
    'bandcamp product identity or listed price changed after preflight': _LISTED_PRICE,
    'beatport product identity or listed price changed after preflight': _LISTED_PRICE,
    'cart state is uncertain after Add': 'Cart state is uncertain after Add. '
                                         'The track may be in the cart. Check the cart in the store. It is not added again automatically',
    'Previous attempt is held for review': 'Previous attempt is held for review',
    'Previous gate attempt is held for review': 'Previous gate attempt is held for review',
    'Previous cart or gate attempt is held for review': 'Previous cart or gate attempt is held for review',
}


def cart_reason(reason):
    return [CART_REASONS[reason]] if reason in CART_REASONS else reason


# Why a gate waits for a person, as gates/browser.py says it word for word, in the person's language.
# Captured values (a host, a site, a step) are never looked up and carry no credential. Any other text is
# shown as it came, without credentials.
GATE_REASONS = frozenset({
    'the gate wants a CAPTCHA solved', 'the gate wants a provider login (Connect)',
    'the gate wants an email address and the profile has none', 'the gate wants a name and the profile has none',
    'Droploud wants the track reposted on SoundCloud by hand', "the gate's download button is not where it was",
    'the gate did not reach its download button', 'the gate did not reach its download', "the gate's link did not open",
    "the gate's step is not one this program knows", "the gate's next step is not one this program knows",
    'the gate page has no step controls this program knows', 'Hypeddit returned to its poll instead of the gate',
    "the gate's step did not clear", "the gate's next step did not clear", 'the next step did not clear',
    'The browser did not confirm the gate step', 'the hidden browser could not open the gate',
    'the browser is asking where to save the download', 'the browser flagged the download as unsafe',
})
# The gate's own step comes before any step, which would also match it.
GATE_TEMPLATES = (
    (re.compile(r"(?P<where>\S+|the provider) wants you to sign in or to allow (\w+); turn on SoundCloud approval in the "
                r"dj-digger browser extension's panel or options to let it allow \2 for you"),
     "{0} wants you to sign in or to allow {1}. Turn on SoundCloud approval in the dj-digger browser extension's "
     "panel or options so it can allow {1} for you"),
    (re.compile(r'(?P<where>\S+|the provider) wants you to sign in or to allow (\w+)'), '{0} wants you to sign in or to allow {1}'),
    (re.compile(r'(\w+) did not confirm SoundCloud after its consent was approved or may have been'),
     '{0} did not confirm SoundCloud after its consent was approved or may have been'),
    (re.compile(r"the gate's (\w+) step is not one this program knows"), "the gate's {0} step is not one this program knows"),
    (re.compile(r"the gate's (.+) step did not clear"), "the gate's {0} step did not clear"),
    (re.compile(r'the (.+) step did not clear'), 'the {0} step did not clear'),
)


def gate_reason(reason):
    """A gate's reason as [template, *values] for the bridge to translate, or the text as it came."""
    if reason in GATE_REASONS:
        return [reason]
    for pattern, template in GATE_TEMPLATES:
        if match := pattern.fullmatch(reason):
            values = [log_safe_text(value) for value in match.groups()]  # a step title is the page's own text
            if match.groupdict().get('where') == 'the provider':  # the driver's word for a page without a host
                values[0] = [values[0]]
            return [template, *values]
    return log_safe_text(reason)


# The combined run's report line for each disposition (services/acquire.py).
ACQUIRE_REASONS = {
    'owned': 'already owned', 'skip': 'marked Skip', 'neither': 'no download and no Bandcamp or Beatport link',
    'downloaded': 'downloaded', 'gate_not_started': 'download not started; Resume runs it',
    'gone': 'the gate is gone; nothing was added to a cart', 'no_download': 'no download offered',
    'store_ready': 'not added to a cart', 'store_not_started': 'cart step not started; Resume runs it',
    'cart_uncertain': 'Add to cart sent but not confirmed; check the cart, it is never sent again',
}


# The report's sections, in order; every row is in exactly one (acquire_section).
ACQUIRE_SECTIONS = (
    ('done', 'Done'), ('skipped', 'Skipped'), ('download_failed', 'Not downloaded'),
    ('cart_failed', 'Not added to a cart'), ('held', 'Held for review, nothing sent'),
    ('unknown', 'Outcome unknown: check the gate or cart yourself'),
)
# What one click on Open failed pages in the browser did; site_access, missing, unknown_cmd and no_window opened nothing.
HANDOFF_NOTES = {
    'grouped': 'Pages opened in your browser: {0}, in one new tab group.',
    'ungrouped': 'Pages opened in your browser: {0}, as separate tabs; this browser did not group them.',
    'partial': 'Pages opened in your browser: {0} of {1}. The browser stopped before the rest; they stay here.',
    'missing': 'Pages opened: none of {0}. The browser extension is not connected; connect it, then try again.',
    'site_access': 'Pages opened: none of {0}. The browser extension is connected, but the browser withholds its site '
                   'access; review that in the browser\'s extension settings, then try again.',
    'unknown_cmd': 'Pages opened: none of {0}. The browser extension is too old for this; update it, then try again.',
    'no_window': 'Pages opened: none of {0}. Bring a normal, non-private browser window to the front, then try again.',
    'unconfirmed': 'Pages opened: unknown, of {0}. The browser did not confirm; check it yourself. '
                   'These pages are not offered again.',
    'refused': 'Pages opened: none of {0}. They did not pass the safety check and are not offered again.',
}


def acquire_section(disposition, failure=None):
    """The report section of one combined-run row; a row without proof of its outcome is unknown."""
    kind, event = disposition.kind, disposition.download
    if acquire_held(disposition):
        return 'held'
    if disposition.unproven:
        return 'unknown'
    if kind in {'downloaded', 'in_cart'}:
        return 'done'
    if kind in {'owned', 'skip', 'neither'}:
        return 'skipped'
    if kind in {'store_ready', 'store_not_started', 'store_report', 'duplicate'}:
        return 'cart_failed'
    if kind in {'gone', 'no_download', 'gate_not_started'} or kind == 'gate_report' and (
            event.kind in {'failed', 'cancelled'} if event else bool(failure)):
        return 'download_failed'
    return 'unknown'


def acquire_held(disposition):
    """Nothing was sent because a durable hold, or a hold store that cannot be trusted, fenced the row."""
    cart, event = disposition.cart, disposition.download
    # The run itself writes a blocked gate row; every workflow event carries its operation ID.
    return bool(cart and cart.code in {'pending_review', 'ledger_full'}) or bool(
        disposition.kind == 'gate_report' and event and not event.operation_id)


def acquire_reason(disposition, failure=None):
    """Plain words for one combined-run row, from its gate or cart evidence, as [template, *values] for the
    bridge to translate; gate and store texts stay values, never templates."""
    if acquire_held(disposition):
        return ['held, nothing sent: {0}', cart_reason(disposition.cart.reason if disposition.cart else disposition.download.message)]
    if disposition.unproven:
        # The gate's own error may say gone or changed, or carry transport detail; neither is proven here.
        event = disposition.download
        word = ('cancelled' if event.kind == 'cancelled' else 'not confirmed') if event else 'not finished'
        return ['{0}; the gate may have been used. Check it there; this action does not send it again', [word]]
    if (cart := disposition.cart) and disposition.kind in {'in_cart', 'store_report', 'duplicate'}:
        status = ['not added:'] if cart.status == 'skipped' else cart_status(cart)
        return ['{0} {1}', status, cart_reason(cart.reason)] if cart.reason else ['{0}', status]
    if disposition.kind == 'gate_report':
        event = disposition.download
        if event and event.kind == 'cancelled':
            return ['cancelled']
        group, message = (event.group, event.message) if event else failure or ('', '')
        return ['{0}', failure_reason(group, message)[0]] if group or message else ['not finished; the gate may have been used']
    return [ACQUIRE_REASONS[disposition.kind]] if disposition.kind in ACQUIRE_REASONS else ['{0}', disposition.kind]


def field(name, label, value='', kind='text', options=(), hint=''):
    """A form row. ``hint`` is a line of plain-language help shown under it. Kinds besides inputs:
    ``note`` / ``path`` / ``copy`` read-only text (the last two with a Copy button), ``section`` a
    header (``collapsed=True`` folds the rows up to the next one), ``buttons`` one footer button
    per option that answers with its value (the dialog then has no OK button)."""
    return dict(name=name, label=label, value=value, kind=kind, options=[list(o) for o in options], hint=hint)


def playlist_sync_field(mode):
    options = list(PLAYLIST_SYNC_MODES.items())
    if not mode:
        options.insert(0, ('', 'Choose on first addition'))
    return field('playlist_sync', 'SoundCloud playlist sync', mode, 'choice', options,
                 hint='Whether tracks you add here to a playlist of yours also go into it on SoundCloud.')


def soundcloud_set_source(source):
    """A SoundCloud playlist link: plain, or the owner's private share link of it (``/s-<token>``)."""
    plain, _, token = source.rpartition('/s-')
    return (import_target(source) == ('set', source)
            or bool(plain) and import_target(plain) == ('set', plain) and bool(re.fullmatch(r'[\w-]+', token, re.ASCII)))


def _has_soundcloud_id(track):
    return track.provider == "soundcloud" and not track.local_id and type(track.id) is int and track.id > 0


def soundcloud_playlist_track(track):
    return _has_soundcloud_id(track) and bool(soundcloud_track_url(track.permalink_url))


MARKED = {GOT: 'Marked as Owned: {0} · {1} undoes it', SKIP: 'Marked as Skipped: {0} · {1} undoes it',
          NEW: 'Status reset: {0} · {1} undoes it'}
# The saved level stays a logging name; people read what it records.
LOG_LEVEL_LABELS = {'CRITICAL': 'Critical errors only', 'ERROR': 'Errors only', 'WARNING': 'Warnings and errors',
                    'INFO': 'Normal', 'DEBUG': 'Detailed (for bug reports)'}
DISPLAY_KINDS = frozenset({'note', 'path', 'copy', 'section', 'connections'})


def section(name, label, hint='', collapsed=False):
    return dict(field(name, label, kind='section', hint=hint), collapsed=collapsed)


def profile_answer(answer):
    """Form validation: the profile link, normalised (ValueError says what to paste)."""
    from ..services.profile_import import profile_url
    return dict(answer, url=profile_url(answer.get('url')), private=bool(answer.get('private')))


# Why a download failed, in plain words, by the service's failure group; True when only a person can fix it.
FAILURE_REASONS = {
    'auth': ('needs you to sign in on the gate site', True),
    'captcha': ('needs a CAPTCHA solved', True),
    'consent': ('wants a follow, like or comment (switched off in Settings)', True),
    'manual': ('needs a step only you can do', True),
    'rejected': ('the gate refused the download', True),
    'protocol': ('the gate is gone or has changed', True),
    'login': ('needs a SoundCloud sign-in', True),
    'profile': ('needs your name and email (Settings)', True),
    'browser': ('the browser was closed or the extension restarted', False),
    'navigation': ('the browser could not open the gate page', False),
    'download': ('the download failed', False),
    'left': ('not started; run it again', False),
}


def failure_reason(group, message):
    """(text, needs a person) for one failed row: the plain phrase, then in brackets the one part of the
    original message (``error (after: earlier reason)``) that does not just repeat the phrase."""
    main, _, after = message.partition(' (after: ')
    lowered = main.lower()  # what failed, not what came before it
    if 'no longer exists' in lowered:
        phrase, human = 'the gate is gone', True
    elif 'site access' in lowered:
        phrase, human = 'the extension has no site access', False
    elif 'update the dj-digger browser extension' in lowered:
        phrase, human = 'the browser extension is out of date', False
    elif 'timed out' in lowered or 'timeout' in lowered:
        phrase, human = 'timed out', False
    else:
        phrase, human = FAILURE_REASONS.get(group, ('', False))
    words = set(re.findall(r'\w+', phrase.lower()))
    after = after.removesuffix(')')
    parts = [log_safe_text(part).strip()[:200] for part in (main, after and 'after: ' + after)]
    detail = next((part for part in parts if not set(re.findall(r'\w+', part.lower())) <= words), '')
    text = phrase + (f' ({detail})' if detail else '') if phrase else detail or 'failed'
    return text, human


def profile_summary(report, error=''):
    """The rows of the import result: counts, then each playlist that did not come in and why."""
    reasons = {'locally_changed': 'deleted or changed here during the import; left as it is',
               'incomplete': 'SoundCloud sent it incomplete; the previous copy was kept'}
    imported = sum(item['status'] == 'imported' for item in report)
    skipped = [item for item in report if item['status'] in ('skipped', 'locally_changed')]
    failed = [item for item in report if item['status'] not in ('imported', 'skipped', 'locally_changed')]
    rows = [dict(field('summary', '', 'Imported {0} / {1} playlists', 'note'), args=[imported, len(report)]),
            dict(field('counts', '', 'Skipped: {0}. Failed: {1}.', 'note'), args=[len(skipped), len(failed)])]
    if error:
        rows.append(dict(field('stopped', '', 'The import stopped: {0}', 'note'), args=[log_safe_text(error)]))
    lines = [f"{item.get('title', item.get('id'))}: {verdict}, "
             f"{reasons.get(item['status']) or log_safe_text(item.get('message') or item['status'])}"
             for verdict, items in (('skipped', skipped), ('failed', failed)) for item in items]
    if lines:
        rows.append(field('details', 'Not imported', '\n'.join(lines), 'log'))
    return rows


def import_target(url):
    """Classify an untrusted link from the extension and return its canonical URL."""
    from urllib.parse import urlsplit

    from ..services.profile_import import PROFILE_NAME, profile_url
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != 'https' or parts.netloc not in IMPORT_HOSTS or len(url) > 512:
        return None
    path = parts.path.removeprefix('/').removesuffix('/')
    if system := SYSTEM_SET.fullmatch(path):
        return 'system-set', f'https://soundcloud.com/discover/sets/{system[1]}::{system[2]}'
    names = path.split('/')
    if names[0].lower() in SOUNDCLOUD_PAGES or not all(PROFILE_NAME.fullmatch(name) for name in names):
        return None
    if len(names) == 3 and names[1] == 'sets':
        link = 'https://soundcloud.com/' + '/'.join(names)
        soundcloud_link('target')({'target': link})  # what Add playlist accepts
        return 'set', link
    if len(names) == 1 or (len(names) == 2 and names[1] in PROFILE_TABS):
        return 'profile', profile_url(url)
    if len(names) == 2 and names[1] not in NOT_TRACKS:
        link = 'https://soundcloud.com/' + '/'.join(names)
        soundcloud_link('target')({'target': link})
        return 'track', link
    return None


def soundcloud_link(name):
    def validate(answer):
        value = str(answer.get(name, '')).strip()
        if not value:
            raise ValueError('This field is required')
        if not is_soundcloud_url(value):
            raise ValueError('Paste a link from soundcloud.com')
        return answer
    return validate


def playlist_link(name):
    """A SoundCloud link, or a YouTube, YouTube Music, Spotify or TIDAL one for provider_link to route."""
    def validate(answer):
        value = str(answer.get(name, '')).strip()
        if not value:
            raise ValueError('This field is required')
        if not is_soundcloud_url(value) and not provider_host(value):
            raise ValueError('Paste a playlist link from SoundCloud, YouTube, YouTube Music, Spotify or TIDAL')
        return answer
    return validate


class FieldError(ValueError):
    """A validation message that names the form field to correct."""
    def __init__(self, message, field):
        super().__init__(message)
        self.field = field


ANALYSIS_RANGE_HINT = ('Estimated tempos outside this range are shown doubled or halved to fit it. '
                       'BPM from file tags or set by hand stays as it is.')
KEY_NOTATIONS = [['camelot', 'Camelot (8A)'], ['classic', 'Classic (Am)']]


def bpm_range_fields(config):
    return [field('analysis_bpm_min', 'Lowest BPM', f'{config.analysis_bpm_min:g}', 'number'),
            field('analysis_bpm_max', 'Highest BPM', f'{config.analysis_bpm_max:g}', 'number')]


def bpm_bounds(answer):
    """The typed tempo range as floats, or a FieldError naming the bound to correct."""
    import math

    from ..config import valid_bpm_range
    bounds = []
    for name in ('analysis_bpm_min', 'analysis_bpm_max'):
        try:
            value = float(str(answer.get(name, '')).strip())
        except ValueError:
            value = math.nan
        if not (math.isfinite(value) and value > 0):
            raise FieldError('Enter a BPM above 0', name)
        bounds.append(value)
    if not valid_bpm_range(*bounds):
        raise FieldError('The highest BPM must be above the lowest', 'analysis_bpm_max')
    return bounds


def required(name):
    def validate(answer):
        if not str(answer.get(name, '')).strip():
            raise ValueError('This field is required')
        return answer
    return validate


# The file picker's choices for link summaries; load_summary tells the two apart by the extension.
SUMMARY_FILTERS = [['Link summaries', '*.json *.csv *.JSON *.CSV'], ['JSON', '*.json *.JSON'], ['CSV', '*.csv *.CSV']]


def summary_path(answer):
    """The export path, given the chosen format's extension when it has none; a different one is refused,
    because the summary would not open again as what it is."""
    required('path')(answer)
    path = Path(answer['path'].strip()).expanduser()
    suffix = '.' + answer.get('format', 'json')
    if not path.suffix:
        path = path.with_name(path.name + suffix)
    elif path.suffix.lower() != suffix:
        raise FieldError('A CSV summary needs a file name ending in .csv' if suffix == '.csv'
                         else 'A JSON summary needs a file name ending in .json', 'path')
    return dict(answer, path=path)


def summary_error(exc):
    """A summary that could not be read, as a catalog sentence and its line; never its path or contents."""
    from ..services.playlist_csv import PlaylistCsvError
    cause, text = exc.__cause__, str(exc)
    if isinstance(exc, PlaylistCsvError):
        line = exc.line
        text = {'size': 'The summary file is larger than 8 MiB.',
                'encoding': 'The summary file is not UTF-8 text.'}.get(exc.code, 'The summary file could not be read.')
    elif isinstance(exc, FileNotFoundError):
        line, text = 0, 'The summary file is no longer there.'
    elif isinstance(exc, OSError):
        line, text = 0, 'The summary file could not be read.'
    elif isinstance(exc, UnicodeDecodeError):
        line, text = 0, 'The summary file is not UTF-8 text.'
    elif isinstance(cause, json.JSONDecodeError):
        line, text = cause.lineno, 'This JSON summary is damaged.'
    elif match := re.fullmatch(r'Invalid summary CSV record ending on line (\d+)', text):
        line, text = int(match[1]), 'This row of the summary is not a valid track link.'
    elif text == 'Invalid summary CSV header':
        line, text = 1, ('This CSV file is not a DJ Digger link summary. Import playlist exports from Spotify, '
                         'TIDAL or YouTube with Import playlist from CSV file.')
    elif 'YAML' in text:
        line, text = 0, 'Summaries saved as YAML are no longer read. Export the links again as JSON or CSV.'
    else:
        line, text = 0, 'This file is not a DJ Digger link summary, or one of its links is not allowed.'
    # The sentence is translated in its own right inside the line template.
    return dict(text='Line {0}: {1}', args=[line, [text]]) if line else dict(text=text)
