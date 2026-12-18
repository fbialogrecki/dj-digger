"""Operation snapshots at the desktop worker boundary, and the status bar that shows them."""
import asyncio
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip('PySide6')

import test_gui  # noqa: E402
from test_gui import backend, wait_event  # noqa: E402,F401

app = test_gui.app
SAFE = 2**53 - 1
ID = 'a' * 32


def test_foreground_restores_latest_scan_and_hidden_scan_cannot_displace_it(backend):  # noqa: F811
    worker, events = backend

    async def scan(handle):
        handle.files(1)
        async def main(job):
            handle.files(23)
            job.report('Fetching tracks', 4, 10)
        await worker.job('Collecting tracks', main)
        assert worker.operation_progress['id'] == handle.id
        assert worker.operation_progress['done'] == 23 and worker.operation_progress['total'] == 0
        assert worker.operation_progress['unit'] == 'files'

    async def foreground(handle):
        await worker.job('Scanning', lambda h: asyncio.sleep(0), lane='scan')
        assert worker.operation_progress['id'] == handle.id

    asyncio.run_coroutine_threadsafe(worker.job('Scanning', scan, lane='scan'), worker.loop).result(timeout=5)
    asyncio.run_coroutine_threadsafe(worker.job('Collecting tracks', foreground), worker.loop).result(timeout=5)
    assert worker.progress_timer is None


def test_fast_scan_flushes_actual_files_without_a_total(backend, tmp_path):  # noqa: F811
    worker, events = backend
    folder = tmp_path / 'library'
    folder.mkdir()
    for name in ('a.mp3', 'b.wav', 'note.txt'):
        (folder / name).write_bytes(b'fixture')
    worker.services.config.scan_directories = [str(folder)]
    for _ in range(2):  # A second walk sees the cached files too.
        worker.submit('scan')
        frames = []
        while not frames or frames[-1]['state'] != 'idle':
            frames.append(wait_event(events, 'operationProgress'))
        final = frames[-2]
        assert final['state'] == 'finished' and not final['cancelled']
        assert final['done'] == 2 and final['total'] == 0 and final['unit'] == 'files'
        assert final['id'] == frames[0]['id']


def frame(**values):
    base = dict(id=ID, name='Collecting tracks', stage='', done=0, total=0, unit='tracks',
                state='running', busy=True, cancelled=False, cancellable=True)
    base.update(values, label=values.get('stage') or values.get('name', base['name']))
    return base


def test_snapshot_is_bounded_before_qml_sees_it():
    from dj_digger.gui.bridge import operation_snapshot
    assert operation_snapshot(frame(done=2**60, total=-5))['done'] == SAFE
    assert operation_snapshot(frame(done=True, total=1.5)) | {} == operation_snapshot(frame()) | {}
    odd = operation_snapshot(dict(id='../x', name=3, stage=None, unit='parsecs', state='exploded', cancellable='yes', busy=True))
    assert odd == dict(id='', name='', stage='', done=0, total=0, unit='', state='idle', busy=False, cancellable=False)
    # Cancelling keeps the job busy but never offers Cancel again.
    assert operation_snapshot(frame(state='cancelling', cancellable=True))['cancellable'] is False


