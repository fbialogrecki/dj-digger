"""Offline desktop contracts for device rows, requests and Preferences."""
import json
import os
import queue
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from dj_digger import volumes

pytest.importorskip('PySide6')
from PySide6.QtTest import QTest

from dj_digger.config import AppConfig
from dj_digger.gui.backend import Backend
from dj_digger.gui.bridge import Bridge, WindowsVolumeEvents
from dj_digger.services.accounts import AccountService
from dj_digger.services.runtime import ApplicationServices
from dj_digger.state import TrackState
from tests.test_gui import app, run_in, wait_event  # noqa: F401  (Qt fixture)


@contextmanager
def desktop(tmp_path, *, watch_volumes=True):
    events = queue.Queue()
    worker = Backend(lambda kind, value: events.put((kind, value)), lambda: ApplicationServices(
        state=TrackState(tmp_path / 'test.sqlite'), config=AppConfig(tmp_path / 'config.json')
    ), watch_volumes=watch_volumes)
    worker.submit('start')
    try:
        yield worker, events
    finally:
        worker.close()
        worker.thread.join(timeout=2)
        assert not worker.thread.is_alive()


def until(events, kind, predicate=lambda _: True):
    deadline = time.monotonic() + 5
    while True:
        event, value = events.get(timeout=max(.01, deadline - time.monotonic()))
        if event == kind and predicate(value):
            return value
        assert time.monotonic() < deadline, (kind, event, value)


def test_explicit_pin_remount_wrong_disk_and_stale_menu(tmp_path, monkeypatch, caplog):
    saved = str(tmp_path / 'old' / 'Sets')
    remapped = str(tmp_path / 'new' / 'Sets')
    for path in (saved, remapped):
        (Path(path) / 'Child').mkdir(parents=True)
    system = volumes.Mount(str(tmp_path), 'system', system=True)
    original = volumes.Mount(str(Path(saved).parent), 'instance-1', 'linux:original-id', 'Private label')
    foreign = volumes.Mount(original.path, 'instance-2', 'linux:foreign-id', 'Foreign')
    remount = volumes.Mount(str(Path(remapped).parent), 'instance-3', original.volume, original.name)
    snapshot = (system, original)
    monkeypatch.setattr(volumes, 'discover_mounts', lambda _: snapshot)
    path = tmp_path / 'config.json'

    with desktop(tmp_path) as (worker, events):
        [device] = until(events, 'sidebar', lambda e: e['volumes'])['volumes']
        assert 'original-id' not in str(device)
        worker.submit('pin', dict(path=saved, token=device['token']))
        pin = until(events, 'sidebar', lambda e: e['bound'].get(saved, {}).get('path'))['bound'][saved]
        assert AppConfig(path).pinned_volumes == {saved: dict(volume=original.volume, path='Sets')}
        before = path.read_bytes()
        worker.submit('folder_children', pin)
        assert until(events, 'folderChildren')['children'] == [str(Path(saved) / 'Child')]
        worker.submit('folder', pin)
        assert until(events, 'folder')['path'] == saved

        snapshot = (system, foreign)
        reads = []
        monkeypatch.setattr(worker.local, 'page', lambda *_a, **_kw: reads.append(True))
        for action in ('folder', 'folder_children', 'folder_reveal', 'hide_folder', 'analyze_folder'):
            worker.submit(action, pin)
            assert until(events, 'error')['text'] == volumes.UNAVAILABLE
        assert not reads
        detached = until(events, 'sidebar', lambda e: e['bound'].get(saved, {}).get('path') is None
                         and e['volumes'] and e['volumes'][0]['name'] == 'Foreign')
        assert detached['bound'][saved]['token'] != pin['token']
        assert until(events, 'folder', lambda e: not e['path'])['path'] == ''
        assert path.read_bytes() == before
        assert all(secret not in caplog.text for secret in (saved, 'original-id', original.name, foreign.name))

    snapshot = (system, foreign, remount)
    with desktop(tmp_path) as (worker, events):
        first = until(events, 'sidebar')
        assert first['pinned'] == [saved] and first['bound'][saved]['path'] is None
        live = until(events, 'sidebar', lambda e: e['bound'][saved]['path'] == remapped)
        assert live['pinned'] == [saved] and path.read_bytes() == before
        worker.submit('unpin', dict(path=remapped, token=live['bound'][saved]['token']))
        assert until(events, 'sidebar', lambda e: not e['pinned'])['volumes']
        assert AppConfig(path).pinned_volumes == {}


