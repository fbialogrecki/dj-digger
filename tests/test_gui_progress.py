"""Operation snapshots at the desktop worker boundary, and the status bar that shows them."""
import asyncio
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
import qt
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QAccessible, QAccessibleActionInterface, QGuiApplication, QKeyEvent
from PySide6.QtTest import QTest
from qt import run_in, wait_event

SAFE = 2**53 - 1
ID, OTHER = 'a' * 32, 'b' * 32
IDLE = dict(id='', name='', stage='', label='', done=0, total=0, unit='', state='idle', busy=False,
            cancelled=False, cancellable=False)


def test_foreground_restores_latest_scan_and_hidden_scan_cannot_displace_it(backend):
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

    run_in(worker, worker.job('Scanning', scan, lane='scan')).result(timeout=5)
    run_in(worker, worker.job('Collecting tracks', foreground)).result(timeout=5)
    assert worker.progress_timer is None


def test_fast_scan_counts_files_then_inspects_them_even_without_a_playlist(backend, tmp_path, monkeypatch):
    from dj_digger.services.operations import OperationHandle

    counts = []
    report_files = OperationHandle.files

    def files(handle, done, total=None):
        counts.append((done, total))
        report_files(handle, done, total)

    monkeypatch.setattr(OperationHandle, 'files', files)
    worker, events = backend
    folder = tmp_path / 'library'
    folder.mkdir()
    for name in ('a.mp3', 'b.wav', 'note.txt'):
        (folder / name).write_bytes(b'fixture')
    worker.services.config.scan_directories = [str(folder)]
    for _ in range(2):  # A second walk sees the cached files too.
        counts.clear()
        worker.submit('scan')
        frames = []
        while not frames or frames[-1]['state'] != 'idle':
            frames.append(wait_event(events, 'operationProgress'))
        final = frames[-2]
        assert final['state'] == 'finished' and not final['cancelled']
        assert (2, None) in counts  # The walk cannot know its total in advance.
        assert final['done'] == 2 and final['total'] == 2 and final['unit'] == 'files'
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


@pytest.fixture
def footer(app, tmp_path):
    """The window with one selected track, and what its status bar shows and sends."""
    with qt.desk(tmp_path, width=1280) as ui:
        ui.bar, ui.cancel, ui.message, ui.counts = (
            ui.item(name) for name in ('operationProgress', 'operationCancel', 'statusMessage', 'operationCounts'))
        ui.bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=1, rows=[qt.row('a', 'Alpha')]))
        ui.bridge.model.select(0, False, False)
        ui.settle()
        yield ui


def show(ui, language='en', **values):
    """What the status bar reads, in ``language``, for an operation frame."""
    if ui.window.property('languageCode') != language:
        ui.window.setProperty('languageCode', language)
        ui.bridge.language(language)
    ui.bridge.receive('operationProgress', frame(**values))
    return status(ui)


def status(ui):
    return ui.message.property('text'), ui.counts.property('text')


def cancels(ui):
    return [call[1]['id'] for call in ui.bridge.backend.calls if call[0] == 'cancel']


def test_the_status_bar_words_every_count_and_stage(footer):
    ui = footer
    # A known total: grouped done / total, the word agreeing with the total, a whole percent, never 100 before the end.
    assert show(ui, stage='Fetching tracks', done=1234, total=5000) == ('Fetching tracks', '1,234 / 5,000 tracks · 24%')
    assert ui.bar.isVisible() and not ui.bar.property('indeterminate') and ui.bar.property('value') == pytest.approx(.2468)
    assert show(ui, done=0, total=1) == ('Collecting tracks', '0 / 1 track · 0%')
    # Exact past 32 bits, up to the JavaScript limit.
    assert show(ui, done=SAFE - 1, total=SAFE, unit='files')[1] == '9,007,199,254,740,990 / 9,007,199,254,740,991 files · 99%'
    assert show(ui, done=SAFE, total=SAFE, unit='files')[1].endswith(' · 100%')
    # An unknown total animates the bar and shows only the count, no share.
    assert show(ui, name='Scanning', done=23, unit='files') == ('Scanning', '23 files') and ui.bar.property('indeterminate')
    assert show(ui, stage='Reading the link') == ('Reading the link', '') and not ui.counts.isVisible()
    assert show(ui, name='Downloading desktop update', done=1_500_000, total=3_000_000, unit='bytes')[1] == '1.5 MB / 3.0 MB · 50%'
    # Machine keys read as words; an unknown stage falls back to the name, then to "Working…".
    assert show(ui, name='unshare', stage='unshare_remove', done=1, total=3)[0] == 'Removing reposts'
    assert show(ui, name='store_search', done=3, total=9, unit='items') == ('Searching stores', '3 / 9 items · 33%')
    assert show(ui, name='store_search', stage='future_key')[0] == 'Searching stores'
    assert show(ui, name='mystery_job', stage='future_key')[0] == 'Working…'
    # Plural forms by the shown number, also past 32 bits (…302 is "few" in Polish, 32-bit %n would read 6, "many").
    for done, words in ((1, '1 plik'), (22, '22 pliki'), (4294967302, '4\xa0294\xa0967\xa0302 pliki')):
        assert show(ui, 'pl', name='Scanning', done=done, unit='files') == ('Skanowanie', words)
    assert show(ui, 'pl', name='Exporting audio', stage='checking', done=2, total=5, unit='playlists') == ('Sprawdzanie plików', '2 / 5 playlist · 40%')
    assert show(ui, 'ru', done=21, unit='links')[1] == '21 ссылка'
    assert show(ui, 'de', done=1, total=2, unit='gates')[1] == '1 / 2 Gates · 50\xa0%'
    # The words on screen follow a language switch while the frame stays.
    show(ui, 'de', name='unshare', stage='unshare_read')
    ui.window.setProperty('languageCode', 'it')
    ui.bridge.language('it')
    assert ui.message.property('text') == 'Controllo dei tuoi repost'


