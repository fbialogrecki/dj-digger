"""Cross-cutting desktop polish: focus ring, toasts, error banner, start state and themes."""
import json
from pathlib import Path

import pytest

pytest.importorskip('PySide6')
import test_gui
from test_gui import row

# The desktop's Qt application fixture, shared with the main GUI tests.
app = test_gui.app


def test_focus_ring_toasts_banner_start_state_and_high_contrast(app, tmp_path, monkeypatch):
    from PySide6.QtCore import SIGNAL, Qt, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QSignalSpy, QTest

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            self.calls = []
        def submit(self, *args):
            self.calls.append(args)

    import gc

    import shiboken6
    from PySide6.QtCore import QTranslator

    # Earlier desktop tests leave their Polish catalog installed; these assertions read English.
    for translator in [o for o in gc.get_objects() if issubclass(type(o), QTranslator)]:
        if shiboken6.isValid(translator):
            app.removeTranslator(translator)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    # A saved high-contrast theme survives a restart.
    (tmp_path / 'config' / 'dj-digger').mkdir(parents=True)
    (tmp_path / 'config' / 'dj-digger' / 'gui.json').write_text(json.dumps({'theme': 'contrast'}), encoding='utf-8')
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda items: warnings.extend(str(w) for w in items))
    bridge = Bridge(engine, backend_factory=PassiveBackend, home_path=tmp_path)
    bridge._stored_settings.result(5)  # read off the Qt thread and applied as the window is created
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    try:
        window = engine.rootObjects()[0]
        window.setProperty('animations', False)
        def qml(expression):
            return QQmlExpression(QQmlEngine.contextForObject(window), window, expression).evaluate()[0]
        def settle():
            painted = QSignalSpy(window.frameSwapped)
            window.update()
            assert painted.wait(3000)
        def item(name):
            return window.findChild(QQuickItem, name)
        assert qml('themeChoice') == 'contrast' and qml('dark') and qml('String(bg)') == '#000000'
        window.setProperty('themeChoice', 'dark')
        bridge.receive('ready', {})
        settle()
        # Nothing open: the start state names the first steps as buttons.
        assert item('emptyState').isVisible() and item('emptyAddPlaylist').isVisible()
        assert item('emptyAddPlaylist').property('text') == 'Import playlist from link…'
        # Its buttons share a row while they fit and stack inside the column when they do not (German at 760 px).
        from PySide6.QtCore import QPointF
        starts = ('emptyAddPlaylist', 'emptyAddFolder', 'emptyImportProfile')
        def inside(name):
            left = item(name).mapToItem(item('emptyState'), QPointF(0, 0)).x()
            return left >= 0 and left + item(name).width() <= item('emptyState').width()
        width = window.width()
        window.setWidth(1400)
        settle()
        assert all(inside(name) for name in starts) and len({item(name).y() for name in starts}) == 1
        german = QTranslator()
        assert german.load('dj_digger/gui/translations/de.qm')
        app.installTranslator(german)
        engine.retranslate()
        settle()
        assert item('emptyImportProfile').property('text') == 'Profil-Playlists importieren…'
        assert len({item(name).y() for name in starts}) == 1, 'a wide window keeps one row'
        window.setWidth(760)
        settle()
        assert all(inside(name) for name in starts)
        app.removeTranslator(german)
        engine.retranslate()
        window.setWidth(width)
        bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=1,
                                    rows=[row('a', 'Alpha'), row('b', 'Beta')]))
        settle()
        assert not item('emptyState').isVisible()
        bridge.receive('view', dict(title='Empty', source='sc:2', local=False, generation=2, rows=[]))
        settle()
        assert item('emptyState').isVisible() and not item('emptyAddPlaylist').isVisible()
        bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=3,
                                    rows=[row('a', 'Alpha'), row('b', 'Beta')]))
        settle()
        # The ring follows keyboard focus only; a click (any other reason) leaves it off.
        ring = item('focusRing')
        qml('moreActions.forceActiveFocus(Qt.TabFocusReason)')
        settle()
        assert ring.isVisible() and ring.parentItem().property('text') == 'More actions'
        assert ring.width() == ring.parentItem().width() and qml('focusRing.border.width') == 2
        qml('table.forceActiveFocus(); moreActions.forceActiveFocus()')
        settle()
        assert not ring.isVisible()
        # Tab from the search field lands on the next control with the ring on it.
        qml('search.forceActiveFocus(Qt.TabFocusReason)')
        QTest.keyClick(window, Qt.Key_Tab)
        settle()
        assert ring.isVisible() and ring.parentItem() is not None
        # Information is confirmed in toasts, at most three; errors go to the banner instead.
        for text in ('one', 'two', 'three', 'four'):
            bridge.receive('message', {'text': text})
        settle()
        assert [qml(f'toastModel.get({i}).text') for i in range(qml('toastModel.count'))] == ['two', 'three', 'four']
        assert qml('toasts.visible')
        qml('toastModel.clear()')
        bridge.receive('error', {'text': 'Something broke. ' * 40})
        settle()
        assert qml('toastModel.count') == 0 and item('errorBanner').isVisible()
        # Cut to three lines, the banner's button says there is more; the status bar points at it.
        assert item('errorDetails').property('text') == 'Show full error'
        assert item('statusMessage').property('text') == 'Error — see the message above'
        qml('errorMessage = ""')
        settle()
        assert item('statusMessage').property('text') == ''
        # Copying confirms itself only when something was copied.
        qml('root.copied(desktop.copy())')
        assert qml('toastModel.count') == 0
        bridge.model.select(0, False, False)
        qml('root.copied(desktop.copy())')
        assert qml('toastModel.count') == 1 and qml('toastModel.get(0).text') == 'Copied to the clipboard'
        assert QGuiApplication.clipboard().text().endswith('Alpha')
        # Check the shipped lifetime, then let the same timer expire on the next tick.
        settle()
        toast = qml('toastList.itemAtIndex(0)')
        timer, = [child for child in toast.children() if child.inherits('QQmlTimer')]
        assert timer.property('running') and timer.property('interval') == 3000
        expired = QSignalSpy(qml('toastModel'), SIGNAL('countChanged()'))
        timer.setProperty('interval', 1)
        assert expired.wait(3000) and qml('toastModel.count') == 0
        # Disabled text reads clearly dimmer than secondary text in every theme.
        for theme in ('dark', 'light', 'contrast'):
            window.setProperty('themeChoice', theme)
            assert qml('Math.abs(disabledFg.hslLightness - muted.hslLightness)') > .15, theme
        assert not [w for w in warnings if 'Main.qml' in w], warnings
    finally:
        shiboken6.delete(engine)


