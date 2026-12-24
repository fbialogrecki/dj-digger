"""The desktop under test: Main.qml over a passive backend, and the small tools its tests share."""
import asyncio
import gc
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QT_QUICK_BACKEND', 'software')
pytest.importorskip('PySide6')
import shiboken6
from PySide6.QtCore import QCoreApplication, QPointF, Qt, QTranslator, QUrl
from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
from PySide6.QtTest import QSignalSpy, QTest

from dj_digger.gui.bridge import Bridge

# Main.qml takes seconds to compile, and every test has a cache directory of its own: compile it once per run instead.
_qml_cache = tempfile.TemporaryDirectory(prefix='djd-qml-', ignore_cleanup_errors=True)
os.environ.setdefault('QML_DISK_CACHE_PATH', _qml_cache.name)


class PassiveBackend:
    """Records what the window sends and answers nothing."""

    def __init__(self, emit):
        self.calls, self.answers = [], []

    def submit(self, *args):
        self.calls.append(args)

    def answer(self, ident, values):
        self.answers.append((ident, values))


def load(engine, bridge, language='en'):
    """The real window, on ``bridge``."""
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', language)
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    return engine.rootObjects()[0]


@contextmanager
def main_window(home, *, bridge_class=Bridge, language='en'):
    """The window without transitions, its bridge over a PassiveBackend, and every QML warning while it lives."""
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda items: warnings.extend(str(w) for w in items))
    bridge = bridge_class(engine, backend_factory=PassiveBackend, home_path=home)
    try:
        bridge._stored_settings.result(5)  # read off the Qt thread and applied as the window is created
        window = load(engine, bridge, language)
        window.setProperty('animations', False)
        yield window, bridge, warnings
    finally:
        bridge.language('en')  # its translators are installed application-wide
        shiboken6.delete(engine)


def qml(window, expression):
    result = QQmlExpression(QQmlEngine.contextForObject(window), window, expression)
    value, _ = result.evaluate()
    assert not result.hasError(), (expression, result.error().toString())
    return value


MENUS = ('contextMenu', 'storesMenu', 'moreMenu')


def menu_entry(name):
    """An entry of the track menu, wherever it sits: the menu itself, Find in stores or More."""
    return (f'[{", ".join(MENUS)}].reduce((all, m) => all.concat(Array.from({{length: m.count}}, (_, i) => m.itemAt(i))), [])'
            f'.find(i => i && i.objectName === "{name}")')


def menu_shown(window, menu):
    """objectNames of the entries an open menu shows (hidden ones collapse to no height)."""
    qml(window, f'{menu}.open()')
    settle(window)
    return [name for i in range(int(qml(window, f'{menu}.count')))
            if (name := qml(window, f'{menu}.itemAt({i}).objectName')) and qml(window, f'{menu}.itemAt({i}).height') > 0]


def settle(window):
    painted = QSignalSpy(window.frameSwapped)
    window.update()
    assert painted.wait(3000)


def wait(condition, ms=5000):
    """Whether ``condition`` came true in time, while Qt and the Python threads run on."""
    deadline = time.monotonic() + ms / 1000
    while not condition():
        if time.monotonic() >= deadline:
            return False
        QCoreApplication.processEvents()
        time.sleep(.005)  # QTest.qWait holds the GIL: let the Python threads run too.
    return True


def find(item, name):
    """An item by objectName; Repeater delegates are only in the item tree."""
    if item.objectName() == name:
        return item
    return next((found for child in item.childItems() if (found := find(child, name))), None)


def center(item):
    return item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()


def click(window, item):
    QTest.mouseClick(window, Qt.LeftButton, pos=center(item))


def luminance(color):
    """The WCAG relative luminance of a QColor."""
    r, g, b = (c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in (color.redF(), color.greenF(), color.blueF()))
    return .2126 * r + .7152 * g + .0722 * b


def contrast(a, b):
    light, dark = sorted((luminance(a), luminance(b)), reverse=True)
    return (light + .05) / (dark + .05)


def untranslated(app):
    """Earlier desktop tests may leave their catalog installed; these assertions read English."""
    for translator in [o for o in gc.get_objects() if issubclass(type(o), QTranslator)]:
        if shiboken6.isValid(translator):
            app.removeTranslator(translator)


class Window:
    """A window and its bridge, driven from the keyboard."""

    def __init__(self, window, bridge):
        self.window, self.bridge = window, bridge
        self.questions = []
        bridge.question.connect(self.questions.append)

    def qml(self, expression):
        return qml(self.window, expression)

    def settle(self):
        settle(self.window)

    wait = staticmethod(wait)

    def item(self, name, root=None):
        return find(root or self.window.contentItem(), name)

    def click(self, item, button=Qt.LeftButton, modifier=Qt.NoModifier):
        QTest.mouseClick(self.window, button, modifier, center(item))
        self.settle()

    def key(self, code, modifier=Qt.NoModifier, times=1):
        for _ in range(times):
            QTest.keyClick(self.window, code, modifier)
        self.settle()


def row(key, title, bpm=120):
    return dict(key=key, title=title, artist='', genre='', bpm=bpm, keySignature='', year='',
                label='', duration=60000, status='new', stores='bandcamp', search=title)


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


def wait_event(events, kind):
    while True:
        received, value = events.get(timeout=10)
        if received == 'error':
            pytest.fail(value['text'])
        if received == kind:
            return value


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


def run_in(worker, coroutine):
    return asyncio.run_coroutine_threadsafe(coroutine, worker.loop)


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


@contextmanager
def desk(tmp_path, width=1400, **options):
    """A started window over a passive backend, as a ``Window``; no QML warning may appear while it lives."""
    with main_window(tmp_path, **options) as (window, bridge, warnings):
        window.setWidth(width)
        bridge.receive('ready', {})
        ui = Window(window, bridge)
        ui.settle()
        yield ui
        assert not warnings, warnings
