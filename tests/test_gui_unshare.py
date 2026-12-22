"""Desktop repost job with real service boundaries and offline transports."""

# ruff: noqa: F811
import threading
import time
from types import SimpleNamespace

import pytest
import qt

pytest.importorskip("PySide6")
from qt import qml, row, settle, wait_event
from test_gui_acquire import Cart, Client, setup, track_row

from dj_digger import browser
from dj_digger.config import AppConfig
from dj_digger.models import Cancelled
from dj_digger.services import unshare
from dj_digger.soundcloud import SoundCloudError


@pytest.fixture
def desktop(backend, monkeypatch, tmp_path):
    worker, events = backend
    client = Client()
    client.oauth_token = "fixture"
    setup(worker, tmp_path, [track_row(i, download=True) for i in [1, 2]], client, Cart())
    state = SimpleNamespace(account=7, ids=[1, 2], calls=[], opened=[], incomplete=False)

    def request(method, url, token):
        assert threading.current_thread() is not worker.thread
        assert token == "fixture"
        if method == "DELETE":
            key = int(url.split(":")[-1])
            state.calls.append(("delete", key))
            state.ids.remove(key)
            return
        if url.endswith("/me"):
            return dict(urn=f"soundcloud:users:{state.account}", username="DJ")
        state.calls.append(("read", tuple(state.ids)))
        return dict(
            partial=state.incomplete,
            collection=[
                dict(
                    urn=f"soundcloud:tracks:{key}",
                    title=f"<{key}>",
                    permalink_url=f"https://soundcloud.com/example/t{key}",
                )
                for key in state.ids
            ],
        )

    monkeypatch.setattr(
        unshare, "account_profile", lambda current: (7, "https://soundcloud.com/dj")
    )
    monkeypatch.setattr(unshare, "_request", request)
    monkeypatch.setattr(browser, "open_url", lambda url, choice: state.opened.append(url) or True)
    state.submit = lambda action: worker.submit(
        action, dict(generation=worker.generation, keys=["1"])
    )
    return worker, events, state


def answer(worker, review, **changes):
    values = dict(action="remove", accountId=review["accountId"], ids=["1"])
    worker.answer(review["id"], {**values, **changes})


def test_manual_one_use_desktop_token(desktop):
    worker, events, state = desktop
    worker.services.config.unshare = "never"
    state.submit("unshare")
    review = wait_event(events, "unshareReview")
    assert review["username"] == "DJ" and review["accountId"] == "7"
    assert review["items"] == [
        dict(
            id="1",
            title="<1>",
            artist="",
            origin="selected",
            url="https://soundcloud.com/example/t1",
        )
    ]
    assert state.ids == [1, 2]
    answer(worker, review)
    answer(worker, review)
    result = wait_event(events, "unshareResult")
    assert result["removed"] == ["1"] and not result["unknown"] and not result["remaining"]
    assert state.calls == [("read", (1, 2)), ("read", (1, 2)), ("delete", 1), ("read", (2,))]
    snapshot = wait_event(events, "operationProgress")
    while snapshot["state"] != "finished":
        snapshot = wait_event(events, "operationProgress")
    assert snapshot["stage"] == "unshare_remove" and snapshot["done"] == snapshot["total"] == 1


def test_review_rejects_mismatched_selection(desktop):
    worker, events, state = desktop
    for changes in (dict(ids=["2"]), dict(ids=[1]), dict(ids=["1", "1"]), dict(accountId="8"), dict(action="open"), dict(ids=[])):
        state.submit("unshare")
        answer(worker, wait_event(events, "unshareReview"), **changes)
        assert wait_event(events, "unshareResult")["reason"] == "selection", changes
        while wait_event(events, "busy")["value"]:
            pass
    assert state.ids == [1, 2] and not state.opened


@pytest.mark.parametrize("abort", ["dismiss", "cancel", "stale", "account", "token"])
def test_confirmation_can_expire(desktop, abort):
    worker, events, state = desktop
    state.submit("unshare")
    review = wait_event(events, "unshareReview")
    if abort == "dismiss":
        worker.answer(review["id"], None)
    if abort == "cancel":
        worker.submit("cancel", {"id": review["operation"]})
    if abort == "stale":
        worker.generation += 1
    if abort == "account":
        state.account += 1
    if abort == "token":
        worker.services.client.oauth_token = None
    if abort in ("dismiss", "cancel", "stale"):
        assert wait_event(events, "dismiss")["id"] == review["id"]
    answer(worker, review)
    while wait_event(events, "busy")["value"]:
        pass
    assert state.ids == [1, 2] and not state.opened


