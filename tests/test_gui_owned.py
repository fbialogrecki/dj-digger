"""Mark owned with files: the prompts, pickers and confirmations, then the same requests through the real backend."""
from pathlib import Path

import pytest
from test_backend_decisions import audio, last, run, worker  # noqa: F401  (worker is a fixture)
from test_gui import app, row  # noqa: F401  (skips without PySide6; app is a fixture)
from test_gui_context_menu import (  # noqa: F401  (window is a fixture)
    entry,
    qml,
    settle,
    shown,
    window,
)


def source(key, title, **flags):
    """A playlist row as the backend sends it, without a file unless the flags give one."""
    values = dict(row(key, title), url='', provider='spotify', media=False, local=False, assigned=False, manual=False,
                  playable=False, analyzable=False, exportable=False, downloadable=False, path='')
    values.update(flags)
    return values


def linked(key, title, path, manual=True):
    return source(key, title, local=True, assigned=True, manual=manual, playable=True, analyzable=True, exportable=True, path=path)


def native(key, title, path):
    return source(key, title, provider='local', media=True, local=True, playable=True, analyzable=True, exportable=True, path=path)


def show(bridge, generation, rows, mixed=False):
    bridge.receive('view', dict(title='Mix', source='spotify:list', local=False, generation=generation,
                                mixedPlaylist=mixed, rows=rows))


def find(win, name, item=None):
    """A visible item by objectName; Repeater delegates are only in the item tree."""
    item = item or win.contentItem()
    if item.objectName() == name and item.property('visible'):
        return item
    return next((found for child in item.childItems() if (found := find(win, name, child))), None)


def key(win, code, modifier=None):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    QTest.keyClick(win, code, modifier or Qt.NoModifier)
    QTest.qWait(30)


def click(win, item):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest
    point = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
    QTest.mouseClick(win, Qt.LeftButton, pos=point)
    QTest.qWait(30)


def focus_table(win):
    from PySide6.QtQuick import QQuickItem
    win.findChild(QQuickItem, 'trackTable').forceActiveFocus()
    settle(win)


def back(win):
    """The picker was a window of its own; the system hands activation back when it closes."""
    from PySide6.QtTest import QTest
    win.requestActivate()
    assert QTest.qWaitForWindowActive(win)


def calls(bridge, *names):
    return [call for call in bridge.backend.calls if call[0] in names]