def test_every_job_name_and_stage_has_words_in_every_language():
    """Job names and stages are static keys; English words come from the catalog, machine keys are mapped first."""
    from typing import get_args

    from dj_digger.cart_models import CartPhase
    from dj_digger.gui.bridge import LANGUAGES, MACHINE_KEY, Bridge
    from dj_digger.services import collection
    sources = ''.join(path.read_text(encoding='utf-8') for path in Path('dj_digger').rglob('*.py'))
    keys = set(re.findall(r"\b(?:job|report|report_progress|progress)\(\s*['\"]([^'\"]+)['\"]", sources))
    keys |= {collection.STAGE_LINK, collection.STAGE_TRACKS, collection.STAGE_HUBS}
    # Keys other work packages send to this desktop: every Unshare step.
    keys |= {'store_search', 'unshare', 'unshare_read', 'unshare_review', 'unshare_open', 'unshare_remove', 'Sign out'}
    # Cart stages are built as f"cart_{phase}", so no literal names them; every phase needs its own words.
    keys |= {f'cart_{phase}' for phase in get_args(CartPhase)}
    assert {'cart_login', 'cart_ready'} <= keys
    assert {'store_search', 'unshare_read', 'Sign out', 'Scanning', 'checking', 'writing',
            'Downloading gates in the background'} <= keys
    english = {key: Bridge.job_text(SimpleNamespace(tr=lambda text: text), key) for key in keys}
    assert not [key for key, text in english.items() if not text or MACHINE_KEY.fullmatch(text)]
    # No prefix stand-in: an unknown cart stage falls back to the job's name like any other key.
    assert [Bridge.job_text(SimpleNamespace(tr=lambda text: text), key) for key in ('cart_', 'cart_future')] == ['', '']
    for code in LANGUAGES:
        root = ET.parse(f'dj_digger/gui/translations/{code}.ts').getroot()
        bridge = {m.findtext('source'): m.findtext('translation') for c in root.iter('context')
                  if c.findtext('name') == 'Bridge' for m in c.iter('message')}
        assert not [text for text in english.values() if not bridge.get(text)], code


