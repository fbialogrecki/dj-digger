"""Small value-only boundary between the QML engine and backend thread."""
import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import (
    Property,
    QAbstractNativeEventFilter,
    QEvent,
    QLibraryInfo,
    QLocale,
    QMimeData,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QStandardPaths,
    Qt,
    QTimer,
    QTranslator,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QDesktopServices, QDrag, QGuiApplication, QKeySequence

from .. import __version__
from ..media import FORMATS
from ..paths import config_dir
from ..private_json import write_private_json
from ..volumes import absolute, within
from . import PRESENTATION, load_presentation
from .backend import Backend, line_text, media_allows
from .directories import DirectoryModel, MusicFolders, VolumeDirectoryModel
from .model import StoreResults, TrackModel

# Catalogs in translations/; English is the source language and needs none.
LANGUAGES = ('de', 'es', 'fr', 'it', 'pl', 'ru')
MEDIA_HANDOVER_SECONDS = 0.2
# The status bar's signature.
PROFILE_URL = 'https://www.instagram.com/peregrin.bonheur/'
# The worker's operationProgress, bounded before QML sees it (§3.8): counters fit a JavaScript number exactly.
SAFE_COUNT = 2**53 - 1
OPERATION_UNITS = ('tracks', 'files', 'bytes', 'playlists', 'items', 'links', 'gates')
MACHINE_KEY = re.compile(r'[a-z0-9_]+')
# Marks a drag that began in this window, so its own drop zones leave it alone; Main.qml's trackDragKey.
TRACK_DRAG = 'application/x-dj-digger-tracks'
# Brand names are never translated (§3.8).
PROVIDER_NAMES = {'spotify': 'Spotify', 'tidal': 'TIDAL', 'youtube': 'YouTube', 'youtube_music': 'YouTube Music'}
YOUTUBE_PLAYLIST = 'https://www.youtube.com/playlist?list='
# The pages a YouTube connection must point to before sign-in; with CSV_TOOLS the only addresses openPolicy opens.
YOUTUBE_POLICIES = {'terms': 'https://www.youtube.com/t/terms',
                    'privacy': 'https://policies.google.com/privacy',
                    'security': 'https://security.google.com/settings/security/permissions'}
# The developer's privacy contact, the same as PRIVACY.md's Contact section.
PRIVACY_CONTACT = 'fbialogrecki@gmail.com'
# Store search results: the ones to act on first, then what was found, then what was not.
STORE_ORDER = ('choose', 'blocked', 'unverified', 'certain', 'manual', 'none', 'rejected')
STORE_NAMES = {'beatport': 'Beatport', 'bandcamp': 'Bandcamp'}
# Store covers: requests in flight to the worker, and thumbnails kept for the shown results.
STORE_COVERS_IN_FLIGHT = 3
STORE_COVERS_KEPT = 120

# The worker events after which every view-wide binding (notify=changed) is read again.
REFRESH = {'view', 'sidebar', 'folder', 'queueUnavailable', 'busy', 'error', 'message', 'question', 'dismiss',
           'providerImport', 'youtubeState', 'ready', 'closed'}


def operation_snapshot(values):
    """Keep only the contract's fields, typed: a malformed frame reads as idle, never as a crash or a wrong count."""
    def count(value):
        return min(max(value, 0), SAFE_COUNT) if type(value) is int else 0
    def text(name):
        return values.get(name) if isinstance(values.get(name), str) else ''
    state = values.get('state') if values.get('state') in ('running', 'cancelling', 'finished') else 'idle'
    ident = text('id') if re.fullmatch(r'[0-9a-f]{32}', text('id')) else ''
    return dict(id=ident, name=text('name'), stage=text('stage'), done=count(values.get('done')),
                total=count(values.get('total')), unit=values.get('unit') if values.get('unit') in OPERATION_UNITS else '',
                state=state, busy=state in ('running', 'cancelling'),
                cancellable=values.get('cancellable') is True and state == 'running')


class WindowsVolumeEvents(QAbstractNativeEventFilter):
    def __init__(self, changed):
        super().__init__()
        self.changed = changed

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in {b'windows_generic_MSG', b'windows_dispatcher_MSG'}:
            from ctypes.wintypes import MSG

            if MSG.from_address(int(message)).message == 0x0219:  # WM_DEVICECHANGE
                self.changed()
        return False, 0


def reveal_in_file_manager(path):
    """Open the file's folder, with the file selected where the platform offers that in one call."""
    path = os.path.abspath(path)
    if sys.platform == 'darwin':
        subprocess.Popen(['open', '-R', path])
    elif sys.platform == 'win32':
        subprocess.Popen(['explorer', '/select,', path])
    else:
        # ponytail: Linux opens the folder only; selecting the file needs the FileManager1 D-Bus call.
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))


# A fallback opens one browser tab per ticked track: only this few start ticked.
UNSHARE_PRETICK_PAGES = 5
# A confirmation accepted sooner than this after the window drew it, or after a key that activates was released or
# repeated, is a stray click or key of the step before. X11 can report a held key's repeat as a fresh press.
UNSHARE_SETTLE_SECONDS = 0.5
UNSHARE_KEYS = (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space, Qt.Key_Select)


def repost_name(item):
    """Artist – title of a repost row as plain text, else its public link."""
    return ' – '.join(part for part in (item.get('artist'), item.get('title')) if part) or item.get('url') or item['id']


def field(name, kind, label, value='', options=(), hint='', **extra):
    """One field of a question's dialog."""
    return dict(extra, name=name, kind=kind, label=label, value=value, options=list(options), hint=hint)


def _current_kicks(audio, kicks):
    return (audio.get('key') == kicks.get('key') and audio.get('playbackId') == kicks.get('playbackId')
            and audio.get('seeks') == kicks.get('seeks'))