def test_g_on_one_track_without_a_file_asks_and_keeps_the_captured_track(window, tmp_path):  # noqa: F811
    from PySide6.QtCore import Qt
    win, bridge = window
    picks = []
    bridge.ownedPick.connect(lambda kind, folder: picks.append((kind, folder)))
    show(bridge, 4, [source('spotify:a', 'Alpha', artist='DJ'), source('spotify:b', 'Beta')])
    bridge.table.select(0)
    focus_table(win)
    key(win, Qt.Key_G)
    assert qml(win, 'dialog.opened') and 'DJ – Alpha' in qml(win, 'dialog.body')
    settle(win)
    assert find(win, 'choice-file').property('filled') and not find(win, 'choice-none').property('filled')
    # Keys of the window do nothing behind the prompt, and Esc leaves everything as it was.
    for typed in (Qt.Key_G, Qt.Key_K, Qt.Key_U):
        key(win, typed)
    key(win, Qt.Key_Escape)
    assert not qml(win, 'dialog.visible') and calls(bridge, 'mark', 'assign_file', 'scan_owned') == [] and picks == []

    key(win, Qt.Key_G)
    qml(win, 'dialogScroll.forceActiveFocus()')
    key(win, Qt.Key_Return)  # Enter takes the preferred Choose file…
    assert picks == [('file', '')] and qml(win, 'ownedFile.visible')
    # A queue step moves the selection while the picker is open; the file still goes to Alpha.
    bridge.table.select(1)
    bridge.ownedPicked(Path('/music/alpha.mp3').as_uri())
    qml(win, 'ownedFile.close()')
    back(win)
    assert calls(bridge, 'assign_file', 'mark') == [('assign_file', dict(generation=4, keys=['spotify:a'], path=str(Path('/music/alpha.mp3'))))]

    # From the keyboard alone: Tab reaches the preselected choice first and Space takes it.
    key(win, Qt.Key_G)
    key(win, Qt.Key_Tab)
    key(win, Qt.Key_Space)
    assert picks[-1] == ('file', '') and qml(win, 'ownedFile.visible')
    qml(win, 'ownedFile.reject()')  # the picker's own Cancel
    back(win)
    assert len(calls(bridge, 'assign_file')) == 1

    bridge.table.select(0)
    key(win, Qt.Key_G)
    click(win, find(win, 'choice-none'))
    assert calls(bridge, 'mark')[-1] == ('mark', dict(generation=4, keys=['spotify:a'], status='got'))
    # F opens the picker straight away, and its Open hands over the file it holds. Offscreen, the fallback
    # picker's accept() reads its own empty list, so the signal is emitted with the file already selected.
    settle(win)
    picks.clear()
    key(win, Qt.Key_F)
    assert picks == [('file', '')] and qml(win, 'ownedFile.visible')
    chosen = tmp_path / 'alpha2.mp3'
    chosen.write_bytes(b'')
    qml(win, f'ownedFile.selectedFile = "{chosen.as_uri()}"; ownedFile.accepted(); ownedFile.close()')
    back(win)
    assert calls(bridge, 'assign_file')[-1][1]['path'] == str(chosen)
    # A cancelled picker sends nothing.
    key(win, Qt.Key_G)
    click(win, find(win, 'choice-file'))
    qml(win, 'ownedFile.reject()')
    bridge.ownedPicked(Path('/late.mp3').as_uri())
    assert len(calls(bridge, 'assign_file', 'mark')) == 3


def test_tracks_that_have_files_are_marked_at_once(window):  # noqa: F811
    from PySide6.QtCore import Qt
    win, bridge = window
    show(bridge, 2, [linked('spotify:a', 'Alpha', '/m/a.mp3', manual=False), native('local:1', 'One', '/m/1.wav'),
                     source('spotify:b', 'Beta')], mixed=True)
    bridge.table.select(0)
    bridge.table.select(1, True)
    focus_table(win)
    assert qml(win, 'ownedAction.enabled') and qml(win, 'ownedButton.visible')
    key(win, Qt.Key_G)
    assert not qml(win, 'dialog.visible')
    assert calls(bridge, 'mark') == [('mark', dict(generation=2, keys=['spotify:a', 'local:1'], status='got'))]
    # Only a folder's own files selected: nothing to own here.
    bridge.table.select(1)
    assert not qml(win, 'ownedAction.enabled')


