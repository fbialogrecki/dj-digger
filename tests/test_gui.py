"""Offline contracts for the optional Qt desktop and its worker boundary."""
import itertools
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QT_QUICK_BACKEND', 'software')
pytest.importorskip('PySide6')
from PySide6.QtCore import QObject, Qt, QThread
from PySide6.QtGui import QGuiApplication, QKeySequence

from dj_digger.config import AppConfig
from dj_digger.gui.backend import Backend
from dj_digger.gui.model import TrackModel
from dj_digger.services.runtime import ApplicationServices
from dj_digger.state import TrackState


@pytest.fixture(scope='module')
def app():
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtQuickControls2 import QQuickStyle
    if QQuickStyle.name() != 'Basic':  # set once, before any module loads QML into the shared application
        QQuickStyle.setStyle('Basic')
    application = QGuiApplication.instance() or QGuiApplication([])
    if sys.platform == 'win32' and application.platformName() == 'offscreen' and not QFontDatabase.families():
        # Without a font the offscreen plugin measures every glyph as a full-width square.
        font = Path(os.environ['WINDIR']) / 'Fonts/segoeui.ttf'
        assert QFontDatabase.addApplicationFont(str(font)) >= 0
    return application


def row(key, title, bpm=120):
    return dict(key=key, title=title, artist='', genre='', bpm=bpm, keySignature='', year='',
                label='', duration=60000, status='new', stores='bandcamp', search=title)


def test_table_selection_survives_sort_and_status_updates(app):
    model = TrackModel()
    model.replace([row('b', 'Beta'), row('a', 'Alpha')])
    model.select(0)
    model.sortBy(2)
    assert model.keys() == ['b']
    assert model.data(model.index(0, 2)) == 'Alpha'
    assert model.data(model.index(1, 1), Qt.UserRole + 1)
    updated = [row('b', 'Beta'), row('a', 'Alpha')]
    updated[0]['status'] = 'got'
    model.update_rows(updated)
    assert model.keys() == ['b']
    model.filter('', {'statuses': ['new', 'played', 'opened']})
    assert model.rowCount() == 1
    assert model.keys() == []
    assert model.thread() == QThread.currentThread()


def test_table_literal_text_and_numeric_sort(app):
    model = TrackModel()
    model.replace([row('1', '<img src="http://127.0.0.1/private">', 99), row('2', 'Other', 120)])
    model.sortBy(4)
    assert model.data(model.index(0, 2)).startswith('<img')
    model.filter('other', {'stores': ['bandcamp']})
    assert model.rowCount() == 1
    assert model.visible[0]['key'] == '2'


def test_table_visible_width_samples_and_header_names(app):
    model = TrackModel()
    model.replace([row('1', 'Short', 99), row('2', 'A much longer title', 120.5), row('3', 'Mid', 100)])
    assert set(model.columnTexts(2)) == {'Short', 'A much longer title', 'Mid'}
    assert '120.5' in model.columnTexts(4)
    assert 'New' in model.columnTexts(0)
    # A played track keeps its listening history visible; long mixes count hours.
    played = [row('1', 'Short', 99), dict(row('2', 'Mix', 120), status='played', duration=8408000)]
    model.replace(played)
    assert model.data(model.index(1, 0)) == 'Played' and model.data(model.index(1, 8)) == '2:20:08'
    assert model.data(model.index(0, 8)) == '1:00'
    model.filter('short', {})
    assert model.columnTexts(2) == ['Short']
    assert model.columnTexts(42) == model.columnTexts(-1) == []
    assert model.headerName(9) == 'Stores' and model.headerName(11) == 'Comment' and model.headerName(12) == '#' and model.headerName(13) == ''
    assert model.headerName(2) == 'Track name'
    assert TrackModel().columnTexts(2) == []


def file_drop_events(point, mime):
    """Enter, move and drop of ``mime`` at the scene ``point``, as a file manager sends them."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
    actions = (Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    try:  # PySide6 6.12 deprecates the QPoint form, the only one 6.10 and 6.11 have
        drag = [QDragEnterEvent(QPointF(point), *actions), QDragMoveEvent(QPointF(point), *actions)]
    except TypeError:
        drag = [QDragEnterEvent(point, *actions), QDragMoveEvent(point, *actions)]
    return [*drag, QDropEvent(QPointF(point), *actions)]


def wait_event(events, kind):
    while True:
        received, value = events.get(timeout=10)
        if received == 'error':
            pytest.fail(value['text'])
        if received == kind:
            return value


@pytest.fixture
def backend(tmp_path, monkeypatch):
    for name in ('XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(name, str(tmp_path / name))
    events = queue.Queue()
    def factory():
        return ApplicationServices(state=TrackState(tmp_path / 'test.sqlite'), config=AppConfig(tmp_path / 'config.json'))
    backend = Backend(lambda kind, value: events.put((kind, value)), factory)
    backend.submit('start')
    wait_event(events, 'ready')
    yield backend, events
    if backend.thread.is_alive():
        backend.close()
        backend.thread.join(timeout=10)
    assert not backend.thread.is_alive()


def test_backend_empty_folder_and_shutdown(backend, tmp_path):
    worker, events = backend
    folder = tmp_path / 'music'
    folder.mkdir()
    worker.submit('folder', {'path': str(folder)})
    view = wait_event(events, 'view')
    assert view['rows'] == []
    assert view['title'] == str(folder)
    worker.close()
    wait_event(events, 'closed')
    worker.thread.join(timeout=2)
    assert not worker.thread.is_alive()


def test_a_folder_row_is_renamed_on_disk_and_its_artist_set_in_place(backend, tmp_path):
    worker, events = backend
    folder = tmp_path / 'music'
    folder.mkdir()
    (folder / 'Song - Artist.wav').write_bytes(b'fixture')
    worker.submit('folder', {'path': str(folder)})
    view = wait_event(events, 'view')
    [first] = view['rows']
    assert (first['title'], first['artist'], first['status'], first['local']) == ('Song - Artist', 'Song', 'new', True)
    target = dict(keys=[first['key']], generation=view['generation'])
    worker.submit('rename', dict(target, field='title', value='Artist - Song'))
    [renamed] = wait_event(events, 'rows')['rows']
    assert (renamed['key'], renamed['title'], renamed['artist']) == (first['key'], 'Artist - Song', 'Artist')
    assert sorted(p.name for p in folder.iterdir()) == ['Artist - Song.wav']
    worker.submit('rename', dict(target, field='artist', value='Someone Else'))
    assert wait_event(events, 'rows')['rows'][0]['artist'] == 'Someone Else'
    worker.submit('rename', dict(target, field='artist', value=''))
    assert wait_event(events, 'rows')['rows'][0]['artist'] == 'Artist'
    worker.submit('rename', dict(target, field='title', value='../outside'))
    while (event := events.get(timeout=10))[0] != 'error':
        pass
    assert 'file name' in event[1]['text']
    assert sorted(p.name for p in folder.iterdir()) == ['Artist - Song.wav']


def test_added_folder_is_opened_and_saved_without_duplicates(backend, tmp_path):
    worker, events = backend
    folder = tmp_path / 'DJ Sets'
    folder.mkdir()
    for _ in range(2):
        worker.submit('add_folder', {'path': str(folder)})
        assert wait_event(events, 'sidebar')['pinned'] == [str(folder)]
        assert wait_event(events, 'view')['title'] == str(folder)
        wait_event(events, 'folder')
    assert AppConfig(tmp_path / 'config.json').pinned_directories == [str(folder)]
    hidden = tmp_path / '.hidden'
    hidden.mkdir()
    worker.submit('add_folder', {'path': str(hidden)})
    kind, value = events.get(timeout=10)
    assert kind == 'error' and 'visible folder' in value['text']
    assert worker.services.config.pinned_directories == [str(folder)]


def test_pinned_folders_lead_sidebar_roots_after_add_folder_and_restart(app, tmp_path, monkeypatch):
    from PySide6.QtCore import QUrl
    from PySide6.QtTest import QTest

    from dj_digger.gui.bridge import Bridge

    for name in ('XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(name, str(tmp_path / name))
    home = tmp_path.resolve() / 'home'
    for name in ('Downloads', 'Music', 'B', 'A'):
        (home / name).mkdir(parents=True)

    def services():
        return ApplicationServices(state=TrackState(tmp_path / 'test.sqlite'), config=AppConfig(tmp_path / 'config.json'))

    def start():
        sent = []
        bridge = Bridge(None, backend_factory=lambda emit: Backend(lambda kind, value: (sent.append(kind), emit(kind, value)), services),
                        home_path=home)
        wait(bridge, lambda: 'sidebar' in sent)
        return bridge

    def wait(bridge, done):
        deadline = time.monotonic() + 10
        while not done() and time.monotonic() < deadline:
            QTest.qWait(10)
        assert done()

    def stop(bridge):
        bridge.backend.close()
        bridge.backend.thread.join(timeout=10)
        assert not bridge.backend.thread.is_alive()

    def root(name, kind='custom'):
        return dict(path=str(home / name), kind=kind)

    defaults = [root('Downloads', 'downloads'), root('Music', 'music')]
    bridge = start()
    try:
        assert bridge.directoryRoots == defaults
        # Added folders come first in the order they were saved, before both defaults.
        steps = (('B', [root('B'), *defaults]), ('A', [root('B'), root('A'), *defaults]),
                 # Pinning Music moves it, once and still as Music, to its saved place.
                 ('Music', [root('B'), root('A'), root('Music', 'music'), root('Downloads', 'downloads')]))
        for name, expected in steps:
            bridge.addFolder(QUrl.fromLocalFile(str(home / name)).toString())
            wait(bridge, lambda: bridge.directoryRoots == expected)
    finally:
        stop(bridge)
    assert AppConfig(tmp_path / 'config.json').pinned_directories == [str(home / name) for name in ('B', 'A', 'Music')]
    # A restart reads the saved list from config and shows the same roots from the startup sidebar.
    bridge = start()
    try:
        wait(bridge, lambda: bridge.directoryRoots == expected)
    finally:
        stop(bridge)


def test_pinned_default_folders_keep_their_kind(app, tmp_path):
    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass

        def submit(self, *args):
            pass

    home = tmp_path / 'home'
    downloads, music, sets = home / 'Downloads', home / 'Music', home / 'Sets'
    for folder in (downloads, music, sets, home / '.hidden'):
        folder.mkdir(parents=True)
    bridge = Bridge(None, backend_factory=PassiveBackend, home_path=home)

    def roots(pinned, hidden=()):
        bridge.receive('sidebar', {'items': [], 'pinned': pinned, 'hidden': list(hidden)})
        return [(Path(root['path']), root['kind']) for root in bridge.directoryRoots]

    # Spellings of one folder are one root; the first accepted one keeps the place and the default's kind.
    assert roots(['', str(sets), str(music) + os.sep, str(sets / '..' / 'Music'), str(home / '.hidden')]) == [
        (sets, 'custom'), (music, 'music'), (downloads, 'downloads')]
    # A hidden folder stays out whether pinned or default.
    assert roots([str(music), str(sets)], hidden=[str(music)]) == [(sets, 'custom'), (downloads, 'downloads')]
    # Downloads wins when Downloads and Music are one folder.
    bridge._default_roots = [str(music), str(music)]
    assert roots([]) == roots([str(music)]) == [(music, 'downloads')]
    # Without a Downloads location, Music is still Music.
    bridge._default_roots = ['', str(music)]
    assert roots([str(sets)]) == [(sets, 'custom'), (music, 'music')]
    assert roots([str(music), str(sets)]) == [(music, 'music'), (sets, 'custom')]


def test_stale_folder_results_do_not_replace_new_view(backend, tmp_path):
    worker, events = backend
    entered, release = threading.Event(), threading.Event()
    def page(folder, offset, *, cancel):
        if folder.name == 'old':
            entered.set()
            assert release.wait(5)
        return [], [], 0, []
    worker.local.page = page
    worker.submit('folder', {'path': str(tmp_path / 'old')})
    assert entered.wait(5)
    worker.submit('folder', {'path': str(tmp_path / 'new')})
    view = wait_event(events, 'view')
    assert view['title'].endswith('new')
    release.set()
    # Closing joins pending workers, so a late result cannot escape the assertion.
    worker.close()
    wait_event(events, 'closed')
    while not events.empty():
        kind, value = events.get_nowait()
        assert kind != 'view' or value['title'].endswith('new')


def test_shutdown_dismisses_pending_confirmation(backend):
    worker, events = backend
    worker.submit('dig')
    question = wait_event(events, 'question')
    worker.close()
    wait_event(events, 'closed')
    assert question['id'] not in worker.questions


def isolated_desktop_paths(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               LOCALAPPDATA=str(tmp_path / 'local'), APPDATA=str(tmp_path / 'roaming'),
               QT_QPA_PLATFORM='offscreen')
    for name in ('XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'):
        env[name] = str(tmp_path / name)
    log_dir = tmp_path / 'local/dj-digger/Logs' if sys.platform == 'win32' else (
        tmp_path / 'Library/Logs/dj-digger' if sys.platform == 'darwin' else Path(env['XDG_STATE_HOME']) / 'dj-digger')
    return env, log_dir


@pytest.mark.parametrize('failure', [None, 'window', 'services', 'unread'])
def test_gui_startup_boundaries_with_temporary_state(tmp_path, failure):
    import re

    env, log_dir = isolated_desktop_paths(tmp_path)
    # 'unread' quits through the real shutdown while gui.json is still being read, so the file must stay as it was.
    stored = Path(env['XDG_CONFIG_HOME']) / 'dj-digger/gui.json'
    if failure == 'unread':
        stored.parent.mkdir(parents=True)
        stored.write_text(json.dumps({'theme': 'contrast', 'sidebarWidth': 265}), encoding='utf-8')
        before = stored.read_bytes()
    source = """
import logging, sys
from functools import partial
from dj_digger.gui import main

def fail(*args, **kwargs):
    raise ValueError('SYNTHETIC_PRIVATE_STARTUP_DETAIL')

if sys.argv[1] == 'window':
    from PySide6 import QtQml
    QtQml.QQmlApplicationEngine = fail
elif sys.argv[1] == 'services':
    from dj_digger.gui import backend
    backend.Backend = partial(backend.Backend, services_factory=fail)
elif sys.argv[1] == 'unread':
    import threading
    import dj_digger.gui
    dj_digger.gui.read_presentation = lambda path: threading.Event().wait()
code = main()
logging.getLogger('urllib3.connectionpool').warning('dependency-after-exit')
raise SystemExit(code)
"""
    command = [sys.executable, '-c', source, failure or 'success', '--smoke-test']
    result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=20)
    assert result.returncode == (1 if failure == 'window' else 0), result.stderr
    for error in ('TypeError', 'ReferenceError', 'failed to load'):
        assert error not in result.stderr, result.stderr
    log = ''.join(path.read_text(encoding='utf-8') for path in (log_dir / 'daily').glob('*.log'))
    if failure is None:
        config = Path(env['XDG_CONFIG_HOME']) / 'dj-digger'
        assert json.loads((config / 'gui.json').read_text())['theme'] == 'system'
        assert json.loads((config / 'config.json').read_text())['log_level'] == 'INFO'
        assert 'Starting dj-digger' in log and 'dependency' not in log
    if failure == 'unread':
        assert stored.read_bytes() == before and not result.stderr, result.stderr
    assert 'SYNTHETIC_PRIVATE_STARTUP_DETAIL' not in log + result.stderr
    phases = ['window'] if failure == 'window' else ['window', 'services']
    for phase in phases:
        lines = [line for line in log.splitlines() if 'Desktop startup ' in line and f'phase={phase}' in line]
        start, end = lines
        run, startup = re.search(r'run=([a-f0-9]{8}).*started: startup=([a-f0-9]{8})', start).groups()
        outcome = 'failed type=ValueError' if failure == phase else 'ready'
        assert f'run={run}' in end and f'ended: startup={startup} phase={phase} outcome={outcome} elapsed=' in end
    assert 'Stopping dj-digger; uptime=' in log


def test_fresh_gui_startup_uses_the_saved_log_level(tmp_path):
    env, log_dir = isolated_desktop_paths(tmp_path)
    config = Path(env['XDG_CONFIG_HOME']) / 'dj-digger/config.json'
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({'log_level': 'WARNING', 'onboarded': True}))
    source = """