def test_browser_fallback_only_by_explicit_consent(desktop):
    worker, events, state = desktop
    worker.services.client.oauth_token = None
    for action, reason in (("remove", "selection"), ("open", "opened")):
        assert not state.opened
        state.submit("unshare")
        review = wait_event(events, "unshareReview")
        assert review["reason"] == "session" and review["accountId"] == ""
        assert not state.opened
        review["items"][0]["url"] = "https://evil.example"
        answer(worker, review, action=action)
        assert wait_event(events, "unshareResult")["reason"] == reason
        while wait_event(events, "busy")["value"]:
            pass
    assert state.opened == ["https://soundcloud.com/example/t1"]
    assert not state.calls


def test_cancelling_the_fallback_opens_no_further_page(desktop, monkeypatch):
    worker, events, state = desktop
    worker.services.client.oauth_token = None
    worker.submit("unshare", dict(generation=worker.generation, keys=["1", "2"]))
    review = wait_event(events, "unshareReview")

    def open_url(url, choice):
        state.opened.append(url)
        worker.submit("cancel", {"id": review["operation"]})  # reaches the worker before this page counts as open
        return True

    monkeypatch.setattr(browser, "open_url", open_url)
    answer(worker, review, action="open", ids=["1", "2"])
    result = wait_event(events, "unshareResult")
    assert (result["reason"], result["remaining"]) == ("cancelled", ["2"])
    assert state.opened == ["https://soundcloud.com/example/t1"]


@pytest.mark.parametrize("action,mode", [("download", "ask"), ("acquire", "always")])
def test_whole_batch_includes_retry_and_other_users_activity(desktop, action, mode):
    worker, events, state = desktop
    worker.services.config.unshare = mode
    client = worker.services.client
    original = client.download_track

    def download(*args, **kwargs):
        if 3 not in state.ids:
            state.ids.append(3)
            if action == "download":
                raise SoundCloudError("fixture")
        state.ids.append(4)
        return original(*args, **kwargs)

    client.download_track = download
    state.submit(action)
    question = wait_event(events, "question")
    assert state.calls == [("read", (1, 2))]
    worker.answer(question["id"], None if action == "acquire" else {"next": "retry"})
    review = wait_event(events, "unshareReview")
    assert state.calls == [("read", (1, 2)), ("read", (1, 2, 3, 4))]
    assert review["mode"] == mode and review["existingCount"] == 2
    assert [(i["id"], i["origin"]) for i in review["items"]] == [("3", "unknown"), ("4", "unknown")]
    answer(worker, review, ids=["4"])
    assert wait_event(events, "unshareResult")["removed"] == ["4"]
    assert state.ids == [1, 2, 3]


@pytest.mark.parametrize("setting", ["never", "cancelled", "incomplete", "changed"])
def test_no_review_after_interrupted_batch(desktop, setting):
    worker, events, state = desktop
    client = worker.services.client
    original = client.download_track
    if setting == "never":
        worker.services.config.unshare = "never"

    def download(*args, **kwargs):
        state.ids.append(3)
        if setting == "cancelled":
            raise Cancelled()
        if setting == "changed":
            worker.services.config.unshare = "never"
        if setting == "incomplete":
            state.incomplete = True
        return original(*args, **kwargs)

    client.download_track = download
    state.submit("download")
    while True:
        kind, payload = events.get(timeout=5)
        assert kind not in {"unshareReview", "question", "error"}
        if kind == "busy" and not payload["value"]:
            break
    assert state.ids == [1, 2, 3]
    assert len(state.calls) == {"never": 0, "incomplete": 2}.get(setting, 1)


def test_persist_only_valid_mode(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"unshare":"bogus"}')
    config = AppConfig(path)
    assert config.unshare == "ask"
    for mode in ("always", "never", "ask"):
        config.unshare = mode
        assert config.save()
        assert AppConfig(path).unshare == mode
    config.unshare = "bogus"
    assert not config.save()


def test_unexpected_error_does_not_log_or_retry(desktop, monkeypatch, caplog):
    worker, events, state = desktop

    def fail(*args):
        state.calls.append("attempt")
        raise RuntimeError("private-exception-detail")

    monkeypatch.setattr(unshare.Unshare, "remove", fail)
    state.submit("unshare")
    answer(worker, wait_event(events, "unshareReview"))
    result = wait_event(events, "unshareResult")
    assert result["reason"] == "unconfirmed" and result["unknown"] == ["1"]
    assert state.calls.count("attempt") == 1
    assert "private-exception-detail" not in str(result) + caplog.text