def test_status_bar_follows_the_operation(app, tmp_path, monkeypatch):
    import shiboken6
    from PySide6.QtCore import QPointF, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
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
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    try:
        window = engine.rootObjects()[0]
        window.setProperty('animations', False)
        def qml(expression):
            return QQmlExpression(QQmlEngine.contextForObject(window), window, expression).evaluate()[0]
        def item(name):
            return window.findChild(QQuickItem, name)
        def settle():
            painted = QSignalSpy(window.frameSwapped)
            window.update()
            assert painted.wait(3000)
        def show(language='en', **values):
            window.setProperty('languageCode', language)
            bridge.language(language)
            bridge.receive('operationProgress', frame(**values))
            return item('statusMessage').property('text'), item('operationCounts').property('text')
        bar, cancel = item('operationProgress'), item('operationCancel')
        bridge.receive('ready', {})
        bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=1,
                                    rows=[test_gui.row('a', 'Alpha')]))
        settle()
        assert not bar.isVisible() and not cancel.isVisible()
        # A known total: grouped done / total, the word agreeing with the total, a whole percent.
        assert show(stage='Fetching tracks', done=1234, total=5000) == ('Fetching tracks', '1,234 / 5,000 tracks · 24%')
        assert bar.isVisible() and not bar.property('indeterminate') and bar.property('value') == pytest.approx(.2468)
        # With room to spare both read whole, the counts right after the words (not pushed to the far end).
        window.setWidth(1280)
        settle()
        message, counts = item('statusMessage'), item('operationCounts')
        assert not message.property('truncated') and not counts.property('truncated')
        gap = counts.mapToScene(QPointF()).x() - message.mapToScene(QPointF(message.width(), 0)).x()
        assert 0 <= gap <= 9
        assert show(done=0, total=1) == ('Collecting tracks', '0 / 1 track · 0%')
        # Past 32 bits up to the JavaScript limit, exactly; never 100% before the end.
        assert show(done=SAFE - 1, total=SAFE, unit='files')[1] == '9,007,199,254,740,990 / 9,007,199,254,740,991 files · 99%'
        assert qml('desktop.operation.total') == SAFE and qml('desktop.operation.total === 9007199254740991')
        assert show(done=SAFE, total=SAFE, unit='files')[1].endswith(' · 100%')
        # An unknown total animates the bar and shows only the count, no share.
        assert show(name='Scanning', done=23, unit='files') == ('Scanning', '23 files')
        assert bar.property('indeterminate') and '%' not in item('operationCounts').property('text')
        assert show(stage='Reading the link') == ('Reading the link', '') and not item('operationCounts').isVisible()
        assert show(name='Downloading desktop update', done=1_500_000, total=3_000_000, unit='bytes')[1] == '1.5 MB / 3.0 MB · 50%'
        # Plural forms by the shown number, also past 32 bits (…302 is "few" in Polish, 32-bit %n would read 6, "many").
        assert show('pl', name='Scanning', done=1, unit='files') == ('Skanowanie', '1 plik')
        assert show('pl', name='Scanning', done=22, unit='files')[1] == '22 pliki'
        assert show('pl', name='Scanning', done=4294967302, unit='files')[1] == '4\xa0294\xa0967\xa0302 pliki'
        assert show('pl', name='Scanning', done=SAFE, unit='files')[1].endswith(' plików')
        assert show('pl', name='Importing playlists', done=2, total=5, unit='playlists')[1] == '2 / 5 playlist · 40%'
        assert show('ru', done=21, unit='links', stage='Opening link hubs')[1] == '21 ссылка'
        assert show('de', done=1, total=2, unit='gates')[1] == '1 / 2 Gates · 50\xa0%'
        # Machine keys read as words; an unknown key falls back to the name, then to "Working…".
        assert show('pl', name='Exporting audio', stage='checking', done=1, total=4, unit='files')[0] == 'Sprawdzanie plików'
        assert show('pl', name='Exporting audio', stage='writing')[0] == 'Zapisywanie plików'
        assert show(name='unshare', stage='unshare_remove', done=1, total=3)[0] == 'Removing reposts'
        assert show(name='store_search', stage='', done=3, total=9, unit='items') == ('Searching stores', '3 / 9 items · 33%')
        assert show(name='store_search', stage='future_key')[0] == 'Searching stores'
        assert show(name='mystery_job', stage='future_key')[0] == 'Working…'
        # The same words follow a language switch while the frame stays.
        bridge.receive('operationProgress', frame(name='unshare', stage='unshare_read'))
        window.setProperty('languageCode', 'it')
        bridge.language('it')
        assert item('statusMessage').property('text') == 'Controllo dei tuoi repost'
        # Cancel names its operation and sends that operation's id, from the mouse and the keyboard alike.
        show(name='Downloading', done=2, total=10)
        settle()
        assert cancel.isVisible() and cancel.property('text') == 'Cancel'
        point = cancel.mapToScene(QPointF(cancel.width() / 2, cancel.height() / 2)).toPoint()
        QTest.mouseClick(window, Qt.LeftButton, pos=point)
        cancel.forceActiveFocus(Qt.TabFocusReason)
        QTest.keyClick(window, Qt.Key_Return)
        assert [call for call in bridge.backend.calls if call[0] == 'cancel'] == [('cancel', {'id': ID})] * 2
        # Cancelling: the button stays in place, focused, reading "Cancelling…", and does nothing.
        bridge.receive('operationProgress', frame(name='Downloading', state='cancelling', cancelled=True, cancellable=False))
        settle()
        assert cancel.isVisible() and cancel.hasActiveFocus() and cancel.property('text') == 'Cancelling…'
        QTest.keyClick(window, Qt.Key_Return)
        assert len([call for call in bridge.backend.calls if call[0] == 'cancel']) == 2
        # A job that cannot stop shows no Cancel; focus goes back to the table.
        show(name='Sign out', cancellable=False)
        assert item('statusMessage').property('text') == 'Signing out' and not cancel.isVisible()
        assert window.activeFocusItem() is item('trackTable')
        # A press on one job and its release after another took the bar cancel only the pressed one.
        show(name='Downloading', done=1, total=4)
        settle()
        point = cancel.mapToScene(QPointF(cancel.width() / 2, cancel.height() / 2)).toPoint()
        QTest.mousePress(window, Qt.LeftButton, pos=point)
        bridge.receive('operationProgress', frame(id='b' * 32, name='Scanning', done=5, unit='files'))
        QTest.mouseRelease(window, Qt.LeftButton, pos=point)
        assert bridge.backend.calls[-1] == ('cancel', {'id': ID})
        # The main job's final frame, then the background scan comes back with its own count; then idle.
        bridge.receive('operationProgress', frame(name='Downloading', state='finished', busy=False, done=4, total=4))
        assert not bar.isVisible() and item('statusMessage').property('text') == ''
        bridge.receive('operationProgress', frame(id='b' * 32, name='Scanning', done=812, unit='files'))
        assert (item('statusMessage').property('text'), item('operationCounts').property('text')) == ('Scanning', '812 files')
        assert bar.isVisible() and bar.property('indeterminate')
        bridge.receive('operationProgress', dict(id='', name='', stage='', label='', done=0, total=0, unit='',
                                                 state='idle', busy=False, cancelled=False, cancellable=False))
        settle()
        assert not bar.isVisible() and not cancel.isVisible() and not item('operationCounts').isVisible()
        # An error does not paint a running operation's words red; they read as status again.
        bridge.receive('error', {'text': 'Something broke'})
        show(name='Scanning', done=3, unit='files')
        assert item('statusMessage').property('text') == 'Scanning' and not item('statusMessage').property('font').bold()
        assert item('statusMessage').property('color') == qml('muted')
        qml('errorMessage = ""')
        # The legacy busy text names machine-keyed jobs in words too.
        bridge.receive('busy', {'value': True, 'text': 'store_search'})
        assert bridge.property('message') == 'Searching stores'
        bridge.receive('busy', {'value': False, 'text': ''})
        # The smallest window, the longest words: operation and Cancel stay whole and inside, the rest gives way.
        footer = item('statusBar')
        for code in ('de', 'ru', 'fr'):
            window.setWidth(window.minimumWidth())
            show(code, name='Downloading or adding to carts', stage='Opening failed pages in the browser',
                 done=SAFE - 1, total=SAFE, unit='links')
            settle()
            assert not item('statusCounts').isVisible() and not item('signature').isVisible()
            right = cancel.mapToScene(QPointF(cancel.width(), 0)).x()
            assert cancel.isVisible() and 0 <= cancel.mapToScene(QPointF()).x() and right <= window.width()
            assert cancel.width() >= cancel.implicitWidth() - 1, code
            message, counts = item('statusMessage'), item('operationCounts')
            assert message.property('truncated') or message.width() >= message.implicitWidth() - 1
            assert counts.width() > 0 and counts.mapToScene(QPointF(counts.width(), 0)).x() <= window.width()
            last = item('statusVersion')
            assert last.mapToScene(QPointF(last.width(), 0)).x() <= footer.width()
        assert not [w for w in warnings if 'Main.qml' in w], warnings
    finally:
        bridge.language('en')
        shiboken6.delete(engine)