def test_discovery_events_discard_old_snapshot_and_do_not_block_close(tmp_path, monkeypatch):
    system = volumes.Mount(str(tmp_path), 'system', system=True)
    drive = volumes.Mount(str(tmp_path / 'USB'), 'old', 'linux:abc', 'Removed')
    entered, released = threading.Event(), threading.Event()
    notifications = queue.Queue()
    calls = []

    def discover(_):
        calls.append(True)
        if len(calls) == 1:
            entered.set()
            released.wait(10)
            return system, drive
        return system,

    monkeypatch.setattr(volumes, 'discover_mounts', discover)
    monkeypatch.setattr(volumes, 'watch_mounts', lambda stop, changed: notifications.put(changed))
    try:
        with desktop(tmp_path, watch_volumes=True) as (worker, events):
            changed = notifications.get(timeout=2)
            assert entered.wait(2)
            assert wait_event(events, 'ready')['volume'] == .8
            changed()
            changed()
            # Flush the backend callbacks so the old generation is invalid before its worker finishes.
            run_in(worker, worker.volumes.refresh()).result(timeout=2)
            assert not until(events, 'sidebar', lambda e: not e['mountsPending'])['volumes']
            assert len(calls) == 2
            assert not released.is_set()
            released.set()
    finally:
        released.set()

    entered.clear()
    released.clear()
    calls.clear()
    try:
        with desktop(tmp_path, watch_volumes=True) as (_, events):
            assert entered.wait(2)
            assert wait_event(events, 'ready')
    finally:
        released.set()


def test_stalled_pin_does_not_hold_back_other_device_events_or_actions(tmp_path, monkeypatch):
    system = volumes.Mount(str(tmp_path), 'system', system=True)
    blocked = volumes.Mount(str(tmp_path / 'Blocked'), 'one', 'linux:blocked')
    healthy = volumes.Mount(str(tmp_path / 'Healthy'), 'two', 'linux:healthy')
    Path(healthy.path).mkdir()
    stalled, release = threading.Event(), threading.Event()
    snapshot = (system, blocked)
    config = AppConfig(tmp_path / 'config.json')
    config.pinned_directories = [blocked.path]
    config.pinned_volumes = {blocked.path: dict(volume=blocked.volume, path='.')}
    config.save()
    check = volumes.Mount.checked

    def checked(mount, path, mounts):
        if mount == blocked:
            stalled.set()
            release.wait(10)
        return check(mount, path, mounts)

    monkeypatch.setattr(volumes.Mount, 'checked', checked)
    monkeypatch.setattr(volumes, 'discover_mounts', lambda _: snapshot)
    try:
        with desktop(tmp_path) as (worker, events):
            assert stalled.wait(2)
            snapshot = (system, healthy)
            worker.submit('refresh_volumes')
            sidebar = until(events, 'sidebar', lambda e: [v['path'] for v in e['volumes']] == [healthy.path])
            assert sidebar['bound'][blocked.path]['path'] is None
            worker.submit('folder_children', sidebar['volumes'][0])
            assert until(events, 'folderChildren')['children'] == []
            assert not release.is_set()
    finally:
        release.set()


def test_unbindable_local_devices_are_present_and_deny_device_actions(tmp_path, monkeypatch):
    system = volumes.Mount(str(tmp_path), 'system', system=True)
    unknown = volumes.Mount(str(tmp_path / 'Unknown'), 'one')
    first = volumes.Mount(str(tmp_path / 'First'), 'two', 'linux:duplicate')
    second = volumes.Mount(str(tmp_path / 'Second'), 'three', first.volume)
    network = volumes.Mount(str(tmp_path / 'Network'), 'four', eligible=False)
    snapshot = (system, unknown, first, second, network)
    monkeypatch.setattr(volumes, 'discover_mounts', lambda _: snapshot)
    monkeypatch.setattr(volumes.Mount, 'checked', lambda *_: pytest.fail('unsafe device was probed'))
    with desktop(tmp_path) as (worker, events):
        sidebar = until(events, 'sidebar', lambda e: e['volumes'])
        assert {row['path'] for row in sidebar['volumes']} == {unknown.path, first.path, second.path}
        assert all(not row['browsable'] and row['token'] for row in sidebar['volumes'])
        for row in sidebar['volumes']:
            for action in ('folder', 'folder_children', 'pin', 'add_folder'):
                worker.submit(action, row)
                assert until(events, 'error')['text'] == volumes.UNAVAILABLE
        assert not worker.services.config.pinned_volumes
        snapshot = (system,)
        worker.submit('refresh_volumes')
        until(events, 'sidebar', lambda e: not e['volumes'])
        worker.submit('folder', sidebar['volumes'][0])
        assert until(events, 'error')['text'] == volumes.UNAVAILABLE