class Bridge(QObject):
    event = Signal(str, object)
    changed = Signal()
    audioChanged = Signal()
    playLoadingChanged = Signal()
    media_changed = Signal()
    playingChanged = Signal()
    playlistsChanged = Signal()
    waveformChanged = Signal()
    artworkChanged = Signal()
    nowPlayingChanged = Signal()
    kicksChanged = Signal()
    mutedChanged = Signal()
    importChanged = Signal()
    operationChanged = Signal()
    rootsChanged = Signal()
    directoryRoutesChanged = Signal()
    directoryBranchLoaded = Signal(str, str)
    accountChanged = Signal()
    updateVersionChanged = Signal()
    presentationChanged = Signal('QVariantMap')
    # Tells the window that gui.json has been read, so it can ask again.
    settingsLoaded = Signal()
    question = Signal('QVariantMap')
    dismiss = Signal(str)
    notice = Signal(str, str)
    # A notice with one button: text, what the button does ('undo' or 'check_files') and the token it needs.
    actionNotice = Signal(str, str, str)
    # A queue step moved the selection: the visible rows of the finished and the new occurrence.
    queueFollowed = Signal(int, int)
    # 'file' or 'folder' with the folder to start in: the window opens that picker; '' closes an open one.
    ownedPick = Signal(str, str)
    # The store search offer, results and report changed; one candidate's cover (a data URL, '' for none) arrived.
    storeChanged = Signal()
    # The dragged tracks have files: the window hands its own drag over to the system (dragOut).
    filesReady = Signal()
    fileSuggestionsChanged = Signal()
    storeCover = Signal(str, int, str)
    # Saved store results to review arrived: the window opens the review.
    storeReview = Signal()
    # The profile panel's playlists changed, it opened (a new id) or closed (empty).
    profileChanged = Signal()
    # A "Download / add to cart" run ended: the window opens its report.
    acquireReported = Signal()
    acquireReportChanged = Signal()
    closed = Signal()

    def __init__(self, engine, *, backend_factory=Backend, home_path=None, watch_native=False, settings=None):
        super().__init__()
        self.engine = engine
        self.table = TrackModel(self)
        self._view = dict(title='', generation=0)
        self._sidebar = []
        self._pinned = []
        self._hidden = []
        self._bound = {}
        self._legacy = {}
        self._devices = []
        self._volume_models = {}
        self._native_root_visibility = {}
        self._native_root_indexes = {}
        self._root_tokens = {}
        self._all_tokens = set()
        self._mounts_pending = watch_native
        self._native_filter = None
        self._watch_native = watch_native
        self._level = 'info'
        self._default_roots = [
            str(Path(home_path) / name) if home_path is not None else
            QStandardPaths.writableLocation(location)
            for name, location in (('Downloads', QStandardPaths.DownloadLocation),
                                   ('Music', QStandardPaths.MusicLocation))
        ]
        self._directories = DirectoryModel(self)
        # The sidebar tree shows only folders with music in them or below them.
        self._folders = MusicFolders(self._directories, self)
        self._roots = []
        self._refresh_roots()
        self._folder = dict(path='', offset=0, total=0, directories=[])
        self._audio = {}
        self.media = {}
        self.media_closing = False
        self._media_inputs = {}
        self._loading_track_key = ''
        # The table's selection serial when the current load began; a queue step follows only an untouched selection.
        self._loading_selection = -1
        # Counts in notices are grouped like the window's own, for the chosen language.
        self._locale = QLocale()
        self._waveform = []
        self._waveform_key = ''
        self._muted = False
        self._artwork = {}
        self._now_playing = {}
        self._kicks = {}
        self._import = {}
        self._profile, self._profile_shown = {}, None
        self._operation = operation_snapshot({})
        self._account = {}
        self._update_version = ''
        self._busy = False
        self._message = ''
        self._busy_message = ''
        # The folder of the last finished copy export: the only one exportFolder may open.
        self._export_folder = ''
        self._ready = False
        self._volume = .8
        # Shutdown writes this to gui.json. It stays None until the stored values reached the window.
        self._settings = None
        self._settings_shown = False
        self._translator = QTranslator(self)
        self._qt_translator = QTranslator(self)
        self._close_timer = None
        # Owned-file prompts answered here, not by the backend: question id -> what was asked about.
        self._owned = {}
        # The selection a file or folder picker is open for, captured when it opened.
        self._pick = None
        # The selection a folder search was sent for, until its proposal arrives.
        self._scan = None
        # A sent file action awaiting the row patch that confirms it: (action, generation, keys).
        self._expect = None
        # Import prompts asked here: question id -> what accepting it does with the dialog's values.
        self._prompts = {}
        # Open csvRecovery questions: the backend's id -> its options, never shown by their source.
        self._recovery = {}
        # Open repost reviews: the backend's id -> its account and offered IDs; the dialog only says which were ticked.
        self._unshare = {}
        self._youtube = False
        # The YouTube playlist (provider, canonical source, open view's source) waiting on the question asked for it;
        # True appended once that very question was agreed to. Only an agreed one imports when the connection
        # comes. Any other import result, cancellation, closed question, view or new request drops it either way.
        self._after_connect = None
        # The list open when the YouTube session ended and the generation of the blank view the worker shows next,
        # before it reloads that list; it stands for the list only while that very blank view is open.
        self._session_list = ('', -1)
        # The open question offering a track's page at its service, so a held play key cannot stack another.
        self._offer = None
        # The last run's report as the worker sent it; its property says it in the current language.
        self._acquired = {}
        # Store search (§3.8): the open offer, the results' list and report, the last request, covers.
        self._store_results = StoreResults(self)
        self._store_offer = {}
        self._store_report = {}
        self._store_asked = ''
        # The offer or Resume token just sent, given back if the worker refuses it as busy.
        self._store_sent = None
        self._store_covers = {}
        self._store_waiting = []
        self._store_flight = set()
        self._file_suggestions = 0
        self._drag_ticket, self._drag_paths = 0, []
        self.event.connect(self.receive)
        self._stored_settings = settings or load_presentation()
        self._stored_settings.add_done_callback(self._settings_read)
        self.backend = backend_factory(self.event.emit)
        self.backend.submit('start')
        if watch_native:
            app = QGuiApplication.instance()
            app.applicationStateChanged.connect(self._application_state)
            if sys.platform == 'win32':
                self._native_filter = WindowsVolumeEvents(self.refreshVolumes)
                app.installNativeEventFilter(self._native_filter)

    version = Property(str, lambda self: __version__, constant=True)
    updateVersion = Property(str, lambda self: self._update_version, notify=updateVersionChanged)
    model = Property(QObject, lambda self: self.table, constant=True)
    view = Property('QVariantMap', lambda self: self._view, notify=changed)
    playlists = Property('QVariantList', lambda self: self._sidebar, notify=playlistsChanged)
    pinnedFolders = Property('QVariantList', lambda self: self._pinned, notify=playlistsChanged)
    hiddenFolders = Property('QVariantList', lambda self: self._hidden, notify=playlistsChanged)
    level = Property(str, lambda self: self._level, notify=changed)
    directoryModel = Property(QObject, lambda self: self._folders, constant=True)
    directoryRoots = Property('QVariantList', lambda self: self._roots, notify=rootsChanged)
    folder = Property('QVariantMap', lambda self: self._folder, notify=changed)
    # Ten position ticks a second must not re-evaluate every view binding, nor carry the waveform.
    audio = Property('QVariantMap', lambda self: self._audio, notify=audioChanged)
    loadingTrackKey = Property(str, lambda self: self._loading_track_key, notify=playLoadingChanged)
    # The loaded track and whether it plays change rarely; table cells bind to these, not to every tick.
    audioKey = Property(str, lambda self: self._audio.get('key', ''), notify=playingChanged)
    playing = Property(bool, lambda self: bool(self._audio.get('playing')), notify=playingChanged)
    waveform = Property('QVariantList', lambda self: self._waveform, notify=waveformChanged)
    waveformKey = Property(str, lambda self: self._waveform_key, notify=waveformChanged)
    # The loaded track's record label as a PNG data URL, '' while loading or without a picture.
    artwork = Property(str, lambda self: self._artwork.get('image', ''), notify=artworkChanged)
    # The same picture as a plain square, for View → Vinyl artwork turned off.
    artworkSquare = Property(str, lambda self: self._artwork.get('square', ''), notify=artworkChanged)
    # Artist, name, BPM and key of the loaded track; empty once another track loads.
    nowPlaying = Property('QVariantMap', lambda self: self._now_playing, notify=nowPlayingChanged)
    # Kick levels (0-1) around the playing position, including audio decoded but
    # not yet heard: the track time of the first, seconds between them, and the
    # levels. A seek or new playback invalidates the previous packet.
    kicks = Property('QVariantMap', lambda self: self._kicks, notify=kicksChanged)
    # Stage, done and total of a playlist import while it runs; empty otherwise.
    importProgress = Property('QVariantMap', lambda self: self._import, notify=importChanged)
    # The visible operation (a main job before the background scan): id, state, done/total/unit and its words in `text`.
    operation = Property('QVariantMap', lambda self: dict(self._operation, text=self.job_text(self._operation['stage'])
                                                          or self.job_text(self._operation['name'])), notify=operationChanged)
    # signedIn, the saved SoundCloud name and the connected browser ('' when none), for the Settings menu.
    account = Property('QVariantMap', lambda self: self._account, notify=accountChanged)
    busy = Property(bool, lambda self: self._busy, notify=changed)
    # A YouTube session for this run (§10.5); titles and channels exist only while it is true.
    youtubeConnected = Property(bool, lambda self: self._youtube, notify=changed)
    # A complete import's offer to search the stores: count, or empty.
    storeOffer = Property('QVariantMap', lambda self: self._store_offer, notify=storeChanged)
    # The last store search or review: code, review, resume, counts per status; empty once dismissed.
    profile = Property('QVariantMap', lambda self: self._profile, notify=profileChanged)
    storeReport = Property('QVariantMap', lambda self: self._store_report, notify=storeChanged)
    # Files that may be a track's, waiting for a tick (Library → Check found files).
    fileSuggestions = Property(int, lambda self: self._file_suggestions, notify=fileSuggestionsChanged)
    storeResults = Property(QObject, lambda self: self._store_results, constant=True)
    ready = Property(bool, lambda self: self._ready, notify=changed)
    volume = Property(float, lambda self: self._volume, notify=changed)
    # Mute as the player reports it, the one place it lives.
    muted = Property(bool, lambda self: self._muted, notify=mutedChanged)
    message = Property(str, lambda self: self._message, notify=changed)
    # The file picker's pattern for audio the library accepts, both cases for case-sensitive file systems.
    audioPatterns = Property(str, lambda self: ' '.join(f'*{e} *{e.upper()}' for e in sorted(FORMATS)), constant=True)

    def _refresh_roots(self):
        def identity(path):
            return os.path.normcase(absolute(path))
        # A pinned Downloads or Music keeps its own kind; Downloads wins when both are one folder.
        kinds = {}
        for kind, path in zip(('downloads', 'music'), self._default_roots):
            if path:
                kinds.setdefault(identity(path), kind)
        roots = []
        seen = set()
        def append(path, info=None, kind=None):
            if not path:
                return
            path = absolute(path)
            key = identity(path)
            if key in seen or Path(path).name.startswith('.') or self._folders.is_hidden(path):
                return
            if info is None and not self._mounts_pending:
                cached = self._native_root_indexes.get(key)
                if cached is None or not cached.isValid() or identity(self._directories.filePath(QModelIndex(cached))) != key:
                    model_index = self._directories.setRootPath(path)
                    if model_index.isValid() and identity(self._directories.filePath(model_index)) == key:
                        self._native_root_indexes[key] = QPersistentModelIndex(model_index)
                        self._native_root_visibility[key] = not self._directories.fileInfo(model_index).isHidden()
                    else:
                        self._native_root_indexes.pop(key, None)
                        self._native_root_visibility[key] = True
                if not self._native_root_visibility[key]:
                    return
            if kind == 'device' or not info or info.get('state') != 'unavailable':
                seen.add(key)
            roots.append(dict(path=path, kind=kind or kinds.get(key, 'custom'), **(info or {})))

        def managed(path):
            matches = [device for device in self._devices if device.get('browsable', True)
                       and within(absolute(path), device['path'])]
            device = max(matches, key=lambda row: len(row['path']), default=None)
            if device and not any(within(absolute(path), root) and within(root, device['path'])
                                  and root != device['path'] for root in self._directories.protected):
                return dict(key=f"path:{path}", token=device['token'], state='legacy')
            if self._directories.is_protected(absolute(path)):
                return dict(key=f"path:{path}", state='unavailable')
            return None

        for pin in self._pinned:
            if pin in self._bound:
                link = self._bound[pin]
                stable = dict(key=f'pin:{pin}', token=link['token'], pin=pin)
                if link['path'] is None:
                    roots.append(dict(path=pin, kind='custom', state='detached', **stable))
                else:
                    append(link['path'], dict(state='bound', **stable))
            elif pin:
                info = managed(pin)
                if pin in self._legacy:
                    info = dict(key=f'pin:{pin}', token=self._legacy[pin], pin=pin, state='legacy', canBind=True)
                elif info:
                    info = dict(info, pin=pin)
                append(pin, info)
        for path in self._default_roots:
            if path:
                append(path, managed(path))
        for device in self._devices:
            append(device['path'], dict(key=f"device:{device['token']}", token=device['token'],
                                       name=device['name'],
                                       state='device' if device.get('browsable', True) else 'unavailable'),
                   kind='device')

        self._folders.set_roots([root['path'] for root in roots
                                if not root.get('state') and not self._mounts_pending])
        if roots != self._roots:
            self._roots = roots
            self.rootsChanged.emit()

    def _update_directory_routes(self, values):
        self._bound = values.get('bound', {})
        self._legacy = values.get('legacy', {})
        self._devices = values.get('volumes', [])
        pending = values.get('mountsPending', False)
        if pending:
            self._mounts_pending = True
        tokens = {row['token']: row['path'] for row in [*self._devices, *self._bound.values()]
                  if row['path'] and row.get('browsable', True)}
        tokens.update({token: absolute(path) for path, token in self._legacy.items()})
        invalid = self._root_tokens.keys() - tokens.keys()
        all_tokens = {*tokens, *(row['token'] for row in [*self._devices, *self._bound.values()])}
        removed = self._all_tokens - all_tokens
        self._root_tokens = tokens
        self._all_tokens = all_tokens
        for token in invalid:
            if model := self._volume_models.pop(token, None):
                model.clear()
                model.deleteLater()
        self._folders.set_protected(values.get('protected', [device['path'] for device in self._devices]))
        self._mounts_pending = pending
        if removed:
            self.directoryRoutesChanged.emit()

    @Slot(str, object)
    def receive(self, kind, values):
        """One worker event, handled by _on_<kind>; most tell QML through a signal of their own."""
        handler = getattr(self, '_on_' + kind, None)
        if handler:
            handler(values)
        if handler is None or kind in REFRESH:
            self.changed.emit()

    def _on_view(self, values):
        if values['generation'] != self._view['generation']:
            self._drop_owned()
            self._store_clear()
        self._view = {k: v for k, v in values.items() if k != 'rows'}
        self.table.replace(values['rows'])

    def _on_rowPatch(self, values):
        if values['generation'] == self._view['generation']:
            self.table.patch_rows(values['patches'])
            self._confirm_owned(values)

    def _on_ownedError(self, values):
        self._expect = None
        self._owned_error(values['code'])

    def _on_rows(self, values):
        if values['generation'] == self._view['generation']:
            self.table.update_rows(values['rows'])

    def _on_progress(self, values):
        if values['generation'] == self._view['generation']:
            self.table.update_progress(values['updates'])

    def _on_sidebar(self, values):
        self._sidebar = values['items']
        self._pinned = values.get('pinned', [])
        self._hidden = values.get('hidden', [])
        self._update_directory_routes(values)
        self._folders.set_hidden(self._hidden)
        self._refresh_roots()
        self.playlistsChanged.emit()

    def _on_folderChildren(self, values):
        token, path = values['token'], values['path']
        if self._route_contains(token, path):
            if token not in self._volume_models:
                self._volume_models[token] = VolumeDirectoryModel(self._root_tokens[token], self)
            model = self._volume_models[token]
            if not model.index_for(path).isValid():
                model.appendRow(model.item_for(path))
            if model.replace_children(path, values['children']):
                self.directoryBranchLoaded.emit(path, token)

    def _on_folderReveal(self, values):
        path, token = values['path'], values.get('token')
        allowed = (self._route_contains(token, path) if token
                   else not self._directories.is_protected(absolute(path)))
        if allowed:
            self._show_folder(path)

    def _on_folder(self, values):
        self._folder = values

    def _on_exportFinished(self, values):
        self._export_folder = values['folder']

    def _on_exportFolder(self, values):
        # The worker verified the journalled folder; anything but the last export's is refused.
        if values.get('path') and values['path'] == self._export_folder:
            self._show_folder(values['path'])

    def _on_playLoading(self, values):
        if values.get('key') and not self._loading_track_key:
            self._loading_selection = self.table.selection_serial
        self._set('_loading_track_key', values.get('key', ''), self.playLoadingChanged)

    def _on_queueAdvanced(self, values):
        if (values['generation'] == self._view['generation'] and values['source'] == self._view.get('source', '')
                and self._loading_selection == self.table.selection_serial):
            before = self.table.occurrence_row(values['previousKey'], values['previousPosition'])
            row = self.table.follow(values['previousKey'], values['previousPosition'], values['key'], values['position'])
            if row >= 0:
                self.queueFollowed.emit(before, row)

    def _on_queueUnavailable(self, values):
        if (count := values.get('count', 1)) > 1:
            # A run of entries skipped at once: only their number, whatever view is open or direction taken.
            # tr's count is 32-bit and only picks the plural form: a stand-in with the same last two digits picks it.
            text = self.tr('Skipped {0} unplayable tracks', '', count if count < 100 else 100 + count % 100)
            self._message = text.format(self._locale.toString(count))
        else:
            # The event names no view: the title shows only while the queue's row is still in the table.
            row = next((r for r in self.table.rows if r['key'] == values['key'] and r.get('position') == values['position']), None)
            name = row and ' – '.join(part for part in (row.get('artist'), row.get('title')) if part)
            self._message = (self.tr('Skipped an unplayable track: {0}').format(name) if name
                             else self.tr('Skipped an unplayable track'))
        self._level = 'info'
        self.notice.emit(self._message, self._level)

    def _on_media(self, values):
        if not self.media_closing:
            self.media = values
            self.media_changed.emit()

    def _on_audio(self, values):
        before = (self._audio.get('key', ''), bool(self._audio.get('playing')))
        self._audio = values
        key = values.get('key', '')
        if not _current_kicks(values, self._kicks):
            self._set('_kicks', {}, self.kicksChanged)
        if key != self._waveform_key:
            self._set_waveform('', [])
        if key != self._artwork.get('key'):
            self._set('_artwork', {}, self.artworkChanged)
        if key != self._now_playing.get('key'):
            self._set('_now_playing', {}, self.nowPlayingChanged)
        if before != (key, bool(values.get('playing'))):
            self.playingChanged.emit()
        self.audioChanged.emit()

    def _on_waveform(self, values):
        self._set_waveform(values['key'], values['samples'])

    def _on_volume(self, values):
        self._volume = values['volume']
        self._set('_muted', values['muted'], self.mutedChanged)

    def _on_artwork(self, values):
        if values.get('key') == self._audio.get('key'):
            self._artwork = values
            self.artworkChanged.emit()

    def _on_operationProgress(self, values):
        self._operation = operation_snapshot(values)
        self.operationChanged.emit()

    def _on_importProgress(self, values):
        self._import = dict(values, stage=self.tr(values['stage'])) if values else {}
        self.importChanged.emit()

    def _on_updateAvailable(self, values):
        self._set('_update_version', values['version'], self.updateVersionChanged)

    def _on_account(self, values):
        if not values.get('signedIn'):
            # Signed out: no removal review of that account stays open; an open-only fallback needs no login.
            for ident in [i for i, asked in self._unshare.items() if asked['action'] == 'remove']:
                self._unshare.pop(ident)
                self.backend.answer(ident, None)
                self.dismiss.emit(ident)
        self._set('_account', values, self.accountChanged)

    def _on_kicks(self, values):
        if _current_kicks(self._audio, values):
            self._set('_kicks', values, self.kicksChanged)

    def _on_nowPlaying(self, values):
        self._set('_now_playing', values, self.nowPlayingChanged)

    def _on_busy(self, values):
        self._busy = values['value']
        if not self._busy:  # a file job ended; its row patch came first or it changed nothing
            self._expect = None
        if values['text']:
            self._message, self._level = self.job_text(values['text']), 'info'
            if 'args' in values:
                self._message = self._message.format(*values['args'])
            self._busy_message = self._message
        elif not self._busy and self._level == 'info' and self._message == self._busy_message:
            # The operation label goes when it ends; a result it reported stays.
            self._message = ''

    def _on_error(self, values):
        self._expect = None
        self._on_message(values, 'error')

    def _on_message(self, values, level='info'):
        self._message, self._level = self.tr(values['text']), level
        # An argument given as [text] is a word of the app's, translated in turn; the others never are.
        args = [line_text(arg, self.tr) if isinstance(arg, list) else arg for arg in values.get('args', ())]
        if args:
            self._message = self._message.format(*args)
        if token := values.get('undo'):
            self.actionNotice.emit(self._message, 'undo', token)
        elif action := values.get('action'):
            self.actionNotice.emit(self._message, action, '')
        else:
            self.notice.emit(self._message, self._level)

    @Slot(str)
    def undoChange(self, token):
        """The Undo of one notice: that change, not the latest one."""
        self.backend.submit('undo', {'token': token})

    def _on_fileSuggestions(self, values):
        self._set('_file_suggestions', values['count'], self.fileSuggestionsChanged)

    def _on_question(self, values):
        values['info'] = values.get('ok') == 'Close'
        for name in ('title', 'body', 'ok', 'error', 'cancel'):
            values[name] = self.tr(values.get(name, ''))
        for item in values['fields']:
            item['label'] = self.tr(item['label'])
            item['hint'] = self.tr(item.get('hint', ''))
            if 'dangerHint' in item:
                item['dangerHint'] = self.tr(item['dangerHint'])
            if 'filters' in item:  # file picker choices: [label, patterns]
                item['filters'] = [[self.tr(label), patterns] for label, patterns in item['filters']]
            # An option may carry arguments for its label after it: [value, label, *args].
            if item['kind'] != 'picks':  # a pick's rows are track and file names, never catalog text
                item['options'] = [[value, self.tr(label).format(*args) if args else self.tr(label)]
                                   for value, label, *args in item.get('options', [])]
            if 'lines' in item:  # an export review or result: catalog templates, file names and errors as values
                item['value'] = '\n'.join(line_text(line, self.tr) for line in item['lines'])
            elif item['kind'] == 'note':
                item['value'] = self.tr(item['value']).format(*item['args']) if 'args' in item else self.tr(item['value'])
        self.question.emit(values)

    def _on_profilePanel(self, values):
        self._profile_shown = values.pop('shown')
        self._set('_profile', dict(values, error=self.tr(values['error'])), self.profileChanged)

    def _on_profileRows(self, values):
        if values['id'] == self._profile.get('id'):  # the panel may have closed meanwhile
            self._set('_profile', dict(values, error=self.tr(values['error'])), self.profileChanged)

    @Slot()
    def profileShown(self):
        shown, self._profile_shown = self._profile_shown, None
        if shown:
            shown()

    def _on_settingsRead(self, values):
        self.settingsLoaded.emit()

    def _on_presentation(self, values):
        self.presentationChanged.emit(values)

    def _on_closeForUpdate(self, values):
        if self.engine and (windows := self.engine.rootObjects()):
            windows[0].close()

    def _on_activate(self, values):
        done = values.get('done', lambda code: None)
        if self._close_timer is None and self.engine is not None and (windows := self.engine.rootObjects()):
            window = windows[0]
            state = window.windowStates()
            # show() would be showNormal(): the person's F11 full screen stays, anything else maximizes.
            if state & Qt.WindowFullScreen:
                window.showFullScreen()
            else:
                window.showMaximized()  # also lifts a minimized window
            window.raise_()
            window.requestActivate()
            def report():
                if self._close_timer or not window.isVisible():
                    done('unavailable')
                elif window.isActive():
                    done('opened')
                else:
                    window.alert(0)
                    done('attention')
            QTimer.singleShot(350, window, report)
        else:
            done('unavailable')

    def _on_dismiss(self, values):
        self._recovery.pop(values['id'], None)
        self._unshare.pop(values['id'], None)
        if values['id'] == self._profile.get('id'):
            self._set('_profile', {}, self.profileChanged)
        self.dismiss.emit(values['id'])

    def _on_ready(self, values):
        self._ready = True
        self._volume = values.get('volume', self._volume)
        if values.get('welcome'):
            self.backend.submit('welcome')

    def _on_closed(self, values):
        if self._close_timer:
            self._close_timer.cancel()
        self.closed.emit()

    def _set_waveform(self, key, samples):
        if (key, samples) != (self._waveform_key, self._waveform):
            self._waveform_key, self._waveform = key, samples
            self.waveformChanged.emit()

    def _set(self, name, value, signal):
        """Store a value QML reads and tell it, only when it changed."""
        if value != getattr(self, name):
            setattr(self, name, value)
            signal.emit()

    @Slot(str)
    @Slot(str, bool)
    def action(self, name, everything=False):
        """Act on the selection; ``everything`` explicitly targets every visible row."""
        keys = self.table.keys()
        selected = bool(keys) and not everything
        if everything:
            keys = [row['key'] for row in self.table.visible]
        values = dict(keys=keys, order=[r['key'] for r in self.table.visible], selected=selected, search=self.table.search,
                      statuses=sorted(self.table.statuses), stores=sorted(self.table.store_filter), generation=self._view['generation'])
        if name == 'acquire':  # the route is what the button said at this click
            values.update(self.table.acquire_plan(everything))
        if name == 'play' and not everything:
            kinds = self.table.selection_kinds()
            if not kinds['playable'] and (service := PROVIDER_NAMES.get(kinds['provider'])):
                if self._offer not in self._prompts:  # one offer at a time; a repeated play gesture adds none
                    self._offer_page(service, self._selection())
                return
            values.update(self.table.play_request())
        if name != 'play':
            self._after_connect = None
        if name == 'export':  # a whole folder is filtered again in the worker, across every page
            values.update(bpm=list(self.table.bpm), keyCodes=sorted(self.table.key_codes), genre=self.table.genre)
        if name in ('store_search', 'store_review'):
            self._store_asked = name
        self.backend.submit(name, values)

    def job_text(self, key):
        """Words for an operation name or stage: English the catalog holds, machine keys mapped first, '' for none."""
        words = {
            'store_search': self.tr('Searching stores'),
            'unshare': self.tr('Repost review'),
            'unshare_read': self.tr('Checking your reposts'),
            'unshare_review': self.tr('Waiting for your choice'),
            'unshare_open': self.tr('Opening reposts in the browser'),
            'unshare_remove': self.tr('Removing reposts'),
            'checking': self.tr('Checking files'),
            'writing': self.tr('Writing files'),
            # One per CartPhase (cart_{phase}); counts are the phase's own, and ready does not mean every item made it.
            'cart_starting': self.tr('Preparing store carts'),
            'cart_login': self.tr('Waiting for a store sign-in'),
            'cart_preflight': self.tr('Checking store pages'),
            'cart_approval': self.tr('Waiting for your approval'),
            'cart_adding': self.tr('Adding to store carts'),
            'cart_ready': self.tr('Store cart step finished'),
            # The job is named after its button; while it runs it reads as an activity.
            'Sign out': self.tr('Signing out'),
        }
        if key in words:
            return words[key]
        return '' if MACHINE_KEY.fullmatch(key or '_') else self.tr(key)

    def _interrupt(self, name, *values):
        """Send a request that also drops the playlist waiting for the YouTube connection."""
        self._after_connect = None
        self.backend.submit(name, *values)

    def _offer_page(self, service, request):
        """No file and no stream: the service's page, opened only by this button, chosen after the play gesture."""
        # ponytail: settle counts from the question's emission, not its first frame; the offer follows a play gesture
        # in an idle window, so it opens at once. Use reviewShown's frame signal if it ever queues behind another dialog.
        shown = monotonic()

        def open_page(_):
            if monotonic() - shown < UNSHARE_SETTLE_SECONDS:
                return self._offer_page(service, request)  # the play key held, repeated or pressed twice: ask again
            self.backend.submit('open_provider', request)
        self._offer = self._prompt(self.tr('Not playable in DJ Digger'), self.tr(
            'This track has no file on this computer, so DJ Digger cannot play it. Listen to it on {0} in your '
            'browser, or choose a file for it.').format(service), self.tr('Open in {0}').format(service), open_page)

    @Slot(str)
    def cancelOperation(self, ident):
        """Cancel the operation the person saw, never an unnamed one; the worker ignores an id no longer visible."""
        self._after_connect = None
        if re.fullmatch(r'[0-9a-f]{32}', ident):
            self.backend.submit('cancel', {'id': ident})

    @Slot()
    def openProfile(self):
        """The author's Instagram, in the "Open links in" browser (the system one until the library has loaded)."""
        self._browse(PROFILE_URL)

    def _browse(self, url):
        from ..browser import SYSTEM_DEFAULT, open_url
        services = getattr(self.backend, 'services', None)
        # Starting a browser can block, so it never runs on the UI thread.
        threading.Thread(target=open_url, args=(url, services.config.browser if services else SYSTEM_DEFAULT), daemon=True).start()

    @Slot()
    def checkForUpdates(self):
        self.backend.submit('updates')

    @Slot('QVariantMap')
    def preferences(self, values):
        self.backend.submit('settings', values)

    # Store search (§3.8). The window gets plain values and opaque tokens: no product or cover address,
    # and nothing here adds to a cart. Every request names the view it was made in.
    def _store_scope(self):
        return dict(generation=self._view['generation'], source=self._view.get('source', ''))

    def _store_current(self, values):
        return (values.get('generation') == self._view['generation']
                and values.get('source', '') == self._view.get('source', ''))

    def _store_clear(self):
        self._store_offer, self._store_report, self._store_asked, self._store_sent = {}, {}, '', None
        self._store_results.replace([])
        self._store_covers.clear()
        self._store_waiting.clear()
        self.storeChanged.emit()

    def _on_storeOffer(self, values):
        if self._store_current(values) and type(values.get('count')) is int and values['count'] > 0:
            self._store_offer = dict(token=values['token'], count=values['count'])
            self.storeChanged.emit()

    def _on_storeResults(self, values):
        if values.get('generation') != self._view['generation']:
            return
        code, asked, sent = values.get('code', ''), self._store_asked, self._store_sent
        self._store_asked, self._store_sent = '', None
        if code == 'busy':  # refused before it ran: whatever is shown stays valid, a waiting choice or token too
            for row, item in enumerate(self._store_results.items):
                if item['pending']:
                    self._store_results.update(row, pending=False)
            if sent and sent[0] == 'offer':
                self._store_offer = sent[1]
            elif sent:
                self._store_report = dict(self._store_report, resume=sent[1])
            self.storeChanged.emit()
            return self._notify(self.tr('Wait for the current task to finish, then try again.'), 'info')
        if code in ('stale', 'blocked') and asked == 'decide':
            # The choice was used up or changed meanwhile: show what is saved now, once.
            return self._store_reload()
        if code in ('stale', 'blocked', 'empty'):
            self._store_offer = {}
            if asked == 'reload':  # nothing saved is left to show for the list a refused choice was in
                self._store_report = {}
                self._store_results.replace([])
            self.storeChanged.emit()
            return self._notify({
                'stale': self.tr('The playlist changed since then. Search the stores again.'),
                'blocked': self.tr('These tracks cannot be looked up in the stores.'),
                'empty': self.tr('No saved store results for the selection.') if asked in ('store_review', 'reload')
                else self.tr('Nothing to look up: these tracks already have store links or results.')}[code], 'info')
        rows = {row['key']: row for row in self.table.rows}
        items = []
        for result in values.get('results', []):
            row = rows.get(result['key'], {})
            candidates = [dict(title=c.get('title', ''), artist=c.get('artist', ''), version=c.get('version', ''),
                               duration=c.get('duration', 0), isrc=c.get('isrc', ''), cover=bool(c.get('artwork')))
                          for c in result.get('candidates', [])]
            items.append(dict(key=result['key'], store=result['store'], storeName=STORE_NAMES.get(result['store'], ''),
                              token=result['token'], status=result['status'], saved=result.get('saved', ''),
                              decided='', pending=False, title=row.get('title', ''), artist=row.get('artist', ''),
                              candidates=candidates))
        items.sort(key=lambda item: STORE_ORDER.index(item['status']) if item['status'] in STORE_ORDER else len(STORE_ORDER))
        counts = {status: sum(item['status'] == status for item in items) for status in STORE_ORDER}
        self._store_offer = {}
        self._store_covers.clear()
        self._store_waiting.clear()
        self._store_results.replace(items)
        self._store_report = dict(code=code, review=asked in ('store_review', 'reload'), resume=values.get('resume', ''),
                                  total=len(items), **counts)
        self.storeChanged.emit()
        if asked in ('store_review', 'reload') and items:
            self.storeReview.emit()

    def _store_reload(self):
        keys = list(dict.fromkeys(item['key'] for item in self._store_results.items))
        if keys:
            self._store_asked = 'reload'
            self.backend.submit('store_review', dict(self._store_scope(), keys=keys))

    def _on_storeDecision(self, values):
        if self._store_current(values):
            for row, item in enumerate(self._store_results.items):
                if (item['key'], item['store']) == (values.get('key'), values.get('store')):
                    self._store_results.update(row, decided=values.get('status') or 'forgotten',
                                               saved=values.get('status', ''), pending=False)

    def _on_storeCover(self, values):
        pair = values.get('token'), values.get('index')
        self._store_flight.discard(pair)
        image = values.get('image')
        # Only a picture the worker made goes to QML; an address there could be loaded by QML itself.
        if (pair[0] in {item['token'] for item in self._store_results.items} and isinstance(image, str)
                and (not image or image.startswith('data:image/png;base64,'))):
            self._store_covers.pop(pair, None)
            self._store_covers[pair] = image
            while len(self._store_covers) > STORE_COVERS_KEPT:
                del self._store_covers[next(iter(self._store_covers))]
            self.storeCover.emit(pair[0], pair[1], image)
        self._store_pump()

    def _store_pump(self):
        while self._store_waiting and len(self._store_flight) < STORE_COVERS_IN_FLIGHT:
            pair = self._store_waiting.pop()  # the latest shown first
            self._store_flight.add(pair)
            self.backend.submit('store_cover', dict(token=pair[0], index=pair[1]))

    @Slot(str, int, result=str)
    def storeCoverFor(self, token, index):
        """A cover already here for a shown candidate, '' while none is."""
        return self._store_covers.get((token, index), '')

    @Slot(str, int)
    def requestStoreCover(self, token, index):
        """Only shown candidates ask, a few at a time; a request for a list no longer shown is never sent."""
        pair = token, index
        if (pair not in self._store_covers and pair not in self._store_flight and pair not in self._store_waiting
                and any(item['token'] == token for item in self._store_results.items)):
            self._store_waiting.append(pair)
            self._store_pump()

    @Slot(str, int)
    def releaseStoreCover(self, token, index):
        if (token, index) in self._store_waiting:
            self._store_waiting.remove((token, index))

    @Slot()
    def acceptStoreOffer(self):
        if self._store_offer:
            self._store_asked, self._store_sent = 'store_search', ('offer', self._store_offer)
            self.backend.submit('store_search', dict(self._store_scope(), token=self._store_offer['token']))
            self._store_offer = {}
            self.storeChanged.emit()

    def _on_acquireReport(self, values):
        self._acquired = values
        self.acquireReportChanged.emit()
        self.acquireReported.emit()

    def _acquire_report(self):
        report = self._acquired
        if not report:
            return {}
        def say(line):
            return line_text(line, self.tr)
        sections = []
        for section in report['sections']:
            rows = [dict(key=row['key'], label=row['label'], reason=say(row['reason']) if row['reason'] else '',
                         actions=[dict(name=name, label=label, key=row['key']) for name, label in (
                             ('choose', self.tr('Choose…')), ('page', self.tr('Open page'))) if row[name]])
                    for row in section['rows']]
            sections.append(dict(name=section['name'], label=self.tr(section['label']), rows=rows))
        return dict(id=report['id'], sections=sections, notes=[say(note) for note in report['notes']],
                    actions=[dict(name=name, label=say([label, count]), key='') for name, label, count in report['actions']])

    # One line per track of the last run, by outcome, with the steps the person can still take.
    acquireReport = Property('QVariantMap', _acquire_report, notify=acquireReportChanged)

    @Slot(str, str, str)
    def acquireNext(self, ident, choice, key):
        """A button of the report shown as ``ident``; ``key`` is its track, if it is one track's."""
        if choice == 'choose':
            self._store_asked = 'store_review'
            return self.backend.submit('store_review', dict(self._store_scope(), keys=[key]))
        self.backend.submit('acquire_next', dict(id=ident, choice=choice, key=key))

    @Slot()
    def dismissStore(self):
        """Not now: the offer, or the report banner, goes; nothing is sent."""
        self._store_offer, self._store_report = {}, {}
        self.storeChanged.emit()

    @Slot()
    def resumeStoreSearch(self):
        if token := self._store_report.get('resume'):
            self._store_asked, self._store_sent = 'store_search', ('resume', token)
            self.backend.submit('store_search', dict(self._store_scope(), token=token))
            self._store_report = dict(self._store_report, resume='')
            self.storeChanged.emit()

    @Slot(int, 'QVariant')
    def decideStore(self, row, choice):
        """This one (a candidate index), None of these ('reject') or Forget ('forget') for one shown result."""
        if not 0 <= row < len(self._store_results.items):
            return
        item = self._store_results.items[row]
        if isinstance(choice, float) and choice.is_integer():
            choice = int(choice)  # a QML number
        if item['pending'] or item['decided'] or not (
                choice in ('reject', 'forget') or type(choice) is int and 0 <= choice < len(item['candidates'])):
            return
        self._store_results.update(row, pending=True)
        self._store_asked = 'decide'
        self.backend.submit('store_decide', dict(self._store_scope(), token=item['token'], choice=choice))

    @Slot(int)
    def searchStoreAgain(self, row):
        """Find in stores for this result's track only, past any remembered result."""
        if 0 <= row < len(self._store_results.items):
            self._store_asked = 'store_search'
            self.backend.submit('store_search', dict(generation=self._view['generation'],
                                                     keys=[self._store_results.items[row]['key']]))

    @Slot(int)
    def findStoreByHand(self, row):
        """The store's own search page for this result's track, in the browser, as Find in does."""
        if 0 <= row < len(self._store_results.items):
            item = self._store_results.items[row]
            if item['storeName']:
                self.backend.submit('track_link', dict(provider=item['storeName'], keys=[item['key']],
                                                       generation=self._view['generation']))

    @Slot()
    def connectStoreBrowser(self):
        self.backend.submit('connect_browser', {})

    def _selection(self, **extra):
        return dict(extra, keys=self.table.keys(), generation=self._view['generation'])

    @Slot(str)
    def trackLink(self, provider):
        self.backend.submit('track_link', self._selection(provider=provider))

    @Slot(str)
    def mark(self, status):
        self.backend.submit('mark', self._selection(status=status))

    # Owned files. Every prompt captures the selection and view when it opens, so a queue step or a view
    # change while it is open never moves a decision onto other tracks. Cancelling at any point sends nothing.
    def _snapshot(self):
        rows = self.table.selected_rows()
        return rows, dict(generation=self._view['generation'], keys=[r['key'] for r in rows])

    def _undo_key(self):
        return QKeySequence('Ctrl+Z').toString(QKeySequence.SequenceFormat.NativeText)

    def _ask(self, kind, request, title, body, ok='', choice=None, **extra):
        ident = 'owned-' + uuid4().hex
        self._owned[ident] = dict(extra, kind=kind, request=request)
        fields = [dict(name='choice', kind='buttons', label='', value=choice[0], options=choice[1])] if choice else []
        self.question.emit(dict(id=ident, title=title, body=body, fields=fields, ok=ok, cancel='', error='', info=False))

    def _drop_owned(self):
        """The view changed: its prompts, picker and proposals no longer apply."""
        for ident, asked in self._owned.items():
            if asked['kind'] == 'matches':
                self.backend.submit('discard_owned', {'token': asked['token']})
            self.dismiss.emit(ident)
        self._owned.clear()
        self._expect = self._scan = None
        if self._pick:
            self._pick = None
            self.ownedPick.emit('', '')

    def _send_owned(self, action, request, **extra):
        self._expect = (action, request['generation'], set(request['keys']))
        self.backend.submit(action, dict(request, **extra))

    def _notify(self, text, level, undo=''):
        self._message, self._level = text, level
        if undo:
            self.actionNotice.emit(text, 'undo', undo)
        else:
            self.notice.emit(text, level)
        self.changed.emit()

    def _confirm_owned(self, values):
        """Say what a file action did once its rows change; the backend reports only plain status marks."""
        if not self._expect or self._expect[1] != values['generation']:
            return
        action, _, keys = self._expect
        done = len(keys & values['patches'].keys())
        if not done:
            return
        self._expect = None
        texts = {'assign_file': self.tr('File linked and marked Owned'),
                 'apply_owned': self.tr('Marked as Owned: {0}'),
                 'detach_file': self.tr('File detached: {0}'),
                 'reset_global': self.tr('Status reset in all playlists: {0}')}
        self._notify(texts[action].format(done), 'info', values.get('undo', ''))

    def _owned_error(self, code):
        texts = {'invalid_file': self.tr('The file could not be linked: it is missing, changed since the search or not '
                                         'an audio format DJ Digger plays. Nothing was changed.'),
                 'invalid_folder': self.tr('That folder could not be searched. Choose a folder that exists and can be opened.'),
                 'invalid_selection': self.tr('Only playlist tracks take a file. Files from your folders already are one.')}
        self._notify(texts.get(code) or self.tr('The playlist or these tracks changed in the meantime. Tracks that changed '
                                                'were left as they were; check them and try again.'), 'error')

    @Slot()
    def markOwned(self):
        """G and every Mark owned entry: tracks without a file first ask for one."""
        rows, request = self._snapshot()
        if not rows:
            return
        missing = [r for r in rows if not (r.get('local') or r.get('media'))]
        if not missing:
            self.backend.submit('mark', dict(request, status='got'))
            return
        if len(rows) == 1:
            name = ' – '.join(part for part in (rows[0].get('artist'), rows[0].get('title')) if part)
            body = self.tr('“{0}” has no audio file yet. Link the file you have, so the track plays, analyzes and '
                           'exports from this playlist.').format(name)
            options = [['file', self.tr('Choose file…')], ['none', self.tr('Mark without file')]]
        else:
            body = self.tr('Selected tracks without an audio file: {0}. Choose a folder to look for them in; '
                           'you see what was found before anything is marked.').format(len(missing))
            options = [['folder', self.tr('Choose folder…')], ['none', self.tr('Mark without files')]]
        if self._busy:
            # A search would wait for the running task; marking without a file does not.
            options = options[1:]
            body += '\n\n' + self.tr('Choosing files is possible once the current task has finished.')
        self._ask('owned', request, self.tr('Mark owned'), body, choice=(options[0][0], options))

    @Slot()
    def assignFile(self):
        """Choose or replace the file of the one selected playlist track."""
        rows, request = self._snapshot()
        if len(rows) == 1 and not rows[0].get('media'):
            self._open_pick(dict(request, kind='file'), rows[0].get('path') if rows[0].get('local') else '')

    def _open_pick(self, pick, current=''):
        self._pick = pick
        self.ownedPick.emit(pick['kind'], QUrl.fromLocalFile(str(Path(current).parent)).toString() if current else '')

    @Slot(str)
    def ownedPicked(self, url):
        """The picker closed with a file or folder URL, or '' when cancelled."""
        pick, self._pick = self._pick, None
        if not pick or not url:
            return
        request = dict(generation=pick['generation'], keys=pick['keys'])
        if request['generation'] != self._view['generation']:
            return self._owned_error('stale')
        if pick['kind'] == 'file':
            self._send_owned('assign_file', request, path=self.localPath(url))
        else:
            self._scan = request
            self.backend.submit('scan_owned', dict(request, folder=self.localPath(url)))

    def _on_ownedMatches(self, values):
        token, request, self._scan = values['token'], self._scan, None
        if not request or values['generation'] != self._view['generation'] or request['generation'] != values['generation']:
            self.backend.submit('discard_owned', {'token': token})
            return
        total = values['matched'] + values['ambiguous'] + values['missing']
        lines = [self.tr('With a file: {0}').format(values['matched']),
                 self.tr('Several possible files, left without one: {0}').format(values['ambiguous']),
                 self.tr('No file found: {0}').format(values['missing']), '',
                 self.tr('Mark all selected tracks ({0}) owned? Only the files found are linked; the others are '
                         'marked without a file.').format(total)]
        self._ask('matches', request, self.tr('Mark owned'), '\n'.join(lines), ok=self.tr('Mark owned'), token=token)

    @Slot()
    def detachFile(self):
        rows, request = self._snapshot()
        keys = [r['key'] for r in rows if r.get('assigned')]
        if keys:
            self._ask('detach_file', dict(request, keys=keys), self.tr('Detach file'),
                      self.tr('Unlink the audio file from the selected tracks ({0})? The files stay on your disk and the '
                              'status does not change. {1} undoes it.').format(len(keys), self._undo_key()),
                      ok=self.tr('Detach file'))

    @Slot()
    def resetGlobal(self):
        rows, request = self._snapshot()
        if rows:
            self._ask('reset_global', request, self.tr('Reset status in all playlists'),
                      self.tr('Set the selected tracks ({0}) back to New in every playlist? Skip marks made in single '
                              'playlists and linked files stay. {1} undoes it.').format(len(rows), self._undo_key()),
                      ok=self.tr('Reset in all playlists'))

    def _owned_answer(self, asked, values):
        request = asked['request']
        if asked['kind'] == 'matches':
            if values is None:
                self.backend.submit('discard_owned', {'token': asked['token']})
            else:
                self._send_owned('apply_owned', request, token=asked['token'])
            return
        if values is None:
            return
        if asked['kind'] != 'owned':
            self._send_owned(asked['kind'], request)
        elif values.get('choice') == 'none':
            self.backend.submit('mark', dict(request, status='got'))
        elif values.get('choice') in ('file', 'folder'):
            self._open_pick(dict(request, kind=values['choice']))

    # Provider imports (§3.8). Prompts asked here carry no provider titles, so a disconnection never leaves one behind.
    def _prompt(self, title, body, ok, act, fields=(), cancel='', error='', focus='', info=False):
        ident = 'import-' + uuid4().hex
        self._prompts[ident] = act
        self.question.emit(dict(id=ident, title=title, body=body, fields=list(fields), ok=ok, cancel=cancel, error=error,
                                focus=focus, info=info))
        return ident

    def _import_text(self, code, provider):
        texts = {
            'provider': self.tr('Choose where the playlist comes from: Spotify, TIDAL, YouTube or YouTube Music.'),
            'file': self.tr('Choose a CSV file on this computer.'),
            'size': self.tr('The CSV file is larger than 8 MiB.'),
            'encoding': self.tr('The file is not UTF-8 text.'),
            'header': self.tr('The CSV file has no columns with track names and IDs or links of this service.'),
            'syntax': self.tr('This row is not valid CSV; check its quotation marks.'),
            'count': self.tr('The CSV file has more than 20,000 tracks.'),
            'columns': self.tr('This row has more cells than the header.'),
            'field': self.tr('A value in this row is too long.'),
            'title': self.tr('This row has no track name.'),
            'identity': self.tr('This row has no valid track ID or link of this service.'),
            'isrc': self.tr('The ISRC in this row is not valid.'),
            'duration': self.tr('The duration in this row is not valid.'),
            'empty': self.tr('The CSV file has no tracks.'),
            'target': self.tr('This playlist can only be updated with a CSV file from the same service.'),
            'conflict': self.tr('The file or the playlist changed in the meantime. Nothing was imported; import it again.'),
            'browser': self.tr('The browser for the YouTube sign-in could not be opened.'),
            'callback': self.tr('The YouTube sign-in could not be received on this computer.'),
            'timeout': self.tr('The YouTube sign-in was not finished within 3 minutes.'),
            'denied': self.tr('YouTube access was not granted.'),
            'expired': self.tr('Connect YouTube to import or refresh this playlist.'),
            'offline': self.tr('YouTube could not be reached. Check the internet connection and try again.'),
            'quota': self.tr('YouTube has no more requests for DJ Digger today. Try again later, or import a CSV file.'),
            'unavailable': self.tr('This YouTube playlist is private, deleted or not available.'),
            'invalid': self.tr('This is not a YouTube playlist link.') if provider else
                       self.tr('Paste a playlist link from SoundCloud, YouTube, YouTube Music, Spotify or TIDAL'),
            'limit': self.tr('This YouTube playlist is longer than DJ Digger can read (5,000 videos).'),
            'incomplete': self.tr('YouTube sent an incomplete answer. The saved playlist stays as it was; try again.'),
            'revoke': self.tr('Disconnected from YouTube, but Google did not confirm removing the access. '
                              'You can remove it in your Google Account security settings.'),
            'blocked': self.tr('Not available for YouTube videos: their titles and links stay in DJ Digger. '
                               'Use Open in YouTube instead.'),
        }
        return texts.get(code) or self.tr('The import did not finish.')

    def _on_providerImport(self, values):
        code, provider, source = values.get('code', ''), values.get('provider', ''), values.get('source', '')
        line, omitted = values.get('line', 0), values.get('omitted', 0)
        youtube = provider in ('youtube', 'youtube_music') and source.startswith(YOUTUBE_PLAYLIST)
        url = source.replace('www.youtube.com', 'music.youtube.com', 1) if provider == 'youtube_music' else source
        self._after_connect = None
        if code == 'ok' and (rows := values.get('rows')):
            self._notify(self.tr('Playlist imported'), 'info')
            return self._prompt(self.tr('Some rows were left out'),
                                self.tr('The rest of the file was imported. These rows could not be read:'),
                                self.tr('Close'), lambda _: None, [self._bad_rows(rows, provider)], info=True)
        if code == 'ok':
            text = (self.tr('Playlist imported. Left out unavailable, private or deleted videos: {0}').format(omitted)
                    if omitted else self.tr('Playlist imported'))
            return self._notify(text, 'info')
        if code == 'csv' and provider in PROVIDER_NAMES:
            # A Spotify or TIDAL link, or a CSV playlist's refresh: the form explains the file it needs.
            return self.backend.submit('import_csv', dict(provider=provider, target=source))
        if code == 'exists' and youtube:
            return self._prompt(self.tr('Playlist already imported'),
                                self.tr('This YouTube playlist is already in your library. Update it from YouTube now? '
                                        'Your statuses, linked files, removed tracks and its name stay.'),
                                self.tr('Update'), lambda _: self.backend.submit('import_youtube', dict(url=url, target=source)))
        if code == 'expired' and youtube and not self._youtube:
            # The open list, not the view's generation: expiry blanks the view and reloads that same list afterwards.
            listed, blank = self._session_list
            opened = self._view.get('source', '') or (listed if self._view['generation'] == blank else '')
            return self.connectYouTube(after=(provider, source, opened))
        if code == 'client':
            return self._prompt(self.tr('YouTube sign-in is not available'),
                                self.tr('This copy of DJ Digger has no YouTube connection set up. Export the playlist as a '
                                        'CSV file and import that instead.'),
                                self.tr('Import CSV file…'), lambda _: self.backend.submit('import_csv', dict(provider='youtube')))
        text = self._import_text(code, provider)
        if line:
            text = self.tr('Line {0}: {1}').format(line, text)
        self._notify(text, 'info' if code == 'blocked' else 'error')

    def _bad_rows(self, rows, provider):
        return field('rows', 'log', '', '\n'.join(
            self.tr('Line {0}: {1}').format(line, self._import_text(code, provider)) for line, code in rows[:500])
            + ('\n…' if len(rows) > 500 else ''))  # thousands of lines freeze the window

    def _on_csvBadRows(self, values):
        """An update from a CSV file with unreadable rows: their tracks would leave the playlist, so ask first."""
        self.question.emit(dict(
            id=values['id'], title=self.tr('Update without some rows?'),
            body=self.tr('These rows of the file could not be read. If you update now, their tracks are removed from this '
                         'playlist. To keep them, cancel and export the file again.'),
            fields=[self._bad_rows(values['rows'], values.get('provider', ''))],
            ok=self.tr('Update without them'), cancel=self.tr('Cancel'), error='', info=False))

    def _on_youtubeState(self, values):
        connected = bool(values.get('connected'))
        was, self._youtube = self._youtube, connected
        if was and not connected:
            self._after_connect = None
            # The worker's disconnection takes one new view for the blank one (§3.8), then loads the list again.
            self._session_list = (self._view.get('source', ''), self._view['generation'] + 1)
            self._notify(self.tr('Disconnected from YouTube. Video titles and channels were cleared from DJ Digger.'), 'info')
        elif connected and not was and (pending := self._after_connect):
            self._after_connect = None
            if len(pending) != 4 or pending[2] != self._view.get('source', ''):
                return  # asked but never agreed, or another list or folder open since
            provider, source, opened, _ = pending
            if any(item.get('source') == source for item in self._sidebar):
                # Replacing a saved list's tracks stays a choice of its own, and an interruption meanwhile ends it.
                self._after_connect = ticket = (provider, source, opened)

                def refresh(_):
                    if self._after_connect is ticket and opened == self._view.get('source', ''):
                        self._after_connect = None
                        self.backend.submit('refresh', {'source': source})
                self._prompt(self.tr('YouTube is connected'), self.tr('Refresh the playlist from YouTube now?'),
                             self.tr('Refresh'), refresh)
            else:
                # The new list the person asked for; without a target the worker still refuses to overwrite (exists).
                url = source.replace('www.youtube.com', 'music.youtube.com', 1) if provider == 'youtube_music' else source
                self.backend.submit('import_youtube', {'url': url})

    def _on_csvRecovery(self, values):
        """A new CSV import matching deleted playlists: one explicit choice, a new playlist by default."""
        options = values.get('options') or []
        self._recovery[values['id']] = options
        lines, choices = [], [['new', self.tr('New playlist, no earlier marks')]]
        for number, option in enumerate(options, 1):
            positions = ', '.join(str(p) for p in option.get('positions', []))
            if option.get('matches', 0) > len(option.get('positions', [])):
                positions += ', …'
            lines.append(self.tr('Deleted playlist {0}: Skip marks {1}; marked rows in this file {2}').format(
                number, option.get('count', 0), option.get('matches', 0)) + (f' ({positions})' if positions else ''))
            choices.append([str(number - 1), self.tr('Skip marks of deleted playlist {0}').format(number)])
        name = PROVIDER_NAMES.get(values.get('provider'), '')
        self.question.emit(dict(
            id=values['id'], title=self.tr('Bring back earlier Skip marks?'),
            body=self.tr('This {0} file has the same tracks, in the same order, as playlists you deleted. DJ Digger can bring '
                         'back the Skip marks of one of them. Its name, removed tracks and other changes are not restored.').format(name),
            fields=[field('details', 'note', '', '\n'.join(lines)),
                    field('choice', 'choice', self.tr('Import'), 'new', choices)],
            ok=self.tr('Import'), cancel=self.tr('Cancel import'), error='', info=False))

    def _on_unshareReview(self, values):
        """A repost review: tick reposts to undo, then confirm exactly those, or tick public pages to open when
        the reposts could not be checked. Each row is told apart by its own canonical SoundCloud link."""
        items, ident = values.get('items') or [], values['id']
        ids, urls = [item.get('id') for item in items], [item.get('url') for item in items]
        if not items or len(set(ids)) != len(ids) or len(set(urls)) != len(urls) or not all(
                isinstance(key, str) and key and isinstance(url, str) and url.startswith('https://soundcloud.com/')
                for key, url in zip(ids, urls)):
            self.backend.answer(ident, None)
            self._notify(self.tr('DJ Digger could not show each repost with its own SoundCloud link, so nothing changed.'), 'error')
            return
        opening = bool(values.get('reason'))
        # Titles and names are untrusted values, never templates; IDs stay the backend's strings.
        rows = [[item['id'], repost_name(item), item['url']] for item in items]
        self._unshare[ident] = dict(accountId=values.get('accountId', ''), ids=ids, rows=rows, mode=values.get('mode'),
                                    username=values.get('username', ''), existing=values.get('existingCount', 0),
                                    action='open' if opening else 'remove', chosen=[], shown=0.0)
        # Only rows the person picked start ticked; a new repost of unknown origin never does, in any mode, and the
        # fallback only while its pages fit in a glance.
        ticked = [item['id'] for item in items if item.get('origin') == 'selected'
                  or item.get('origin') == 'browser' and len(items) <= UNSHARE_PRETICK_PAGES]
        self._unshare_pick(ident, ticked)

    def _unshare_account(self, asked):
        return self.tr('Signed in to SoundCloud as {0} (account ID {1}).').format(asked['username'], asked['accountId'])

    def _unshare_pick(self, ident, ticked):
        asked = self._unshare[ident]
        asked['step'] = 'pick'
        if asked['action'] == 'open':
            title, label, cancel = self.tr('Open tracks on SoundCloud?'), self.tr('Tracks to open'), self.tr('Not now')
            body = self.tr('DJ Digger could not check your reposts on SoundCloud, so it undoes none. Each row shows the track '
                           'and its own SoundCloud link. DJ Digger can open the ticked ones in your browser, where you undo '
                           'a repost yourself.')
        else:
            title, cancel = self.tr('Undo reposts on SoundCloud?'), self.tr('Keep reposts')
            lines = [self._unshare_account(asked)]
            if asked['mode'] == 'manual':
                label = self.tr('Selected tracks reposted on this account')
            else:
                label = self.tr('New reposts')
                lines.append(self.tr('These reposts appeared during the downloads. No gate confirms that it made them, so '
                                     'none is ticked. Some may be your own.'))
                if asked['mode'] == 'always':
                    lines.append(self.tr('Always undoes only reposts a gate confirms. None is confirmed, so each waits for you.'))
                if existing := asked['existing']:
                    lines.append(self.tr('1 repost from before the downloads is not listed and stays.') if existing == 1 else
                                 self.tr('%n reposts from before the downloads are not listed and stay.', '', existing))
            lines.append(self.tr('Each row shows the track and its own SoundCloud link. You confirm the ticked reposts on '
                                 'the next step.'))
            body = '\n\n'.join(lines)
        # countOk: the window asks reviewOk for OK's words as the ticks change and disables it at none.
        self.question.emit(dict(id=ident, title=title, body=body, countOk=True, danger=False,
                                fields=[field('ids', 'picks', label, options=asked['rows'], ticked=ticked)],
                                ok='', cancel=cancel, error='', info=False))

    def _unshare_confirm(self, ident):
        """The ticked reposts alone, with the account, before anything is undone. Back returns to the ticks."""
        asked = self._unshare[ident]
        # Not on show until the window reports it open through reviewShown, as a long list keeps the main thread busy.
        asked['step'], asked['shown'], asked['down'] = 'confirm', float('inf'), set()
        count, chosen = len(asked['chosen']), set(asked['chosen'])
        title = self.tr('Undo 1 repost on SoundCloud?') if count == 1 else self.tr('Undo %n reposts on SoundCloud?', '', count)
        body = '\n\n'.join([self._unshare_account(asked), self.tr(
            'DJ Digger undoes the reposts listed here one at a time and then checks SoundCloud again.')])
        self.question.emit(dict(id=ident, title=title, body=body, danger=True,
                                fields=[field('confirm', 'tracks', self.tr('Reposts to undo'),
                                              options=[row for row in asked['rows'] if row[0] in chosen])],
                                ok=self.tr('Undo 1 repost') if count == 1 else self.tr('Undo %n reposts', '', count),
                                cancel=self.tr('Back'), error='', info=False))

    @Slot(str)
    def reviewShown(self, ident):
        """The window drew the confirmation of an open repost review, so its settle time starts now."""
        if (asked := self._unshare.get(ident)) is not None and asked['step'] == 'confirm':
            asked['shown'] = monotonic()
            if self.engine is not None and (windows := self.engine.rootObjects()):
                windows[0].installEventFilter(self)  # for the confirmation's time only, see eventFilter

    def eventFilter(self, window, event):
        """While a repost confirmation is open, a repeat of a key that activates, or the release of one pressed before,
        restarts its settle time."""
        confirming = [asked for asked in self._unshare.values() if asked['step'] == 'confirm']
        if not confirming:
            window.removeEventFilter(self)
        elif event.type() in (QEvent.KeyPress, QEvent.KeyRelease) and (key := event.key()) in UNSHARE_KEYS:
            for asked in confirming:
                if event.type() == QEvent.KeyPress and not event.isAutoRepeat():
                    asked['down'].add(key)  # pressed here, so its own release may click a button
                elif event.isAutoRepeat() or key not in asked['down']:
                    asked['shown'] = max(asked['shown'], monotonic())  # one not drawn yet stays unsettled
                else:
                    asked['down'].discard(key)
        return False

    @Slot(str, int, result=str)
    def reviewOk(self, ident, count):
        """OK's words for the ticking step of an open repost review."""
        if (asked := self._unshare.get(ident)) is None:
            return ''
        if asked['action'] == 'open':
            return self.tr('Open 1 track') if count == 1 else self.tr('Open %n tracks', '', count)
        return self.tr('Continue with 1 repost') if count == 1 else self.tr('Continue with %n reposts', '', count)

    def _on_unshareResult(self, values):
        """How a repost review ended; tracks with an unconfirmed or no change are named in a dialog."""
        reason, items = values.get('reason', ''), values.get('items') or []
        rows = {item['id']: [item['id'], repost_name(item), item.get('url', '')] for item in items}
        removed, unknown, remaining = (list(values.get(name) or []) for name in ('removed', 'unknown', 'remaining'))
        texts = {
            '': (self.tr('SoundCloud confirms 1 repost undone.') if len(removed) == 1 else
                 self.tr('SoundCloud confirms %n reposts undone.', '', len(removed))),
            'opened': self.tr('The tracks opened on SoundCloud in your browser. Undo the reposts there. '
                              'DJ Digger did not change or check them.'),
            'empty': self.tr('None of these tracks is reposted on your SoundCloud account.'),
            'session': self.tr('Sign in to SoundCloud to check your reposts.'),
            'account': self.tr('The SoundCloud account changed during the repost review.'),
            'incomplete': self.tr('SoundCloud returned an incomplete list of your reposts.'),
            'unavailable': (self.tr('The browser could not open the tracks.') if any(i.get('origin') == 'browser' for i in items)
                            else self.tr('Your SoundCloud reposts could not be checked.')),
            'rate_limit': self.tr('SoundCloud is limiting requests. Try again later.'),
            'cancelled': self.tr('Repost review cancelled.'),
            'consent': self.tr('Stopped before the next change because the repost review no longer applies.'),
            'selection': self.tr('The ticked reposts no longer matched the review, so none was undone.'),
            'unconfirmed': self.tr('SoundCloud did not confirm every change. DJ Digger did not try again.'),
        }
        text = texts.get(reason, texts['unavailable'])
        if unknown or remaining:
            fields = [field(name, 'tracks', label.format(len(ids)), options=[rows.get(i, [i, i, '']) for i in ids])
                      for name, label, ids in (
                ('removed', self.tr('Undone and confirmed by SoundCloud ({0})'), removed),
                ('unknown', self.tr('Not confirmed, so check these on SoundCloud ({0})'), unknown),
                ('remaining', self.tr('Not changed ({0})'), remaining)) if ids]
            self._prompt(self.tr('Repost review'), text, self.tr('Close'), lambda _: None, fields, info=True)
        else:
            self._notify(text, 'info' if reason in ('', 'opened', 'empty', 'cancelled') else 'error')

    def _youtube_notice(self):
        """DJ Digger's privacy notice for its YouTube connection, the same in the consent and in the read-only view."""
        return [
            field('about', 'note', self.tr('About this notice'), self.tr(
                'This notice covers the optional YouTube connection of the DJ Digger desktop app. DJ Digger uses YouTube '
                'API Services and is not made or endorsed by YouTube or Google. Using the connection means you agree to '
                'the YouTube Terms of Service; the Google Privacy Policy describes how Google handles your data.')),
            field('signin', 'note', self.tr('Google sign-in'), self.tr(
                'DJ Digger opens Google sign-in in your own browser, where Google handles your password, cookies and '
                'consent. DJ Digger asks only for read-only access to YouTube. Google sends a one-time code to DJ Digger '
                'on this computer, which exchanges it for an access token. DJ Digger shows no ads and sets no cookies.')),
            field('sent', 'note', self.tr('What is sent, and to whom'), self.tr(
                'Only when you import or refresh a YouTube playlist, DJ Digger sends the token, the playlist ID and video '
                'IDs to the YouTube Data API at Google. Nothing is sent to the developer of DJ Digger or shared with stores '
                'or other services. Opening a video takes you to YouTube in your browser.')),
            field('session', 'note', self.tr('Kept for this session only'), self.tr(
                'The token and what YouTube returns (titles, channels, durations, descriptions and the shop links found in '
                'them) stay in memory only. They are cleared when you disconnect, when you quit and after one hour at most. '
                'Refresh tokens are not kept. YouTube Music imports skip descriptions.')),
            field('saved', 'note', self.tr('Saved on this computer'), self.tr(
                'Your own choices stay in the DJ Digger library after you disconnect: the playlist link you pasted, the '
                'import mode, times, your names, statuses, tracks you added or removed and linked files. To match them '
                'when you connect again, DJ Digger keeps SHA-256 hashes of video IDs, not titles. Your agreement is not '
                'saved; you are asked each time you connect.')),
            field('never', 'note', self.tr('Never done'), self.tr(
                'DJ Digger does not copy YouTube titles or channels to store searches, carts, link summaries or the '
                'clipboard, does not stream or download YouTube videos, and does not change your YouTube playlists.')),
            field('control', 'note', self.tr('Disconnecting and deleting'), self.tr(
                'Disconnect YouTube in the Library menu or in Preferences clears the session and asks Google once to revoke the access; if '
                'that request fails, the session still ends here. Quitting or expiry does not revoke the access; remove '
                'it any time in the security settings of your Google Account. Deleting a playlist in DJ Digger removes '
                'its entry; some Skip marks and hashes can stay so the marks can be brought back. DJ Digger has no server '
                'and keeps no copy elsewhere.')),
            field('contact', 'copy', self.tr('Privacy questions and deletion requests'), PRIVACY_CONTACT),
            *(field(name, 'link', label, YOUTUBE_POLICIES[name])
              for name, label in (('terms', self.tr('YouTube Terms of Service')), ('privacy', self.tr('Google Privacy Policy')),
                                  ('security', self.tr('Google security settings'))))]

    @Slot()
    def youtubePrivacy(self):
        """The notice to read at any time: it only closes, so it can never connect."""
        self._prompt(self.tr('YouTube privacy notice'), '', self.tr('Close'), lambda _: None, self._youtube_notice(), info=True)

    @Slot()
    def connectYouTube(self, after=None, error=''):
        """Consent first: the whole notice, then an unticked agreement; nothing connects without it."""
        if self._youtube:
            return
        self._after_connect = after
        # The message also sits under the box, in view where the focus scrolls to it.
        agree = field('agree', 'bool', self.tr('I have read this notice and agree to it and to the YouTube Terms of Service'),
                      False, hint=error)

        def connect(values):
            # The link only while nothing interrupted since it was asked for; a late answer connects without it.
            current = after if after is not None and self._after_connect is after else None
            if values.get('agree') is not True:
                return self.connectYouTube(current, self.tr('Tick the agreement to continue, or cancel.'))
            # A consent without the link also ends an earlier agreed one, whose sign-in may have failed unreported.
            self._after_connect = (*current, True) if current is not None else None
            self.backend.submit('youtube_login', dict(
                callbackText=self.tr('DJ Digger is connected to YouTube. You can close this tab.'),
                errorText=self.tr('DJ Digger was not connected to YouTube. You can close this tab.')))
        self._prompt(self.tr('Connect YouTube'), self.tr('Read how DJ Digger handles YouTube data, then tick the agreement '
                                                         'at the end to continue in your browser.'),
                     self.tr('Continue in browser'), connect, [*self._youtube_notice(), agree], error=error,
                     focus='agree' if error else '')

    @Slot()
    def disconnectYouTube(self):
        self._interrupt('youtube_logout')

    @Slot(str)
    def openPolicy(self, name):
        """One of the fixed policy pages or playlist CSV tools, in the "Open links in" browser."""
        from .provider_imports import CSV_TOOLS
        if url := YOUTUBE_POLICIES.get(name) or {tool: url for tool, _, url in CSV_TOOLS.values()}.get(name):
            self._browse(url)

    @Slot()
    def importCsv(self):
        self._interrupt('import_csv', {})

    @Slot('QVariantList', result=bool)
    def dropFiles(self, urls):
        """A link, a folder, or a CSV or JSON file dropped on the window: a summary opens as one, a playlist export
        asks for its service."""
        from .provider_imports import PlaylistCsvError, csv_path
        # Check the URI as dropped: toLocalFile() and QUrl's tolerant parsing drop a host, query or fragment.
        dropped = [url.toEncoded().data().decode('ascii') if isinstance(url, QUrl) else str(url) for url in urls]
        if len(dropped) != 1:
            self._notify(self.tr('Drop a playlist link, a folder, or one CSV or JSON file.'), 'error')
            return False
        try:
            if re.match('https?:', dropped[0], re.I):
                return self.dropLink(dropped[0])
            if not dropped[0][:5].lower() == 'file:':
                raise PlaylistCsvError('file')  # anything else is never read as a path
            path = csv_path(dropped[0])
        except PlaylistCsvError:
            self._notify(self.tr('Only a file or folder on this computer can be added. Drop it from a local folder.'),
                         'error')
            return False
        # Only the worker may look at the disk: whatever is no CSV or JSON file must be a folder there.
        action = {'.csv': 'import_csv', '.json': 'import_summary'}.get(path.suffix.lower(), 'drop_folder')
        self._interrupt(action, {'path': str(path)})
        return True

    @Slot(str, result=bool)
    def dropLink(self, text):
        """Dropped text, only ever read as a playlist link; the worker checks it like a pasted one."""
        self._interrupt('drop_link', {'target': text.strip()})
        return True

    @Slot()
    def dragFiles(self):
        """A drag of the selected tracks began: ask which of them have a file to drag out of the window."""
        self._drag_ticket += 1
        self.backend.submit('drag_files', self._selection(ticket=self._drag_ticket))

    def _on_dragFiles(self, values):
        if values['ticket'] == self._drag_ticket and values['paths']:
            self._drag_paths = values['paths']
            self.filesReady.emit()

    @Slot(QObject)
    def dragOut(self, window):
        """Hand the files to the system as a copy: no program is ever offered to move the originals."""
        paths, self._drag_paths = self._drag_paths, []
        if not paths:
            return
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path) for path in paths])
        mime.setData(TRACK_DRAG, b'1')
        drag = QDrag(window)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)

    @Slot()
    def openInProvider(self):
        """The one selected track's own page at its service (open_provider checks its identity)."""
        self.backend.submit('open_provider', self._selection())

    @Slot(str)
    def load(self, source):
        self._interrupt('load', {'source': source})

    @Slot(str, str, str)
    def rename(self, key, field, value):
        """Edit a local file's name (renamed on disk) or artist from the table."""
        self.backend.submit('rename', dict(keys=[key], field=field, value=value, generation=self._view['generation']))

    @Slot('QVariantList')
    def deletePlaylists(self, sources):
        self._interrupt('delete_playlist', {'sources': sources})

    def _route_contains(self, token, path):
        return token in self._root_tokens and within(absolute(path), self._root_tokens[token])

    @Slot(str, result=bool)
    def directoryRouteCurrent(self, token):
        return token in self._all_tokens

    def refreshVolumes(self):
        self.backend.submit('refresh_volumes')

    def _application_state(self, state):
        if state == Qt.ApplicationState.ApplicationActive:
            self.refreshVolumes()

    def stop_volume_events(self):
        if not self._watch_native:
            return
        self._watch_native = False
        app = QGuiApplication.instance()
        app.applicationStateChanged.disconnect(self._application_state)
        if self._native_filter is not None:
            app.removeNativeEventFilter(self._native_filter)
            self._native_filter = None

    @Slot(str, result=QObject)
    def directoryModelFor(self, token):
        return self._volume_models.get(token) if token else self._folders

    @Slot(str, str, result=bool)
    def directoryLoaded(self, path, token):
        model = self._volume_models.get(token)
        return model is not None and path in model.loaded

    def _loaded_native_index(self, path):
        path = os.path.normcase(absolute(path))
        if self._mounts_pending or self._directories.is_protected(path):
            return QModelIndex()
        model = self._directories
        root = max((p for p, index in self._native_root_indexes.items()
                    if index.isValid() and within(path, p)), key=len, default=None)
        if root is None:
            return QModelIndex()
        index = QModelIndex(self._native_root_indexes[root])
        if os.path.normcase(model.filePath(index)) != root:
            return QModelIndex()
        # The path overload of QFileSystemModel.index can populate the model and emit signals.
        # Use only existing rows, including when a QML binding reevaluates during a model change.
        if path != root:
            for name in os.path.relpath(path, root).split(os.sep):
                for row in range(model.rowCount(index)):
                    child = model.index(row, 0, index)
                    if os.path.normcase(model.fileName(child)) == name:
                        index = child
                        break
                else:
                    return QModelIndex()
        return index

    @Slot(str)
    @Slot(str, str)
    def expandDirectory(self, path, token=''):
        if token:
            if self._route_contains(token, path):
                self.backend.submit('folder_children', dict(path=self.localPath(path), token=token))
            return
        index = self._loaded_native_index(path)
        if index.isValid() and self._directories.canFetchMore(index):
            self._directories.fetchMore(index)

    @Slot(str, result=QModelIndex)
    @Slot(str, str, result=QModelIndex)
    def directoryIndex(self, path, token=''):
        if token:
            model = self._volume_models.get(token)
            return model.index_for(path) if model else QModelIndex()
        return self._folders.mapFromSource(self._loaded_native_index(path))

    @Slot(str, result=bool)
    @Slot(str, str, result=bool)
    def directoryHasChildren(self, path, token=''):
        index = self.directoryIndex(path, token)
        return index.isValid() and index.model().rowCount(index) > 0

    @Slot(str, result=bool)
    @Slot(str, str, result=bool)
    def folderNeedsExpand(self, path, token=''):
        """True for a folder whose music is all in folders below it: a click opens it in the tree."""
        from .directories import NESTED
        return (not token and not self._mounts_pending and not self._directories.is_protected(absolute(path))
                and self._folders.music(self.localPath(path)) == NESTED)

    @Slot(str, str)
    @Slot(str, str, str)
    def folderAction(self, name, path, token=''):
        """A sidebar folder menu action (pin, unpin, hide_folder, unhide_folder, analyze_folder) on that folder."""
        values = {'path': self.localPath(path)}
        if token:
            values['token'] = token
        self._interrupt(name, values)

    @Slot(str, str)
    def playlistAction(self, name, source):
        """A sidebar playlist menu action (refresh, rename_playlist, duplicate_playlist, export) on that playlist."""
        self._interrupt(name, {'source': source})

    @Slot(str)
    def addToPlaylist(self, source):
        """Send the visible selected tracks in table order to an existing playlist."""
        self.backend.submit('add_to_playlist', self._selection(source=source))

    @Slot(str, result=bool)
    def isPinned(self, path):
        pins = (self._bound[pin]['path'] if pin in self._bound else pin for pin in self._pinned)
        return any(pin and self.samePath(absolute(path), absolute(pin)) for pin in pins)

    @Slot(str, result=str)
    def pinnedFolderToken(self, path):
        """Capture the live pin identity when opening a menu on a tree child."""
        path = absolute(path)
        for pin in self._pinned:
            link = self._bound.get(pin)
            if link and link['path'] and self.samePath(path, link['path']):
                return link['token']
            if pin in self._legacy and self.samePath(path, absolute(pin)):
                return self._legacy[pin]
        return ''

    @Slot(str)
    @Slot(str, str)
    def rescanFolder(self, path, token=''):
        if token:
            self.folderAction('folder_rescan', path, token)
        elif not self._mounts_pending and not self._directories.is_protected(absolute(path)):
            self._folders.rescan(self.localPath(path))

    @Slot(str)
    @Slot(str, str)
    def showFolder(self, path, token=''):
        """Open a sidebar folder itself in the file manager."""
        if token or self._mounts_pending or self._directories.is_protected(absolute(path)):
            self.folderAction('folder_reveal', path, token)
        else:
            self._show_folder(self.localPath(path))

    @staticmethod
    def _show_folder(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    @Slot(QModelIndex, str, result=bool)
    def folderMatches(self, index, text):
        """The sidebar filter keeps a folder whose name holds the text, or one holding such a folder among those read so far."""
        if not index.isValid():
            return not text
        if isinstance(index.model(), VolumeDirectoryModel):
            return index.model().matches(index, text)
        return self._folders.matches(index, text)

    @Slot(str)
    def addFolder(self, path):
        self.backend.submit('add_folder', {'path': self.localPath(path)})

    @Slot(int, str, result='QVariantList')
    def waveformColumns(self, width, key=''):
        """Levels of the loaded waveform in ``width`` columns.

        It reads the waveform held here rather than a copy from QML; ``key`` only
        makes a QML binding follow the waveform.
        """
        from ..waveform import column_levels
        return column_levels(self._waveform, width)

    @Slot(str, result=str)
    def coverFileUrl(self, value):
        try:
            path = Path(value).expanduser()
        except RuntimeError:
            return ''
        if value and path.is_absolute() and not str(path).startswith(('//', chr(92) * 2)):
            return QUrl.fromLocalFile(str(path)).toString()
        return ''

    @Slot(str, result=str)
    def localPath(self, value):
        url = QUrl(value)
        return url.toLocalFile() if url.isLocalFile() else value

    @Slot(str, str, result=bool)
    def samePath(self, first, second):
        # QFileSystemModel reports forward slashes; the backend echoes native paths.
        normalize = lambda value: os.path.normcase(os.path.normpath(self.localPath(value)))  # noqa: E731
        return bool(first) and bool(second) and normalize(first) == normalize(second)

    @Slot(str, int)
    @Slot(str, int, str)
    def openFolder(self, path, offset=0, token=''):
        values = {'path': self.localPath(path), 'offset': offset}
        if token:
            values['token'] = token
        self._interrupt('folder', values)

    # The copy slots return how many lines they copied, so the window confirms only a real copy.
    @Slot(result=int)
    def copy(self):
        # YouTube API titles and channels never leave the app (§10.5).
        rows = [r for r in self.table.picked() if not r.get('youtubeApi')]
        QGuiApplication.clipboard().setText('\n'.join(r['artist'] + ' — ' + r['title'] for r in rows))
        return len(rows)

    @Slot(str, result=int)
    def copyText(self, text):
        QGuiApplication.clipboard().setText(text)
        return int(bool(text))

    @Slot(result=int)
    def copyLinks(self):
        """Copy the selected tracks' SoundCloud links; only web addresses, like opening them."""
        from ..http import is_openable
        urls = [u for r in self.table.picked() if is_openable(u := r.get('url', ''))]
        QGuiApplication.clipboard().setText('\n'.join(urls))
        return len(urls)

    @Slot()
    def reveal(self):
        """Show the first selected local file in the system file manager."""
        row = next(iter(self.table.picked()), None)
        if row and row.get('local') and row.get('path'):
            reveal_in_file_manager(row['path'])

    @Slot(str)
    def revealFolder(self, which):
        """Show the data folder, or the folder holding the current log, in the file manager."""
        from ..logging_setup import current_log_path
        from ..paths import data_dir, log_dir
        log = current_log_path()
        folder = data_dir() if which == 'data' else log.parent if log else log_dir()
        self._show_folder(str(folder))

    @Slot(int)
    def step(self, direction):
        self.backend.submit('step', {'direction': direction})

    @Slot(str, float)
    def transport(self, operation, value=0):
        self.backend.submit('transport', dict(operation=operation, value=value))

    def media_command(self, epoch, command, *, source=None):
        if (not self.media_closing and epoch == self.media.get('epoch')
                and media_allows(self.media, command)):
            if source is not None:
                now = monotonic()
                previous = self._media_inputs.pop(command, None)
                # ponytail: Qt and MPRIS share no press ID. Pair one nearby echo until routing can supply an ID.
                if (previous and previous[0] == epoch and previous[1] != source
                        and now - previous[2] <= MEDIA_HANDOVER_SECONDS):
                    return True
                self._media_inputs[command] = (epoch, source, now)
            self.backend.submit('media', dict(epoch=epoch, command=command))
            return True
        return False

    @Slot('QVariantList', bool)
    def browserLook(self, colors, dark):
        """The colour pair and theme, for the browser extension's player panel."""
        self.backend.submit('look', dict(colors=[str(c) for c in colors], dark=bool(dark)))

    @Slot(str, 'QVariantMap', bool)
    def answer(self, ident, values, accepted):
        if ident.startswith('owned-'):  # asked here; one dropped with its view needs no answer
            if asked := self._owned.pop(ident, None):
                self._owned_answer(asked, values if accepted else None)
            return
        if ident.startswith('import-'):
            if (act := self._prompts.pop(ident, None)) and accepted:
                act(values)
            elif act:
                self._after_connect = None
            return
        if ident in self._unshare:
            asked = self._unshare[ident]
            if asked['step'] == 'confirm':
                if not accepted:
                    return self._unshare_pick(ident, asked['chosen'])  # Back, with the same ticks
                if values != {}:  # Confirmation is read-only. A delayed selection shares its ID but cannot consent.
                    return
                if monotonic() - asked['shown'] < UNSHARE_SETTLE_SECONDS:
                    return self._unshare_confirm(ident)  # a click or key from the ticking step, queued or held; ask again
                ids = asked['chosen']
            else:
                ticks = values.get('ids') if accepted else None  # the window's map of ticked id -> true
                chosen = {str(key) for key, on in ticks.items() if on is True} if isinstance(ticks, dict) else set()
                ids = [key for key in asked['ids'] if key in chosen]
                if ids and asked['action'] == 'remove':
                    asked['chosen'] = ids
                    return self._unshare_confirm(ident)
            self._unshare.pop(ident)  # one answer; a later click or key finds nothing
            # Account and IDs are the review's own, never the dialog's; nothing ticked closes it unchanged.
            self.backend.answer(ident, dict(accountId=asked['accountId'], ids=ids, action=asked['action']) if ids else None)
            return
        if ident in self._recovery:
            options = self._recovery.pop(ident)
            choice = str(values.get('choice', '')) if accepted else ''
            # Only an offered set is ever restored; anything else is a new list or no import at all.
            if choice == 'new':
                values = {'new': True}
            elif choice.isdigit() and int(choice) < len(options):
                values = {'restore': options[int(choice)]['source']}
            else:
                accepted = False
        self.backend.answer(ident, values if accepted else None)

    @Slot(str)
    def language(self, language):
        self._locale = QLocale(language)
        app = QGuiApplication.instance()
        app.removeTranslator(self._translator)
        app.removeTranslator(self._qt_translator)
        if language in LANGUAGES:
            if self._qt_translator.load(f'qtbase_{language}', QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
                app.installTranslator(self._qt_translator)
            path = Path(__file__).parent / 'translations' / f'{language}.qm'
            if self._translator.load(str(path)):
                app.installTranslator(self._translator)
        self.engine.retranslate()
        self.operationChanged.emit()
        self.acquireReportChanged.emit()
        last = self.table.columnCount() - 1
        self.table.headerDataChanged.emit(Qt.Horizontal, 0, last)
        if self.table.visible:
            self.table.dataChanged.emit(self.table.index(0, 0), self.table.index(len(self.table.visible) - 1, last))
        self.table.columnContentsChanged.emit()
        self.table._changed(stores=True)  # the store pills name their stores in the language too
        self.changed.emit()

    def _settings_read(self, _):
        # Called on the reading thread, or here when the read had already finished.
        try:
            self.event.emit('settingsRead', None)
        except RuntimeError:  # the bridge was already deleted
            pass

    @Slot(result='QVariant')
    def settings(self):
        """The checked gui.json values, or null while they are still being read off this thread."""
        if not self._stored_settings.done():
            return None
        self._settings_shown = True
        return self._stored_settings.result() or {}

    @Slot('QVariantMap')
    def saveSettings(self, values):
        # Only this fixed presentation shape is persisted. A file the window has not applied or could not read stays as it is.
        if self._settings_shown and self._stored_settings.result() is not None:
            self._settings = {k: v for k, v in values.items() if k in PRESENTATION}

    @Slot()
    def close(self):
        if self._close_timer is not None:
            return
        self.stop_media()
        self.stop_volume_events()
        self._folders.stop()
        def deadline():
            logging.getLogger(__name__).warning('Desktop shutdown exceeded the existing three-second grace')
            from ..media_processes import terminate_owned
            terminate_owned()
            os._exit(0)
        self._close_timer = threading.Timer(3.0, deadline)
        self._close_timer.daemon = True
        self._close_timer.start()
        # Tiny private settings file is written on the backend executor, not Qt.
        async def save_and_close():
            try:
                if self._settings is not None:
                    await self.backend.io(write_private_json, config_dir() / 'gui.json', self._settings)
            finally:
                await self.backend._close()
        self.backend.loop.call_soon_threadsafe(lambda: self.backend.loop.create_task(save_and_close()))

    def stop_media(self):
        self.media_closing = True
        self.media = {}
        self.media_changed.emit()
