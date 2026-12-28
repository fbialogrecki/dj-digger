"""Fewer steps: a notice's own Undo, files found after an import, the import queue, dropping and dragging."""
import pytest
import qt
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from qt import row

from dj_digger.models import Track
from dj_digger.rows import Row


@pytest.fixture
def ui(app, tmp_path):
    qt.untranslated(app)
    with qt.desk(tmp_path) as ui:
        ui.bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=1, rows=[row('a', 'Alpha')]))
        ui.settle()
        yield ui


def toast(ui, index):
    """A toast's delegate, its timer and its button."""
    ident, found = ui.qml(f'toastModel.get({index}).ident'), []
    assert ui.wait(lambda: found.extend(d for d in ui.qml('toastList.contentItem').childItems() if d.property('ident') == ident) or found)
    timer, = [child for child in found[0].children() if child.inherits('QQmlTimer')]
    return found[0], timer, ui.item('toastAction', found[0])


def test_a_notices_undo_names_its_own_change_waits_and_takes_the_keyboard(ui):
    for number in (1, 2):
        ui.bridge.receive('message', {'text': 'Marked as Skipped: {0}', 'args': [number], 'undo': f'token-{number}'})
    ui.bridge.receive('message', {'text': 'Plain'})
    ui.settle()
    item, timer, button = toast(ui, 0)
    assert timer.property('interval') == 10000 and timer.property('running')
    assert button.isVisible() and button.property('text') == 'Undo'
    assert ui.qml('toastList.contentItem.children.length') >= 3
    assert not toast(ui, 2)[2].isVisible() and toast(ui, 2)[1].property('interval') == 3000
    # Under the pointer it waits.
    QTest.mouseMove(ui.window, qt.center(item))
    assert ui.wait(lambda: not timer.property('running'))
    QTest.mouseMove(ui.window, QPoint(5, 5))
    assert ui.wait(lambda: timer.property('running'))
    # Tab reaches it, focus holds it, and Return undoes exactly the older change.
    ui.qml('table.forceActiveFocus()')
    for _ in range(80):
        ui.key(Qt.Key_Tab)
        if button.hasActiveFocus():
            break
    assert button.hasActiveFocus() and not timer.property('running') and button.property('visualFocus')
    ui.key(Qt.Key_Return)
    assert ui.bridge.backend.calls[-1] == ('undo', {'token': 'token-1'})
    assert [ui.qml(f'toastModel.get({i}).text') for i in range(2)] == ['Marked as Skipped: 2', 'Plain']
    assert ui.qml('table.activeFocus')


def send(ui, item, mime):
    """Drop ``mime`` on an item as another program would; whether the window took it."""
    events = qt.file_drop_events(qt.center(item), mime)
    for event in events:
        QGuiApplication.sendEvent(ui.window, event)
    return events[-1].isAccepted()


def test_a_dropped_link_or_folder_starts_its_own_import(ui, tmp_path):
    table, calls = ui.item('trackTable'), ui.bridge.backend.calls
    link, folder = QMimeData(), QMimeData()
    url = 'https://soundcloud.com/dj/sets/night'
    link.setUrls([QUrl(url)])
    link.setText(url)
    assert send(ui, table, link) and calls[-1] == ('drop_link', {'target': url})
    # Over the folder list a link is still a link.
    assert send(ui, ui.item('foldersHeader'), link) and calls[-1] == ('drop_link', {'target': url})
    text = QMimeData()
    text.setText(f' {url}\n')
    assert send(ui, table, text) and calls[-1] == ('drop_link', {'target': url})
    folder.setUrls([QUrl.fromLocalFile(str(tmp_path))])
    assert send(ui, table, folder) and calls[-1] == ('drop_folder', {'path': str(tmp_path)})