def test_saved_device_path_is_protected_before_the_first_sidebar(tmp_path, monkeypatch):
    saved = tmp_path / 'Previously mounted here'
    saved.mkdir()
    config = AppConfig(tmp_path / 'config.json')
    config.pinned_directories = [str(saved)]
    config.pinned_volumes = {str(saved): dict(volume='linux:saved', path='.')}
    config.save()
    entered, release = threading.Event(), threading.Event()

    def recover(_db):
        entered.set()
        release.wait(5)
        return []

    monkeypatch.setattr('dj_digger.export.recover', recover)
    with desktop(tmp_path) as (worker, events):
        try:
            assert entered.wait(2) and worker.sidebar_payload is None
            worker.submit('folder', dict(path=str(saved)))
            assert until(events, 'error')['text'] == volumes.UNAVAILABLE
            assert worker.folder is None and worker.sidebar_payload is None
        finally:
            release.set()


def test_preferences_unchanged_preserve_spelling_and_concurrent_pin(tmp_path, monkeypatch):
    monkeypatch.setattr(AccountService, 'browser_choices', lambda _: ([('', 'System default')], ''))
    local = str(tmp_path / 'Legacy ')
    added = str(tmp_path / 'Added')
    (tmp_path / 'Added').mkdir()
    saved = str(tmp_path / 'Saved')
    config = AppConfig(tmp_path / 'config.json')
    config.pinned_directories = [local, saved]
    config.pinned_volumes = {saved: dict(volume='linux:abc', path='Sets')}
    config.save()
    before = config.path.read_bytes()
    with desktop(tmp_path) as (worker, events):
        wait_event(events, 'ready')
        worker.submit('settings')
        question = until(events, 'question')
        answer = {f['name']: f['value'] for f in question['fields']}
        assert answer['pinned_directories'] == f'{local}\n{saved}'
        worker.answer(question['id'], answer)
        until(events, 'presentation')
        assert config.path.read_bytes() == before

        worker.submit('settings')
        question = until(events, 'question')
        worker.submit('add_folder', dict(path=added))
        until(events, 'sidebar', lambda e: added in e['pinned'])
        answer['pinned_directories'] = local
        worker.answer(question['id'], answer)
        until(events, 'presentation')
        loaded = AppConfig(config.path)
        assert loaded.pinned_directories == [local, added]
        assert not loaded.pinned_volumes