def test_remote_cancel_stays_with_its_job_and_repeated_cancel_does_not_flush_counts(backend):  # noqa: F811
    worker, events = backend

    async def scan(bg):
        async def main(job):
            await worker.dispatch('remote', {'op': 'cancel', 'operationId': bg.id})
            assert not job.cancel.is_set() and not bg.cancel.is_set()
            return job.id

        prior = await worker.job('Downloading', main)
        await worker.dispatch('remote', {'op': 'cancel', 'operationId': prior})
        assert not bg.cancel.is_set()
        for i in range(30):
            bg.files(i)
            await worker.dispatch('remote', {'op': 'cancel', 'operationId': bg.id})
        assert bg.cancel.is_set()

    test_gui.run_in(worker, worker.job('Scanning', scan, lane='scan')).result(5)
    frames = [v for k, v in events.queue if k == 'operationProgress']
    assert sum(f['state'] == 'cancelling' for f in frames) == 1
    assert frames[-2]['cancelled'] and frames[-2]['done'] == 29


def test_download_flushes_last_row_value_before_return(backend):  # noqa: F811
    worker, events = backend

    async def batch():
        put, flushing = worker.progress_batch({'generation': 5})
        async with flushing():
            put('1', .25)
            await asyncio.sleep(0)
            put('1', 1.)
            put('2', -1)

    test_gui.run_in(worker, batch()).result(5)
    assert [v['updates'] for k, v in events.queue if k == 'progress'] == [{'1': .25}, {'1': 1., '2': -1}]


@pytest.fixture
def footer(app, tmp_path, monkeypatch):
    """Main.qml on a passive backend that records what it is sent."""
    import shiboken6
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QSignalSpy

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
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    window = engine.rootObjects()[0]
    window.setProperty('animations', False)
    window.setWidth(1280)

    def settle():
        painted = QSignalSpy(window.frameSwapped)
        window.update()
        assert painted.wait(3000)

    ui = SimpleNamespace(
        bridge=bridge, window=window, warnings=warnings, settle=settle,
        qml=lambda expression: QQmlExpression(QQmlEngine.contextForObject(window), window, expression).evaluate()[0],
        item=lambda name: window.findChild(QQuickItem, name),
        cancels=lambda: [call[1] for call in bridge.backend.calls if call[0] == 'cancel'],
        status=lambda: (ui.item('statusMessage').property('text'), ui.item('operationCounts').property('text')))
    bridge.receive('ready', {})
    bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=1, rows=[test_gui.row('a', 'Alpha')]))
    bridge.model.select(0, False, False)
    settle()
    yield ui
    assert not [w for w in warnings if 'Main.qml' in w], warnings
    shiboken6.delete(engine)


