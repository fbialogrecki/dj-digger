"""Presentation preferences in gui.json are read off the Qt thread, checked at the boundary and kept across restarts."""
import json
import threading
from pathlib import Path

import pytest

pytest.importorskip('PySide6')
import test_gui

app = test_gui.app

GOOD = dict(language='pl', theme='contrast', sidebarWidth=265, sidebarSplit=.37, sidebarVisible=True,
            sidebarCollapsed=['playlists', 'folders'], keyNotation='classic', animations=False, compactRows=True,
            colors='magenta-blue', columnWidthOverrides={'3': 157}, hiddenColumns=[4, 5, 11],
            columnOrder=[0, 2, 1, *range(3, 13)], recent=[dict(kind='playlist', target='local:próba')],
            previewStart='30', vinyl=False, sortColumn=3, sortReverse=True)


def test_presentation_keeps_valid_values_and_drops_only_bogus_ones(tmp_path):
    from dj_digger.gui import presentation, read_presentation

    bogus = dict(GOOD, width=10**100, height=float('nan'), sidebarWidth=float('inf'), sortColumn=True,
                 sidebarSplit=-1e400, compactRows=1, unknown={'deep': [[[1]]]},
                 columnWidthOverrides={'3': 157, '4': 10**30, '5': None, 'x': 9},
                 recent=[dict(kind='playlist', target='local:próba', extra=10**100), 'junk', dict(kind=1, target='x')])
    assert presentation(bogus) == {k: v for k, v in GOOD.items() if k not in ('sidebarWidth', 'sidebarSplit', 'sortColumn',
                                                                            'compactRows')}
    # Earlier versions saved whole columns as floats, which still restore. A fraction is dropped.
    assert presentation(dict(hiddenColumns=[4.0, 11], columnOrder=[0.5])) == dict(hiddenColumns=[4.0, 11])
    assert presentation(['other']) == {} and presentation({k: None for k in GOOD}) == {}
    path = tmp_path / 'gui.json'
    for text in ('{"theme":', '["other"]', '{"unknown":' + '[' * 100_000 + ']' * 100_000 + '}', '\udcff'):
        path.write_text(text, encoding='utf-8', errors='surrogateescape')
        assert read_presentation(path) == {}
    assert read_presentation(tmp_path / 'missing.json') == {}
    assert read_presentation(tmp_path) is None  # an unreadable file shows the defaults and is never replaced


class Window:
    """One desktop window over a passive backend. Its close() persists what the window saved, as shutdown does."""

    def __init__(self, path):
        from PySide6.QtCore import QUrl, Slot
        from PySide6.QtQml import QQmlApplicationEngine

        from dj_digger.gui.bridge import Bridge

        class PassiveBackend:
            def __init__(self, emit):
                pass

            def submit(self, *args):
                pass

        class SavingBridge(Bridge):
            @Slot()
            def close(self):
                if self._settings is not None:
                    path.write_text(json.dumps(self._settings), encoding='utf-8')

        self.engine = QQmlApplicationEngine()
        self.bridge = SavingBridge(self.engine, backend_factory=PassiveBackend, home_path=path.parent)
        self.engine.rootContext().setContextProperty('desktop', self.bridge)
        self.engine.rootContext().setContextProperty('systemLanguage', 'en')
        self.engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
        self.window = self.engine.rootObjects()[0]

    def qml(self, expression):
        from PySide6.QtQml import QQmlEngine, QQmlExpression

        result = QQmlExpression(QQmlEngine.contextForObject(self.window), self.window, expression)
        value, _ = result.evaluate()
        assert not result.hasError(), result.error().toString()
        return value.toVariant() if hasattr(value, 'toVariant') else value

    def wait(self, condition):
        from PySide6.QtTest import QTest

        for _ in range(300):
            if condition():
                return True
            QTest.qWait(10)
        return condition()

    def close(self):
        import shiboken6

        self.window.close()
        # The saved language installed app-wide translators, and bridges outlive their tests, so restore English.
        self.bridge.language('')
        shiboken6.delete(self.engine)