def test_files_are_dragged_out_as_copies_and_never_dropped_back(ui, tmp_path, monkeypatch):
    dragged = []

    class Drag:
        def __init__(self, source):
            assert source is not None

        def setMimeData(self, mime):
            self.mime = mime

        def exec(self, *actions):
            dragged.append(([url.toLocalFile() for url in self.mime.urls()], actions))
            Drag.last = self.mime
    monkeypatch.setattr('dj_digger.gui.bridge.QDrag', Drag)
    calls, table = ui.bridge.backend.calls, ui.item('trackTable')
    start = table.mapToScene(QPointF(300, ui.qml('rowHeight') * .5)).toPoint()

    def drag():
        QTest.mousePress(ui.window, Qt.LeftButton, pos=start)
        for step in (10, 30, 60):
            QTest.mouseMove(ui.window, start - QPoint(step, 0))
        assert ui.item('trackDrag').isVisible() and calls[-1][0] == 'drag_files'
        return calls[-1][1]
    asked = drag()
    assert asked['keys'] == ['a'] and asked['generation'] == 1
    # No file, or an answer to an earlier drag: the drag stays inside the window.
    ui.bridge.receive('dragFiles', {'ticket': asked['ticket'], 'paths': []})
    ui.bridge.receive('dragFiles', {'ticket': asked['ticket'] - 1, 'paths': ['/m/old.wav']})
    assert ui.item('trackDrag').isVisible() and not dragged
    path = tmp_path / 'ä #1.wav'
    ui.bridge.receive('dragFiles', {'ticket': asked['ticket'], 'paths': [str(path)]})
    assert ui.wait(lambda: dragged) and dragged == [([path.as_posix()], (Qt.CopyAction,))]
    assert not ui.item('trackDrag').isVisible() and ui.qml('table.gesture === null')
    QTest.mouseRelease(ui.window, Qt.LeftButton, pos=start)
    # Released before the answer: nothing starts afterwards.
    asked = drag()
    QTest.mouseRelease(ui.window, Qt.LeftButton, pos=start)
    ui.bridge.receive('dragFiles', {'ticket': asked['ticket'], 'paths': [str(path)]})
    ui.settle()
    assert len(dragged) == 1
    # Back over this window, its import and folder zones take no notice.
    before = len(calls)
    for name in ('trackTable', 'foldersHeader'):
        assert not send(ui, ui.item(name), Drag.last)
    assert len(calls) == before
    # A sidebar playlist still takes them, as tracks.
    ui.bridge.receive('sidebar', {'items': [dict(title='Crate', source='local-playlist:1', count=0, provider='')]})
    ui.settle()
    assert send(ui, ui.item('playlist-local-playlist:1'), Drag.last)
    assert calls[-1] == ('add_to_playlist', dict(source='local-playlist:1', keys=['a'], generation=1))


def test_the_worker_checks_what_was_dropped_and_dragged(backend, tmp_path, monkeypatch):
    worker, events = backend
    imported = []

    async def dig(values):
        imported.append(values)
    monkeypatch.setattr(worker, 'action_dig', dig)
    folder, notes = tmp_path / 'Crates', tmp_path / 'notes.txt'
    folder.mkdir()
    notes.write_text('x')
    for link in ('https://soundcloud.com/dj/sets/night', 'https://evil.example/sets/night', 'javascript:alert(1)', str(notes)):
        qt.run_in(worker, worker.dispatch('drop_link', {'target': link})).result(timeout=5)
    # Imported like a pasted link, and refused with the same sentence as one.
    assert imported == [dict(target='https://soundcloud.com/dj/sets/night', add=True, manual=True)]
    refused = 'Paste a playlist link from SoundCloud, YouTube, YouTube Music, Spotify or TIDAL'
    assert [qt.next_of(events, 'error')[1]['text'] for _ in range(3)] == [refused] * 3
    qt.run_in(worker, worker.dispatch('drop_folder', {'path': str(notes)})).result(timeout=5)
    assert qt.next_of(events, 'error')[1]['text'] == 'Drop a playlist link, a folder, or one CSV or JSON file.'
    qt.run_in(worker, worker.dispatch('drop_folder', {'path': str(folder)})).result(timeout=5)
    assert worker.folder == folder and worker.services.config.pinned_directories == [str(folder)]

    here = tmp_path / 'here.wav'
    here.write_bytes(b'audio')
    worker.folder, worker.folder_request = None, None
    worker.rows = [Row(i, Track(f'T{i}', '', id=i, local_path=path), []) for i, path in
                   enumerate([str(here), str(tmp_path / 'gone.wav'), None, None], 1)]
    worker.file_suggestions['3'] = str(notes), 'T3'
    asked = dict(ticket=4, keys=['1', '2', '3'], generation=worker.generation)
    qt.run_in(worker, worker.dispatch('drag_files', asked)).result(timeout=5)
    assert qt.wait_event(events, 'dragFiles') == {'ticket': 4, 'paths': [str(here)]}
