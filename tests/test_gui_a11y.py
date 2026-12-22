"""Cross-cutting desktop polish: focus ring, toasts, error banner and start state."""
import pytest
import qt
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QGuiApplication
from qt import row


@pytest.fixture
def ui(app, tmp_path):
    qt.untranslated(app)
    with qt.desk(tmp_path) as ui:
        yield ui


def show(ui, *rows, generation=1):
    ui.bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=generation, rows=rows))
    ui.settle()


def test_the_start_state_offers_the_first_steps_at_any_width(ui):
    state = ui.item('emptyState')
    steps = [ui.item(name) for name in ('emptyAddPlaylist', 'emptyAddFolder', 'emptyImportProfile')]

    def places():
        """The steps' heights, once all of them are seen to be inside the table area."""
        area = state.parentItem()
        for step in steps:
            left = step.mapToItem(area, QPointF(0, 0)).x()
            assert step.isVisible() and left >= 0 and left + step.width() <= area.width(), step.property('text')
        return {step.y() for step in steps}

    assert steps[0].property('text') == 'Import playlist from link…' and len(places()) == 1
    # They share a row while they fit and stack when they do not, as in German in the narrowest window.
    ui.bridge.language('de')
    ui.settle()
    assert steps[2].property('text') == 'Profil-Playlists importieren…' and len(places()) == 1
    # Wider than the text above them, as in Russian and French, the row still stands in the middle.
    for language in ('de', 'ru'):
        ui.bridge.language(language)
        ui.settle()
        area, buttons = state.parentItem(), steps[0].parentItem()
        middle = buttons.mapToItem(area, QPointF(buttons.width() / 2, 0)).x()
        assert len(places()) == 1 and abs(middle - area.width() / 2) <= 2, language
    ui.bridge.language('de')
    ui.window.setWidth(ui.window.minimumWidth())
    ui.settle()
    assert places()
    ui.bridge.language('')
    # An open playlist has no first steps, not even an empty one, which says so instead.
    show(ui, row('a', 'Alpha'))
    assert not state.isVisible()
    show(ui, generation=2)
    assert state.isVisible() and not steps[0].isVisible()


def test_the_focus_ring_follows_the_keyboard_only(ui):
    show(ui, row('a', 'Alpha'))
    ring = ui.item('focusRing')
    for change, shown in (('moreActions.forceActiveFocus(Qt.TabFocusReason)', True),
                          ('table.forceActiveFocus(); moreActions.forceActiveFocus()', False)):  # a click, or any other reason
        ui.qml(change)
        ui.settle()
        assert ring.isVisible() == shown
        if shown:
            assert ring.parentItem().property('text') == 'More actions' and ring.width() == ring.parentItem().width()
    ui.qml('search.forceActiveFocus(Qt.TabFocusReason)')
    ui.key(Qt.Key_Tab)
    assert ring.isVisible() and ring.parentItem() is not None


def test_notices_are_toasts_and_errors_stay_in_the_banner(ui):
    bridge, qml, status = ui.bridge, ui.qml, ui.item('statusMessage')
    show(ui, row('a', 'Alpha'), row('b', 'Beta'))
    for text in ('one', 'two', 'three', 'four'):
        bridge.receive('message', {'text': text})
    ui.settle()
    assert toasts(ui) == ['two', 'three', 'four'] and qml('toasts.visible')
    qml('toastModel.clear()')
    bridge.receive('error', {'text': 'Something broke. ' * 40})
    ui.settle()
    # Cut to three lines, the banner's button says there is more; the status bar points at it.
    assert not toasts(ui) and ui.item('errorBanner').isVisible()
    assert ui.item('errorDetails').property('text') == 'Show full error'
    assert status.property('text') == 'Error — see the message above'
    qml('errorMessage = ""')
    ui.settle()
    assert status.property('text') == ''
    # Copying confirms itself only when something was copied.
    qml('root.copied(desktop.copy())')
    assert not toasts(ui)
    bridge.model.select(0, False, False)
    qml('root.copied(desktop.copy())')
    assert toasts(ui) == ['Copied to the clipboard'] and QGuiApplication.clipboard().text().endswith('Alpha')
    # It lasts three seconds: checked as set, then shortened to end on the next tick.
    ui.settle()
    timer = toast_timer(ui, 0)
    assert timer.property('running') and timer.property('interval') == 3000
    timer.setProperty('interval', 1)
    assert ui.wait(lambda: not toasts(ui))


def toasts(ui):
    return [ui.qml(f'toastModel.get({i}).text') for i in range(int(ui.qml('toastModel.count')))]


def toast_timer(ui, index):
    """The timer in a toast's delegate, created on the list's next polish."""
    ident = ui.qml(f'toastModel.get({index}).ident')
    found = []
    assert ui.wait(lambda: found.extend(d for d in ui.qml('toastList.contentItem').childItems() if d.property('ident') == ident) or found)
    timer, = [child for child in found[0].children() if child.inherits('QQmlTimer')]
    return timer


@pytest.mark.parametrize('motion', [False, True])
def test_a_late_toast_timer_or_click_never_removes_another_toast(ui, motion):
    """An evicted toast's delegate outlives its row briefly; its timer or a click must not hit a newer one."""
    ui.window.setProperty('animations', motion)
    for text in ('one', 'two', 'three'):
        ui.qml(f'toast("{text}")')
    evicted, ident = toast_timer(ui, 0), ui.qml('toastModel.get(0).ident')
    ui.qml('toast("four")')  # evicts "one" while its delegate, timer and handler still exist
    evicted.triggered.emit()
    ui.qml(f'dismissToast({ident})')  # what its TapHandler calls on a late click
    assert toasts(ui) == ['two', 'three', 'four']
    # The newest toast's own timer still dismisses exactly that toast, and a second, late shot nothing.
    newest = toast_timer(ui, 2)
    newest.triggered.emit()
    newest.triggered.emit()
    assert toasts(ui) == ['two', 'three']