def test_a_late_toast_timer_or_click_never_removes_another_toast(app, tmp_path, monkeypatch):
    """An evicted toast's delegate outlives its row briefly; its timer or a click must not hit a newer one."""
    import shiboken6
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
    from PySide6.QtTest import QTest

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass
        def submit(self, *args):
            pass

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda items: warnings.extend(str(w) for w in items))
    bridge = Bridge(engine, backend_factory=PassiveBackend, home_path=tmp_path)
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    try:
        window = engine.rootObjects()[0]
        def qml(expression):
            return QQmlExpression(QQmlEngine.contextForObject(window), window, expression).evaluate()[0]
        def texts():
            return [qml(f'toastModel.get({i}).text') for i in range(int(qml('toastModel.count')))]
        bridge.receive('ready', {})
        def delegate(row):
            ident = qml(f'toastModel.get({row}).ident')
            for _ in range(200):  # created on the list's next polish
                found = [d for d in qml('toastList.contentItem').childItems() if d.property('ident') == ident]
                if found:
                    return found[0]
                QTest.qWait(10)
            raise AssertionError(ident)
        for motion in (False, True):
            window.setProperty('animations', motion)
            qml('toastModel.clear()')
            for text in ('one', 'two', 'three'):
                qml(f'toast("{text}")')
            app.processEvents()
            oldest = delegate(0)
            timer, = [child for child in oldest.children() if child.inherits('QQmlTimer')]
            evicted = oldest.property('ident')
            qml('toast("four")')  # evicts "one" while its delegate, timer and handler still exist
            timer.triggered.emit()
            qml(f'dismissToast({evicted})')  # what its TapHandler calls on a late click
            assert texts() == ['two', 'three', 'four'], motion
            assert not [w for w in warnings if 'Main.qml' in w], warnings
            # The newest toast's own timer still dismisses exactly that toast.
            newest = delegate(2)
            timer, = [child for child in newest.children() if child.inherits('QQmlTimer')]
            timer.triggered.emit()
            timer.triggered.emit()  # a second, late shot finds nothing to remove
            assert texts() == ['two', 'three'], motion
        assert not [w for w in warnings if 'Main.qml' in w], warnings
    finally:
        shiboken6.delete(engine)
