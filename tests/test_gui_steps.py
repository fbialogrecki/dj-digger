"""Fewer steps: a notice's own Undo, files found after an import, the import queue, dropping and dragging."""
import pytest
import qt
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from qt import row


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