def test_mixed_selection_searches_one_folder_for_every_selected_track(window):  # noqa: F811
    from PySide6.QtCore import Qt
    win, bridge = window
    picks, notices = [], []
    bridge.ownedPick.connect(lambda kind, folder: picks.append(kind))
    bridge.notice.connect(lambda text, level: notices.append((text, level)))
    rows = [native('local:1', 'One', '/m/1.wav'), linked('spotify:a', 'Alpha', '/m/a.mp3'), source('spotify:b', 'Beta'),
            dict(source('spotify:b', 'Beta'), position=4)]
    show(bridge, 7, rows, mixed=True)
    bridge.table.selectAll()
    focus_table(win)
    assert qml(win, 'root.mixedSelection') and qml(win, 'ownedButton.visible')
    key(win, Qt.Key_G)
    # Three tracks (the repeated one once), one without a file: the folder prompt, not the file one.
    assert find(win, 'choice-folder') and not find(win, 'choice-file') and ': 1.' in qml(win, 'dialog.body')
    click(win, find(win, 'choice-folder'))
    assert picks == ['folder'] and qml(win, 'ownedFolder.visible')
    folder = Path('/music/crates')
    bridge.ownedPicked(folder.as_uri())
    qml(win, 'ownedFolder.close()')
    back(win)
    assert calls(bridge, 'scan_owned') == [('scan_owned', dict(generation=7, keys=['local:1', 'spotify:a', 'spotify:b'], folder=str(folder)))]

    bridge.receive('ownedMatches', dict(generation=7, token='t1', matched=2, ambiguous=0, missing=1))
    settle(win)
    body = qml(win, 'dialog.body')
    assert qml(win, 'dialog.opened') and all(text in body for text in (': 2', ': 0', ': 1', '(3)'))
    key(win, Qt.Key_Escape)
    assert calls(bridge, 'discard_owned', 'apply_owned') == [('discard_owned', {'token': 't1'})]

    bridge.ownedPicked(folder.as_uri())  # no picker open: ignored
    assert len(calls(bridge, 'scan_owned')) == 1
    key(win, Qt.Key_G)
    click(win, find(win, 'choice-folder'))
    bridge.ownedPicked(folder.as_uri())
    qml(win, 'ownedFolder.close()')
    back(win)
    bridge.receive('ownedMatches', dict(generation=7, token='t2', matched=3, ambiguous=0, missing=0))
    settle(win)
    qml(win, 'dialog.standardButton(Dialog.Ok).clicked()')
    assert calls(bridge, 'apply_owned') == [('apply_owned', dict(generation=7, keys=['local:1', 'spotify:a', 'spotify:b'], token='t2'))]
    bridge.receive('rowPatch', dict(generation=7, patches={k: {'status': 'got'} for k in ('local:1', 'spotify:a', 'spotify:b')}))
    assert notices[-1][1] == 'info' and '3' in notices[-1][0]
    # A file action that ended without its rows changing never claims success later.
    count = len(notices)
    bridge.table.select(2)
    bridge.assignFile()
    bridge.ownedPicked(Path('/music/beta.mp3').as_uri())
    qml(win, 'ownedFile.close()')
    bridge.receive('error', {'text': 'Scanning is still running'})
    bridge.receive('rowPatch', dict(generation=7, patches={'spotify:b': {'status': 'skip'}}))
    assert len(notices) == count + 1 and notices[-1][1] == 'error'
    bridge.assignFile()
    bridge.ownedPicked(Path('/music/beta.mp3').as_uri())
    qml(win, 'ownedFile.close()')
    bridge.receive('busy', {'value': False, 'text': ''})
    bridge.receive('rowPatch', dict(generation=7, patches={'spotify:b': {'status': 'new'}}))
    assert len(notices) == count + 1


def test_a_view_change_drops_prompts_pickers_and_proposals(window, tmp_path):  # noqa: F811
    from PySide6.QtCore import Qt
    win, bridge = window
    notices = []
    bridge.notice.connect(lambda text, level: notices.append((text, level)))
    show(bridge, 1, [source('spotify:a', 'Alpha'), source('spotify:b', 'Beta')])
    bridge.table.selectAll()
    focus_table(win)
    key(win, Qt.Key_G)
    assert qml(win, 'dialog.opened')
    show(bridge, 2, [source('spotify:c', 'Gamma')])
    settle(win)
    assert not qml(win, 'dialog.visible')

    bridge.table.selectAll()
    bridge.assignFile()
    assert qml(win, 'ownedFile.visible')
    show(bridge, 3, [source('spotify:c', 'Gamma')])
    assert not qml(win, 'ownedFile.visible')
    # The folder picker's own Choose sends the folder; its Cancel sends nothing.
    show(bridge, 3, [source('spotify:c', 'Gamma'), source('spotify:d', 'Delta')])
    bridge.table.selectAll()
    bridge.markOwned()
    settle(win)
    click(win, find(win, 'choice-folder'))
    qml(win, 'ownedFolder.reject()')
    assert calls(bridge, 'scan_owned') == []
    bridge.markOwned()
    settle(win)
    click(win, find(win, 'choice-folder'))
    qml(win, f'ownedFolder.selectedFolder = "{tmp_path.as_uri()}"; ownedFolder.accept()')
    assert calls(bridge, 'scan_owned') == [('scan_owned', dict(generation=3, keys=['spotify:c', 'spotify:d'], folder=str(tmp_path)))]
    show(bridge, 4, [source('spotify:c', 'Gamma')])
    bridge.ownedPicked(Path('/m/c.mp3').as_uri())
    assert calls(bridge, 'assign_file', 'mark') == [] and len(calls(bridge, 'scan_owned')) == 1

    # A proposal for a view that is gone is discarded unseen.
    bridge.receive('ownedMatches', dict(generation=2, token='old', matched=1, ambiguous=0, missing=0))
    assert calls(bridge, 'discard_owned') == [('discard_owned', {'token': 'old'})] and not qml(win, 'dialog.visible')
    for code in ('invalid_file', 'invalid_folder', 'stale', 'invalid_selection'):
        bridge.receive('ownedError', {'code': code})
        assert notices[-1][1] == 'error' and qml(win, 'root.errorMessage') == notices[-1][0]
    assert len({text for text, _ in notices}) == 4