@pytest.mark.parametrize("conflict", [True, False])
def test_repeated_track_handoff(desktop, conflict):
    worker, events, state = desktop
    worker.services.client.oauth_token = None
    other = track_row(1, download=True)
    other.track.permalink_url = (
        "https://soundcloud.com/other/t1"
        if conflict
        else "https://soundcloud.com/example/t1?ignored=1"
    )
    worker.rows.append(other)
    state.submit("unshare")
    if conflict:
        assert wait_event(events, "unshareResult")["reason"] == "selection"
        assert not state.opened
    else:
        review = wait_event(events, "unshareReview")
        assert len(review["items"]) == 1
        answer(worker, review, action="open")
        assert wait_event(events, "unshareResult")["reason"] == "opened"
        assert state.opened == ["https://soundcloud.com/example/t1"]
    assert not state.calls


def test_download_no_credentials_no_prompt_or_network(desktop):
    worker, events, state = desktop
    worker.services.client.oauth_token = None
    state.submit("download")
    while True:
        kind, payload = events.get(timeout=5)
        assert kind not in {"unshareReview", "unshareResult", "question", "error"}
        if kind == "busy" and not payload["value"]:
            break
    assert not state.calls


# Review events fed in, answers recorded: the bridge alone (desk) or with Main.qml (window). No backend or network.
from test_gui_imports import desk  # noqa: E402,F401
from test_gui_store_review import calls, view, window  # noqa: E402,F401

BIG = str(2**53 + 1)  # one past JavaScript's exact integers: it must come back as the same string


def child(win, name, root=None):
    """A dialog row by objectName: the dialog lives in the overlay."""
    return qt.find(root or win.contentItem(), name)


def ok_button(win):
    return qml(win, "dialog.standardButton(Dialog.Ok)")


def recorded(window):
    win, bridge = window
    return win, bridge, bridge.backend.answers


def review(bridge, ident="r1", mode="ask", reason="", account="7", origin="unknown", **extra):
    items = [
        dict(id=BIG, title="<i>Halo</i> {0}", artist="Supra", url="https://soundcloud.com/supra/halo", origin=origin),
        dict(id="5", title="Orbit", artist="", url="https://soundcloud.com/supra/orbit", origin=origin),
    ]
    bridge.receive("unshareReview", dict(dict(id=ident, operation="op", mode=mode, accountId=account,
                                              username="DJ <b>{0}</b>", existingCount=3, reason=reason, items=items), **extra))


def shown(win, ident="r1"):
    assert qt.wait(lambda: qml(win, "dialog.opened") and qml(win, "dialog.ident") == ident)
    settle(win)


def confirm_step(win, count):
    """The second step lists exactly the ticked reposts; OK there is accepted once the step has settled."""
    title = "Undo 1 repost on SoundCloud?" if count == 1 else f"Undo {count} reposts on SoundCloud?"
    assert qt.wait(lambda: qml(win, "dialog.opened") and qml(win, "dialog.title") == title)
    settle(win)
    ok = ok_button(win)
    assert ok.property("danger") and ok.property("enabled") and qml(win, "dialog.cancelText") == "Back"
    return ok


def test_new_reposts_start_unticked_and_only_the_confirmed_ticks_are_sent(window):
    win, bridge, answers = recorded(window)
    review(bridge, mode="always")
    shown(win)
    body = qml(win, "dialog.body")
    # Names are shown as given, never as markup or a template, with the account's ID beside its name.
    assert "Signed in to SoundCloud as DJ <b>{0}</b> (account ID 7)." in body
    assert "3 reposts from before the downloads are not listed" in body and "None is confirmed, so each waits for you." in body
    big = child(win, f"check-ids-{BIG}")
    assert big.property("text") == "Supra – <i>Halo</i> {0}" and qml(big, "contentItem.children[0].textFormat === Text.PlainText")
    assert not big.property("checked") and not child(win, "check-ids-5").property("checked")
    ok = ok_button(win)
    assert ok.property("text") == "Continue with 0 reposts" and not ok.property("enabled") and not ok.property("danger")
    qt.click(win, ok)  # disabled: nothing is sent
    assert not answers and qml(win, "dialog.visible")
    qt.click(win, big)
    assert qt.wait(lambda: ok.property("enabled")) and ok.property("text") == "Continue with 1 repost"
    qt.click(win, ok)
    ok = confirm_step(win, 1)
    assert qml(win, "dialog.ident") == "r1" and "(account ID 7)" in qml(win, "dialog.body")
    assert [o[0] for o in qml(win, "dialog.fields")[0]["options"]] == [BIG]
    qt.click(win, ok)  # at once: the stray second click of the first step only shows the confirmation again
    ok = confirm_step(win, 1)
    assert not answers
    time.sleep(0.6)
    qt.click(win, ok)
    assert qt.wait(lambda: answers) and answers == [("r1", dict(accountId="7", ids=[BIG], action="remove"))]
    assert qt.wait(lambda: not qml(win, "dialog.visible"))
    bridge.answer("r1", {"ids": {BIG: True, "5": True}}, True)  # a late click finds no review to widen
    assert all(values is None or values.get("action") is None for _, values in answers[1:])