def test_the_status_bar_shows_errors_idle_and_the_longest_words(footer):
    ui, idle = footer, (footer.bar, footer.cancel, footer.counts)
    assert not any(item.isVisible() for item in idle)
    # With room to spare both read whole, the counts right after the words.
    show(ui, stage='Fetching tracks', done=1234, total=5000)
    ui.settle()
    assert not ui.message.property('truncated') and not ui.counts.property('truncated')
    assert 0 <= ui.counts.mapToScene(QPointF()).x() - ui.message.mapToScene(QPointF(ui.message.width(), 0)).x() <= 9
    # The main job's final frame, then the background scan comes back with its own count; then idle.
    show(ui, name='Downloading', state='finished', busy=False, done=4, total=4)
    assert not ui.bar.isVisible() and ui.message.property('text') == ''
    assert show(ui, id=OTHER, name='Scanning', done=812, unit='files') == ('Scanning', '812 files') and ui.bar.isVisible()
    ui.bridge.receive('operationProgress', IDLE)
    ui.settle()
    assert not any(item.isVisible() for item in idle)
    # An error does not paint a running operation's words red.
    ui.bridge.receive('error', {'text': 'Something broke'})
    assert show(ui, name='Scanning', done=3, unit='files')[0] == 'Scanning'
    assert ui.message.property('color') == ui.qml('muted') and not ui.message.property('font').bold()
    ui.qml('errorMessage = ""')
    ui.bridge.receive('busy', {'value': True, 'text': 'store_search'})
    assert ui.bridge.property('message') == 'Searching stores'
    ui.bridge.receive('busy', {'value': False, 'text': ''})
    # The smallest window, the longest words: operation and Cancel stay whole and inside, the rest gives way.
    ui.window.setWidth(ui.window.minimumWidth())
    for code in ('de', 'ru', 'fr'):
        show(ui, code, name='Downloading or adding to carts', stage='Opening failed pages in the browser', done=SAFE - 1, total=SAFE, unit='links')
        ui.settle()
        assert not ui.item('statusCounts').isVisible() and not ui.item('signature').isVisible()
        assert ui.cancel.isVisible() and ui.cancel.width() >= ui.cancel.implicitWidth() - 1 and ui.counts.width() > 0, code
        assert ui.message.property('truncated') or ui.message.width() >= ui.message.implicitWidth() - 1
        for item in (ui.message, ui.counts, ui.cancel, ui.item('statusVersion')):
            assert 0 <= item.mapToScene(QPointF()).x() and item.mapToScene(QPointF(item.width(), 0)).x() <= ui.window.width(), code


def test_remote_cancel_stays_with_its_job_and_repeated_cancel_does_not_flush_counts(backend):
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

    qt.run_in(worker, worker.job('Scanning', scan, lane='scan')).result(5)
    frames = [v for k, v in events.queue if k == 'operationProgress']
    assert sum(f['state'] == 'cancelling' for f in frames) == 1
    assert frames[-2]['cancelled'] and frames[-2]['done'] == 29


def test_download_flushes_last_row_value_before_return(backend):
    worker, events = backend

    async def batch():
        put, flushing = worker.progress_batch({'generation': 5})
        async with flushing():
            put('1', .25)
            await asyncio.sleep(0)
            put('1', 1.)
            put('2', -1)

    qt.run_in(worker, batch()).result(5)
    assert [v['updates'] for k, v in events.queue if k == 'progress'] == [{'1': .25}, {'1': 1., '2': -1}]