def test_detach_and_reset_everywhere_are_separate_confirmed_actions(window):  # noqa: F811
    from PySide6.QtCore import Qt
    win, bridge = window
    show(bridge, 5, [linked('spotify:a', 'Alpha', '/m/a.mp3'), source('spotify:b', 'Beta'), native('local:1', 'One', '/m/1.wav')],
         mixed=True)
    bridge.table.selectAll()
    focus_table(win)
    key(win, Qt.Key_F, Qt.ShiftModifier)
    detach = qml(win, 'dialog.body')
    assert qml(win, 'dialog.opened') and '(1)' in detach
    assert qml(win, 'dialog.standardButton(Dialog.Ok).filled')
    key(win, Qt.Key_Escape)
    assert calls(bridge, 'detach_file', 'reset_global', 'mark') == []
    key(win, Qt.Key_F, Qt.ShiftModifier)
    qml(win, 'dialog.standardButton(Dialog.Ok).clicked()')
    # Only the linked track: the others have no link to remove and a folder file is never unlinked.
    assert calls(bridge, 'detach_file') == [('detach_file', dict(generation=5, keys=['spotify:a']))]

    key(win, Qt.Key_U, Qt.ShiftModifier)
    reset = qml(win, 'dialog.body')
    assert reset != detach and '(3)' in reset
    qml(win, 'dialog.standardButton(Dialog.Ok).clicked()')
    assert calls(bridge, 'reset_global') == [('reset_global', dict(generation=5, keys=['spotify:a', 'spotify:b', 'local:1']))]
    key(win, Qt.Key_U)  # U is the plain, unconfirmed reset of this view
    assert calls(bridge, 'mark')[-1] == ('mark', dict(generation=5, keys=['spotify:a', 'spotify:b', 'local:1'], status='new'))
    assert not qml(win, 'dialog.visible')