def test_manual_review_ticks_the_selection_back_keeps_ticks_and_closing_sends_nothing(window):
    win, bridge, answers = recorded(window)
    review(bridge, mode="manual", origin="selected")
    shown(win)
    ok = ok_button(win)
    assert ok.property("text") == "Continue with 2 reposts" and ok.property("enabled")
    assert "from before the downloads" not in qml(win, "dialog.body")
    qt.click(win, child(win, "check-ids-5"))
    assert qt.wait(lambda: ok.property("text") == "Continue with 1 repost")
    qt.click(win, ok)
    confirm_step(win, 1)
    qml(win, "dialog.reject()")  # Back
    shown(win)
    assert ok_button(win).property("text") == "Continue with 1 repost" and child(win, f"check-ids-{BIG}").property("checked")
    assert not child(win, "check-ids-5").property("checked") and not answers
    qml(win, "dialog.reject()")  # Keep reposts
    assert qt.wait(lambda: answers) and answers == [("r1", None)]


def test_same_names_are_told_apart_by_their_own_link_everywhere(window):
    """Two tracks with one artist and title, long unbroken text and markup: the link names the track that goes."""
    from PySide6.QtCore import QObject, Slot
    from PySide6.QtGui import QDesktopServices
    win, bridge, answers = recorded(window)

    class Catch(QObject):
        opened = []

        @Slot("QUrl")
        def open(self, url):
            self.opened.append(url)
    catcher = Catch()
    for scheme in ("https", "http"):
        QDesktopServices.setUrlHandler(scheme, catcher, "open")
    try:
        win.setWidth(760)
        win.setHeight(520)
        title = ("<b>Halo</b> {0} " + "x" * 300)[:256]
        user = "u" * 120
        items = [dict(id="11", title=title, artist="Supra", url=f"https://soundcloud.com/{user}/halo", origin="unknown"),
                 dict(id="12", title=title, artist="Supra", url=f"https://soundcloud.com/{user}/halo-1", origin="unknown")]
        bridge.receive("unshareReview", dict(id="r1", operation="op", mode="ask", accountId="7", username="n" * 200,
                                             existingCount=0, reason="", items=items))
        shown(win)
        assert qml(win, "dialog.x >= 0 && dialog.y >= 0 && dialog.x + dialog.width <= root.width && dialog.y + dialog.height <= root.height")
        first, second = child(win, "check-ids-11"), child(win, "check-ids-12")
        links = [child(win, "link", row) for row in (first, second)]
        assert [link.property("text") for link in links] == [items[0]["url"], items[1]["url"]]
        for row, link in zip((first, second), links):
            # The whole link is on show inside its row and the list, wrapped, never elided.
            assert not link.property("truncated") and link.property("lineCount") >= 2
            assert link.mapToItem(row, 0, 0).x() + link.property("contentWidth") <= row.width() + 1
            assert row.width() <= child(win, "list-ids").width() + 1
        assert qml(second, "Accessible.name") == f"Supra – {title}, {items[1]['url']}"
        qt.click(win, links[1])  # the link is text: a click ticks its row and opens nothing
        assert qt.wait(lambda: second.property("checked")) and not first.property("checked") and not catcher.opened
        qt.click(win, ok_button(win))
        confirm_step(win, 1)
        confirmed = qml(win, "dialog.fields")[0]["options"]
        assert confirmed == [["12", f"Supra – {title}", items[1]["url"]]]
        assert child(win, "link", child(win, "check-confirm-12")).property("text") == items[1]["url"]
        assert child(win, "check-confirm-11") is None
        time.sleep(0.6)
        qt.click(win, ok_button(win))
        assert qt.wait(lambda: answers) and answers == [("r1", dict(accountId="7", ids=["12"], action="remove"))]
        assert not catcher.opened and not calls(bridge, "open")
    finally:
        for scheme in ("https", "http"):
            QDesktopServices.unsetUrlHandler(scheme)


def test_a_review_whose_rows_cannot_be_told_apart_is_refused(desk):
    bridge = desk.bridge
    items = [dict(id="11", title="Halo", artist="Supra", url="https://soundcloud.com/supra/halo", origin="selected"),
             dict(id="12", title="Halo", artist="Supra", url="https://soundcloud.com/supra/halo-1", origin="selected")]
    flaws = [dict(url=items[0]["url"]), dict(url=""), dict(id="11"), dict(url="https://evil.example/supra/halo")]
    for flaw in flaws:
        review(bridge, mode="manual", items=[items[0], {**items[1], **flaw}])
        assert bridge.backend.answers == [("r1", None)] and not desk.questions, flaw
        text, level = desk.notices.pop()
        assert level == "error" and "own SoundCloud link" in text
        bridge.backend.answers.clear()