IDLE = dict(id='', name='', stage='', label='', done=0, total=0, unit='', state='idle', busy=False,
            cancelled=False, cancellable=False)


def test_footer_cancel_stays_with_the_job_its_interaction_began_on(footer):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QGuiApplication, QKeyEvent
    from PySide6.QtTest import QTest
    ui, B = footer, 'b' * 32
    cancel = ui.item('operationCancel')

    def key(code, kind=QEvent.KeyPress, repeat=False):
        QGuiApplication.sendEvent(ui.window, QKeyEvent(kind, code, Qt.NoModifier, ' ' if code == Qt.Key_Space else '', repeat))

    def centre():
        return cancel.mapToScene(QPointF(cancel.width() / 2, cancel.height() / 2)).toPoint()

    # Between a job's final frame and the busy event after it nothing names a job: no Cancel, nothing to send.
    ui.bridge.receive('busy', {'value': True, 'text': 'Downloading'})
    ui.bridge.receive('operationProgress', frame(name='Downloading', done=1, total=4))
    ui.settle()
    cancel.forceActiveFocus(Qt.TabFocusReason)
    ui.bridge.receive('operationProgress', frame(name='Downloading', state='finished', busy=False, done=1, total=4))
    ui.settle()
    assert ui.qml('desktop.busy') and not cancel.isVisible() and not cancel.hasActiveFocus()
    key(Qt.Key_Return)
    ui.bridge.receive('operationProgress', IDLE)
    ui.bridge.receive('busy', {'value': True, 'text': 'Downloading'})  # busy alone, as older code paths send it
    ui.settle()
    assert not cancel.isVisible()
    assert ui.cancels() == []
    ui.bridge.receive('busy', {'value': False, 'text': ''})
    # Return sends the job on screen once; a held key's repeats never reach the job that follows.
    ui.bridge.receive('operationProgress', frame(name='Downloading', done=1, total=4))
    ui.settle()
    cancel.forceActiveFocus(Qt.TabFocusReason)
    key(Qt.Key_Return)
    ui.bridge.receive('operationProgress', frame(id=B, name='Scanning', done=5, unit='files'))
    key(Qt.Key_Return, repeat=True)
    key(Qt.Key_Enter, repeat=True)
    assert ui.cancels() == [{'id': ID}]
    # Space: pressed on the scan, another job takes the bar, repeats, released: the scan alone is sent.
    key(Qt.Key_Space)
    ui.bridge.receive('operationProgress', frame(name='Downloading', done=2, total=4))
    key(Qt.Key_Space, repeat=True)
    key(Qt.Key_Space, QEvent.KeyRelease)
    assert ui.cancels() == [{'id': ID}, {'id': B}]
    # A held Space repeats as release + press pairs (X11, Wayland): only the real release cancels, the first job.
    key(Qt.Key_Space)
    ui.bridge.receive('operationProgress', frame(id=B, name='Scanning', done=6, unit='files'))
    for _ in range(2):
        key(Qt.Key_Space, QEvent.KeyRelease, repeat=True)
        key(Qt.Key_Space, repeat=True)
    key(Qt.Key_Space, QEvent.KeyRelease)
    assert ui.cancels() == [{'id': ID}, {'id': B}, {'id': ID}]
    ui.bridge.receive('operationProgress', frame(name='Downloading', done=2, total=4))
    # The pointer: pressed on one job, released over the next.
    ui.settle()
    QTest.mousePress(ui.window, Qt.LeftButton, pos=centre())
    ui.bridge.receive('operationProgress', frame(id=B, name='Scanning', done=6, unit='files'))
    QTest.mouseRelease(ui.window, Qt.LeftButton, pos=centre())
    assert ui.cancels()[-1] == {'id': ID} and len(ui.cancels()) == 4
    # A screen reader's press action is its own start: it cancels the job on screen.
    from PySide6.QtGui import QAccessible, QAccessibleActionInterface
    QAccessible.queryAccessibleInterface(cancel).actionInterface().doAction(QAccessibleActionInterface.pressAction())
    assert ui.cancels()[-1] == {'id': B}
    # The slot itself refuses anything but an operation ID.
    for ident in ('', 'B' * 32, 'a' * 31, '../' + 'a' * 29):
        ui.bridge.cancelOperation(ident)
    assert len(ui.cancels()) == 5