def test_menu_offers_file_actions_and_says_why_others_are_off(window):  # noqa: F811
    win, bridge = window
    win.setWidth(1200)
    show(bridge, 3, [linked('spotify:a', 'Alpha', '/m/a.mp3'), source('spotify:b', 'Beta')])
    bridge.table.select(0)
    qml(win, 'contextMenu.open()')
    settle(win)
    names = shown(win)
    assert {'assignFile', 'detachFile', 'resetGlobal', 'reveal', 'edit', 'export'} <= set(names)
    assert qml(win, entry(win, 'assignFile') + '.text') == 'Change file…'
    assert qml(win, entry(win, 'assignFile') + '.shortcutText') == 'F'
    assert qml(win, entry(win, 'export') + '.enabled') and qml(win, 'analyzeAction.enabled')
    # Manual BPM / key edits stay with folder files.
    assert not qml(win, entry(win, 'edit') + '.enabled') and qml(win, entry(win, 'edit') + '.reason')
    qml(win, 'contextMenu.close()')

    bridge.table.select(1)
    qml(win, 'contextMenu.open()')
    settle(win)
    assert qml(win, entry(win, 'assignFile') + '.text') == 'Choose file…'
    assert not qml(win, entry(win, 'detachFile') + '.enabled') and qml(win, entry(win, 'detachFile') + '.reason')
    # A provider without streams says what would make it play.
    assert not qml(win, entry(win, 'play') + '.enabled') and qml(win, entry(win, 'play') + '.reason')
    assert 'reveal' not in shown(win) and not qml(win, 'analyzeAction.enabled')
    qml(win, 'contextMenu.close()')

    bridge.table.selectAll()
    assert not qml(win, 'assignFileAction.enabled') and qml(win, 'detachFileAction.enabled')
    bridge.receive('busy', {'value': True, 'text': ''})
    bridge.table.select(1)
    assert not qml(win, 'assignFileAction.enabled')
    bridge.markOwned()  # still asks, but offers no search while a task runs
    settle(win)
    assert find(win, 'choice-none') and not find(win, 'choice-file')
    qml(win, 'dialog.reject()')


def test_linked_file_role_and_translated_prompt(window):  # noqa: F811
    from PySide6.QtCore import Qt, QTranslator
    from PySide6.QtGui import QGuiApplication
    win, bridge = window
    show(bridge, 1, [linked('spotify:a', 'Alpha', '/m/a.mp3'), source('spotify:b', 'Beta')])
    settle(win)
    assert bridge.table.roleNames()[Qt.UserRole + 7] == b'manual'
    assert bridge.table.data(bridge.table.index(0, 0), Qt.UserRole + 7) is True
    assert bridge.table.data(bridge.table.index(1, 0), Qt.UserRole + 7) is False
    translator = QTranslator()
    assert translator.load('dj_digger/gui/translations/pl.qm')
    QGuiApplication.installTranslator(translator)
    try:
        bridge.table.select(1)
        bridge.markOwned()
        settle(win)
        assert find(win, 'choice-file').property('text') == 'Wskaż plik…'
        assert find(win, 'choice-none').property('text') == 'Oznacz bez pliku'
        qml(win, 'dialog.reject()')
    finally:
        QGuiApplication.removeTranslator(translator)


class Recorder:
    def __init__(self, emit):
        self.calls = []

    def submit(self, *args):
        self.calls.append(args)


@pytest.fixture
def wired(app, worker, tmp_path, monkeypatch):  # noqa: F811
    """A bridge whose requests are replayed into the real backend, with the backend's events fed back."""
    from dj_digger.gui.bridge import Bridge
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    bridge = Bridge(None, backend_factory=Recorder, home_path=tmp_path)
    questions = []
    bridge.question.connect(questions.append)

    def flush():
        sent, bridge.backend.calls[:] = list(bridge.backend.calls), []
        for name, *values in sent:
            if name != 'start':
                seen = len(worker.events)
                run(worker, worker.dispatch(name, values[0] if values else {}))
                for kind, value in worker.events[seen:]:
                    assert kind != 'error', value
                    if kind in ('ownedMatches', 'ownedError', 'rowPatch', 'rows'):
                        bridge.receive(kind, value)

    def view():
        bridge.receive('view', dict(title='Mix', source=worker.record.source, local=False, generation=worker.generation,
                                    mixedPlaylist=True, rows=[worker.row_value(r) for r in worker.rows]))
    return bridge, questions, flush, view


def answer(bridge, questions, choice=None):
    values = {'choice': choice} if choice else {}
    bridge.answer(questions[-1]['id'], values, True)