def test_a_review_the_worker_withdraws_or_a_sign_out_closes_without_removal(window):
    win, bridge, answers = recorded(window)
    for ident, kind, values in [("r1", "dismiss", {"id": "r1"}), ("r2", "account", dict(signedIn=False, name="", browser=""))]:
        review(bridge, ident, origin="selected")
        shown(win, ident)
        bridge.receive(kind, values)
        assert qt.wait(lambda: not qml(win, "dialog.visible"))
        bridge.answer(ident, {"ids": {BIG: True}}, True)  # a stale accept, which the worker does not know
        settle(win)
        assert not qml(win, "dialog.visible")
    assert ("r2", None) in answers
    assert not [values for _, values in answers if values and values.get("action")]


def test_browser_fallback_opens_only_on_request_and_never_reads_as_removal(window):
    win, bridge, answers = recorded(window)
    review(bridge, reason="session", account="", origin="browser")
    shown(win)
    assert qml(win, "dialog.title") == "Open tracks on SoundCloud?"
    assert "undoes none" in qml(win, "dialog.body") and "Undo" not in qml(win, "dialog.body")
    ok = ok_button(win)
    assert ok.property("text") == "Open 2 tracks" and not ok.property("danger")
    assert child(win, "link", child(win, f"check-ids-{BIG}")).property("text") == "https://soundcloud.com/supra/halo"
    bridge.receive("account", dict(signedIn=False, name="", browser=""))  # the fallback is for signed-out use
    assert not answers and qml(win, "dialog.visible")
    qt.click(win, ok)
    assert qt.wait(lambda: answers) and answers == [("r1", dict(accountId="", ids=[BIG, "5"], action="open"))]
    bridge.receive("unshareResult", dict(operation="op", mode="manual", reason="opened", items=[], removed=[], unknown=[], remaining=[]))
    assert "did not change or check them" in bridge.message and "confirms" not in bridge.message


def test_a_long_fallback_starts_with_nothing_ticked(desk):
    for count in (5, 6):
        review(desk.bridge, reason="unavailable", account="", items=many(count, "browser"))
        assert len(desk.questions[-1]["fields"][0]["ticked"]) == (5 if count == 5 else 0)


def test_a_gate_question_already_waiting_comes_first(window):
    win, bridge, answers = recorded(window)
    bridge.receive("question", dict(id="gate", title="Gate", body="", fields=[], ok="OK", cancel="Cancel", error=""))
    shown(win, "gate")
    review(bridge, origin="selected")
    settle(win)
    assert qml(win, "dialog.ident") == "gate"
    qml(win, "dialog.accept()")
    shown(win, "r1")
    assert answers[0][0] == "gate"


def test_results_say_what_soundcloud_confirmed_and_name_the_rest(window):
    win, bridge, answers = recorded(window)
    items = [dict(id=BIG, title="Halo", artist="Supra", url="https://soundcloud.com/supra/halo", origin="unknown"),
             dict(id="5", title="Halo", artist="Supra", url="https://soundcloud.com/supra/halo-1", origin="unknown")]
    def result(reason, removed=(), unknown=(), remaining=()):
        bridge.receive("unshareResult", dict(operation="op", mode="ask", reason=reason, items=items,
                                             removed=list(removed), unknown=list(unknown), remaining=list(remaining)))
    result("", removed=[BIG])
    assert bridge.message == "SoundCloud confirms 1 repost undone." and bridge.level == "info"
    result("incomplete")
    assert bridge.message == "SoundCloud returned an incomplete list of your reposts." and bridge.level == "error"
    result("unconfirmed", unknown=[BIG], remaining=["5"])
    shown(win, qml(win, "dialog.ident"))
    fields = {f["name"]: [o[1:] for o in f["options"]] for f in qml(win, "dialog.fields")}
    # The uncertain track and the untouched one share a name: each is named with its own link.
    assert fields == {"unknown": [["Supra – Halo", "https://soundcloud.com/supra/halo"]],
                      "remaining": [["Supra – Halo", "https://soundcloud.com/supra/halo-1"]]} and qml(win, "dialog.info")
    assert child(win, "link", child(win, f"check-unknown-{BIG}")).property("text") == "https://soundcloud.com/supra/halo"
    assert not child(win, "check-remaining-5").property("indicator").property("visible")
    assert "did not try again" in qml(win, "dialog.body")