def test_bridge_lazy_controls_and_detached_path_collision(app, tmp_path, monkeypatch):  # noqa: F811
    class Passive:
        def __init__(self, emit):
            self.calls = []

        def submit(self, *args):
            self.calls.append(args)

    bridge = Bridge(None, backend_factory=Passive, home_path=tmp_path)
    try:
        def no_probe(*args):
            pytest.fail('passive device rows must not probe the disk')

        path = str(tmp_path / 'Downloads')
        child = str(Path(path) / 'Sets')
        # Both defaults lie below the protected test mount, so the legacy Qt model has no roots here.
        monkeypatch.setattr(bridge._directories, 'setRootPath', no_probe)
        monkeypatch.setattr(bridge._folders, '_scan', no_probe)
        bridge.receive('sidebar', dict(items=[], pinned=[path], bound={path: dict(path=None, token='detached')},
                                      volumes=[dict(path=path, name='Foreign', token='live')],
                                      protected=[str(tmp_path)]))
        assert [(row['path'], row['state']) for row in bridge.directoryRoots] == [
            (path, 'detached'), (path, 'legacy'), (str(tmp_path / 'Music'), 'unavailable')
        ]
        assert not bridge.isPinned(path)
        assert not bridge.directoryHasChildren(path, 'detached')
        assert not bridge.directoryIndex(path).isValid()
        assert not bridge.folderMatches(bridge.directoryIndex(path, 'live'), 'Sets')
        assert not bridge.folderNeedsExpand(path, 'live')
        bridge._folders._check_empty()
        assert bridge.backend.calls == [('start',)]

        bridge.expandDirectory(path, 'live')
        bridge.folderAction('unpin', path, 'detached')
        assert bridge.backend.calls[-2:] == [
            ('folder_children', dict(path=path, token='live')), ('unpin', dict(path=path, token='detached'))
        ]
        bridge.receive('folderChildren', dict(path=path, token='live', children=[child]))
        assert bridge.directoryLoaded(path, 'live') and bridge.directoryHasChildren(path, 'live')
        assert bridge.folderMatches(bridge.directoryIndex(path, 'live'), 'SETS')
        bridge.receive('sidebar', dict(items=[], pinned=[path], bound={path: dict(path=None, token='detached')},
                                      protected=[str(tmp_path)]))
        bridge.receive('folderChildren', dict(path=path, token='live', children=[child]))
        assert not bridge.directoryRouteCurrent('live')
        assert not bridge.directoryIndex(path, 'live').isValid()
        assert bridge.directoryRouteCurrent('detached')
        QTest.qWait(1)
    finally:
        bridge._folders.stop()


def test_windows_native_event_requests_refresh_for_same_letter_replacements():
    from ctypes import addressof
    from ctypes.wintypes import MSG

    changes = []
    watcher = WindowsVolumeEvents(lambda: changes.append(True))
    message = MSG()
    message.message = 0x0219
    assert watcher.nativeEventFilter(b'windows_generic_MSG', addressof(message)) == (False, 0)
    assert watcher.nativeEventFilter(b'windows_generic_MSG', addressof(message)) == (False, 0)
    message.message = 0x000F
    assert watcher.nativeEventFilter(b'windows_generic_MSG', addressof(message)) == (False, 0)
    assert changes == [True, True]