def test_mixed_selection_through_the_real_backend_and_one_undo(wired, worker, tmp_path):  # noqa: F811
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import GOT, Track
    from dj_digger.rows import Row
    bridge, questions, flush, view = wired
    state = worker.services.state
    media = worker.local.register(Path(audio(tmp_path / 'own.wav')))
    first = audio(tmp_path / 'kept.wav')
    folder = tmp_path / 'crate'
    folder.mkdir()
    found = audio(folder / 'DJ - Beta.wav')
    tracks = [media, Track('Alpha', '', artist='DJ', provider='spotify', provider_track_id='a'),
              Track('Beta', '', artist='DJ', provider='spotify', provider_track_id='b'),
              Track('Gone', '', artist='DJ', provider='spotify', provider_track_id='c')]
    worker.record = CrateRecord('spotify:mix', 'Mix', tracks=tracks, provider='spotify')
    worker.rows = [Row(i, t, []) for i, t in enumerate(tracks)]
    view()
    bridge.table.select(1)
    bridge.assignFile()
    bridge.ownedPicked(Path(first).as_uri())
    flush()
    assert state.local_file('spotify:a') == first and state.observe_file('spotify:a').manual
    view()

    bridge.table.selectAll()
    bridge.markOwned()
    answer(bridge, questions, 'folder')
    bridge.ownedPicked(folder.as_uri())
    flush()
    # Nothing is linked or marked before the proposal is confirmed.
    assert state.local_file('spotify:b') is None and state.get('spotify:b') != GOT
    assert ': 3' in questions[-1]['body'] and ': 1' in questions[-1]['body'] and '(4)' in questions[-1]['body']
    answer(bridge, questions)
    flush()
    keys = [t.key for t in tracks]
    assert all(state.get(k) == GOT for k in keys)
    assert state.local_file('spotify:b') == found and state.local_file('spotify:a') == first
    assert state.local_file('spotify:c') is None and Path(media.local_path).exists()
    assert bridge.message.startswith('Marked as Owned: 4')

    bridge.action('undo')  # the menu's Ctrl+Z
    flush()
    assert all(state.get(k) != GOT for k in keys if k != 'spotify:a') and state.get('spotify:a') == GOT
    assert state.local_file('spotify:a') == first and state.observe_file('spotify:a').manual
    assert state.local_file('spotify:b') is None and Path(found).exists()


def test_reassignment_and_u_or_undo_keep_a_manual_path_in_a_skipped_playlist(wired, worker, tmp_path):  # noqa: F811
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import GOT, SKIP, Track
    from dj_digger.rows import Row
    bridge, questions, flush, view = wired
    state = worker.services.state
    track = Track('Tune', '', provider='tidal', provider_track_id='t')
    worker.record = CrateRecord('tidal:A', 'A', tracks=[track], provider='tidal')
    worker.rows = [Row(0, track, [])]
    one, two = audio(tmp_path / 'one.wav'), audio(tmp_path / 'two.wav')
    view()
    bridge.table.select(0)
    for path in (one, two):
        bridge.assignFile()
        bridge.ownedPicked(Path(path).as_uri())
        flush()
        view()
    assert state.local_file(track.key) == two and 'Ctrl+Z' in bridge.message
    scope = worker.view_scope()
    bridge.mark('skip')
    flush()
    bridge.mark('new')  # U
    flush()
    assert state.get(track.key, scope) == GOT and state.local_file(track.key) == two and state.observe_file(track.key).manual
    bridge.mark('skip')
    flush()
    assert state.get(track.key, scope) == SKIP
    bridge.action('undo')
    flush()
    assert state.get(track.key, scope) == GOT and state.local_file(track.key) == two and state.observe_file(track.key).manual
    for _ in range(3):  # U, the skip, then the replacement
        bridge.action('undo')
        flush()
    assert state.local_file(track.key) == one and state.observe_file(track.key).manual
    # Detach is its own confirmed action and never deletes the file.
    view()
    bridge.table.select(0)
    bridge.detachFile()
    answer(bridge, questions)
    flush()
    assert state.local_file(track.key) is None and state.get(track.key) == GOT and Path(one).exists()
    assert last(worker, 'rowPatch')['patches'][track.key]['assigned'] is False
