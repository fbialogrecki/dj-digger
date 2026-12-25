"""Keyboard and long lists in the question dialog, whichever job asks."""

import pytest
import qt

pytest.importorskip("PySide6")
from qt import qml, settle
from test_gui_store_review import window  # noqa: F401

from dj_digger.gui.backend import field

# ruff: noqa: F811


def ok_button(win):
    return qml(win, "dialog.standardButton(Dialog.Ok)")


def ask(window, ident, fields=()):
    win, bridge = window
    bridge.receive("question", dict(id=ident, title="Question", body="", fields=list(fields), ok="OK", cancel="Cancel", error=""))
    assert qt.wait(lambda: qml(win, "dialog.opened") and qml(win, "dialog.ident") == ident)
    settle(win)
    return win, bridge, bridge.backend.answers


def picks(count):
    rows = [[str(i), f"Track {i}", f"/music/{i}.mp3"] for i in range(count)]
    return dict(field("ids", "Files", kind="picks", options=rows), ticked=[row[0] for row in rows])


def ticked(win):
    return qml(win, "Object.keys(dialog.values.ids).length")


def rows_in_view(win):
    found = []

    def walk(item):
        if item.objectName().startswith("check-") and item.isVisible():
            found.append(item)
        for c in item.childItems():
            walk(c)
    walk(win.contentItem())
    return found


def in_list(win, name="list-ids"):
    """The keyboard focus is in the list (on its current row)."""
    item = win.activeFocusItem()
    while item is not None and item.objectName() != name:
        item = item.parentItem()
    return item is not None


def key(win, k, release=False, repeat=False):
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    kind = QEvent.KeyRelease if release else QEvent.KeyPress
    QCoreApplication.sendEvent(win, QKeyEvent(kind, k, Qt.NoModifier, {Qt.Key_Return: "\r", Qt.Key_Space: " "}.get(k, ""), repeat))


def keyboard_on(win, where):
    (qt.find(win.contentItem(), "list-ids") if where == "list" else ok_button(win)).forceActiveFocus()
    assert in_list(win) if where == "list" else win.activeFocusItem() == ok_button(win)


def test_a_long_list_builds_only_the_rows_in_view_and_keeps_one_tab_stop(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    count = 3000
    win, bridge, answers = ask(window, "long", [picks(count)])
    assert len(rows_in_view(win)) < 60 and qml(win, "dialog.y >= 0 && dialog.y + dialog.height <= root.height")
    assert ticked(win) == count
    # One Tab reaches the list, Space unticks the current row there (playback keeps its Space elsewhere), one more Tab leaves it.
    qml(win, "dialog.forceActiveFocus()")
    for tabs in range(1, 4):
        QTest.keyClick(win, Qt.Key_Tab)
        if in_list(win):
            break
    assert in_list(win) and tabs <= 2
    QTest.keyClick(win, Qt.Key_End)
    QTest.keyClick(win, Qt.Key_Space)
    last = str(count - 1)
    assert qt.wait(lambda: ticked(win) == count - 1)
    assert qt.find(win.contentItem(), f"check-ids-{last}").property("checked") is False
    # End places the list from estimated row heights and its next layout pass, run before a frame, puts it at the real
    # end. So the scroll is read once a frame is drawn, and it shows the last row whole.
    settle(win)
    view = qt.find(win.contentItem(), "list-ids")
    assert qt.wait(lambda: view.property("contentY") + view.height()
                   == view.property("originY") + view.property("contentHeight"))
    y = view.property("contentY")
    # Worker and player updates while the question waits leave the ticks, the keyboard and the scroll where they are.
    for kind, values in [("audio", dict(key="", playing=False)), ("account", dict(signedIn=True, name="dj", browser="Chromium")),
                         ("busy", dict(value=True, text="Scanning"))]:
        bridge.receive(kind, values)
        settle(win)
        assert (view.property("contentY"), view.property("currentIndex"), ticked(win), in_list(win)) == (
            y, count - 1, count - 1, True), kind
    QTest.keyClick(win, Qt.Key_Tab)
    assert not in_list(win) and win.activeFocusItem().inherits("QQuickAbstractButton")
    qt.click(win, ok_button(win))
    assert qt.wait(lambda: answers)
    ident, values = answers[0]
    assert ident == "long" and len(values["ids"]) == count - 1 and last not in values["ids"]


def test_the_repeats_of_a_held_key_press_nothing(window):
    from PySide6.QtCore import Qt
    # Return held since before the dialog opened reaches it as repeats only.
    win, bridge, answers = ask(window, "held")
    qml(win, "dialogScroll.forceActiveFocus()")
    key(win, Qt.Key_Return, repeat=True)
    settle(win)
    assert not answers and qml(win, "dialog.visible")
    key(win, Qt.Key_Return)
    assert qt.wait(lambda: [ident for ident, _ in answers] == ["held"])
    # A held Space repeats as release and press pairs: one of them alone must not click.
    ask(window, "button")
    keyboard_on(win, "OK")
    key(win, Qt.Key_Space)
    key(win, Qt.Key_Space, release=True, repeat=True)
    settle(win)
    assert len(answers) == 1 and qml(win, "dialog.visible")
    key(win, Qt.Key_Space, repeat=True)
    key(win, Qt.Key_Space, release=True)
    assert qt.wait(lambda: [ident for ident, _ in answers] == ["held", "button"])
    ask(window, "list", [picks(2)])
    keyboard_on(win, "list")
    key(win, Qt.Key_Space)
    key(win, Qt.Key_Space, release=True, repeat=True)
    key(win, Qt.Key_Space, repeat=True)
    key(win, Qt.Key_Space, release=True)
    assert ticked(win) == 1


def test_return_in_a_text_field_answers_once(window):
    """The field's own Return and the dialog's Return key are one press, so the form is answered once."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    for keys in ([], [Qt.Key_Tab]):
        win, bridge, answers = ask(window, "form", [field("first", "First", "alpha"), field("second", "Second", "beta")])
        answers.clear()
        for k in keys:
            QTest.keyClick(win, k)
        assert win.activeFocusItem().inherits("QQuickTextInput")
        QTest.keyClick(win, Qt.Key_Return)
        assert qt.wait(lambda: not qml(win, "dialog.opened"))
        qt.wait(lambda: False, 200)
        assert answers == [("form", {"first": "alpha", "second": "beta"})]