def test_qml_cold_inventory_keeps_verified_local_actions_available(app, tmp_path, monkeypatch):  # noqa: F811
    import shiboken6
    from PySide6.QtCore import Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    from tests.test_gui_preferences import Window

    home = tmp_path / 'home'
    # Win32 strips trailing spaces from real directory names.
    local = home / ('Legacy folder' if os.name == 'nt' else 'Legacy ')
    disk, unknown = tmp_path / 'Drive', tmp_path / 'Unknown'
    # The original mount is gone. The same spelling now points to an ordinary system directory.
    bound = home / 'Saved from disk'
    for folder in (local, bound, disk, unknown, home / 'Downloads', home / 'Music'):
        folder.mkdir(parents=True)
    config = AppConfig(tmp_path / 'config.json')
    config.onboarded = True
    config.pinned_directories = [str(local), str(bound)]
    config.pinned_volumes = {str(bound): dict(volume='linux:original', path='Sets')}
    config.save()
    mounts = (volumes.Mount(str(tmp_path), 'system', system=True),
              volumes.Mount(str(disk), 'foreign', 'linux:foreign'),
              volumes.Mount(str(unknown), 'unknown'))
    started, release = threading.Event(), threading.Event()

    def discover(_anchors):
        if not started.is_set():
            started.set()
            release.wait(10)
        return mounts

    monkeypatch.setattr(volumes, 'discover_mounts', discover)
    # The first notification is controlled by release. The separate event-overtake test covers activation refreshes.
    monkeypatch.setattr(Bridge, '_application_state', lambda _self, _state: None)
    engine = QQmlApplicationEngine()
    bridge = Bridge(engine, home_path=home, watch_native=True, backend_factory=lambda emit: Backend(
        emit, lambda: ApplicationServices(config=AppConfig(config.path), state=TrackState(tmp_path / 'test.sqlite')),
        watch_volumes=True,
    ))
    warnings, reads, lookups, roots, reveals, errors = ([] for _ in range(6))
    engine.warnings.connect(lambda found: warnings.extend(str(w) for w in found))
    bridge.event.connect(lambda kind, value: errors.append(value['text']) if kind == 'error' else None)
    native_index, set_root = bridge._directories.index, bridge._directories.setRootPath

    def index(*args):
        if args and isinstance(args[0], str):
            lookups.append(args[0])
        return native_index(*args)

    monkeypatch.setattr(bridge._directories, 'index', index)
    monkeypatch.setattr(bridge._directories, 'setRootPath', lambda path: roots.append(path) or set_root(path))
    monkeypatch.setattr(bridge, '_show_folder', reveals.append)

    def wait(check):
        deadline = time.monotonic() + 4
        while not check() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.005)
        assert check()

    try:
        assert started.wait(2)
        engine.rootContext().setContextProperty('desktop', bridge)
        engine.rootContext().setContextProperty('systemLanguage', 'en')
        engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
        ui = Window(engine, bridge)
        wait(lambda: bridge.ready and bridge._mounts_pending and ui.item('root-' + str(local)) is not None)
        assert not roots
        assert next(row for row in bridge.directoryRoots if row.get('pin') == str(bound))['state'] == 'detached'
        worker = bridge.backend
        page = worker.local.page
        monkeypatch.setattr(worker.local, 'page', lambda path, *args, **kwargs:
                            reads.append(str(path)) or page(path, *args, **kwargs))

        ui.item('root-' + str(local)).forceActiveFocus()
        QTest.keyClick(ui.window, Qt.Key_Return)
        wait(lambda: bridge.folder.get('path') == str(local))
        bridge.showFolder(str(local))
        wait(lambda: reveals == [str(local)])
        for unsafe in (bound, unknown):
            before = len(errors)
            bridge.openFolder(str(unsafe), 0)
            wait(lambda: len(errors) > before)
            assert errors[-1] == volumes.UNAVAILABLE
        assert bridge._mounts_pending and reads == [str(local)] and not roots

        release.set()
        wait(lambda: not bridge._mounts_pending and len(bridge.directoryRoots) == 6)
        wait(lambda: bridge.directoryIndex(str(local)).isValid())
        assert all(volumes.within(path, str(home)) for path in roots)
        assert str(bound) not in roots
        assert not lookups and not warnings, warnings
        assert bridge.folder.get('path') == str(local)
    finally:
        release.set()
        bridge.stop_volume_events()
        bridge._folders.stop()
        bridge.backend.close()
        bridge.backend.thread.join(timeout=3)
        shiboken6.delete(engine)
        assert not bridge.backend.thread.is_alive()


def test_qml_local_folder_click_unfolds_when_child_scan_finishes(app, tmp_path, monkeypatch):  # noqa: F811
    import shiboken6
    from PySide6.QtCore import QPointF, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    from dj_digger.gui import directories
    from tests.test_gui_preferences import Window

    music = tmp_path / 'Music'
    branch, sibling = music / 'Branch', music / 'Plain'
    child = branch / 'Deep'
    for path in (child, sibling):
        path.mkdir(parents=True)
        (path / 'Fixture.wav').touch()

    release = threading.Event()
    scan = directories.has_audio

    def hold_child(path, stop, protected):
        if Path(path) == child:
            assert release.wait(8)
        return scan(path, stop, protected)

    monkeypatch.setattr(directories, 'has_audio', hold_child)
    calls = []

    class Passive:
        def __init__(self, emit):
            pass

        def submit(self, action, values=None):
            calls.append((action, values))

    engine = QQmlApplicationEngine()
    bridge = Bridge(engine, backend_factory=Passive, home_path=tmp_path)

    def wait(check):
        deadline = time.monotonic() + 3
        while not check() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.005)
        assert check()

    try:
        engine.rootContext().setContextProperty('desktop', bridge)
        engine.rootContext().setContextProperty('systemLanguage', 'en')
        engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
        ui = Window(engine, bridge)
        bridge.receive('ready', {})
        wait(lambda: ui.item('expand-music').isVisible())
        ui.item('root-music').forceActiveFocus()
        QTest.keyClick(ui.window, Qt.Key_Right)

        branch_name, child_name = 'directory-' + branch.as_posix(), 'directory-' + child.as_posix()
        def visible(name):
            return (item := ui.item(name)) is not None and item.isVisible()

        wait(lambda: visible(branch_name))
        row = ui.item(branch_name)
        assert bridge.folderNeedsExpand(str(branch))
        assert not row.property('hasChildren') and not visible(child_name)
        point = row.mapToScene(QPointF(row.width() / 2, row.height() / 2)).toPoint()
        QTest.mouseClick(ui.window, Qt.LeftButton, pos=point)
        assert [value for action, value in calls if action == 'folder'] == [{'path': branch.as_posix(), 'offset': 0}]
        release.set()
        wait(lambda: visible(child_name))
    finally:
        release.set()
        bridge._folders.stop()
        shiboken6.delete(engine)