def test_menu_entry_applies_to_soundcloud_tracks_only(window):
    win, bridge, answers = recorded(window)
    view(bridge, [dict(row("a", "Halo"), url="https://soundcloud.com/supra/halo"), dict(row("b", "Orbit"), url="https://example.com/b")])
    entry = 'Array.from({length: contextMenu.count}, (_, i) => contextMenu.itemAt(i)).find(i => i.objectName === "unshare")'
    bridge.table.select(1)
    assert not qml(win, entry + ".enabled") and qml(win, entry + ".reason") == "select SoundCloud tracks only"
    bridge.table.select(0)
    bridge.receive("busy", {"value": True, "text": ""})
    assert not qml(win, entry + ".enabled") and qml(win, entry + ".reason") == "wait for the current task"
    bridge.receive("busy", {"value": False, "text": ""})
    assert qml(win, entry + ".enabled") and qml(win, entry + ".text") == "Undo reposts…"
    qml(win, entry + ".action.trigger()")
    assert [c["keys"] for c in calls(bridge, "unshare")] == [["a"]]


def test_polish_review_reads_in_polish(window):
    win, bridge, answers = recorded(window)
    bridge.language("pl")
    settle(win)  # the window's own LanguageChange renames standard buttons; it lands on the next turns of the loop
    qt.wait(lambda: False, 200)
    review(bridge, origin="selected")
    shown(win)
    assert qml(win, "dialog.title") == "Cofnąć reposty na SoundCloudzie?"
    assert ok_button(win).property("text") == "Dalej z 2 repostami"


def many(count, origin):
    return [dict(id=str(10**12 + i), title="Halo", artist="Supra", url=f"https://soundcloud.com/supra/halo-{i}", origin=origin)
            for i in range(count)]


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