def test_saved_layout_survives_repeated_restarts_hidden_sidebars_and_narrow_screens(app, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    path = tmp_path / 'dj-digger' / 'gui.json'
    path.parent.mkdir()
    # Saved on a larger monitor than the offscreen screen, with a sidebar wider than the earlier 400 px restore cap.
    path.write_text(json.dumps(dict(GOOD, width=1400, height=900)), encoding='utf-8')
    expected = dict(GOOD, width=1400, height=900)
    screen = app.primaryScreen().size()
    assert 760 <= screen.width() < 1400 and screen.height() < 900
    for cycle in range(4):
        ui = Window(path)
        try:
            assert ui.wait(lambda: ui.qml('themeChoice') == 'contrast')
            assert ui.qml('sidebarCollapsed') == expected['sidebarCollapsed']
            assert ui.qml('height') == screen.height()  # fitted to this screen only
            assert ui.qml('width') == (screen.width() if cycle < 2 else 760)
            if cycle == 0:
                ui.qml('sidebarVisible = false')
                expected['sidebarVisible'] = False
            elif cycle == 1:
                # Shown again on a narrow window, the sidebar fits it and keeps its chosen width.
                assert ui.qml('sidebar.visible') is False
                ui.qml('width = 760; sidebarVisible = true')
                assert ui.wait(lambda: ui.qml('sidebar.width') <= 240)
                expected.update(sidebarVisible=True, width=760)
            elif cycle == 2:
                assert ui.qml('sidebar.width') <= 240
                ui.qml('sidebar.SplitView.preferredWidth = 500')  # what a drag on a wide window leaves
                expected['sidebarWidth'] = 500
            else:
                assert ui.qml('sidebar.SplitView.preferredWidth') == 500
        finally:
            ui.close()
        saved = json.loads(path.read_text(encoding='utf-8'))
        # The stored window size outlives starts on a smaller screen until the window is resized.
        assert {k: saved.get(k) for k in expected} == expected, cycle


def test_overflowing_numbers_drop_only_themselves(app, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    path = tmp_path / 'dj-digger' / 'gui.json'
    path.parent.mkdir()
    path.write_text(json.dumps(dict(GOOD, width=10**100)), encoding='utf-8')
    ui = Window(path)
    try:
        assert ui.wait(lambda: ui.qml('themeChoice') == 'contrast')
        assert ui.qml('keyNotation') == 'classic' and ui.qml('columnOrder') == GOOD['columnOrder']
    finally:
        ui.close()
    assert {k: v for k, v in json.loads(path.read_text()).items() if k in GOOD} == GOOD


def test_settings_are_read_off_the_qt_thread_and_an_early_close_keeps_the_file(app, tmp_path, monkeypatch):
    from PySide6.QtTest import QSignalSpy

    import dj_digger.gui as gui

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    path = tmp_path / 'dj-digger' / 'gui.json'
    path.parent.mkdir()
    path.write_text(json.dumps(GOOD), encoding='utf-8')
    before = path.read_bytes()
    readers, release, original = [], threading.Event(), gui.read_presentation

    def blocked(target):
        readers.append(threading.get_ident())
        assert release.wait(10)
        return original(target)
    monkeypatch.setattr(gui, 'read_presentation', blocked)

    # A window closed while the file is still being read applies nothing and writes nothing.
    ui = Window(path)
    try:
        assert ui.wait(lambda: readers) and threading.get_ident() not in readers
        assert ui.qml('themeChoice') == 'system' and ui.qml('sidebarCollapsed') == []
        assert ui.window.isVisible()
        ui.qml('sidebarVisible = false')
        ui.window.close()
        assert ui.bridge._settings is None
        loaded = QSignalSpy(ui.bridge.settingsLoaded)
        release.set()
        assert ui.wait(lambda: loaded.count() == 1)
        assert ui.qml('themeChoice') == 'system'  # the late result is ignored once closing
    finally:
        release.set()
        ui.close()
    assert path.read_bytes() == before

    # Arriving after the window opened, the values apply once and are saved as read.
    release.clear()
    ui = Window(path)
    try:
        assert ui.wait(lambda: len(readers) == 2) and ui.qml('themeChoice') == 'system'
        release.set()
        assert ui.wait(lambda: ui.qml('themeChoice') == 'contrast')
        assert ui.qml('sidebarCollapsed') == GOOD['sidebarCollapsed'] and ui.qml('sidebar.SplitView.preferredWidth') == 265
    finally:
        release.set()
        ui.close()
    assert {k: v for k, v in json.loads(path.read_text()).items() if k in GOOD} == GOOD


def test_desktop_startup_reads_settings_before_qt_on_a_worker(monkeypatch):
    import dj_digger.gui as gui

    seen = []
    monkeypatch.setattr(gui, 'read_presentation', lambda path: seen.append((path, threading.get_ident())) or {'theme': 'dark'})
    future = gui.load_presentation()
    assert future.result(5) == {'theme': 'dark'}
    assert seen[0][0].name == 'gui.json' and seen[0][1] != threading.get_ident()


def test_an_unreadable_settings_file_shows_defaults_and_is_never_replaced(app, tmp_path, monkeypatch):
    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass

        def submit(self, *args):
            pass

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    (tmp_path / 'dj-digger' / 'gui.json').mkdir(parents=True)  # reading it fails with an OSError
    bridge = Bridge(None, backend_factory=PassiveBackend, home_path=tmp_path)
    assert bridge._stored_settings.result(5) is None and bridge.settings() == {}
    bridge.saveSettings(dict(theme='dark'))
    assert bridge._settings is None