def test_qml_device_rows_detached_pins_menus_and_stale_tokens(app, tmp_path, monkeypatch):  # noqa: F811
    import shiboken6
    from PySide6.QtCore import QPointF, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
    from PySide6.QtTest import QSignalSpy

    class Passive:
        def __init__(self, emit):
            self.calls = []

        def submit(self, *args):
            self.calls.append(args)

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    home = tmp_path / 'home'
    (home / 'Downloads').mkdir(parents=True)
    media = tmp_path / 'media'
    # Nothing below the mount exists: a disk read of a device row would fail loudly or find nothing.
    device, legacy, child = str(media / 'USB'), str(media / 'Old' / 'Sets'), str(media / 'USB' / 'Crates')
    engine = QQmlApplicationEngine()
    bridge = Bridge(engine, backend_factory=Passive, home_path=home)
    probes = []
    real_root = bridge._directories.setRootPath
    monkeypatch.setattr(bridge._directories, 'setRootPath', lambda path: probes.append(path) or real_root(path))
    monkeypatch.setattr(bridge._folders, '_scan', lambda *args: probes.append(args[0]))
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    errors = []
    engine.warnings.connect(lambda warnings: errors.extend(str(w) for w in warnings))
    calls = bridge.backend.calls
    try:
        window = engine.rootObjects()[0]
        window.setProperty('animations', False)
        bridge.receive('ready', {})
        volumes_payload = [dict(path=device, name='USB Stick', token='dev')]
        sidebar = dict(items=[], pinned=[device, legacy], hidden=[],
                       bound={device: dict(path=None, token='det')}, legacy={legacy: 'leg'},
                       volumes=volumes_payload, protected=[str(media)])
        bridge.receive('sidebar', sidebar)

        def qml(expression, scope=window):
            return QQmlExpression(QQmlEngine.contextForObject(scope), scope, expression).evaluate()[0]

        def find(name, item=None):
            item = item or window.contentItem()
            if item.objectName() == name:
                return item
            return next((found for kid in item.childItems() if (found := find(name, kid))), None)

        def settle():
            painted = QSignalSpy(window.frameSwapped)
            window.update()
            assert painted.wait(3000)

        def click(item, button=Qt.LeftButton):
            QTest.mouseClick(window, button, pos=item.mapToScene(QPointF(8, item.height() / 2)).toPoint())

        def visible_entries():
            count = qml('folderMenu.count')
            return [qml(f'folderMenu.itemAt({i}).text') for i in range(count)
                    if qml(f'folderMenu.itemAt({i}).visible') and qml(f'folderMenu.itemAt({i}).text')]

        settle()
        # The detached pin keeps its slot, greyed and named "not connected"; a live foreign disk at the same
        # path is a separate device row with the drive icon and its label.
        detached, live = find('root-' + device), find('root-device-' + device)
        assert detached is not None and live is not None and find('root-' + legacy) is not None
        assert detached.parentItem().y() < live.parentItem().y()
        assert qml('Accessible.name', detached) == 'USB, Not connected'
        assert find('rootStatus', detached).isVisible()
        assert qml('Accessible.name', live) == 'USB Stick, Device'
        assert find('rootIcon', live).property('source').toString().endswith('icons/drive.svg')
        before = len(calls)
        click(detached)
        detached.forceActiveFocus()
        for key in (Qt.Key_Return, Qt.Key_Right):
            QTest.keyClick(window, key)
        assert calls[before:] == []
        QTest.keyClick(window, Qt.Key_Menu)
        assert qml('folderMenu.visible') and visible_entries() == ['Copy path', 'Unpin folder']
        qml('folderMenu.itemAt(8).triggered(); folderMenu.close()')
        assert calls[-1] == ('unpin', dict(path=device, token='det'))

        # Keyboard: Down reaches the device row, Right asks for one listing level and unfolds when it lands.
        detached.forceActiveFocus()
        walked = []
        for _ in range(4):
            QTest.keyClick(window, Qt.Key_Down)
            walked.append(window.activeFocusItem().objectName())
        assert walked == ['root-' + legacy, 'root-downloads', 'root-music', 'root-device-' + device]
        QTest.keyClick(window, Qt.Key_Right)
        assert calls[-1] == ('folder_children', dict(path=device, token='dev'))
        assert not find('directoryTree-device-' + device).isVisible()
        bridge.receive('folderChildren', dict(path=device, token='dev', children=[child]))
        settle()
        assert find('directory-' + child) is not None and find('directory-' + child).isVisible()
        # An unread subfolder shows a chevron; Enter opens it through the device route.
        assert find('pendingIndicator', find('directory-' + child)).isVisible()
        click(find('directory-' + child), Qt.LeftButton)
        assert calls[-1] == ('folder', dict(path=child, offset=0, token='dev'))

        # Pages of a device folder keep its route token.
        bridge.receive('view', dict(title=device, source='', local=True, generation=1, rows=[]))
        bridge.receive('folder', dict(path=device, token='dev', offset=0, total=600, directories=[]))
        settle()
        assert live.property('highlighted') and not detached.property('highlighted')
        qml('desktop.openFolder(desktop.folder.path, desktop.folder.offset + 250, desktop.folder.token || "")')
        assert calls[-1] == ('folder', dict(path=device, offset=250, token='dev'))

        # A legacy path pin on a recognised device offers explicit binding through its route.
        qml(f'root.folderMenuAt({json.dumps(legacy)}, desktop.directoryRoots.find(r => r.pin === {json.dumps(legacy)}))')
        assert 'Pin to this device' in visible_entries() and 'Unpin folder' in visible_entries()
        qml('folderMenu.itemAt(10).triggered(); folderMenu.close()')
        assert calls[-1] == ('pin', dict(path=legacy, token='leg'))

        # A sidebar update rebuilds the rows: the device row keeps its unfolding and the focus.
        live.forceActiveFocus()
        assert live.hasActiveFocus() and qml('root.folderFocusKey') == 'device:dev', qml('root.folderFocusKey')
        bridge.receive('sidebar', dict(sidebar, volumes=[*volumes_payload, dict(path=str(media / 'B'), name='B', token='b')]))
        settle()
        live = find('root-device-' + device)
        assert find('directory-' + child).isVisible() and live.hasActiveFocus()

        # The device goes away while its menu is open: the menu closes and a late trigger sends nothing.
        qml(f'root.folderMenuAt({json.dumps(device)}, desktop.directoryRoots.find(r => r.kind === "device"))')
        assert qml('folderMenu.token') == 'dev' and qml('folderMenu.visible')
        bridge.receive('sidebar', dict(sidebar, volumes=[]))
        assert not qml('folderMenu.visible')
        before = len(calls)
        qml('folderMenu.itemAt(0).triggered()')
        assert calls[before:] == []
        late = len(calls)
        bridge.receive('folderChildren', dict(path=device, token='dev', children=[child]))
        settle()
        assert find('root-device-' + device) is None and calls[late:] == []
        bridge.receive('sidebar', dict(sidebar, volumes=[dict(path=device, name='USB Stick', token='unknown',
                                                              browsable=False)]))
        settle()
        present = find('root-device-' + device)
        assert qml('Accessible.name', present) == 'USB Stick, Device'
        assert find('rootIcon', present).property('source').toString().endswith('icons/drive.svg')
        assert find('rootStatus', present).isVisible() and find('rootStatus', present).property('text') == 'Device'
        before = len(calls)
        click(present)
        present.forceActiveFocus()
        QTest.keyClick(window, Qt.Key_Right)
        QTest.keyClick(window, Qt.Key_Menu)
        assert visible_entries() == ['Copy path']
        assert calls[before:] == []
        assert not [path for path in probes if str(path).startswith(str(media))]
        assert not errors, errors
    finally:
        bridge._folders.stop()
        shiboken6.delete(engine)