def test_a_long_review_builds_only_the_rows_in_view_and_keeps_one_tab_stop(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win, bridge, answers = recorded(window)
    count = 3000
    bridge.receive("unshareReview", dict(id="r1", operation="op", mode="manual", accountId="7", username="dj", existingCount=0,
                                         reason="", items=many(count, "selected")))
    shown(win)
    assert len(rows_in_view(win)) < 60 and qml(win, "dialog.y >= 0 && dialog.y + dialog.height <= root.height")
    assert qml(win, "dialog.pickedCount") == count and ok_button(win).property("text") == f"Continue with {count} reposts"
    # One Tab reaches the list, Space unticks the current row there (playback keeps its Space elsewhere), one more Tab leaves it.
    qml(win, "dialog.forceActiveFocus()")
    for tabs in range(1, 4):
        QTest.keyClick(win, Qt.Key_Tab)
        if in_list(win):
            break
    assert in_list(win) and tabs <= 2
    QTest.keyClick(win, Qt.Key_End)
    QTest.keyClick(win, Qt.Key_Space)
    last = str(10**12 + count - 1)
    assert qt.wait(lambda: ok_button(win).property("text") == f"Continue with {count - 1} reposts")
    assert qml(win, f'dialog.values.ids["{last}"]') is None and child(win, f"check-ids-{last}").property("checked") is False
    # End places the list from estimated row heights and its next layout pass, run before a frame, puts it at the real
    # end. So the scroll is read once a frame is drawn, and it shows the last row whole.
    settle(win)
    view = child(win, "list-ids")
    y = view.property("contentY")
    assert y + view.height() == view.property("originY") + view.property("contentHeight")

    def kept():
        current = view.property("currentItem")
        top = view.property("contentY")
        return (top, view.property("currentIndex"), qml(win, "dialog.pickedCount"), in_list(win),
                top <= current.y() and current.y() + current.height() <= top + view.height())
    assert kept() == (y, count - 1, count - 1, True, True)
    # Worker, player and extension updates while the review waits leave the ticks, the keyboard and the scroll where they are.
    for kind, values in [("audio", dict(key="", playing=False)), ("account", dict(signedIn=True, name="dj", browser="Chromium")),
                         ("busy", dict(value=True, text="unshare")),
                         ("operationProgress", dict(id="op", name="unshare", stage="unshare_review", done=0, total=0, unit="",
                                                    state="running", cancelled=False, cancellable=True, busy=True, label=""))]:
        bridge.receive(kind, values)
        settle(win)
        assert kept() == (y, count - 1, count - 1, True, True), kind
    QTest.keyClick(win, Qt.Key_Tab)
    assert not in_list(win) and win.activeFocusItem().inherits("QQuickAbstractButton")
    qt.click(win, ok_button(win))
    ok = confirm_step(win, count - 1)
    assert len(qml(win, "dialog.fields")[0]["options"]) == count - 1 and len(rows_in_view(win)) < 60
    time.sleep(0.6)
    qt.click(win, ok)
    assert qt.wait(lambda: answers)
    ident, values = answers[0]
    assert ident == "r1" and values["action"] == "remove" and len(values["ids"]) == count - 1 and last not in values["ids"]


def key(win, k, release=False, repeat=False):
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    kind = QEvent.KeyRelease if release else QEvent.KeyPress
    QCoreApplication.sendEvent(win, QKeyEvent(kind, k, Qt.NoModifier, {Qt.Key_Return: "\r", Qt.Key_Space: " "}.get(k, ""), repeat))


def hold(win, k, seconds=0.8, interval=0.04, misread=True):
    """A key held as X11 reports it: after the delay, repeats in release and press pairs marked as repeats. Qt reads a
    pair from the queue to tell, so a busy window can take one for a real release and a real press."""
    key(win, k)
    qt.wait(lambda: False, 650)
    if misread:
        key(win, k, release=True)
        key(win, k)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        key(win, k, release=True, repeat=True)
        key(win, k, repeat=True)
        qt.wait(lambda: False, interval * 1000)
    key(win, k, release=True)
    qt.wait(lambda: False, 300)


def activate(win, how):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    if how == "click":
        qt.click(win, ok_button(win))
    else:
        QTest.keyClick(win, Qt.Key_Return if how == "Return" else Qt.Key_Space)


def keyboard_on(win, where):
    (child(win, "list-ids") if where == "list" else ok_button(win)).forceActiveFocus()
    assert in_list(win) if where == "list" else win.activeFocusItem() == ok_button(win)


def test_the_repeats_of_a_held_key_press_nothing_in_a_dialog(window):
    from PySide6.QtCore import Qt
    win, bridge, answers = recorded(window)

    def ask(ident):
        bridge.receive("question", dict(id=ident, title="Gate", body="", fields=[], ok="OK", cancel="Cancel", error=""))
        shown(win, ident)
        settle(win)

    # Return held since before the dialog opened reaches it as repeats only.
    ask("held")
    qml(win, "dialogScroll.forceActiveFocus()")
    key(win, Qt.Key_Return, repeat=True)
    settle(win)
    assert not answers and qml(win, "dialog.visible")
    key(win, Qt.Key_Return)
    assert qt.wait(lambda: [ident for ident, _ in answers] == ["held"])
    # A held Space repeats as release and press pairs: one of them alone must not click.
    ask("button")
    keyboard_on(win, "OK")
    key(win, Qt.Key_Space)
    key(win, Qt.Key_Space, release=True, repeat=True)
    settle(win)
    assert len(answers) == 1 and qml(win, "dialog.visible")
    key(win, Qt.Key_Space, repeat=True)
    key(win, Qt.Key_Space, release=True)
    assert qt.wait(lambda: [ident for ident, _ in answers] == ["held", "button"])
    review(bridge, mode="manual", origin="selected")
    shown(win)
    keyboard_on(win, "list")
    ticked = qml(win, "dialog.pickedCount")
    key(win, Qt.Key_Space)
    key(win, Qt.Key_Space, release=True, repeat=True)
    assert qml(win, "dialog.pickedCount") == ticked
    key(win, Qt.Key_Space, repeat=True)
    key(win, Qt.Key_Space, release=True)
    assert abs(qml(win, "dialog.pickedCount") - ticked) == 1


@pytest.mark.parametrize(("where", "interval"), [("list", 0.04), ("Continue", 0.04), ("Continue", 0.6)])
def test_one_held_key_never_also_confirms_the_removal(window, where, interval):
    from PySide6.QtCore import Qt
    win, bridge, answers = recorded(window)
    review(bridge, mode="manual", origin="selected")
    shown(win)
    keyboard_on(win, where)
    if where == "list":
        # A held Space ticks the current row once and stays on the list. A misread pair is two real presses to the
        # row, so it is held with the repeats alone.
        hold(win, Qt.Key_Space, misread=False)
        assert not answers and qml(win, "dialog.title") == "Undo reposts on SoundCloud?" and qml(win, "dialog.pickedCount") == 1
        activate(win, "Space")
        assert qml(win, "dialog.pickedCount") == 2
    held = "Return" if where == "list" else "Space"
    hold(win, Qt.Key_Return if where == "list" else Qt.Key_Space, seconds=1.5 if interval > 0.5 else 0.8, interval=interval)
    assert not answers
    confirm_step(win, 2)
    qt.wait(lambda: False, 600)
    activate(win, held)  # a new press, released and pressed again on purpose, confirms once
    assert qt.wait(lambda: answers)
    qt.wait(lambda: False, 200)
    assert answers == [("r1", dict(accountId="7", ids=[BIG, "5"], action="remove"))] and not qml(win, "dialog.visible")


def test_a_second_click_or_key_queued_while_a_slow_confirmation_is_built_is_refused(window):
    win, bridge, answers = recorded(window)

    def slow(question):  # a long list or a busy machine: the window draws the step this much later
        if question.get("danger") and question["id"] not in delayed:
            delayed.add(question["id"])
            time.sleep(0.6)
    delayed = set()
    bridge.question.connect(slow)
    for ident, how in (("r1", "click"), ("r2", "Return")):
        review(bridge, ident, mode="manual", origin="selected")
        shown(win, ident)
        keyboard_on(win, "list")
        activate(win, how)
        assert qt.wait(lambda: qml(win, "dialog.opened") and qml(win, "dialog.danger"))
        activate(win, how)  # the double click's or double press's second half, delivered as the step shows
        confirm_step(win, 2)
        assert not answers
        qt.wait(lambda: False, 600)
        activate(win, how)
        assert qt.wait(lambda: answers) and answers == [(ident, dict(accountId="7", ids=[BIG, "5"], action="remove"))]
        answers.clear()


def test_return_with_nothing_ticked_keeps_the_review_open(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win, bridge, answers = recorded(window)
    review(bridge)  # new reposts: none ticked, so Continue is disabled
    shown(win)
    keyboard_on(win, "list")
    QTest.keyClick(win, Qt.Key_Return)
    qt.wait(lambda: False, 300)
    assert not answers and qml(win, "dialog.opened") and qml(win, "dialog.ident") == "r1"
    assert not ok_button(win).property("enabled") and qml(win, "dialog.title") == "Undo reposts on SoundCloud?"


def test_return_in_a_text_field_answers_once(window):
    """The field's own Return and the dialog's Return key are one press, so the form is answered once."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from dj_digger.gui.backend import field
    win, bridge, answers = recorded(window)
    for keys in ([], [Qt.Key_Tab]):
        answers.clear()
        bridge.receive("question", dict(id="form", title="Two fields", body="", error="", info=False, ok="Save", cancel="",
                                        fields=[field("first", "First", "alpha"), field("second", "Second", "beta")]))
        shown(win, "form")
        for k in keys:
            QTest.keyClick(win, k)
        assert win.activeFocusItem().inherits("QQuickTextInput")
        QTest.keyClick(win, Qt.Key_Return)
        assert qt.wait(lambda: not qml(win, "dialog.opened"))
        qt.wait(lambda: False, 200)
        assert answers == [("form", {"first": "alpha", "second": "beta"})]


# End to end: the real Backend, Bridge and Main.qml, with the repost transport faked as above.
from test_gui_preferences import ui  # noqa: E402,F401


def test_window_double_click_removes_one_exact_big_id_once(ui, monkeypatch, tmp_path):
    worker, key = ui.bridge.backend, 2**53 + 1
    client = Client()
    client.oauth_token = "fixture"
    setup(worker, tmp_path, [track_row(key, download=True)], client, Cart())
    ids, calls = [key, 2], []

    def request(method, url, token):
        if method == "DELETE":
            calls.append(("delete", url.split(":")[-1]))
            ids.remove(int(url.split(":")[-1]))
            return
        if url.endswith("/me"):
            return dict(urn="soundcloud:users:7", username="DJ")
        calls.append(("read",))
        return dict(collection=[dict(urn=f"soundcloud:tracks:{i}", title=f"Track {i}",
                                     permalink_url=f"https://soundcloud.com/example/t{i}") for i in ids])

    monkeypatch.setattr(unshare, "account_profile", lambda current: (7, "https://soundcloud.com/dj"))
    monkeypatch.setattr(unshare, "_request", request)
    worker.submit("unshare", dict(generation=worker.generation, keys=[str(key)]))
    assert ui.wait(lambda: ui.qml("dialog.opened") and ui.qml("dialog.title") == "Undo reposts on SoundCloud?")
    ui.settle()
    assert ui.qml("dialog.fields[0].options[0][0]") == str(key) and ui.qml("Object.keys(dialog.values.ids).join()") == str(key)
    assert not [c for c in calls if c[0] == "delete"], "nothing is removed before OK"
    ok = ui.qml("dialog.standardButton(Dialog.Ok)")
    assert ok.property("text") == "Continue with 1 repost"
    qt.click(ui.window, ok)
    qt.click(ui.window, ok)  # the second click of a double click lands on the confirmation, which only shows again
    ok = confirm_step(ui.window, 1)
    assert ui.qml("dialog.fields[0].options[0][2]") == f"https://soundcloud.com/example/t{key}"
    ui.wait(lambda: False, 300)
    assert not [c for c in calls if c[0] == "delete"], "nothing is removed before the confirmation"
    ui.wait(lambda: False, 400)
    qt.click(ui.window, ok)
    qt.click(ui.window, ok)
    assert ui.wait(lambda: ui.bridge.message == "SoundCloud confirms 1 repost undone.")
    assert [c for c in calls if c[0] == "delete"] == [("delete", str(key))] and ids == [2]