def test_cancel_says_what_it_does_and_leaves_with_a_job_that_cannot_stop(footer):
    ui, cancel = footer, footer.cancel
    show(ui, name='Downloading', done=2, total=10)
    ui.settle()
    assert cancel.isVisible() and cancel.property('text') == 'Cancel'
    ui.click(cancel)
    cancel.forceActiveFocus(Qt.TabFocusReason)
    ui.key(Qt.Key_Return)
    assert cancels(ui) == [ID] * 2
    # Cancelling: the button stays in place, focused, reading "Cancelling…", and does nothing.
    show(ui, name='Downloading', state='cancelling', cancelled=True, cancellable=False)
    ui.settle()
    assert cancel.isVisible() and cancel.hasActiveFocus() and cancel.property('text') == 'Cancelling…'
    ui.key(Qt.Key_Return)
    assert cancels(ui) == [ID] * 2
    # A job that cannot stop shows no Cancel; focus goes back to the table.
    assert show(ui, name='Sign out', cancellable=False)[0] == 'Signing out' and not cancel.isVisible()
    assert ui.window.activeFocusItem() is ui.item('trackTable')
    # Between a job's final frame and the busy event after it nothing names a job: no Cancel, nothing to send.
    ui.bridge.receive('busy', {'value': True, 'text': 'Downloading'})
    show(ui, name='Downloading', done=1, total=4)
    ui.settle()
    cancel.forceActiveFocus(Qt.TabFocusReason)
    for last in (frame(name='Downloading', state='finished', busy=False, done=1, total=4), IDLE):
        ui.bridge.receive('operationProgress', last)
        ui.settle()
        assert ui.qml('desktop.busy') and not cancel.isVisible() and not cancel.hasActiveFocus()
        ui.key(Qt.Key_Return)
    assert cancels(ui) == [ID] * 2
    # The slot itself refuses anything but an operation ID.
    for ident in ('', 'B' * 32, 'a' * 31, '../' + 'a' * 29):
        ui.bridge.cancelOperation(ident)
    assert cancels(ui) == [ID] * 2


def test_cancel_stays_with_the_job_its_press_began_on(footer):
    ui, cancel = footer, footer.cancel

    def job(ident):
        show(ui, id=ident, name='Scanning', done=1, unit='files')

    def key(code, kind=QEvent.KeyPress, repeat=False):
        QGuiApplication.sendEvent(ui.window, QKeyEvent(kind, code, Qt.NoModifier, ' ' if code == Qt.Key_Space else '', repeat))

    # Return sends the job on screen once; a held key's repeats never reach the job that follows.
    job(ID)
    ui.settle()
    cancel.forceActiveFocus(Qt.TabFocusReason)
    key(Qt.Key_Return)
    job(OTHER)
    for code in (Qt.Key_Return, Qt.Key_Enter):
        key(code, repeat=True)
    assert cancels(ui) == [ID]
    # Space cancels on release. Held, it repeats as presses, or as release and press pairs (X11, Wayland).
    for pairs in (False, True):
        job(OTHER)
        key(Qt.Key_Space)
        job(ID)
        for _ in range(2):
            if pairs:
                key(Qt.Key_Space, QEvent.KeyRelease, repeat=True)
            key(Qt.Key_Space, repeat=True)
        key(Qt.Key_Space, QEvent.KeyRelease)
    assert cancels(ui) == [ID, OTHER, OTHER]
    # The pointer: pressed on one job, released over the next.
    QTest.mousePress(ui.window, Qt.LeftButton, pos=qt.center(cancel))
    job(OTHER)
    QTest.mouseRelease(ui.window, Qt.LeftButton, pos=qt.center(cancel))
    assert cancels(ui) == [ID, OTHER, OTHER, ID]
    # A screen reader's press action is its own start: it cancels the job on screen.
    QAccessible.queryAccessibleInterface(cancel).actionInterface().doAction(QAccessibleActionInterface.pressAction())
    assert cancels(ui) == [ID, OTHER, OTHER, ID, OTHER]


def test_background_refresh_neither_locks_actions_nor_offers_cancel(footer):
    ui = footer
    # After a main job, and on its own: the refresh shows, actions stay free, nothing can be cancelled.
    ui.bridge.receive('busy', {'value': True, 'text': 'Downloading'})
    show(ui, name='Downloading', done=4, total=4)
    show(ui, name='Downloading', state='finished', busy=False, done=4, total=4)
    for sequence in ('after a job', 'alone'):
        shown = show(ui, id='c' * 32, name='Collecting tracks', done=3, total=12, unit='playlists', cancellable=False)
        ui.bridge.receive('busy', {'value': False, 'text': ''})
        ui.settle()
        assert shown == status(ui) == ('Collecting tracks', '3 / 12 playlists · 25%'), sequence
        assert not ui.qml('desktop.busy') and ui.qml('acquireAction.enabled') and ui.item('acquireButton').isEnabled(), sequence
        assert not ui.cancel.isVisible() and ui.bar.isVisible(), sequence
        ui.bridge.receive('operationProgress', IDLE)


def test_cart_stages_never_claim_more_than_was_done(footer):
    def cart(stage, **values):
        return show(footer, name='Adding to store carts', stage=stage, unit='items', **values)

    # Cancelling part-way, or a ready step that added fewer than it had: the share stays what was done.
    for state in ('running', 'cancelling'):
        for stage, words in (('cart_adding', 'Adding to store carts'), ('cart_ready', 'Store cart step finished')):
            assert cart(stage, done=2, total=5, state=state, cancelled=state == 'cancelling') == (words, '2 / 5 items · 40%'), state
    # A finished frame is not a success: no bar, no counts, no percent, whatever its counts.
    for done in (5, 2):
        assert cart('cart_ready', done=done, total=5, state='finished', busy=False)[1] == '' and not footer.bar.isVisible(), done
    assert cart('cart_preflight', done=3) == ('Checking store pages', '3 items')