def test_background_refresh_neither_locks_actions_nor_offers_cancel(footer):
    ui = footer
    cancel = ui.item('operationCancel')
    refresh = dict(id='c' * 32, name='Collecting tracks', done=3, total=12, unit='playlists', cancellable=False)
    # After a main job, and on its own: the refresh shows, actions stay free, nothing can be cancelled.
    ui.bridge.receive('busy', {'value': True, 'text': 'Downloading'})
    ui.bridge.receive('operationProgress', frame(name='Downloading', done=4, total=4))
    ui.bridge.receive('operationProgress', frame(name='Downloading', state='finished', busy=False, done=4, total=4))
    for sequence in ('after a job', 'alone'):
        ui.bridge.receive('operationProgress', frame(**refresh))
        ui.bridge.receive('busy', {'value': False, 'text': ''})
        ui.settle()
        assert ui.status() == ('Collecting tracks', '3 / 12 playlists · 25%'), sequence
        assert not ui.qml('desktop.busy') and ui.qml('downloadAction.enabled') and ui.qml('cartAction.enabled'), sequence
        assert not cancel.isVisible() and ui.item('operationProgress').isVisible(), sequence
        assert ui.cancels() == [], sequence
        ui.bridge.receive('operationProgress', IDLE)


def test_cart_stages_read_as_words_and_never_claim_more_than_was_done(footer):
    ui = footer
    bridge = ui.bridge
    words = {'cart_starting': 'Preparing store carts', 'cart_login': 'Waiting for a store sign-in',
             'cart_preflight': 'Checking store pages', 'cart_approval': 'Waiting for your approval',
             'cart_adding': 'Adding to store carts', 'cart_manual': 'Waiting for you in the browser',
             'cart_ready': 'Store cart step finished'}
    for stage, text in words.items():
        bridge.receive('operationProgress', frame(name='Adding to store carts', stage=stage, done=0, total=5, unit='items'))
        assert ui.status() == (text, '0 / 5 items · 0%'), stage
    # Cancelling part-way, or a ready step that added fewer than it had: the share stays what was done.
    for state in ('running', 'cancelling'):
        bridge.receive('operationProgress', frame(name='Adding to store carts', stage='cart_adding', done=2, total=5,
                                                  unit='items', state=state, cancelled=state == 'cancelling'))
        assert ui.status() == ('Adding to store carts', '2 / 5 items · 40%'), state
        bridge.receive('operationProgress', frame(name='Adding to store carts', stage='cart_ready', done=2, total=5,
                                                  unit='items', state=state, cancelled=state == 'cancelling'))
        assert ui.status() == ('Store cart step finished', '2 / 5 items · 40%'), state
    # A finished frame is not a success: no bar, no counts, no percent, whatever its counts.
    for done in (5, 2):
        bridge.receive('operationProgress', frame(name='Adding to store carts', stage='cart_ready', done=done, total=5,
                                                  unit='items', state='finished', busy=False))
        ui.settle()
        assert ui.status()[1] == '' and not ui.item('operationProgress').isVisible(), done
    bridge.receive('operationProgress', frame(name='Adding to store carts', stage='cart_preflight', done=3, unit='items'))
    assert ui.status() == ('Checking store pages', '3 items')
    # Every language has its own words for every phase, never the key.
    for code in ('de', 'es', 'fr', 'it', 'pl', 'ru'):
        ui.window.setProperty('languageCode', code)
        bridge.language(code)
        for stage in words:
            bridge.receive('operationProgress', frame(name='Adding to store carts', stage=stage))
            text = ui.status()[0]
            assert text and not text.startswith('cart_') and text != words[stage], (code, stage)
    bridge.language('en')