import logging, sys
from dj_digger.gui import main
code = main()
logging.getLogger('urllib3.connectionpool').warning('dependency-after-exit')
raise SystemExit(code)
"""
    result = subprocess.run([sys.executable, '-c', source, '--smoke-test'], env=env, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    log = ''.join(path.read_text(encoding='utf-8') for path in (log_dir / 'daily').glob('*.log'))
    assert not any(marker in log for marker in ('Starting dj-digger', 'Desktop startup ended', 'Stopping dj-digger'))
    assert 'dependency' not in log
    assert json.loads(config.read_text())['log_level'] == 'WARNING'


def test_finished_progress_emits_redraw_even_if_row_data_is_unchanged(app):
    model = TrackModel()
    rows = [row('1', 'Track')]
    model.replace(rows)
    redraws = []
    model.dataChanged.connect(lambda *args: redraws.append(args))
    model.update_progress({'1': 0.5})
    first, last, *_ = redraws[-1]
    assert (first.column(), last.column()) == (0, model.columnCount()-1)
    assert model.data(model.index(0, 0)) == '50%'
    redraws.clear()
    model.update_rows(rows)
    assert redraws
    assert model.progress == {}


def test_packaged_window_icon_loads(app):
    from PySide6.QtGui import QIcon
    icon = QIcon(str(Path('dj_digger/gui/qml/icons/app.png').resolve()))
    assert not icon.isNull() and icon.availableSizes()[0].width() == 256


def test_cli_does_not_import_optional_qt():
    result = subprocess.run([sys.executable, '-c',
                             'import sys; import dj_digger.cli; assert not any(k.startswith("PySide6") for k in sys.modules)'],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def online_rows(count):
    from dj_digger.models import LinkRecord, Track
    from dj_digger.rows import Row
    result = []
    for i in range(count):
        track = Track(f'Track {i}', f'https://soundcloud.com/example/track{i}', id=i+1)
        records = [LinkRecord(store, track, f'https://{store}.com/track/{i}', '')
                   for store in ('bandcamp', 'beatport')]
        result.append(Row(i, track, records))
    return result


def test_open_uses_only_selected_store(backend):
    worker, events = backend
    worker.rows = online_rows(1)
    opened = []
    worker.services.opening.open_one = lambda url, *args: opened.append(url)
    worker.submit('open', {'keys': ['1'], 'generation': 0, 'stores': ['beatport']})
    wait_event(events, 'rows')
    assert opened == ['https://beatport.com/track/0']


def test_mark_and_undo_update_statuses_without_reloading_the_crate(backend):
    worker, events = backend
    worker.rows = online_rows(3)
    worker.services.library.load = lambda source: pytest.fail('a mark must not reload the crate')
    worker.submit('mark', {'keys': ['1', '3'], 'generation': 0, 'status': 'got'})
    marked = wait_event(events, 'rowPatch')['patches']
    assert marked == {'1': {'status': 'got'}, '3': {'status': 'got'}}
    worker.submit('undo', {})
    assert wait_event(events, 'rowPatch')['patches'] == {'1': {'status': 'new'}, '3': {'status': 'new'}}


def test_cancel_bulk_open_has_no_browser_side_effect(backend):
    worker, events = backend
    worker.rows = online_rows(21)
    opened = []
    worker.services.opening.open_one = lambda url, *args: opened.append(url)
    # Ten links open without a prompt; the eleventh asks first, naming how many tabs.
    worker.submit('open', {'keys': [str(i) for i in range(1, 22)], 'generation': 0})
    question = wait_event(events, 'question')
    assert question['fields'][0]['args'] == [21] and question['fields'][-1]['kind'] == 'log' and question['ok'] == 'Open'
    worker.answer(question['id'], None)
    assert wait_event(events, 'message')['text'] == 'Cancelled'
    assert not opened


@pytest.mark.parametrize('title,base_name,subfolder,count,local', [
    ('Warehouse / Session: 01', 'Downloads', 'Warehouse Session 01', 1, False),
    ('Warehouse / Session: 01', 'Downloads', 'Warehouse Session 01', 2, False),
    ('Warehouse / Session: 01', 'Downloads', 'Warehouse Session 01', 1, True),
    ('Warehouse Session 01', 'warehouse session 01', '', 1, False),
    ('', 'Downloads', '', 1, False),
])
def test_download_uses_playlist_folder(backend, tmp_path, title, base_name, subfolder, count, local):
    from dj_digger.crate_models import CrateRecord

    worker, events = backend
    worker.rows = online_rows(count)
    worker.record = CrateRecord(source='playlist', title=title)
    base = tmp_path / base_name
    worker.services.config.download_directory = str(base)
    worker.services.config.first_run = False
    for row in worker.rows:
        row.track.downloadable = True
        row.track.has_downloads_left = True
        if local:
            source = tmp_path / 'existing.wav'
            source.write_bytes(b'audio')
            row.track.local_path = str(source)

    class Client:
        def download_track(self, track, directory, **kwargs):
            assert not local
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f'{track.id}.wav'
            path.write_bytes(b'audio')
            return path

        def close(self):
            pass

    worker.services._client = Client()
    keys = [row.track.key for row in worker.rows]
    worker.submit('download', {'keys': keys, 'generation': worker.generation})
    wait_event(events, 'rows')
    expected = base / subfolder if subfolder else base
    paths = worker.services.state.db.all_track_local_files()
    for key in keys:
        assert worker.services.state.get(key) == 'got'
        assert Path(paths[key]).parent == expected
        assert Path(paths[key]).read_bytes() == b'audio'


@pytest.mark.parametrize('choice', ['retry', 'open'])
def test_failed_downloads_end_in_results_with_retry_or_open(backend, tmp_path, choice):
    from dj_digger.soundcloud import SoundCloudError

    worker, events = backend
    worker.rows = online_rows(1)
    worker.services.config.download_directory = str(tmp_path)
    worker.services.config.first_run = False
    [row] = worker.rows
    row.track.downloadable = True
    row.track.has_downloads_left = True
    calls, opened = [], []
    worker.services.opening.open_one = lambda url, *args: opened.append(url)

    class Client:
        def download_track(self, track, directory, **kwargs):
            calls.append(track.key)
            if len(calls) == 1:
                raise SoundCloudError('the file went away')
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f'{track.id}.wav'
            path.write_bytes(b'audio')
            return path

        def close(self):
            pass

    worker.services._client = Client()
    worker.submit('download', {'keys': [row.track.key], 'generation': worker.generation})
    question = wait_event(events, 'question')
    assert question['title'] == 'Download results'
    assert 'the file went away' in question['fields'][0]['value']
    worker.answer(question['id'], {'next': choice})
    while wait_event(events, 'busy')['value']:
        pass
    if choice == 'retry':
        assert calls == [row.track.key] * 2 and worker.services.state.get(row.track.key) == 'got'
    else:
        assert calls == [row.track.key] and opened == [row.track.permalink_url]


def test_cancel_in_gates_need_you_stops_the_whole_download(backend, tmp_path):
    from dj_digger.gate_models import GateCaptchaRequired
    from dj_digger.models import LinkRecord
    from dj_digger.services.downloads import FileBatchResult

    worker, events = backend
    from dj_digger.soundcloud import SoundCloudError

    worker.rows = online_rows(2)
    worker.services.config.download_directory = str(tmp_path)
    worker.services.config.first_run = False
    row, gone = worker.rows
    row.records = [LinkRecord('gate', row.track, 'https://hypeddit.com/track/abc', '')]
    row.track.purchase_url = 'https://hypeddit.com/track/abc'
    gone.track.downloadable = gone.track.has_downloads_left = True

    class Client:
        def download_track(self, track, directory, **kwargs):
            if track.key == gone.track.key:
                raise SoundCloudError('the gate page no longer exists')
            raise GateCaptchaRequired('Hypeddit CAPTCHA requires browser completion')

        def close(self):
            pass

    def finish_gates(items, directory, cancel, *, config, status=None, attend=None, progress=None):
        attend({key: 'the gate wants a CAPTCHA solved' for key in (t.key for t, _url in items)})
        return FileBatchResult()

    worker.services._client = Client()
    worker.services.downloads.finish_gates = finish_gates
    worker.submit('download', {'keys': [row.track.key, gone.track.key], 'generation': worker.generation})
    question = wait_event(events, 'question')
    assert question['title'] == 'Gates need you'
    worker.answer(question['id'], None)
    asked = []
    while True:
        kind, value = events.get(timeout=10)
        asked += [value['title']] if kind == 'question' else []
        if kind == 'busy' and not value['value']:
            break
    assert asked == [], "no Download results after Cancel"


def test_form_reopens_with_entered_values_until_valid(backend, tmp_path):
    worker, events = backend
    # Settings validation keeps what was typed instead of dropping the dialog.
    worker.submit('settings', {})
    question = wait_event(events, 'question')
    browser = next(f for f in question['fields'] if f['name'] == 'browser')
    assert browser['kind'] == 'choice' and browser['options'][0] == ['', 'System default']
    assert [o[0] for o in browser['options']].count('') == 1, "System default is offered once"
    answer = {f['name']: f['value'] for f in question['fields']}
    answer.update(user_email='not-an-email', user_name='Digger', download_directory=str(tmp_path))
    worker.answer(question['id'], answer)
    retry = wait_event(events, 'question')
    assert retry['error'] == 'Enter a valid email' and retry['title'] == 'Preferences'
    assert {f['name']: f['value'] for f in retry['fields']}['user_name'] == 'Digger'
    worker.answer(retry['id'], dict(answer, user_email='dj@example.com'))
    wait_event(events, 'dismiss')
    wait_event(events, 'sidebar')
    assert worker.services.config.user_email == 'dj@example.com'


def settings_answer(worker, events, tmp_path, **changes):
    worker.submit('settings', {})
    question = wait_event(events, 'question')
    answer = {f['name']: f['value'] for f in question['fields']}
    worker.answer(question['id'], dict(answer, download_directory=str(tmp_path), **changes))
    return question


def test_settings_save_and_apply_every_log_level_in_the_same_run(backend, tmp_path):
    import logging

    from dj_digger.config import LOG_LEVELS
    from dj_digger.logging_setup import DiagnosticHandler, configure_logging
    worker, events = backend
    path = configure_logging('INFO', str(tmp_path / 'desktop.log'))
    handler = next(h for h in logging.getLogger().handlers if isinstance(h, DiagnosticHandler))
    previous = 'INFO'
    for level in [*LOG_LEVELS, 'INFO']:
        question = settings_answer(worker, events, tmp_path, log_level=level)
        names = [f['name'] for f in question['fields']]
        assert names[names.index('log_level') - 2:names.index('log_level')] == ['section_diagnostics', 'check_updates']
        choice = question['fields'][names.index('log_level')]
        assert (choice['kind'], choice['label'], choice['value']) == ('choice', 'Log level', previous)
        # Saved as the logging name, read as what it records.
        assert [value for value, _ in choice['options']] == LOG_LEVELS
        assert dict(choice['options'])['DEBUG'] == 'Detailed (for bug reports)' and dict(choice['options'])['INFO'] == 'Normal'
        wait_event(events, 'sidebar')
        assert json.loads((tmp_path / 'config.json').read_text())['log_level'] == worker.services.config.log_level == level
        assert handler.level == getattr(logging, level)
        previous = level
    assert path.read_text().count('Starting dj-digger') == 1
    assert next(h for h in logging.getLogger().handlers if isinstance(h, DiagnosticHandler)) is handler


@pytest.mark.parametrize('fail_export', [False, True], ids=['saved', 'write-failed'])
def test_export_decks_interleave_with_a_preferences_log_level_save(backend, tmp_path, monkeypatch, fail_export):
    import logging
    import wave

    from dj_digger import config as config_module
    from dj_digger import export
    from dj_digger.decks import DECK_GROUPS, Profile
    from dj_digger.logging_setup import DiagnosticHandler, configure_logging
    from dj_digger.models import Track
    from dj_digger.rows import Row

    worker, events = backend
    config, accounts = worker.services.config, worker.services.accounts
    old_decks = list(config.export_decks)
    assert run_in(worker, worker.io(accounts.save_preferences, {'export_decks': old_decks})).result(timeout=10)
    configure_logging('INFO', str(tmp_path / 'desktop.log'))
    handler = next(h for h in logging.getLogger('dj_digger').handlers if isinstance(h, DiagnosticHandler))
    track_path = tmp_path / 'fixture.wav'
    with wave.open(str(track_path), 'wb') as audio:
        audio.setparams((2, 2, 44100, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\0' * 1764)
    track = Track('Fixture audio', '', id=1, local_path=str(track_path))
    worker.rows = [Row(0, track, [])]
    monkeypatch.setattr(export, 'probe', lambda *_args: dict(Profile('wav', bits=16, rate=44100).media(), duration=.01))

    group = next(i for i, group in enumerate(DECK_GROUPS) if 'XDJ-AERO' in group)
    decks = list(DECK_GROUPS[group])
    prefs_writing, release, export_saving = (threading.Event() for _ in range(3))
    write, save = config_module.write_private_json, accounts.save_preferences

    def controlled_write(path, payload, **kwargs):
        if path == config.path:
            if payload['export_decks'] == old_decks and payload['log_level'] == 'DEBUG':
                prefs_writing.set()
                assert release.wait(10)
            if fail_export and payload['export_decks'] == decks:
                raise OSError('fixture write refused')
        return write(path, payload, **kwargs)

    def capture_patch(values):
        if 'export_decks' in values:
            assert values == {'export_decks': decks}
            assert threading.current_thread() is not worker.thread
            export_saving.set()
        return save(values)

    monkeypatch.setattr(config_module, 'write_private_json', controlled_write)
    monkeypatch.setattr(accounts, 'save_preferences', capture_patch)
    exporting = run_in(worker, worker.dispatch('export', {'keys': [track.key], 'generation': worker.generation}))
    form = wait_event(events, 'question')
    assert form['title'] == 'Export audio'
    settings_answer(worker, events, tmp_path, log_level='DEBUG')
    try:
        assert prefs_writing.wait(10)
        worker.answer(form['id'], dict(decks=[str(group)], format='auto', folder=str(tmp_path), mode='copy'))
        assert export_saving.wait(10)
        saved = json.loads(config.path.read_text())
        assert saved['export_decks'] == config.export_decks == old_decks
        assert saved['log_level'] == config.log_level == 'INFO' and handler.level == logging.INFO
    finally:
        release.set()

    review = wait_event(events, 'question')
    assert review['title'] == 'Review export'
    lines = next(f for f in review['fields'] if f['name'] == 'decks')['value'].splitlines()
    assert 'Plays on: ' + ', '.join(decks) in lines
    saved = json.loads(config.path.read_text())
    assert saved['export_decks'] == config.export_decks == (old_decks if fail_export else decks)
    assert saved['log_level'] == config.log_level == 'DEBUG' and handler.level == logging.DEBUG
    worker.answer(review['id'], None)
    exporting.result(timeout=10)


def test_settings_reject_an_unknown_log_level(backend, tmp_path):
    worker, events = backend
    settings_answer(worker, events, tmp_path, log_level='TRACE')
    retry = wait_event(events, 'question')
    assert retry['error'] == 'Log level'
    assert worker.services.config.log_level == 'INFO'


def test_cart_version_setting_defaults_saves_reloads_and_reaches_the_cart_batch(backend, tmp_path, monkeypatch):
    from dj_digger.cart_models import CartBatchOutcome
    from dj_digger.stores import bandcamp
    worker, events = backend
    question = settings_answer(worker, events, tmp_path, cart_version='original')
    names = [f['name'] for f in question['fields']]
    choice = question['fields'][names.index('cart_version')]
    assert names.index('section_gates') < names.index('cart_version') < names.index('section_folders')
    assert (choice['kind'], choice['value']) == ('choice', 'extended')
    assert choice['options'] == [['extended', 'Extended Mix'], ['original', 'Original Mix']]
    wait_event(events, 'sidebar')
    assert json.loads((tmp_path / 'config.json').read_text())['cart_version'] == 'original'
    assert AppConfig(tmp_path / 'config.json').cart_version == 'original'
    worker.submit('settings', {})
    reopened = wait_event(events, 'question')
    assert next(f for f in reopened['fields'] if f['name'] == 'cart_version')['value'] == 'original'
    worker.answer(reopened['id'], None)
    settings_answer(worker, events, tmp_path, cart_version='remix')
    retry = wait_event(events, 'question')
    assert retry['error'] == 'Track version to add to the cart'
    worker.answer(retry['id'], None)
    assert worker.services.config.cart_version == 'original'

    # The real session reads the saved choice per batch; only its browser steps are faked.
    session, seen = worker.services.cart, []
    async def pages(count=2):
        return []
    async def preflight(requests, pages, cancel, progress):
        seen.append(bandcamp.CART_VERSION.get())
        return CartBatchOutcome(())
    monkeypatch.setattr(session, '_work_pages', pages)
    monkeypatch.setattr(session, '_preflight_batch', preflight)
    worker.rows = online_rows(1)
    worker.submit('cart', {'keys': ['1'], 'generation': 0})
    worker.answer(wait_event(events, 'question')['id'], None)
    assert seen == ['original']


def test_a_failed_settings_save_has_no_partial_effect(backend, tmp_path, monkeypatch):
    import logging

    from dj_digger.logging_setup import DiagnosticHandler, configure_logging
    worker, events = backend
    configure_logging('INFO', str(tmp_path / 'desktop.log'))
    handler = next(h for h in logging.getLogger().handlers if isinstance(h, DiagnosticHandler))
    worker.services.config.first_run = True
    saved = (tmp_path / 'config.json').read_text()
    def refuse(*args, **kwargs):
        raise OSError('read-only')
    monkeypatch.setattr('dj_digger.config.write_private_json', refuse)
    settings_answer(worker, events, tmp_path, log_level='DEBUG', user_name='Changed')
    assert next_of(events, 'error', 'presentation')[1] == {'text': 'Could not save preferences'}
    config = worker.services.config
    assert (config.log_level, config.user_name, config.first_run) == ('INFO', 'Music Listener', True)
    assert (tmp_path / 'config.json').read_text() == saved
    assert handler.level == logging.INFO


def test_a_cancelled_settings_save_still_lands_and_applies(backend, tmp_path, monkeypatch):
    import logging
    import threading

    from dj_digger import config as config_module
    from dj_digger.logging_setup import DiagnosticHandler, configure_logging
    worker, _ = backend
    configure_logging('INFO', str(tmp_path / 'desktop.log'))
    handler = next(h for h in logging.getLogger().handlers if isinstance(h, DiagnosticHandler))
    entered, release, real = threading.Event(), threading.Event(), config_module.write_private_json
    def slow(*args, **kwargs):
        entered.set()
        release.wait(10)
        return real(*args, **kwargs)
    monkeypatch.setattr(config_module, 'write_private_json', slow)
    future = run_in(worker, worker.io(worker.services.accounts.save_preferences, {'log_level': 'DEBUG'}))
    assert entered.wait(10)
    future.cancel()
    release.set()
    deadline = time.monotonic() + 10
    while worker.services.config.log_level != 'DEBUG' and time.monotonic() < deadline:
        time.sleep(.01)
    assert json.loads((tmp_path / 'config.json').read_text())['log_level'] == 'DEBUG'
    assert handler.level == logging.DEBUG


def test_settings_show_placeholder_email_as_empty(backend, tmp_path):
    from dj_digger.config import DEFAULT_EMAIL
    worker, events = backend
    for _ in range(2):
        worker.submit('settings', {})
        question = wait_event(events, 'question')
        answer = {f['name']: f['value'] for f in question['fields']}
        # A placeholder shown here would fail validation on every save.
        assert answer['user_email'] == ''
        worker.answer(question['id'], dict(answer, download_directory=str(tmp_path)))
        wait_event(events, 'sidebar')
        # The same spelling of "no email" the TUI saves.
        assert json.loads((tmp_path / 'config.json').read_text())['user_email'] == DEFAULT_EMAIL


def test_add_playlist_lists_the_import_at_once_and_fills_it_as_tracks_arrive(backend):
    from dj_digger.models import Crate, Track

    worker, events = backend
    received = []

    class Collection:
        def collect(self, target, options, generation, export_format, export_path, cancel, progress, on_tracks=None):
            received.append(target)
            progress('Fetching tracks', 1, 2)
            on_tracks(Crate(source=target, tracks=[Track('One', 'https://soundcloud.com/a/one', id=1)], title='Set'))
            progress('Fetching tracks', 2, 2)
            return type('Result', (), {'record': None})()

    worker.services._collection = Collection()
    worker.submit('dig', {})
    question = wait_event(events, 'question')
    assert question['fields'][0]['label'] == 'Paste a playlist link from SoundCloud, YouTube or YouTube Music'
    for typed in ('my-saved-page.html', 'https://soundcloud.com.evil/a', 'javascript:alert(1)', 'ftp://www.youtube.com/playlist?list=x'):
        worker.answer(question['id'], {'target': typed})
        question = wait_event(events, 'question')
        assert question['error'] == 'Paste a playlist link from SoundCloud, YouTube, YouTube Music, Spotify or TIDAL'
    url = 'https://soundcloud.com/a/sets/b'
    worker.answer(question['id'], {'target': f'  {url}  '})
    seen = []
    while not seen or seen[-1][0] != 'sidebar' or seen[-1][1]['items'][:1] == [dict(title='Set', source=url, pending=True)] \
            or any(item.get('pending') for item in seen[-1][1]['items']):
        kind, value = events.get(timeout=10)
        assert kind != 'error', value
        seen.append((kind, value))
    assert received == [url]
    sidebars = [value['items'] for kind, value in seen if kind == 'sidebar']
    assert sidebars[0][0] == dict(title=url, source=url, pending=True)
    assert dict(title='Set', source=url, pending=True) in sidebars[1]
    views = [value for kind, value in seen if kind == 'view']
    assert [len(view['rows']) for view in views[:2]] == [0, 1] and views[1]['source'] == url
    # Nothing was saved, so the half-filled view is withdrawn; the progress line clears.
    assert views[-1]['title'] == ''
    progress = [value for kind, value in seen if kind == 'importProgress']
    assert progress[0] == dict(stage='Fetching tracks', done=1, total=2) and progress[-1] == {}


def next_of(events, *kinds):
    while (event := events.get(timeout=10))[0] not in kinds:
        pass
    return event


class FakeLink:
    """A listener stand-in: the browsers that said hello, and a connection() that records waits."""

    def __init__(self, *hellos, publish_player=lambda state: None):
        self.publish_player = publish_player
        self.waited = []
        self._connections = [type('Connection', (), dict(compatible=h.get('protocol') == 1, last_active=i, hello=h))()
                             for i, h in enumerate(hellos)]

    def connections(self):
        return self._connections

    def connection(self, timeout):
        self.waited.append(timeout)

    def close(self):
        pass


@pytest.fixture
def extension(backend, tmp_path, monkeypatch):
    """The Connect-browser dialog without touching the real HOME: a fake registration."""
    from dj_digger.webext import register
    folder = tmp_path / 'browser-extension'
    monkeypatch.setattr(register, 'register', lambda: register.Registration(extension_dir=folder, notes=['No browser']))
    removed = []
    monkeypatch.setattr(register, 'unregister', lambda: removed.append(1) or ['manifest.json'])
    worker, events = backend
    worker.services.browser_link = FakeLink()
    return worker, events, folder, removed


def run_in(worker, coroutine):
    import asyncio
    return asyncio.run_coroutine_threadsafe(coroutine, worker.loop)


@pytest.mark.parametrize('choice', ['check', 'cancel'])
def test_missing_extension_shows_the_connect_dialog_and_retries(extension, choice):
    from dj_digger.models import Cancelled
    from dj_digger.webext.link import ExtensionMissing
    worker, events, folder, _ = extension
    calls = []

    async def call():
        calls.append(1)
        if len(calls) == 1:
            raise ExtensionMissing('The dj-digger browser extension is not connected')
        return 'done'

    result = run_in(worker, worker.with_extension(call, threading.Event()))
    question = next_of(events, 'question')[1]
    assert question['title'] == 'Connect browser'
    fields = {f['name']: f for f in question['fields']}
    assert fields['next']['options'] == [['store', 'Open Chrome Web Store'], ['check', 'Check connection']]
    assert fields['status']['value'] == 'Not connected: install the dj-digger extension in your browser'
    assert fields['folder'] == dict(fields['folder'], kind='path', value=str(folder))
    assert fields['notes']['value'] == 'No browser'
    assert {'chrome_steps', 'chrome_steps_developer', 'firefox_steps'} <= set(fields) and 'Chromium' not in str(question)
    assert fields['section_developer']['collapsed'] is True
    assert (fields['chrome_page']['kind'], fields['chrome_page']['value']) == ('copy', 'chrome://extensions')
    assert fields['firefox_page']['value'] == 'about:debugging#/runtime/this-firefox' and question['cancel'] == 'Not now'
    worker.answer(question['id'], {} if choice == 'check' else None)
    if choice == 'cancel':
        with pytest.raises(Cancelled):
            result.result(timeout=10)
        assert len(calls) == 1
    else:
        assert result.result(timeout=10) == 'done' and len(calls) == 2
        assert worker.services.browser_link.waited == [5], 'the retry waits for the extension to say hello'


def test_login_without_the_extension_offers_to_connect_it_and_retries(extension, monkeypatch):
    from dj_digger import browser
    from dj_digger.services.accounts import AuthenticationResult
    from dj_digger.webext.link import ExtensionMissing
    worker, events, *_ = extension
    calls, opened = [], []
    monkeypatch.setattr(browser, 'open_url', lambda url, choice: opened.append(url) or True)

    def authenticate(method, token, cancel, status):
        calls.append(method)
        if len(calls) == 1:
            raise ExtensionMissing('not connected')
        return AuthenticationResult(token='secret')

    worker.services.accounts.authenticate = authenticate
    worker.services.adopt_login = lambda token: True
    login = run_in(worker, worker.action_login({}))
    assert next_of(events, 'message', 'error')[1]['text'] == 'Opening your browser for the SoundCloud sign-in…'
    question = next_of(events, 'question')[1]
    assert question['title'] == 'Connect browser'
    assert opened == ['https://soundcloud.com'] and worker.services.browser_link.waited == [20.0], \
        'a closed browser is opened and given time to connect before Connect browser is shown'
    worker.answer(question['id'], {})
    assert next_of(events, 'message', 'error')[1]['text'].startswith('Connected: ')
    login.result(timeout=10)
    assert calls == ['browser', 'browser']


def test_an_expired_login_asks_once_then_signs_in_again_through_the_connected_browser(extension):
    from dj_digger.services.accounts import AuthenticationResult
    worker, events, *_ = extension
    worker.services.browser_link = FakeLink(dict(protocol=1, browser='firefox'))
    worker.services.accounts.authenticate = lambda *_args: AuthenticationResult(token='fresh', username='dj')
    worker.services.adopt_login = lambda token: True
    worker.services.on_token_rejected()
    worker.services.on_token_rejected()
    question = next_of(events, 'question')[1]
    assert (question['title'], question['ok'], question['cancel']) == ('SoundCloud login expired', 'Refresh login', 'Not now')
    worker.answer(question['id'], {})
    assert next_of(events, 'account', 'message', 'error')[0] == 'account'
    assert worker.services.browser_link.waited == [], 'a connected browser is not reopened'
    assert not any(kind == 'question' for kind, _ in list(events.queue)), 'the second rejection asked nothing'


def test_an_unconnected_extension_surfaces_from_the_account_service():
    from contextlib import nullcontext

    from dj_digger import auth
    from dj_digger.services.accounts import AccountService
    from dj_digger.webext.link import ExtensionMissing

    def login(*_args, **_kwargs):
        try:
            raise ExtensionMissing('not connected')
        except ExtensionMissing as exc:
            raise auth.SoundCloudAuthError('Connect the dj-digger browser extension') from exc

    accounts = AccountService(None, lambda: 'id', nullcontext)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(auth, 'login_with_browser', login)
        with pytest.raises(ExtensionMissing):
            accounts.authenticate('browser', '', threading.Event(), lambda _text: None)
    assert accounts._auth_settled.is_set()


@pytest.mark.parametrize('hellos, status', [
    ([], 'Not connected: install the dj-digger extension in your browser'),
    ([dict(browser='chrome', version='0.3.1', protocol=1, permissions=True)], 'Chrome, extension 0.3.1: connected'),
    ([dict(browser='firefox', version='0.3.1', protocol=1, permissions=False)],
     'Firefox, extension 0.3.1: missing site access, allow it in the extension settings'),
    ([dict(browser='chrome', version='0.1.0', protocol=0)], 'The extension is out of date: reload it in your browser'),
])
def test_settings_show_the_browser_automation_status(extension, tmp_path, hellos, status):
    worker, events, *_ = extension
    worker.services.browser_link = FakeLink(*hellos)
    worker.submit('settings', {})
    question = wait_event(events, 'question')
    gates = next(f for f in question['fields'] if f['name'] == 'section_gates')['hint']
    assert 'accounts logged in to your browser' in gates and 'Deezer' in gates
    note = next(f for f in question['fields'] if f['name'] == 'browser_status')
    assert (note['kind'], note['label'], note['value'].format(*note.get('args', []))) == ('note', 'Browser automation', status)
    answer = {f['name']: f['value'] for f in question['fields']}
    worker.answer(question['id'], dict(answer, download_directory=str(tmp_path)))
    wait_event(events, 'sidebar')
    assert not hasattr(worker.services.config, 'browser_status'), 'a read-only row is not a preference'
    assert 'browser_status' not in json.loads((tmp_path / 'config.json').read_text())


def test_settings_status_survives_a_rejected_save(extension, tmp_path):
    worker, events, *_ = extension
    worker.submit('settings', {})
    question = wait_event(events, 'question')
    answer = {f['name']: f['value'] for f in question['fields']}
    worker.answer(question['id'], dict(answer, user_email='nope', download_directory=str(tmp_path)))
    retry = wait_event(events, 'question')
    assert retry['error'] == 'Enter a valid email'
    assert next(f for f in retry['fields'] if f['name'] == 'browser_status') == next(f for f in question['fields'] if f['name'] == 'browser_status')


@pytest.mark.parametrize('confirm', [True, False])
def test_disconnecting_browsers_asks_first(extension, confirm):
    worker, events, _, removed = extension
    worker.submit('disconnect_browsers', {})
    question = wait_event(events, 'question')
    assert question['title'] == 'Disconnect browsers' and question['ok'] == 'Disconnect' and not removed
    worker.answer(question['id'], {} if confirm else None)
    if not confirm:
        worker.submit('no_such_action', {})  # the next thing said after the dialog closed
    message = next_of(events, 'message', 'error')[1]
    if confirm:
        assert removed and message == {'text': 'Browsers disconnected: {0}', 'args': [1]}
    else:  # a dialog closed, nothing was running: no "Cancelled"
        assert not removed and message['text'] == 'Unknown desktop action'


def test_store_login_is_gone():
    from dj_digger.gui import backend as gui_backend
    from dj_digger.services.purchases import CartBrowserSession
    assert not hasattr(gui_backend.Backend, 'action_store_login')
    assert not hasattr(gui_backend.Backend, 'with_chromium') and not hasattr(CartBrowserSession, 'setup_logins')


def test_the_desktop_listens_for_the_extension_and_registers_the_host(tmp_path, monkeypatch):
    from dj_digger.webext import link, page, register
    started, listeners = threading.Event(), []

    class Listener:
        def __init__(self):
            self.state = []
            listeners.append(self)

        def start(self):
            self.state.append('start')

        def close(self):
            self.state.append('close')

    monkeypatch.setattr(link, 'Listener', Listener)
    monkeypatch.setattr(register, 'register', started.set)
    chosen = []
    monkeypatch.setattr(page, 'set_listener', chosen.append)
    services = ApplicationServices(state=TrackState(tmp_path / 'test.sqlite'), config=AppConfig(tmp_path / 'config.json'))
    services.connect_browser()
    assert started.wait(5), 'registration runs in the background'
    assert chosen == [listeners[0]] and services.browser_link is listeners[0]
    services.stop()
    assert listeners[0].state == ['start', 'close'] and chosen[-1] is None and services.browser_link is None


def test_the_backend_opens_the_extension_channel_only_when_asked(tmp_path, monkeypatch):
    for name in ('XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(name, str(tmp_path / name))
    connected = []

    class Services(ApplicationServices):
        def connect_browser(self):
            connected.append(1)

    for enabled in (False, True):
        events = queue.Queue()
        worker = Backend(lambda kind, value: events.put((kind, value)),
                         lambda: Services(state=TrackState(tmp_path / 'test.sqlite'), config=AppConfig(tmp_path / 'config.json')),
                         connect_browser=enabled)
        worker.submit('start')
        wait_event(events, 'ready')
        worker.close()
        worker.thread.join(timeout=10)
    assert connected == [1]


def test_replace_export_needs_no_destination_folder(backend, tmp_path, monkeypatch):
    from dj_digger import export

    monkeypatch.setattr(export, 'destination_drive', lambda folder: (tmp_path, 'ntfs'))
    worker, events = backend
    folder = tmp_path / 'music'
    folder.mkdir()
    (folder / 'track.wav').write_bytes(b'audio')
    worker.submit('folder', {'path': str(folder)})
    generation = wait_event(events, 'view')['generation']
    worker.submit('export', {'keys': [], 'generation': generation})
    question = wait_event(events, 'question')
    answer = {f['name']: f['value'] for f in question['fields']}
    # The dialog asks for groups of decks that play the same files, those holding the
    # original CDJ set ticked the first time; the format follows from them.
    from dj_digger.decks import DECK_GROUPS, DEFAULT_DECKS
    decks = next(f for f in question['fields'] if f['name'] == 'decks')
    assert decks['kind'] == 'checks'
    # Model names never break at their hyphen.
    assert [label for _, label in decks['options']] == [', '.join(group).replace('-', '\u2011') for group in DECK_GROUPS]
    mode = question['fields'][0]
    assert (mode['name'], mode['kind'], mode['danger']) == ('mode', 'segment', 'replace')
    assert next(f for f in question['fields'] if f['name'] == 'folder')['requiresValue'] == 'copy'
    assert {name for index in answer['decks'] for name in DECK_GROUPS[int(index)]} >= set(DEFAULT_DECKS)
    assert answer['format'] == 'auto'
    assert not {'bits', 'rate'} & set(answer)
    newest = str(next(i for i, group in enumerate(DECK_GROUPS) if 'CDJ-3000' in group))
    worker.answer(question['id'], dict(answer, folder=' '))
    retry = wait_event(events, 'question')
    assert retry['error'] == 'This field is required'
    # The retry keeps the ticked groups rather than the deck names they stand for.
    assert next(f for f in retry['fields'] if f['name'] == 'decks')['value'] == answer['decks']
    none = dict(answer, folder='', mode='replace', decks=[])
    worker.answer(retry['id'], none)
    retry = wait_event(events, 'question')
    assert retry['error'] == 'Choose at least one deck'
    worker.answer(retry['id'], dict(answer, mode='replace', format='flac'))
    retry = wait_event(events, 'question')
    assert 'CDJ-2000' in retry['error']
    worker.answer(retry['id'], dict(none, decks=[newest]))
    review = wait_event(events, 'question')
    assert review['title'] == 'Review export'
    # The drive warning comes first; the decks name the format converted files get, then where they play.
    assert review['fields'][0]['label'] == 'Destination drive'
    assert review['fields'][0]['value'].startswith('The destination drive uses NTFS')
    summary = next(f for f in review['fields'] if f['name'] == 'decks')['value'].splitlines()
    assert summary[0] == 'Converted files: FLAC, up to 24-bit / 96 kHz'
    newest_decks = ['CDJ-3000', 'CDJ-3000X', 'OPUS-QUAD', 'XDJ-AZ']
    assert summary[1].split(': ', 1)[1].split(', ') == newest_decks
    assert worker.services.config.export_decks == newest_decks
    worker.answer(review['id'], None)
    assert wait_event(events, 'message')['text'] == 'Cancelled'
    assert not [path for path in tmp_path.rglob('dj-digger-*') if path.is_dir()]


def test_playing_sends_the_kick_levels_ahead(backend):
    import asyncio
    from types import SimpleNamespace
    worker, events = backend

    class Playing:
        playing, position, duration = True, 10.0, 300.0

        def __init__(self):
            self.loaded = SimpleNamespace(track=SimpleNamespace(key='k', label='K'))

        def heard(self):
            return 9.93

        def kicks(self):
            return 9.7, .01, [0.0, .5, 1.0]

        def take_event(self):
            self.loaded = None  # One tick, then the loop ends.

    worker.services._player = Playing()
    worker.playback_id = 'started'  # as a play request would set it
    try:
        asyncio.run_coroutine_threadsafe(worker.tick(), worker.loop).result(timeout=5)
        audio = wait_event(events, 'audio')
        assert audio['heard'] == 9.93 and abs(audio['at'] - time.time()) < 5
        assert audio['playbackId'] == 'started' and audio['seeks'] == 0
        assert wait_event(events, 'kicks') == dict(key='k', playbackId='started', seeks=0, start=9.7, step=.01,
                                                   levels=[0.0, .5, 1.0])
    finally:
        worker.services._player = None


def test_empty_replace_selection_reports_instead_of_crashing(backend, tmp_path):
    worker, events = backend
    folder = tmp_path / 'empty'
    folder.mkdir()
    worker.submit('folder', {'path': str(folder)})
    generation = wait_event(events, 'view')['generation']
    worker.submit('export', {'keys': [], 'generation': generation})
    question = wait_event(events, 'question')
    worker.answer(question['id'], dict({f['name']: f['value'] for f in question['fields']}, folder='', mode='replace'))
    while (event := events.get(timeout=10))[0] != 'error':
        pass
    assert 'No audio files selected' in event[1]['text']


def test_title_only_scan_match_is_a_local_preview_only(backend, tmp_path, monkeypatch):
    from dj_digger.models import Track
    from dj_digger.rows import Row
    worker, events = backend
    loose = tmp_path / 'maybe.wav'
    loose.write_bytes(b'audio')
    worker.rows = [Row(0, Track('Maybe', 'https://soundcloud.com/a/maybe', id=7), [])]
    library = worker.services.library
    from dj_digger.scanner import LocalMatch
    scanner = type('Scanner', (), {'scan': lambda self, cancel=None, progress=None: None,
                                   'match_track': lambda self, track: LocalMatch(str(loose), False),
                                   'had_stale_match': lambda self, track: False})()
    monkeypatch.setattr(library, 'scanner', lambda directories: scanner)
    worker.submit('scan', {})
    row = wait_event(events, 'rows')['rows'][0]
    assert row['path'] == str(loose) and row['status'] != 'got'
    assert worker.rows[0].track.local_path is None
    prepared = []
    def prepare_local(track):
        prepared.append(track.local_path)
        raise ValueError('stop before audio')
    monkeypatch.setattr('dj_digger.local_audio.prepare_local', prepare_local)
    worker.submit('play', {'keys': ['7'], 'generation': worker.generation})
    while events.get(timeout=10)[0] != 'error':
        pass
    assert prepared == [str(loose)]
    worker.submit('mark', {'keys': ['7'], 'status': 'skip', 'generation': worker.generation})
    assert wait_event(events, 'rowPatch')['patches']['7'] == {'status': 'skip', 'path': ''}
    assert worker.playable(worker.rows[0].track).local_path is None


def test_a_track_without_an_id_says_there_is_nothing_to_stream(backend):
    from dj_digger.models import Track
    from dj_digger.rows import Row
    worker, events = backend
    worker.rows = [Row(0, Track('Nameless', 'https://soundcloud.com/a/nameless'), [])]
    worker.submit('play', {'keys': ['https://soundcloud.com/a/nameless'], 'generation': worker.generation})
    while (event := events.get(timeout=10))[0] != 'error':
        pass
    assert event[1]['text'] == 'No track id, so there is nothing to stream'


def test_delete_refuses_a_selected_link_before_asking(backend, tmp_path):
    folder = tmp_path / 'links'
    folder.mkdir()
    target = tmp_path / 'target.wav'
    target.write_bytes(b'fixture')
    try:
        (folder / 'link.wav').symlink_to(target)
    except OSError:
        pytest.skip('symlinks unavailable')
    worker, events = backend
    worker.submit('folder', {'path': str(folder)})
    view = wait_event(events, 'view')
    worker.submit('delete_files', {'keys': [view['rows'][0]['key']], 'generation': view['generation']})
    while (event := events.get(timeout=10))[0] not in ('error', 'question'):
        pass
    assert event[0] == 'error' and 'symbolic link' in event[1]['text']
    assert target.exists()


def test_refresh_keeps_a_locally_removed_row_and_shows_new_arrivals(backend, monkeypatch):
    from dj_digger.models import Crate, Track
    worker, events = backend
    source = 'https://soundcloud.com/a/sets/b'
    tracks = [Track(f'Track {n}', f'https://soundcloud.com/a/{n}', id=n) for n in (1, 2, 3)]
    served = [tracks[:2]]
    monkeypatch.setattr(worker.services.collection, 'read',
                        lambda target, options, **kwargs: Crate(source, list(served[0]), 'Playlist'))
    worker.submit('dig', {'target': source})
    view = wait_event(events, 'view')
    assert [row['key'] for row in view['rows']] == ['1', '2']
    worker.submit('remove', {'keys': ['1'], 'generation': view['generation']})
    worker.answer(wait_event(events, 'question')['id'], {})
    assert [row['key'] for row in wait_event(events, 'view')['rows']] == ['2']
    served[0] = tracks
    worker.submit('refresh', {})
    # Arrivals sort above older tracks; the removed row stays out.
    assert [row['key'] for row in wait_event(events, 'view')['rows']] == ['3', '2']


def test_export_notice_names_the_first_failure():
    from dj_digger.gui.backend import export_notice
    complete = {'status': 'complete', 'missing': [], 'results': [{'source': '/m/a.wav', 'status': 'complete'}]}
    assert export_notice(complete) == ('message', {'text': 'Export: {0}; missing files: {1}', 'args': [['complete'], 0]})
    assert export_notice({'status': 'cancelled', 'missing': ['/m/a.wav'], 'results': []})[0] == 'message'
    partial = {'status': 'partial', 'missing': ['/m/a.wav', '/m/b.wav'], 'results': [
        {'source': '/m/a.wav', 'status': 'failed', 'error': 'Source changed since export was reviewed'},
        {'source': '/m/b.wav', 'status': 'failed', 'error': 'Destination already exists'}]}
    kind, payload = export_notice(partial)
    assert kind == 'error'
    # The status and the reason are words of the app's, sent to be translated; the file name is not.
    assert payload['args'] == [['partial'], 2, 'a.wav', ['{0} (+{1})', ['Source changed since export was reviewed'], 1]]


def test_finished_operation_label_is_cleared_but_results_stay(app, tmp_path, monkeypatch):
    from PySide6.QtQml import QQmlApplicationEngine

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass
        def submit(self, *args):
            pass

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    bridge = Bridge(QQmlApplicationEngine(), backend_factory=PassiveBackend, home_path=tmp_path)
    bridge.receive('busy', {'value': True, 'text': 'Collecting tracks'})
    assert bridge.message == 'Collecting tracks'
    bridge.receive('busy', {'value': False, 'text': ''})
    assert bridge.message == ''
    bridge.receive('busy', {'value': True, 'text': 'Importing playlists'})
    bridge.receive('message', {'text': 'Signed in'})
    bridge.receive('busy', {'value': False, 'text': ''})
    assert bridge.message == 'Signed in'
    bridge.receive('busy', {'value': True, 'text': 'Exporting audio'})
    bridge.receive('busy', {'value': False, 'text': ''})
    bridge.receive('error', {'text': 'Disk full'})
    assert bridge.message == 'Disk full'
    bridge.receive('message', {'text': 'Marked as Owned: {0} · {1} undoes it', 'args': [3], 'shortcut': 'Ctrl+Z'})
    undo = QKeySequence('Ctrl+Z').toString(QKeySequence.SequenceFormat.NativeText)  # ⌘Z on macOS
    assert bridge.message == f'Marked as Owned: 3 · {undo} undoes it'


def test_model_counts_store_summary_and_status_labels(app):
    model = TrackModel()
    rows = [row('a', 'Alpha'), row('b', 'Beta'), row('c', 'Gamma')]
    rows[1]['status'] = 'got'
    rows[2]['stores'] = 'beatport, bandcamp'
    model.replace(rows)
    assert model.summary() == dict(visible=3, total=3, got=1, skipped=0, selected=0)
    assert model.store_counts() == [dict(name='bandcamp', label='Bandcamp', count=3, category='bandcamp'),
                                    dict(name='beatport', label='Beatport', count=1, category='beatport')]
    assert model.data(model.index(1, 0)) == 'Owned'
    assert model.data(model.index(0, 4)) == '120'
    model.selectAll()
    assert model.summary()['selected'] == 3
    model.clearSelection()
    assert model.keys() == []


def test_a_gate_reads_and_filters_as_its_site(app):
    from dj_digger import links
    from dj_digger.models import LinkRecord, Track
    from dj_digger.rows import Row
    track = Track('T', 'https://soundcloud.com/a/t')
    records = [LinkRecord('gate', track, 'https://www.toneden.io/a/post/t', ''),
               LinkRecord('bandcamp', track, 'https://a.bandcamp.com/track/t', ''),
               LinkRecord('gate', track, 'https://gate.example/t', '')]
    assert Row(0, track, records).names == ['ToneDen', 'bandcamp', 'gate']
    assert links.gate_name('https://hypd.it/x') == 'Hypeddit'
    model = TrackModel()
    model.replace([{**row('a', 'Alpha'), 'stores': 'gate, bandcamp', 'storeNames': 'Hypeddit, bandcamp'}])
    assert model.data(model.index(0, 9)) == 'Hypeddit, Bandcamp'
    assert model.data(model.index(0, 9), Qt.UserRole + 6) == 'gate, bandcamp'
    # The store filter names a gate by its site too, as the Stores column does, and marks it as a gate.
    assert dict(name='Hypeddit', label='Hypeddit', count=1, category='gate') in model.store_counts()


def test_a_hub_shows_only_when_nothing_better_is_there(app):
    """A smart link reads as Hub, and only on a row with no store, gate or SoundCloud file."""
    model = TrackModel()
    model.replace([{**row('a', 'Alpha'), 'stores': 'beatport, smartlink'},
                   {**row('b', 'Beta'), 'stores': 'gate, smartlink, streaming', 'storeNames': 'Hypeddit, smartlink, streaming'},
                   {**row('c', 'Gamma'), 'stores': 'soundcloud, smartlink'},
                   {**row('d', 'Delta'), 'stores': 'smartlink, streaming'},
                   {**row('e', 'Epsilon'), 'stores': 'smartlink'}])
    cells = [model.data(model.index(i, 9)) for i in range(5)]
    assert cells == ['Beatport', 'Hypeddit, Streaming', 'SoundCloud', 'Hub, Streaming', 'Hub']
    # The categories role stays aligned with the names, so badge colours follow their store.
    assert [model.data(model.index(i, 9), Qt.UserRole + 6) for i in range(5)] == \
        ['beatport', 'gate, streaming', 'soundcloud', 'smartlink, streaming', 'smartlink']
    assert {s['name']: (s['label'], s['count']) for s in model.store_counts()}['smartlink'] == ('Hub', 2)
    model.filter('', {'stores': ['smartlink']})
    assert [r['key'] for r in model.visible] == ['d', 'e']
    assert sorted(model.columnTexts(9)) == ['Hub', 'Hub, Streaming']


def keyed(key, title, key_signature, bpm=120):
    from dj_digger.analysis import key_names
    classic, camelot = key_names(key_signature) or ('', '')
    return {**row(key, title, bpm), 'keySignature': key_signature, 'classicKey': classic, 'camelot': camelot}


def test_keys_follow_the_chosen_notation_and_sort_around_the_wheel(app):
    model = TrackModel()
    model.replace([keyed('a', 'A', 'A minor', 120.35), keyed('b', 'B', '12B'), keyed('c', 'C', 'Hm'), keyed('d', 'D', 'Db')])
    assert [model.data(model.index(i, 5)) for i in range(4)] == ['8A', '12B', 'Hm', '3B']
    assert model.data(model.index(0, 4)) == '120.3' and model.data(model.index(1, 4)) == '120'
    assert model.data(model.index(3, 5), Qt.UserRole + 5) == '3B'
    changed = []
    model.dataChanged.connect(lambda first, last, roles: changed.append((first.column(), last.column())))
    model.setKeyNotation('classic')
    assert changed == [(5, 5)]
    assert [model.data(model.index(i, 5)) for i in range(4)] == ['Am', 'E', 'Hm', 'C#']
    model.setKeyNotation('bogus')
    assert model.key_notation == 'classic'
    model.sortBy(5)
    assert [r['key'] for r in model.visible] == ['d', 'a', 'b', 'c']


def test_only_real_status_changes_flash_and_bulk_changes_do_not(app):
    from dj_digger.gui.model import FLASH_LIMIT
    model = TrackModel()
    flashes = []
    model.statusFlashed.connect(flashes.append)
    rows = [row('a', 'Alpha'), row('b', 'Beta')]
    model.replace(rows)
    model.update_progress({'a': .5})
    model.select(0)
    model.update_rows([dict(r) for r in rows])
    assert flashes == []
    changed = [dict(r) for r in rows]
    changed[1]['status'] = 'got'
    model.sortBy(2)  # The reset path flashes too.
    model.update_rows(changed)
    assert flashes == [{'b': 'got'}]
    many = [row(str(i), str(i)) for i in range(FLASH_LIMIT + 1)]
    model.replace(many)
    model.update_rows([{**r, 'status': 'skip'} for r in many])
    assert len(flashes) == 1


def test_presentation_settings_keep_only_known_keys(app, tmp_path):
    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass
        def submit(self, *args):
            pass

    bridge = Bridge(None, backend_factory=PassiveBackend, home_path=tmp_path)
    settings = {
        'keyNotation': 'classic', 'animations': False, 'theme': 'dark', 'colors': 'green-yellow',
        'previewStart': '30', 'vinyl': False, 'sortColumn': 4, 'sortReverse': True, 'compactRows': True,
    }
    bridge._stored_settings.result(5)
    assert bridge.settings() == {}  # saving waits for the stored values to reach the window
    bridge.saveSettings(dict(settings, pulseOffset=140, token='secret', other=1))
    assert bridge._settings == settings


@pytest.mark.parametrize('delay', [0, 0.6])
def test_unshare_selection_cannot_confirm_removal(app, tmp_path, monkeypatch, delay):
    from unittest.mock import Mock

    from dj_digger.gui.bridge import Bridge

    bridge = Bridge(None, backend_factory=Mock(), home_path=tmp_path)
    questions = []
    bridge.question.connect(questions.append)
    item = dict(id='4', title='Track', artist='DJ', url='https://soundcloud.com/dj/track')
    bridge.receive('unshareReview', dict(id='r', accountId='7', mode='manual', items=[item]))
    selection = {'ids': {'4': True}}
    bridge.answer('r', selection, True)
    monkeypatch.setattr('dj_digger.gui.bridge.monotonic', lambda: 0)
    bridge.reviewShown('r')
    monkeypatch.setattr('dj_digger.gui.bridge.monotonic', lambda: delay)
    bridge.answer('r', selection, True)
    bridge.backend.answer.assert_not_called()
    assert len(questions) == 2

    monkeypatch.setattr('dj_digger.gui.bridge.monotonic', lambda: 1)
    bridge.answer('r', {}, True)
    bridge.backend.answer.assert_called_once_with('r', dict(accountId='7', ids=['4'], action='remove'))


def test_summary_overwrite_needs_separate_confirmation(backend, tmp_path):
    worker, events = backend
    worker.rows = online_rows(1)
    path = tmp_path / 'summary.json'
    path.write_text('keep existing content', encoding='utf-8')
    worker.submit('summary', {'keys': ['1'], 'generation': 0})
    question = wait_event(events, 'question')
    worker.answer(question['id'], {'path': str(path), 'format': 'json'})
    confirmation = wait_event(events, 'question')
    assert confirmation['title'] == 'Replace existing file'
    worker.answer(confirmation['id'], None)
    worker.submit('no_such_action', {})
    assert next_of(events, 'message', 'error')[1]['text'] == 'Unknown desktop action'  # no "Cancelled"
    assert path.read_text(encoding='utf-8') == 'keep existing content'


def test_closing_settings_is_not_a_cancelled_job_but_cancelling_a_job_is(backend):
    worker, events = backend
    worker.submit('settings', {})
    worker.answer(wait_event(events, 'question')['id'], None)
    worker.submit('no_such_action', {})
    assert next_of(events, 'message', 'error')[1]['text'] == 'Unknown desktop action'
    worker.rows = online_rows(11)
    worker.submit('download', {'keys': [str(i) for i in range(1, 12)], 'generation': 0})
    worker.answer(wait_event(events, 'question')['id'], None)  # "Download 11 tracks?" of a running job
    assert next_of(events, 'message', 'error')[1]['text'] == 'Cancelled'


def test_local_waveform_arrives_after_pause_without_blocking_play(backend, tmp_path, monkeypatch):
    import array
    import asyncio
    import math
    import shutil
    import wave
    from types import SimpleNamespace

    from dj_digger import local_audio
    from dj_digger.models import Track
    from dj_digger.rows import Row

    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg is not installed')
    path = tmp_path / 'local.wav'
    with wave.open(str(path), 'wb') as output:
        output.setparams((1, 2, 22050, 0, 'NONE', 'not compressed'))
        samples = array.array('h', (int(10000 * math.sin(i * math.tau * 440 / 22050)) for i in range(22050)))
        if sys.byteorder != 'little':
            samples.byteswap()
        output.writeframes(samples.tobytes())
    worker, events = backend
    track = Track('Local waveform', '', local_path=str(path), local_id='test')
    worker.rows = [Row(0, track, [])]
    device = SimpleNamespace(start=lambda generator: None)
    monkeypatch.setattr(worker.services.player, '_device_for', lambda *args: device)
    entered, release = threading.Event(), threading.Event()
    original = local_audio.waveform

    def delayed(source, cancel, *, metadata=None):
        entered.set()
        assert release.wait(5)
        return original(source, cancel)

    monkeypatch.setattr(local_audio, 'waveform', delayed)
    play = asyncio.run_coroutine_threadsafe(worker.action_play({'generation': 0, 'keys': [track.key]}), worker.loop)
    try:
        assert entered.wait(5)
        # Decoding the envelope must not hold up play/automatic-next orchestration.
        play.result(timeout=2)
        pause = asyncio.run_coroutine_threadsafe(worker.action_transport({'operation': 'toggle'}), worker.loop)
        pause.result(timeout=2)
    finally:
        release.set()
    now_playing = wait_event(events, 'nowPlaying')
    assert (now_playing['key'], now_playing['name'], now_playing['camelot']) == (track.key, 'Local waveform', '')
    waveform = wait_event(events, 'waveform')
    assert waveform['key'] == track.key
    assert len(waveform['samples']) == 1024
    assert max(waveform['samples']) > 0
    assert not wait_event(events, 'audio')['playing']


def test_play_loading_is_announced_before_preparation_and_cleared_by_the_current_request(backend, monkeypatch):
    import asyncio

    from dj_digger.models import Track
    from dj_digger.rows import Row

    worker, events = backend
    wait_event(events, 'account')  # Startup publishes the account asynchronously after ready.
    first, second = Track('First', '', id=101), Track('Second', '', id=102)
    worker.rows = [Row(0, first, []), Row(1, second, [])]
    release = threading.Event()

    async def prepare(track):
        if track.key == first.key:
            assert await worker.io(release.wait, 5)
        raise ValueError(track.title)

    monkeypatch.setattr(worker, 'prepare_track', prepare)
    first_play = asyncio.run_coroutine_threadsafe(worker.action_play({'generation': 0, 'keys': [first.key]}), worker.loop)
    try:
        assert wait_event(events, 'playLoading') == {'key': first.key}
        assert wait_event(events, 'media') == dict(epoch=1, track=0, playing=False, next=False, previous=False)
        second_play = asyncio.run_coroutine_threadsafe(worker.action_play({'generation': 0, 'keys': [second.key]}), worker.loop)
        assert wait_event(events, 'playLoading') == {'key': second.key}
        with pytest.raises(ValueError, match='Second'):
            second_play.result(timeout=2)
        assert wait_event(events, 'playLoading') == {}
        assert wait_event(events, 'media') == {}
    finally:
        release.set()
    first_play.result(timeout=2)  # superseded errors must not reach dispatch and open a dialog
    assert events.empty()


def test_seeks_collapse_to_the_newest_and_nudges_add_up(backend, monkeypatch):
    import asyncio

    from dj_digger.models import Track
    from dj_digger.player import Loaded
    from dj_digger.services.playback import Stream

    worker, events = backend
    player = worker.services.player
    player._loaded = Loaded(Track('Seekable', '', local_path='synthetic.wav'), Stream('synthetic.wav', duration=100))
    applied = []

    def slow_seek(seconds):
        time.sleep(.05)
        applied.append(seconds)
        player._offset = seconds

    monkeypatch.setattr(player, 'seek', slow_seek)
    try:
        for value in range(1, 21):
            worker.submit('transport', {'operation': 'seek', 'value': value})
        worker.submit('transport', {'operation': 'nudge', 'value': 10})
        worker.submit('transport', {'operation': 'nudge', 'value': -3})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (applied and applied[-1] == 27):
            time.sleep(.02)
        assert applied[-1] == 27 and len(applied) < 10
        assert applied[0] == 1  # the first seek was already running when the rest arrived
        # Every applied seek publishes a snapshot immediately rather than waiting for the ticker.
        assert wait_event(events, 'audio')['position'] in applied
        assert asyncio.run_coroutine_threadsafe(worker.action_transport({'operation': 'nudge', 'value': 5}), worker.loop).result(2) is None
        # The seek to 27 may still be finishing, in which case the nudge queues behind it.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and applied[-1] != 32:
            time.sleep(.02)
        assert applied[-1] == 32
    finally:
        player._loaded = None


def test_stopped_local_waveform_is_cancelled_and_cannot_restore_audio(backend, tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from dj_digger import local_audio
    from dj_digger.models import Track
    from dj_digger.player import Loaded
    from dj_digger.services.playback import Stream

    worker, events = backend
    wait_event(events, 'account')  # Startup publishes the account asynchronously after ready.
    path = tmp_path / 'synthetic.wav'
    path.write_bytes(b'audio')
    loaded = Loaded(Track('Old local', '', local_path=str(path)), Stream(str(path), duration=10))
    worker.services.player._loaded = loaded
    entered, release = threading.Event(), threading.Event()
    cancel = worker.waveform_cancel
    def delayed(path, stop, *, metadata=None):
        assert stop is cancel
        entered.set()
        assert release.wait(5)
        return [123]  # Even a late worker ignoring cancellation must be discarded.
    monkeypatch.setattr(local_audio, 'waveform', delayed)
    future = asyncio.run_coroutine_threadsafe(worker.load_waveform(loaded, None, cancel), worker.loop)
    try:
        assert entered.wait(5)
        asyncio.run_coroutine_threadsafe(worker.action_transport({'operation': 'stop'}), worker.loop).result(timeout=2)
        assert cancel.is_set()
        assert wait_event(events, 'audio') == {}
        worker.services.player._loaded = SimpleNamespace(track=loaded.track)
    finally:
        release.set()
    future.result(timeout=5)
    assert events.empty()
    worker.services.player._loaded = None


def test_qml_folder_roots_leaves_and_one_sided_waveform(app, tmp_path, monkeypatch):
    import time

    import shiboken6
    from PySide6.QtCore import QPointF, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QSignalSpy, QTest

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            self.calls = []
        def submit(self, *args):
            self.calls.append(args)

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    home = tmp_path / 'home'
    (home / 'Downloads').mkdir(parents=True)
    (home / 'Music' / 'House' / 'Deep').mkdir(parents=True)
    (home / 'Music' / 'House' / 'Deep' / 'set.mp3').write_bytes(b'')
    (home / 'Music' / 'No music' / 'Notes').mkdir(parents=True)
    (home / 'Music' / 'No music' / 'Notes' / 'readme.txt').write_text('')
    (home / 'Music' / 'Only partial').mkdir()
    (home / 'Music' / 'Only partial' / ('track.' + '0' * 32 + '.partial.mp3')).write_bytes(b'')
    (home / 'Music' / '.hidden').mkdir()
    (home / 'Music' / 'Only hidden' / '.private').mkdir(parents=True)
    (home / 'Music' / 'Only audio').mkdir()
    (home / 'Music' / 'Only audio' / 'track.wav').write_bytes(b'audio')
    # Music of its own, so a click on the root opens it whether or not its check has finished.
    (home / 'Music' / 'loose.mp3').write_bytes(b'')
    (home / 'Sets').mkdir()
    (home / 'hidden-from-folder-tree.wav').write_bytes(b'')
    engine = QQmlApplicationEngine()
    bridge = Bridge(engine, backend_factory=PassiveBackend, home_path=home)
    loaded = set()
    bridge._directories.directoryLoaded.connect(lambda path: loaded.add(Path(path)))
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    errors = []
    engine.warnings.connect(lambda warnings: errors.extend(str(w) for w in warnings))
    try:
        assert engine.rootObjects()
        window = engine.rootObjects()[0]
        # Geometry and colours are asserted as they settle, without transitions in between.
        window.setProperty('animations', False)
        bridge.receive('ready', {})
        # Before anything plays the record already stands on the pair's colours, with a white
        # label and no code, and the waveform drifts as slow noise with no cursor.
        def named(name):
            return window.findChild(QQuickItem, name)
        window.setWidth(1200)  # The artwork is full size from a 640 px player panel.
        painted = QSignalSpy(window.frameSwapped)
        window.update()
        assert painted.wait(3000)
        assert named('cover').isVisible() and named('cover').property('idle') is True
        backdrop = named('loadingBackdrop')
        assert backdrop.property('opacity') == 0 and named('whiteLabel').property('opacity') == 1
        assert named('trackCode').property('opacity') == 0
        assert named('waveform').isVisible() and not named('cursor').isVisible()
        # Moving bars are rectangles; the canvas waits for a settled waveform.
        assert named('noiseBars').isVisible() and not named('unplayedBars').isVisible()
        assert not named('noisePlayed').isVisible()
        # Preparing the source moves the backdrop even before an audio snapshot.
        from PySide6.QtCore import SIGNAL
        advanced = QSignalSpy(backdrop, SIGNAL('phaseChanged()'))
        window.setProperty('animations', True)
        bridge.receive('playLoading', {'key': 'w'})
        assert backdrop.property('phase') > 0 or advanced.wait(3000)
        assert backdrop.property('opacity') == 1 and backdrop.property('phase') > 0
        window.setProperty('animations', False)
        phase = backdrop.property('phase')
        QTest.qWait(40)
        assert backdrop.property('phase') == phase
        playback = dict(playbackId='w-1', seeks=0)  # one playback of w, kept by its pauses
        bridge.receive('audio', dict(key='w', title='Local fixture.wav', playing=True, position=1, duration=4, **playback))
        bridge.receive('playLoading', {})
        assert named('cover').property('idle') is False and named('cursor').isVisible()
        # Until its waveform arrives the track shows placeholder bars and a blank record.
        loading, blank = window.findChild(QQuickItem, 'waveform'), window.findChild(QQuickItem, 'cover')
        # The placeholder bars left of the playhead are lit, the rest stay dim; the edge is the real position.
        lit = named('noisePlayed')
        assert lit.isVisible() and lit.width() == pytest.approx(loading.width() / 4, abs=1)
        bridge.receive('audio', dict(key='w', title='Local fixture.wav', playing=True, position=2, duration=4, **playback))
        assert lit.width() == pytest.approx(loading.width() / 2, abs=1)
        # An unknown length shows no position at all, not even the pointer's while scrubbing.
        bridge.receive('audio', dict(key='w', title='Local fixture.wav', playing=True, position=2, duration=0))
        loading.setProperty('scrub', .5)
        assert not lit.isVisible() and not named('cursor').isVisible()
        loading.setProperty('scrub', -1)
        bridge.receive('audio', dict(key='w', title='Local fixture.wav', playing=True, position=1, duration=4, **playback))
        assert not loading.property('ready') and blank.property('reveal') == 0
        bridge.receive('waveform', dict(key='w', samples=[1000] * 512 + [200] * 512))
        assert loading.property('ready') and blank.property('reveal') == 1 and backdrop.property('opacity') == 0
        assert named('unplayedBars').isVisible() and not named('noiseBars').isVisible()
        # Artwork of another track is ignored; the loaded track's goes on the label as it is.
        from PySide6.QtCore import QBuffer, QByteArray
        from PySide6.QtGui import QColor, QImage

        from dj_digger.gui.artwork import label_image
        picture, encoded = QImage(16, 16, QImage.Format_RGB32), QByteArray()
        picture.fill(QColor('red'))
        buffer = QBuffer(encoded)
        buffer.open(QBuffer.WriteOnly)
        picture.save(buffer, 'PNG')
        bridge.receive('artwork', dict(key='other', image='data:image/png;base64,'))
        assert bridge.artwork == ''
        bridge.receive('artwork', dict(key='w', image=label_image(bytes(encoded))))
        label = window.findChild(QQuickItem, 'labelArtwork')
        deadline = time.monotonic() + 5
        while label.property('opacity') < 1 and time.monotonic() < deadline:
            QTest.qWait(10)
        assert label.property('source').toString().startswith('data:image/png') and label.property('opacity') == 1
        assert len(bridge.waveform) == 1024
        tree = window.findChild(QQuickItem, 'directoryTree-music')
        canvas = window.findChild(QQuickItem, 'waveform')
        def find_item(item, name):
            if item.objectName() == name:
                return item
            return next((found for child in item.childItems() if (found := find_item(child, name))), None)
        scene = window.contentItem()
        tree = find_item(scene, 'directoryTree-music')
        def folder_row(name):
            # Tree rows are named after their full path, so two folders called alike stay apart.
            return 'directory-' + (home / 'Music' / ('House/Deep' if name == 'Deep' else name)).as_posix()
        assert bridge.directoryRoots == [dict(path=str(home / 'Downloads'), kind='downloads'),
                                         dict(path=str(home / 'Music'), kind='music')]
        assert find_item(scene, 'directory-' + (home / 'Sets').as_posix()) is None
        assert find_item(scene, 'addFolder').property('text') == 'Add folder…'
        assert find_item(scene, 'addPlaylist').property('text') == 'Import playlist from link…'
        painted = QSignalSpy(window.frameSwapped)
        window.update()
        assert painted.wait(3000)
        music = find_item(scene, 'root-music')
        point = music.mapToScene(QPointF(100, 16)).toPoint()
        QTest.mouseClick(window, Qt.LeftButton, pos=point)
        assert any(call[0] == 'folder' and Path(call[1]['path']) == home / 'Music' and call[1]['offset'] == 0
                   for call in bridge.backend.calls)
        only_audio = home / 'Music' / 'Only audio'
        expand = find_item(scene, 'expand-music')
        deadline = time.monotonic() + 5
        while not expand.isEnabled() and time.monotonic() < deadline:
            QTest.qWait(10)
        assert expand.isEnabled()
        assert not find_item(scene, 'expand-downloads').isEnabled()
        point = expand.mapToScene(QPointF(expand.width()/2, expand.height()/2)).toPoint()
        QTest.mouseClick(window, Qt.LeftButton, pos=point)
        deadline = time.monotonic() + 5
        while (find_item(tree, folder_row('House')) is None
               or not find_item(tree, folder_row('House')).property('hasChildren')) and time.monotonic() < deadline:
            QTest.qWait(10)
        # Only folders with music in them or below them are listed.
        assert tree.property('rows') == 2
        for name in ('.hidden', 'Only hidden', 'No music', 'Only partial'):
            assert find_item(tree, folder_row(name)) is None
        leaf = find_item(tree, folder_row('Only audio'))
        assert leaf is not None and not leaf.property('hasChildren')
        assert not leaf.property('indicator').isVisible()
        # Wait for the native model to enumerate the leaf and start watching it.
        deadline = time.monotonic() + 10
        while only_audio not in loaded and time.monotonic() < deadline:
            QTest.qWait(10)
        assert only_audio in loaded

        # Move a populated directory in and back out. Each move is one change to the
        # watched parent, and the test waits for automatic detection before the next move.
        staged = tmp_path / 'New folder'
        staged.mkdir()
        (staged / 'new.flac').write_bytes(b'')
        child = staged.rename(only_audio / staged.name)
        # QTest.qWait holds the GIL. Let Qt deliver events and the Python scanner run.
        deadline = time.monotonic() + 10
        while not bridge.directoryHasChildren(str(only_audio)) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        assert bridge.directoryHasChildren(str(only_audio))
        child.rename(staged)
        deadline = time.monotonic() + 10
        while bridge.directoryHasChildren(str(only_audio)) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        assert not bridge.directoryHasChildren(str(only_audio))

        # The native model must see an empty child while the music filter excludes it.
        from dj_digger.gui.directories import NONE

        empty = only_audio / 'Empty'
        empty.mkdir()
        deadline = time.monotonic() + 10
        while bridge._folders.music(str(empty)) != NONE and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        assert bridge._folders.music(str(empty)) == NONE
        assert not bridge.directoryHasChildren(str(only_audio))
        painted = QSignalSpy(window.frameSwapped)
        window.update()
        assert painted.wait(3000)  # Use the settled delegate geometry for the next click.
        house = find_item(tree, folder_row('House'))
        indicator = house.property('indicator')
        point = indicator.mapToScene(QPointF(indicator.width()/2, indicator.height()/2)).toPoint()
        QTest.mouseClick(window, Qt.LeftButton, pos=point)
        deadline = time.monotonic() + 5
        while find_item(tree, folder_row('Deep')) is None and time.monotonic() < deadline:
            QTest.qWait(10)
        assert find_item(tree, folder_row('Deep')) is not None
        bridge.addFolder(QUrl.fromLocalFile(str(home / 'Sets')).toString())
        action, values = bridge.backend.calls[-1]
        assert action == 'add_folder'
        assert Path(values['path']) == home / 'Sets'
        painted = QSignalSpy(window.frameSwapped)
        window.update()
        assert painted.wait(3000)
        frame = window.grabWindow()
        assert not frame.isNull()
        origin = canvas.mapToScene(QPointF(0, 0))
        scale = frame.width() / window.width()
        x, y = int(origin.x() * scale), int(origin.y() * scale)
        width, height = int(canvas.width() * scale), int(canvas.height() * scale)
        # Bars rise from the bottom edge, never mirrored: the loud first half
        # reaches the top rows, the quiet second half leaves them empty while
        # still touching the bottom row.
        background = frame.pixelColor(x+width-2, y+2)
        assert any(frame.pixelColor(x+dx, y+dy) != background
                   for dx in range(2, width//2-2, 2) for dy in range(2, height//4))
        assert all(frame.pixelColor(x+dx, y+dy) == background
                   for dx in range(width//2+4, width-2, 2) for dy in range(2, height//4))
        assert any(frame.pixelColor(x+dx, y+height-1) != background
                   for dx in range(width//2+4, width-2, 2))
        # Scrubbing shows the pointer's time and sends one seek on release; the target stays on
        # screen until the backend reports a matching position.
        assert abs(canvas.property('fraction') - .25) < .01
        seeks = lambda: [c[1]['value'] for c in bridge.backend.calls if c[0] == 'transport' and c[1]['operation'] == 'seek']  # noqa: E731
        QTest.mousePress(window, Qt.LeftButton, pos=canvas.mapToScene(QPointF(canvas.width() * .5, 5)).toPoint())
        QTest.mouseMove(window, canvas.mapToScene(QPointF(canvas.width() * .6, 5)).toPoint())
        QTest.mouseMove(window, canvas.mapToScene(QPointF(canvas.width() * .75, 5)).toPoint())
        assert abs(canvas.property('fraction') - .75) < .01 and not seeks()
        QTest.mouseRelease(window, Qt.LeftButton, pos=canvas.mapToScene(QPointF(canvas.width() * .75, 5)).toPoint())
        assert len(seeks()) == 1 and abs(seeks()[0] - 3) < .05
        assert abs(canvas.property('fraction') - .75) < .01
        bridge.receive('audio', dict(key='w', title='Local fixture.wav', playing=True, position=1, duration=4, **playback))
        assert abs(canvas.property('fraction') - .75) < .01
        bridge.receive('audio', dict(key='w', title='Local fixture.wav', playing=True, position=3, duration=4, **playback))
        assert abs(canvas.property('fraction') - .75) < .01
        bridge.receive('audio', dict(key='w', title='Local fixture.wav', playing=True, position=3.2, duration=4, **playback))
        assert abs(canvas.property('fraction') - .8) < .01
        assert len(bridge.waveform) == 1024
        # The light follows the kick levels the player computed ahead of the speaker.
        from PySide6.QtQml import QQmlEngine, QQmlExpression
        def qml(expression):
            result, _ = QQmlExpression(QQmlEngine.contextForObject(window), window, expression).evaluate()
            return result
        played, kick = find_item(canvas, 'playedBars'), find_item(canvas, 'kickBars')
        # Only the played side pulses; the unplayed side has no peak layer.
        assert find_item(canvas, 'unplayedKickBars') is None
        assert find_item(canvas, 'unplayedBars').property('opacity') == 1
        cover = find_item(scene, 'cover')
        window.setProperty('animations', True)
        # The snapshot says what reached the speaker and when; the clock runs from there.
        qml('audioClock = -1; syncClock(1.0, 5000, 1.5, 5010)')
        assert qml('audioClock') == pytest.approx(1.01) and qml('playhead') == pytest.approx(1.01)
        # Levels every 10 ms from 1.0 s: a kick peaking at 1.09 s. The light samples
        # them 40 ms ahead of the heard time, for the frames still on their way to the eye.
        assert window.property('displayLead') == pytest.approx(.04)
        bridge.receive('kicks', dict(key='w', **playback, start=1.0, step=.01, levels=[0] * 8 + [.5, 1, .6, .2] + [0] * 8))
        qml('lastTick = 5010; pulseTick(5010)')
        assert window.property('flash') == 0
        # It jumps up with the kick, sampled between levels, and is never late;
        # a faint level shows nothing.
        qml('pulseTick(5035)')
        assert window.property('flash') == pytest.approx(.25) and window.property('glow') == pytest.approx(.1 / .85)
        qml('pulseTick(5039)')
        assert window.property('flash') == pytest.approx(.45)
        qml('pulseTick(5050)')
        assert window.property('flash') == pytest.approx(1) and window.property('glow') == pytest.approx(1)
        assert played.property('opacity') == 1 and kick.property('opacity') == pytest.approx(1)
        assert cover.property('opacity') == 1
        assert find_item(cover, 'coverGlow').property('opacity') == pytest.approx(1)
        # The neon covers the whole played side: full-width bars under the played bars' clip, which
        # ends at the cursor; no shader glow under the software renderer.
        cursor_x = canvas.property('fraction') * canvas.width()
        assert kick.property('width') == canvas.width() and kick.parentItem() == played.parentItem()
        assert played.parentItem().width() == pytest.approx(cursor_x)
        window.setProperty('playhead', 3.5)
        assert played.parentItem().width() == pytest.approx(canvas.width() * 3.5 / 4)
        window.setProperty('playhead', 1.01)
        assert find_item(canvas, 'kickGlow').property('active') is False
        # Then it dies away like a lamp, by e every 75 ms, slower than the levels drop,
        # and is under the gate within 150 ms.
        qml('pulseTick(5125)')
        assert window.property('flash') == pytest.approx(math.exp(-1)) and window.property('glow') == pytest.approx((math.exp(-1) - .15) / .85)
        qml('pulseTick(5200)')
        assert window.property('flash') == pytest.approx(math.exp(-2)) and window.property('glow') == 0
        # Levels of another track are ignored.
        bridge.receive('kicks', dict(key='wrong', playbackId='wrong-1', seeks=0, start=1.4, step=.01, levels=[1] * 30))
        qml('pulseTick(6050)')
        assert window.property('flash') == 0
        # The clock never runs past the handed position (1.5 s here).
        bridge.receive('kicks', dict(key='w', **playback, start=1.4, step=.01, levels=[1] * 30))
        qml('pulseTick(6060)')
        assert qml('playhead') == pytest.approx(1.5) and window.property('flash') == pytest.approx(1)
        # A late snapshot re-anchors the clock without cutting the light; another track clears it.
        qml('syncClock(1.4, 6070, 1.55, 6070)')
        assert qml('audioClock') == pytest.approx(1.4) and window.property('flash') == pytest.approx(1)
        qml('clockKey = "other"; syncClock(1.4, 6080, 1.55, 6080)')
        assert window.property('flash') == 0
        bridge.receive('kicks', dict(key='w', **playback, start=0, step=.01, levels=[]))
        QTest.qWait(250)
        assert kick.property('opacity') == 0  # Nothing lingers in a break.
        bridge.receive('audio', dict(key='w', title='Local fixture.wav', playing=False, position=3.2, duration=4, **playback))
        assert canvas.property('opacity') == 1 and cover.property('opacity') == 1
        # While playing with motion on, the playhead follows the interpolated heard clock, at subpixel x.
        bridge.receive('audio', dict(key='w', title='Local fixture.wav', playing=True, position=3.2, duration=4, **playback))
        qml('audioClock = 2; clockAt = 1000; lastPosition = 3')
        qml('pulseTick(1250)')
        assert window.property('playhead') == pytest.approx(2.25)
        assert canvas.property('fraction') == pytest.approx(2.25 / 4)
        cursor = find_item(canvas, 'cursor')
        assert cursor.property('x') == pytest.approx(canvas.width() * 2.25 / 4)
        # Pausing hands the playhead back to the snapshot position.
        bridge.receive('audio', dict(key='w', title='Local fixture.wav', playing=False, position=3.2, duration=4, **playback))
        assert window.property('playhead') == -1 and canvas.property('fraction') == pytest.approx(.8)
        # The peak colours stay under the WCAG 2.3.1 general and red flash thresholds
        # at the layers' full crossfade, in both themes and for every artwork tone.
        def flash_luminance(color):
            r, g, b = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in (color.redF(), color.greenF(), color.blueF())]
            return .2126 * r + .7152 * g + .0722 * b, r / (r + g + b) >= .8, (r - g - b) * 320
        pairs = qml('Object.keys(colorPairs).join(",")').split(',')
        assert pairs[0] == 'magenta-blue' and len(pairs) >= 4
        for pair in pairs:
            window.setProperty('colorPair', pair)
            for theme in ('dark', 'light'):
                window.setProperty('themeChoice', theme)
                for tone in ('waveRestFoot', 'waveRestTop', 'accent2'):
                    base, peak = qml(tone), qml(f'peakColor({tone})')
                    assert peak.hslHueF() == pytest.approx(base.hslHueF(), abs=.01)
                    assert peak.hslSaturationF() >= base.hslSaturationF() - .01 and peak.lightnessF() > base.lightnessF()
                    (y0, red_base, red0), (y1, red_peak, red1) = flash_luminance(base), flash_luminance(peak)
                    assert abs(y1 - y0) < .1, (pair, theme, tone)
                    assert not (red_base or red_peak) or abs(red1 - red0) < 20, (pair, theme, tone)
        assert flash_luminance(qml('accent2'))[1]  # The red bound is exercised.
        # A kick lights the waveform up: on the dark theme the neon is at least twice
        # as bright as the muted rest (a lighter rest read as lit, and the kick as
        # going out), on both themes it is more vivid, and no colour is a saturated
        # red. The resting bars keep 3:1 against the surfaces behind them.
        for pair, theme in itertools.product(pairs, ('dark', 'light')):
            window.setProperty('colorPair', pair)
            window.setProperty('themeChoice', theme)
            # The backdrop is always the pair's two resting colours; only their layout is per track.
            backdrop = find_item(cover, 'coverBackdrop')
            assert (backdrop.property('first'), backdrop.property('second')) == (window.property('waveRestFoot'), window.property('waveRestTop'))
            for side in ('Foot', 'Top'):
                rest, neon = window.property(f'waveRest{side}'), window.property(f'waveNeon{side}')
                (y0, red0, _), (y1, red1, _) = flash_luminance(rest), flash_luminance(neon)
                assert not red0 and not red1, (pair, theme, side)
                assert neon.hsvSaturationF() > rest.hsvSaturationF(), (pair, theme, side)
                if theme == 'dark':
                    assert y1 >= 2 * y0, (pair, side)
                    # Deep and neon, not pastel.
                    assert rest.hsvSaturationF() >= .7 and neon.hsvSaturationF() >= .8, (pair, side)
                for surface in ('panel', 'bg'):
                    y2 = flash_luminance(window.property(surface))[0]
                    assert (max(y0, y2) + .05) / (min(y0, y2) + .05) >= 3, (pair, theme, side, surface)
        window.setProperty('colorPair', 'magenta-blue')
        window.setProperty('animations', False)
        bridge.receive('audio', dict(key='other', title='Other', playing=True, position=0, duration=4))
        assert bridge.waveform == []
        # Switch in place as in the user's screenshots; rendered delegates must
        # not retain light host-palette roles when the app selects a dark theme.
        def contrast(a, b):
            def luminance(color):
                rgb = [color.redF(), color.greenF(), color.blueF()]
                linear = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in rgb]
                return sum(c * weight for c, weight in zip(linear, (.2126, .7152, .0722)))
            light, dark = sorted((luminance(a), luminance(b)), reverse=True)
            return (light + .05) / (dark + .05)

        search = window.findChild(QQuickItem, 'trackSearch')
        store = window.findChild(QQuickItem, 'statusFilter')
        for theme in ('dark', 'light', 'dark'):
            window.setProperty('themeChoice', theme)
            painted = QSignalSpy(window.frameSwapped)
            window.update()
            assert painted.wait(3000)
            search_background = search.property('background').property('color')
            assert contrast(search.property('placeholderTextColor'), search_background) >= 4.5
            assert contrast(search.property('color'), search_background) >= 4.5
            assert contrast(store.property('indicator').property('color'), store.property('background').property('color')) >= 3
            deadline = time.monotonic() + 3
            while any(find_item(tree, folder_row(name)) is None for name in ('House', 'Deep')) and time.monotonic() < deadline:
                QTest.qWait(10)
            for name in ('House', 'Deep'):
                item = find_item(tree, folder_row(name))
                assert item is not None, (theme, name, tree.property('rows'), tree.property('height'))
                background = item.property('background').property('color')
                icon, label = item.property('contentItem').childItems()[:2]
                assert label.property('text') == name
                assert contrast(label.property('color'), background) >= 4.5
                assert contrast(icon.property('color'), background) >= 3
                arrow = item.property('indicator').childItems()[0]
                assert contrast(arrow.property('color'), background) >= 3
            # Disabled controls stay visible but read clearly dimmer than secondary (muted) text.
            search.setProperty('enabled', False)
            surface = search.property('background').property('color')
            disabled = contrast(search.property('color'), surface)
            assert 2 <= disabled <= contrast(window.property('muted'), surface) - 2
            search.setProperty('enabled', True)
        # The chevron folds a folder; its name always opens it, and one whose music is all
        # in subfolders also unfolds them, never folds them away.
        house = find_item(tree, folder_row('House'))
        assert bridge.folderNeedsExpand(str(home / 'Music' / 'House'))
        assert not bridge.folderNeedsExpand(str(home / 'Music' / 'Only audio'))
        calls, rows = len(bridge.backend.calls), tree.property('rows')
        point = house.mapToScene(QPointF(house.width() - 20, house.height() / 2)).toPoint()
        indicator = house.property('indicator')
        chevron = indicator.mapToScene(QPointF(indicator.width()/2, indicator.height()/2)).toPoint()
        def rows_become(count):
            deadline = time.monotonic() + 5
            while tree.property('rows') != count and time.monotonic() < deadline:
                QTest.qWait(10)  # TreeView applies a collapse on its next polish.
            return tree.property('rows') == count
        QTest.mouseClick(window, Qt.LeftButton, pos=point)
        assert rows_become(rows) and bridge.backend.calls[-1][0] == 'folder'
        assert Path(bridge.backend.calls[-1][1]['path']) == home / 'Music' / 'House'
        QTest.mouseClick(window, Qt.LeftButton, pos=chevron)
        assert rows_become(rows - 1) and len(bridge.backend.calls) == calls + 1
        QTest.mouseClick(window, Qt.LeftButton, pos=point)
        assert rows_become(rows) and len(bridge.backend.calls) == calls + 2
        # Folder rows highlight the loaded folder only; loading a playlist clears them.
        own = find_item(tree, folder_row('Only audio'))
        point = own.mapToScene(QPointF(own.width() - 20, own.height() / 2)).toPoint()
        QTest.mouseClick(window, Qt.LeftButton, pos=point)
        folder_call = bridge.backend.calls[-1]
        assert folder_call[0] == 'folder' and Path(folder_call[1]['path']) == home / 'Music' / 'Only audio'
        bridge.receive('folder', {'path': str(home / 'Music' / 'Only audio'), 'offset': 0, 'total': 0})
        bridge.receive('view', dict(title=str(home / 'Music' / 'Only audio'), source='', local=True, generation=2, rows=[]))
        assert own.property('highlighted') is True
        assert house.property('highlighted') is False
        bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=3, rows=[]))
        assert own.property('highlighted') is False
        # A right click offers to hide a folder; once the backend saved it, the tree leaves it out.
        QTest.mouseClick(window, Qt.RightButton, pos=house.mapToScene(QPointF(house.width() - 20, house.height() / 2)).toPoint())
        assert qml('folderMenu.visible') is True and Path(qml('folderMenu.path')) == home / 'Music' / 'House'
        assert qml('folderMenu.itemAt(9).text') == 'Hide folder'
        qml('folderMenu.itemAt(9).triggered(); folderMenu.close()')
        assert bridge.backend.calls[-1][0] == 'hide_folder' and Path(bridge.backend.calls[-1][1]['path']) == home / 'Music' / 'House'
        bridge.receive('sidebar', {'items': [], 'pinned': [], 'hidden': [str(home / 'Music' / 'House')]})
        deadline = time.monotonic() + 5
        while tree.property('rows') != 1 and time.monotonic() < deadline:
            QTest.qWait(10)
        # Only "Only audio" is left: House and the Deep folder inside it are gone.
        assert tree.property('rows') == 1 and find_item(tree, folder_row('Only audio')).isVisible()
        bridge.receive('sidebar', {'items': [], 'pinned': [], 'hidden': []})
        assert bridge.samePath(str(home / 'Music' / './House'), str(home / 'Music' / 'House'))
        assert not bridge.samePath('', str(home / 'Music'))
        assert not errors
        bridge.receive('sidebar', {'items': [], 'pinned': [str(home / 'Sets'), str(home / 'Music'),
                                                         str(home / 'Music' / '.hidden')]})
        assert bridge.directoryRoots == [dict(path=str(home / 'Sets'), kind='custom'), dict(path=str(home / 'Music'), kind='music'),
                                         dict(path=str(home / 'Downloads'), kind='downloads')]
    finally:
        shiboken6.delete(engine)


def test_qml_compact_controls_play_target_and_error_banner(app, tmp_path, monkeypatch):
    import shiboken6
    from PySide6.QtCore import QPointF, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QSignalSpy, QTest

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            self.calls = []
        def submit(self, *args):
            self.calls.append(args)

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda items: warnings.extend(str(w) for w in items))
    bridge = Bridge(engine, backend_factory=PassiveBackend, home_path=tmp_path)
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'pl')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    try:
        window = engine.rootObjects()[0]
        # Geometry and colours are asserted as they settle, without transitions in between.
        # This section checks the expanded toolbar; offscreen Windows can start at 800 px.
        # The explicit compact-width assertions below resize it again.
        window.setWidth(1400)
        window.setProperty('animations', False)
        def settle():
            painted = QSignalSpy(window.frameSwapped)
            window.update()
            assert painted.wait(3000)
        def click(item):
            settle()
            point = item.mapToScene(QPointF(item.width()/2, item.height()/2)).toPoint()
            QTest.mouseClick(window, Qt.LeftButton, pos=point)
        def find(item, name):
            if item.objectName() == name:
                return item
            return next((found for child in item.childItems() if (found := find(child, name))), None)
        bridge.receive('ready', {})
        bridge.receive('sidebar', {'items': [{'source': 'fixture', 'title': 'Test playlist'}]})
        bridge.receive('view', dict(title='Local', source='fixture', local=True, generation=1,
                                    rows=[row('a', 'Alpha'), row('b', 'Beta')]))
        bridge.receive('audio', dict(key='a', title='Alpha', playing=True, duration=180, position=30))
        bridge.table.select(1)
        play = window.findChild(QQuickItem, 'playPause')
        # With a track loaded, Play and Space only pause or resume it, whatever is selected;
        # Enter starts the selected track.
        assert window.property('pauseTarget')
        click(play)
        assert bridge.backend.calls[-1] == ('transport', {'operation': 'toggle', 'value': 0.0})
        window.findChild(QQuickItem, 'trackTable').forceActiveFocus()
        QTest.keyClick(window, Qt.Key_Space)
        assert bridge.backend.calls[-1] == ('transport', {'operation': 'toggle', 'value': 0.0})
        QTest.keyClick(window, Qt.Key_Return)
        assert bridge.backend.calls[-1][0] == 'play' and bridge.backend.calls[-1][1]['keys'] == ['b']
        # Mute is a speaker icon that is struck through while muted; its name stays accessible.
        from PySide6.QtQml import QQmlEngine, QQmlExpression
        mute = window.findChild(QQuickItem, 'muteButton')
        def mute_icon():
            return QQmlExpression(QQmlEngine.contextForObject(mute), mute, 'icon.source.toString()').evaluate()[0]
        assert mute_icon().endswith('icons/volume.svg')
        click(mute)
        assert bridge.backend.calls[-1][0] == 'transport' and bridge.backend.calls[-1][1]['operation'] == 'mute'
        # The button shows what the player reports, not a guess of its own.
        assert mute_icon().endswith('icons/volume.svg')
        bridge.receive('volume', {'volume': .8, 'muted': True})
        assert mute_icon().endswith('icons/volume-muted.svg')
        assert mute.property('text') == 'Wyłącz wyciszenie'
        click(mute)
        bridge.receive('volume', {'volume': .8, 'muted': False})
        assert mute_icon().endswith('icons/volume.svg')
        # With nothing loaded, Play starts the selected track.
        bridge.receive('audio', {})
        assert not window.property('pauseTarget')
        click(play)
        assert bridge.backend.calls[-1][0] == 'play' and bridge.backend.calls[-1][1]['keys'] == ['b']
        bridge.receive('audio', dict(key='a', title='Alpha', playing=True, duration=180, position=30))
        bridge.table.clearSelection()
        # The action buttons are present as soon as a view is loaded and enable with a selection.
        actions = window.findChild(QQuickItem, 'trackActions')
        assert actions.isVisible()
        # Local views expose no store actions. Open saved link belongs to the menu.
        assert window.findChild(QQuickItem, 'openButton') is None
        download_button = window.findChild(QQuickItem, 'downloadButton')
        assert not download_button.isVisible()
        skip = window.findChild(QQuickItem, 'skipButton')
        assert not skip.isEnabled()
        bridge.table.select(1)
        settle()
        assert skip.isEnabled()
        # The row menu's entries per view are covered in test_gui_context_menu.py.
        def qml(expression):
            return QQmlExpression(QQmlEngine.contextForObject(window), window, expression).evaluate()[0]
        bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=2, rows=[row('a', 'Alpha'), row('b', 'Beta')]))
        bridge.table.select(1)
        settle()
        assert download_button.isVisible() and download_button.isEnabled()
        bridge.receive('view', dict(title='Local', source='fixture', local=True, generation=3, rows=[row('a', 'Alpha'), row('b', 'Beta')]))
        bridge.table.select(1)
        settle()
        # The menu bar holds what has no button elsewhere, plus the transport; every entry shows its shortcut in one column.
        titles = [qml(f'menuBar.menuAt({i}).title') for i in range(int(qml('menuBar.count')))]
        assert titles == ['Biblioteka', 'Utwory', 'Odtwarzanie', 'Widok', 'Ustawienia', 'Pomoc']
        entries = [qml(f'menuBar.menuAt({m}).actionAt({i}) ? menuBar.menuAt({m}).actionAt({i}).text : ""')
                   for m in range(len(titles)) for i in range(int(qml(f'menuBar.menuAt({m}).count')))]
        for duplicate in ('Otwórz linki', 'Pobierz', 'Oznacz jako posiadane', 'Pomiń', 'Szukaj', 'Ukryj obsłużone'):
            assert duplicate not in entries
        assert qml('menuBar.menuAt(1).itemAt(0).text') == 'Zaznacz wszystko'
        assert qml('menuBar.menuAt(1).itemAt(0).shortcutText') == 'Ctrl+A'
        assert qml('menuBar.menuAt(4).itemAt(0).shortcutText') == 'Shift+S, Ctrl+,'
        assert qml('menuBar.menuAt(3).itemAt(0).checkable') is True
        assert qml('menuBar.menuAt(1).itemAt(0).leftPadding') == qml('menuBar.menuAt(3).itemAt(0).leftPadding')
        assert qml('contextMenu.itemAt(0).shortcutText') == 'Enter'
        # Keys of actions that left the menus still work and are still listed, with the toolbar naming them too.
        assert download_button.property('keys') == 'D'
        bridge.backend.calls.clear()
        table = window.findChild(QQuickItem, 'trackTable')
        table.forceActiveFocus()
        QTest.keyClick(window, Qt.Key_K)
        assert bridge.backend.calls[-1][0] == 'mark' and bridge.backend.calls[-1][1]['status'] == 'skip'
        listed = qml('shortcutList()')
        assert '  K\tPomiń' in listed and '  Space\tOdtwórz / pauza' in listed and '  Shift+S, Ctrl+,\tPreferencje…' in listed
        # In a folder view a slow second click on the selected name edits it in place (once a double
        # click is ruled out); typing never fires a shortcut, Enter saves and Esc cancels.
        settle()
        pause = QGuiApplication.styleHints().mouseDoubleClickInterval() + 150
        name = table.mapToScene(QPointF(qml('table.columnWidth(0) + table.columnWidth(1)') + 30, 17)).toPoint()
        QTest.mouseClick(window, Qt.LeftButton, pos=name)
        QTest.qWait(pause)
        QTest.mouseClick(window, Qt.LeftButton, pos=name)
        assert find(window.contentItem(), 'cellEditor') is None
        QTest.qWait(pause)
        settle()
        assert find(window.contentItem(), 'cellEditor') is not None
        bridge.backend.calls.clear()
        for char in 'Artist - Song':
            QTest.keyClick(window, char)
        QTest.keyClick(window, Qt.Key_Return)
        settle()
        assert bridge.backend.calls == [('rename', dict(keys=['a'], field='title', value='Artist - Song', generation=3))]
        assert find(window.contentItem(), 'cellEditor') is None
        artist = table.mapToScene(QPointF(qml('table.columnWidth(0)') + 30, 17)).toPoint()
        QTest.mouseClick(window, Qt.LeftButton, pos=artist)
        QTest.qWait(pause)
        settle()
        for char in 'Nobody':
            QTest.keyClick(window, char)
        QTest.keyClick(window, Qt.Key_Escape)
        settle()
        # Esc only cancels the edit; it does not go on to clear the selection.
        assert bridge.table.keys() == ['a']
        assert bridge.backend.calls == [('rename', dict(keys=['a'], field='title', value='Artist - Song', generation=3))]
        assert find(window.contentItem(), 'cellEditor') is None
        # A double click on the name plays, it never edits.
        QTest.mouseDClick(window, Qt.LeftButton, pos=name)
        QTest.qWait(pause)
        settle()
        assert find(window.contentItem(), 'cellEditor') is None and bridge.backend.calls[-1][0] == 'play'
        # Columns: a dragged or fitted width wins over the saved one, the divider fits on
        # double-click without sorting, and the header menu toggles visibility.
        settle()
        qml('table.setColumnWidth(1, 222); table.forceLayout()')
        assert qml('table.columnWidth(1)') == 222
        window.setWidth(1400)
        settle()
        short_title_width = qml('contentWidth(2)')
        bridge.table.update_rows([row('a', 'A much longer track title that needs a wider column')])
        assert qml('contentWidth(2)') > short_title_width
        settle()
        artist_header = qml('header.itemAtCell(Qt.point(1, 0))')
        edge = artist_header.mapToScene(QPointF(artist_header.width() - 3, artist_header.height() / 2)).toPoint()
        QTest.mouseDClick(window, Qt.LeftButton, pos=edge)
        settle()
        assert qml('table.columnWidth(1)') == qml('contentWidth(1)') != 222
        assert bridge.table.sort_column == -1
        middle = artist_header.mapToScene(QPointF(40, artist_header.height() / 2)).toPoint()
        QTest.mouseClick(window, Qt.RightButton, pos=middle)
        settle()
        assert qml('columnMenu.visible') is True and qml('columnMenu.column') == 1
        stores = window.findChild(QObject, 'column-9')
        assert stores.property('text') == 'Sklepy' and stores.property('checked') is True
        assert window.findChild(QObject, 'column-2').property('enabled') is False
        # Genre, year and label show in folder views too, filled from the files' tags.
        assert window.findChild(QObject, 'column-3').property('enabled') is True
        qml('columnMenu.close()')
        bridge.table.update_rows([row('a', 'A track title that pushes the last column offscreen ' * 8)])
        settle()

        # TableView reports -1 for unloaded columns, including visible ones outside the viewport.
        def rendered_width(slot):
            qml(f'table.positionViewAtColumn({slot}, TableView.Contain)')
            settle()
            return qml(f'table.columnWidth({slot})')

        qml('fitColumn(9)')
        assert rendered_width(9) == qml('contentWidth(9)') > 40
        qml('table.positionViewAtColumn(0, TableView.AlignLeft)')
        settle()
        qml('toggleColumn(9)')
        # Unloaded (zero-width) columns report -1 from TableView.
        assert qml('table.columnWidth(9)') <= 0 and stores.property('checked') is False
        assert window.property('hiddenColumns').toVariant() == [10, 11, 9]
        qml('toggleColumn(9); resetColumnWidths()')
        assert stores.property('checked') is True
        assert rendered_width(1) == qml('contentWidth(1)')
        assert rendered_width(9) == qml('contentWidth(9)')
        # A narrower width saved by an older version never cuts statuses or times short.
        qml('table.setColumnWidth(0, 60); table.setColumnWidth(8, 40); table.forceLayout()')
        assert rendered_width(8) == 70
        assert rendered_width(0) == 104
        qml('resetColumnWidths()')
        assert window.property('hiddenColumns').toVariant() == [10, 11]
        # Use a short title again so the first three delegates fit after reordering.
        bridge.table.update_rows([row('a', 'Alpha')])
        settle()
        # Columns can be reordered; the order is tracked for persistence and can be reset.
        qml('table.moveColumn(0, 2)')
        settle()
        assert window.property('columnOrder').toVariant() == [1, 2, 0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
        cells = qml('(function(){ let out = []; for (let c of table.contentItem.children) if (c.column !== undefined && c.row === 0 && c.visible) out.push([Math.round(c.x), c.column]); out.sort((a, b) => a[0] - b[0]); return JSON.stringify(out.slice(0, 3).map(c => c[1])) })()')
        assert json.loads(cells) == [1, 2, 0]
        qml('resetColumnOrder()')
        settle()
        assert window.property('columnOrder').toVariant() == list(range(13))
        # The status bar spans the whole window and the dialog buttons are localized and compact.
        status = window.findChild(QQuickItem, 'statusBar')
        assert status.width() == window.width()
        bridge.receive('question', dict(id='q1', title='Dodaj playlistę', body='', ok='Dodaj',
                                        fields=[dict(name='url', label='Adres', kind='text', value='')]))
        settle()
        assert qml('dialog.standardButton(Dialog.Cancel).text') == 'Anuluj'
        assert qml('dialog.standardButton(Dialog.Ok).text') == 'Dodaj'
        assert qml('dialog.standardButton(Dialog.Cancel).width') < qml('dialog.width') / 3
        qml('dialog.close()')
        settle()
        # Several ticks under one label sit two to a row and answer with the ticked values.
        bridge.receive('question', dict(id='q2', title='Export', body='', ok='Export', fields=[dict(
            name='decks', label='Decks', kind='checks', value=['1'],
            options=[['0', 'CDJ-350, CDJ-850 / 850-K'], ['1', 'CDJ-900, CDJ-2000'], ['2', 'XDJ-AERO']])]))
        settle()
        boxes = [find(window.contentItem(), f'check-decks-{i}') for i in range(3)]
        assert [box.property('checked') for box in boxes] == [False, True, False]
        assert boxes[0].y() == boxes[1].y() < boxes[2].y() and boxes[0].x() < boxes[1].x()
        QTest.mouseClick(window, Qt.LeftButton, pos=boxes[2].mapToScene(QPointF(8, boxes[2].height() / 2)).toPoint())
        settle()
        assert qml('JSON.stringify(dialog.values.decks)') == '["1","2"]'
        qml('dialog.close()')
        settle()
        # Read-only status text is translated with its arguments; a path can be copied.
        bridge.receive('question', dict(id='q3', title='Connect browser', body='', ok='Check connection', fields=[
            dict(name='status', label='Status', kind='note', value='{0}, extension {1}: connected', args=['Chrome', '0.3.1'], options=[]),
            dict(name='folder', label='Extension folder', kind='path', value='/data/browser-extension', options=[])]))
        settle()
        assert 'rozszerzenie 0.3.1: po' in qml('dialog.fields[0].value')
        click(find(window.contentItem(), 'copy-folder'))
        assert QGuiApplication.clipboard().text() == '/data/browser-extension'
        qml('dialog.close()')
        settle()
        for theme in ('light', 'dark'):
            window.setProperty('themeChoice', theme)
            settle()
            playlist = find(window.contentItem(), 'playlist-fixture')
            assert playlist.property('background').property('color') == window.property('rowSelection') == window.property('accent')
            labels = [item.childItems()[0] if item.objectName() == 'playlistMark' else item
                      for item in playlist.property('contentItem').childItems() if item.isVisible()]
            assert all(label.property('color') == window.property('rowSelectionText') for label in labels)
        # Hover lights the row under the pointer, also once the table has scrolled.
        bridge.receive('view', dict(title='Local', source='fixture', local=True, generation=2,
                                    rows=[row(str(i), f'Track {i}') for i in range(60)]))
        settle()
        height = qml('rowHeight')
        qml('table.contentY = rowHeight * 4')
        settle()
        table = window.findChild(QQuickItem, 'trackTable')
        for visible_row in (1, 3):
            point = table.mapToScene(QPointF(200, visible_row * height + height / 2)).toPoint()
            QTest.mouseMove(window, point)
            settle()
            assert qml('table.hoverRow') == 4 + visible_row
        QTest.mouseMove(window, QPointF(2, 2).toPoint())
        settle()
        window.setWidth(760)
        window.setHeight(520)
        bridge.receive('error', {'text': 'Unable to load track. ' * 30})
        bridge.receive('message', {'text': 'Background scan completed'})
        settle()
        banner = window.findChild(QQuickItem, 'errorBanner')
        assert banner.isVisible()
        for name in ('volumeSlider', 'trackActions', 'errorBanner'):
            item = window.findChild(QQuickItem, name)
            for control in ([item] if name != 'trackActions' else item.childItems()):
                if not control.isVisible():
                    continue
                corner = control.mapToScene(QPointF(control.width(), control.height()))
                assert corner.x() <= window.width() + 1, (name, corner)
                assert corner.y() <= window.height() + 1, (name, corner)
        click(window.findChild(QQuickItem, 'errorDetails'))
        assert window.property('dialogOpen')
        QTest.keyClick(window, Qt.Key_Escape)
        settle()
        assert banner.isVisible()
        click(window.findChild(QQuickItem, 'dismissError'))
        assert not banner.isVisible()
        assert 'Unable to load track.' in str(window.property('messages').toVariant())
        # With motion on, the played layer waits for the bars to settle from the noise and is then
        # painted again; it once kept the first frame of the blend, noise over the waveform.
        window.setProperty('animations', True)
        bridge.receive('audio', dict(key='blend', title='Blend', playing=True, position=10, duration=100))
        bridge.receive('waveform', dict(key='blend', samples=[900] * 1024))
        waveform, played = window.findChild(QQuickItem, 'waveform'), window.findChild(QQuickItem, 'playedBars')
        assert waveform.property('moving') and not played.parentItem().isVisible()
        from PySide6.QtCore import SIGNAL
        repainted = QSignalSpy(waveform, SIGNAL('repaint()'))
        deadline = time.monotonic() + 5
        while waveform.property('moving') and time.monotonic() < deadline:
            QTest.qWait(20)
        assert not waveform.property('moving') and played.parentItem().isVisible() and repainted.count() >= 1
        window.setProperty('animations', False)
        assert not warnings
    finally:
        app.removeTranslator(bridge._translator)
        app.removeTranslator(bridge._qt_translator)
        shiboken6.delete(engine)


def test_cart_runs_without_review_and_offers_the_links_it_could_not_add(backend):
    from dj_digger.cart_models import CartBatchOutcome, CartResult
    from dj_digger.models import LinkRecord, Track
    from dj_digger.rows import Row

    worker, events = backend
    worker.rows = online_rows(2)
    bare = Track('No store', 'https://soundcloud.com/example/bare', id=9)
    worker.rows.append(Row(2, bare, [LinkRecord('free', bare, 'https://hypeddit.com/x', '')]))
    worker.services.config.nyp_price = 'suggested'
    seen, opened = [], []
    worker.services.opening.open_one = lambda url, *args: opened.append(url)

    class Cart:
        async def run_batch(self, requests, cancel, *, approve, nyp_price, op, progress, manual=None):
            from dj_digger.cart_models import CartProgress
            assert op == worker.services.operations.visible.id[:8]
            progress(CartProgress('preflight', 1, 2, track_label='private'))
            frame = worker.services.operations.snapshot()
            assert frame['done'] == 1 and frame['total'] == 2 and 'private' not in str(frame)
            assert frame['stage'] == 'cart_preflight'
            seen.append(([r.track.key for r in requests], nyp_price, manual))
            first, second = requests
            return CartBatchOutcome((
                CartResult(first.track.key, first.track.label, 'bandcamp', 'added'),
                CartResult(second.track.key, second.track.label, 'beatport', 'playlist_ready',
                           'not on its page', 'playlist_ready'),
            ), ('bandcamp',))

        async def close(self):
            pass

    worker.services._cart = Cart()
    worker.submit('cart', {'keys': ['1', '2', bare.key], 'generation': 0})
    question = wait_event(events, 'question')
    assert question['title'] == 'Cart results', 'no review form before the cart'
    assert seen == [(['1', '2'], 'suggested', None)]
    summary, log, choice = question['fields']
    assert summary['args'] == [1, 2] and 'no Bandcamp or Beatport link' in log['value']
    # The steps are footer buttons (Close is the dialog's own), the playlist preselected.
    assert choice['kind'] == 'buttons' and question['cancel'] == 'Close'
    assert [value for value, _label in choice['options']] == ['playlist', 'links', 'focus'] and choice['value'] == 'playlist'
    # In a cart counts as acted on, like an opened link; the playlist entry is not in a cart.
    assert [worker.services.state.get(key) for key in ('1', '2')] == ['opened', 'new']
    worker.answer(question['id'], {'next': 'links'})
    while wait_event(events, 'busy')['value']:
        pass
    assert opened == [bare.permalink_url, 'https://beatport.com/track/1']


def test_status_patch_preserves_progress_and_updates_hidden_duplicates(app):
    model = TrackModel()
    model.replace([row('a', 'First'), row('b', 'Other'), row('a', 'Second')])
    model.progress['b'] = .4
    model.filter('', {'statuses': ['new']})
    model.patch_rows({'a': {'status': 'got'}})
    assert [r['key'] for r in model.visible] == ['b'] and model.progress['b'] == .4
    model.patch_rows({'a': {'status': 'new'}})
    assert [r['key'] for r in model.visible] == ['a', 'b', 'a']


def test_folder_tags_arrive_before_the_last_probe_and_stop_on_navigation(backend, tmp_path, monkeypatch):
    from dataclasses import replace

    from dj_digger.models import Track

    worker, events = backend
    old, new = tmp_path / 'old', tmp_path / 'new'
    tracks = [Track(str(i), '', local_id=str(i), local_path=str(old / f'{i}.wav')) for i in (1, 2, 3)]
    def page(folder, offset, *, cancel):
        return (tracks if folder == old else []), [], 0, []
    entered, stopped = threading.Event(), threading.Event()
    def inspect(path, *, inspect, cancel):
        if path.stem == '2':
            entered.set()
            assert cancel.wait(5)
            stopped.set()
        return replace(tracks[int(path.stem) - 1], duration=1200, artist='Tagged')
    monkeypatch.setattr(worker.local, 'page', page)
    monkeypatch.setattr(worker.local, 'register', inspect)
    worker.submit('folder', {'path': str(old)})
    first = wait_event(events, 'view')
    patch = wait_event(events, 'rowPatch')
    assert patch['generation'] == first['generation'] and patch['patches'][tracks[0].key]['artist'] == 'Tagged'
    assert entered.wait(2)
    worker.submit('folder', {'path': str(new)})
    assert wait_event(events, 'view')['title'] == str(new)
    assert stopped.wait(2)


def test_diagnostics_dialog_follows_midnight_and_refuses_replaced_log(backend, monkeypatch, tmp_path):
    import logging
    from datetime import date

    from dj_digger import logging_setup as setup

    day = [date(2026, 1, 20)]
    monkeypatch.setattr(setup, '_today', lambda: day[0])
    first = setup.configure_logging('INFO')
    worker, events = backend
    day[0] = date(2026, 1, 21)
    worker.submit('logs', {})
    question = wait_event(events, 'question')
    second = first.with_name('dj-digger-2026-01-21.log')
    assert question['title'] == 'Diagnostics' and question['body'] == str(second)
    assert setup.current_log_path() == second and second.exists()
    worker.answer(question['id'], {})

    if os.name != 'nt':
        second.rename(second.with_suffix('.saved'))
        target = tmp_path / 'foreign.txt'
        target.write_text('FOREIGN CONTENT')
        second.symlink_to(target)
        worker.submit('logs', {})
        question = wait_event(events, 'question')
        assert question['fields'][0]['value'] == 'File logging status: open (dropped=0)'
        worker.answer(question['id'], {})
        logging.getLogger('dj_digger').info('same-day recovery after replacement')
        assert setup.current_log_path() == second.with_name('dj-digger-2026-01-21.1.log')
        assert target.read_text() == 'FOREIGN CONTENT'


def test_job_logs_correlated_return_failure_and_cancellation(backend, caplog):
    import asyncio
    import logging

    from dj_digger.models import Cancelled

    worker, _ = backend
    ids = []
    async def run():
        async def work(handle):
            ids.append(handle.id[:8])
            if failure is not None:
                raise failure

        for failure in (None, ValueError('private@example.com /private/music.mp3'), Cancelled()):
            try:
                await worker.job('Test task', work, operation='SoundCloud playlist sync')
            except (ValueError, Cancelled):
                pass

    with caplog.at_level(logging.INFO, logger='dj_digger'):
        asyncio.run_coroutine_threadsafe(run(), worker.loop).result(timeout=5)
    boundaries = [r.getMessage() for r in caplog.records if r.getMessage().startswith('Operation ')]
    assert len(boundaries) == 6
    for index, result in enumerate(('returned', 'raised type=ValueError', 'cancelled type=Cancelled')):
        op = f'op={ids[index]} name=SoundCloud playlist sync lane=main'
        assert boundaries[index * 2] == f'Operation started: {op}'
        assert boundaries[index * 2 + 1].startswith(f'Operation ended: {op} outcome={result} elapsed=')
    assert 'private' not in '\n'.join(boundaries)


def test_playback_logs_replacements_replay_failure_and_stop_once(backend, monkeypatch, caplog):
    import asyncio
    import logging
    import re
    from types import SimpleNamespace

    from dj_digger.models import Track
    from dj_digger.player import PlaybackEvent
    from dj_digger.rows import Row
    from dj_digger.services.playback import Prepared, Stream

    worker, _ = backend
    player = worker.services.player
    first = Track('Track A private', '', local_path='/private/a.mp3', local_id='a')
    second = Track('Track B private', '', local_path='/private/b.mp3', local_id='b')
    broken = Track('Broken private', '', local_path='/private/broken.mp3', local_id='c')
    worker.rows = [Row(i, track, []) for i, track in enumerate((first, second, broken))]
    device = SimpleNamespace(start=lambda _: None)

    async def prepare(track):
        if track.key == broken.key:
            raise ValueError(track.local_path)
        return Prepared(track, Stream('synthetic.mp3', duration=100))

    async def noop(*args):
        pass

    def decoder_error():
        raise OSError('private decoder failure')
        yield

    monkeypatch.setattr(player, '_miniaudio', object())
    monkeypatch.setattr(player, '_device_for', lambda *args: device)
    monkeypatch.setattr(player, '_open_stream', lambda *_: iter(()))
    monkeypatch.setattr(worker, 'prepare_track', prepare)
    monkeypatch.setattr(worker, 'load_waveform', noop)
    monkeypatch.setattr(worker, 'load_artwork', noop)
    monkeypatch.setattr(worker, 'publish_now_playing', lambda: None)

    async def run():
        worker.ticker = worker.loop.create_future()
        try:
            for track in (first, second, first):
                await worker.action_play({'generation': 0, 'keys': [track.key]})
            await worker.action_transport({'operation': 'toggle'})
            await worker.action_transport({'operation': 'toggle'})
            generation = player._generation
            with pytest.raises(StopIteration):
                player._generator.send(1)
            with monkeypatch.context() as m:
                m.setattr(player, '_open_stream', lambda *_: decoder_error())
                await worker.action_play({'generation': 0, 'keys': [first.key]})
            with pytest.raises(StopIteration):
                player._generator.send(1)
            assert not player.playing and not player.ended
            await worker.action_transport({'operation': 'toggle'})
            player._events.put(PlaybackEvent('error', generation, 'late error'))
            assert player.take_event() is None
            with pytest.raises(ValueError):
                await worker.action_play({'generation': 0, 'keys': [broken.key]})
            await worker.action_transport({'operation': 'stop'})
        finally:
            worker.ticker.set_result(None)

    with caplog.at_level(logging.INFO, logger='dj_digger'):
        asyncio.run_coroutine_threadsafe(run(), worker.loop).result(timeout=5)
    events = [r.getMessage() for r in caplog.records if r.getMessage().startswith('Playback ')]
    assert 'private' not in '\n'.join(events)
    starts = [line for line in events if line.startswith('Playback started:')]
    ends = [line for line in events if line.startswith('Playback ended:')]
    assert [re.search(r'play=(\d+)', line)[1] for line in starts] == ['1', '2', '3', '4', '5']
    assert [re.search(r'play=(\d+) reason=(\w+)', line).groups() for line in ends] == [
        ('1', 'replaced'), ('2', 'replaced'), ('3', 'finished'), ('4', 'error'), ('5', 'stopped')]
    assert 'replay=1' in starts[3]
    assert events.index(ends[3]) < events.index(starts[4])
    assert any(line.startswith('Playback start failed: play=6 type=ValueError elapsed=') for line in events)
