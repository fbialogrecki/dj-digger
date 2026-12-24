"""Undo reposts in the desktop: the real worker and window, with the SoundCloud transport faked."""

# ruff: noqa: F811
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from qt import menu_entry, qml, row, settle, wait_event
from test_gui_acquire import Cart, Client, setup, track_row
from test_gui_store_review import calls, view, window  # noqa: F401

from dj_digger.services import unshare

BIG = 2**53 + 1  # one past JavaScript's exact integers


@pytest.fixture
def desktop(backend, monkeypatch, tmp_path):
    worker, events = backend
    client = Client()
    client.oauth_token = "fixture"
    setup(worker, tmp_path, [track_row(i, download=True) for i in [1, 2, BIG]], client, Cart())
    state = SimpleNamespace(ids=[1, 2, BIG, 77], calls=[], after_delete=lambda key: None)

    def request(method, url, token):
        assert threading.current_thread() is not worker.thread and token == "fixture"
        if method == "DELETE":
            key = int(url.split(":")[-1])
            state.calls.append(key)
            state.ids.remove(key)
            return state.after_delete(key)
        if url.endswith("/me"):
            return dict(urn="soundcloud:users:7", username="DJ")
        state.calls.append("read")
        return dict(collection=[dict(urn=f"soundcloud:tracks:{key}", title=f"<{key}>",
                                     permalink_url=f"https://soundcloud.com/example/t{key}") for key in state.ids])

    monkeypatch.setattr(unshare, "account_profile", lambda current: (7, "https://soundcloud.com/dj"))
    monkeypatch.setattr(unshare, "_request", request)
    state.submit = lambda *keys, action="unshare": worker.submit(
        action, dict(generation=worker.generation, keys=[str(key) for key in keys]))
    return worker, events, state


def finished(events):
    """Every event until the job ends."""
    seen = []
    while not seen or seen[-1][0] != "busy" or seen[-1][1]["value"]:
        seen.append(events.get(timeout=5))
    return seen


def ids(reposts):
    return [r["id"] for r in reposts]


def test_the_command_acts_at_once_on_the_selection_alone(desktop):
    worker, events, state = desktop
    state.submit(1, BIG)
    seen = finished(events)
    result = next(values for kind, values in seen if kind == "unshareResult")
    assert ids(result["removed"]) == [1, BIG] and result["confirmed"] and not result["reason"]
    assert state.calls == ["read", 1, BIG, "read"] and state.ids == [2, 77]
    assert "question" not in [kind for kind, _ in seen]


def test_cancel_stops_the_next_removal_and_still_reports(desktop):
    worker, events, state = desktop
    state.after_delete = lambda key: worker.services.operations.cancel(worker.services.operations.visible)
    state.submit(1, 2)
    result = wait_event(events, "unshareResult")
    assert (ids(result["removed"]), ids(result["remaining"]), result["reason"]) == ([1], [2], "cancelled")
    assert state.calls == ["read", 1, "read"]


def test_opening_another_list_does_not_stop_the_run(desktop):
    worker, events, state = desktop
    state.after_delete = lambda key: setattr(worker, "generation", worker.generation + 1)
    state.submit(1, 2)
    assert ids(wait_event(events, "unshareResult")["removed"]) == [1, 2]
    worker.submit("unshare", dict(generation=0, keys=["1"]))  # a click from a view that is gone does nothing
    worker.submit("unshare", dict(generation=worker.generation, keys=[]))
    assert state.calls == ["read", 1, 2, "read"]


def test_a_download_never_reads_or_touches_reposts(desktop):
    worker, events, state = desktop
    state.submit(1, action="acquire")
    kinds = [kind for kind, _ in finished(events)]
    assert "unshareResult" not in kinds and not state.calls


def repost(key, title="Halo", artist="Supra"):
    return dict(id=key, title=title, artist=artist, url=f"https://soundcloud.com/supra/t{key}")


def result(bridge, removed=0, unknown=0, remaining=0, reason="", confirmed=True):
    keys = iter(range(1, 100))
    parts = [[repost(next(keys)) for _ in range(count)] for count in (removed, unknown, remaining)]
    bridge.receive("unshareResult", dict(zip(("removed", "unknown", "remaining"), parts), reason=reason, confirmed=confirmed))
    return bridge.message, bridge.level


def test_the_notice_says_what_happened(window):
    win, bridge = window
    assert result(bridge, 12) == ("12 reposts undone", "info")
    assert result(bridge, 1) == ("1 repost undone", "info")
    assert result(bridge, 12, remaining=38, reason="cancelled") == ("Stopped. 12 of 50 reposts undone", "info")
    assert result(bridge, 3, reason="unavailable") == ("3 reposts undone", "info")  # the last reply was lost, the list is clear
    assert result(bridge, unknown=12, confirmed=False) == ("Sent 12, could not confirm", "error")
    assert result(bridge, unknown=5, remaining=2, reason="account", confirmed=False) == (
        "The SoundCloud sign-in changed, so DJ Digger stopped. Sent 5, could not confirm", "error")
    assert result(bridge, 1, 1) == ("1 of 2 reposts undone", "error")
    assert result(bridge) == ("None of these tracks is reposted on your SoundCloud account.", "info")
    assert result(bridge, reason="skipped")[0].startswith("These tracks are private or their address")
    assert result(bridge, reason="session") == ("Sign in to SoundCloud to check your reposts.", "error")
    assert result(bridge, reason="cancelled") == ("Stopped.", "info")


def test_messages_list_every_track_with_its_link(window):
    win, bridge = window
    bridge.receive("unshareResult", dict(removed=[repost(1, "<b>{0}</b>")], unknown=[repost(2, artist="")],
                                         remaining=[repost(3)], reason="cancelled", confirmed=True))
    settle(win)
    summary, details = qml(win, "root.messages.slice(0, 2)").toVariant()
    assert summary.endswith("Stopped. 1 of 3 reposts undone")
    assert details.split("   ", 1)[1].split("\n") == [
        "Undone and confirmed by SoundCloud (1)", "Supra – <b>{0}</b>  https://soundcloud.com/supra/t1",
        "Not confirmed, so check these on SoundCloud (1)", "Halo  https://soundcloud.com/supra/t2",
        "Not changed (1)", "Supra – Halo  https://soundcloud.com/supra/t3"]


def test_the_menu_entry_counts_the_selection_and_takes_soundcloud_tracks_only(window):
    win, bridge = window
    view(bridge, [dict(row(key, key), url=url) for key, url in (
        ("a", "https://soundcloud.com/supra/halo"), ("b", "https://soundcloud.com/supra/orbit"), ("c", "https://example.com/c"))])
    entry = menu_entry("unshare")
    bridge.table.selectAll()
    assert not qml(win, entry + ".enabled") and qml(win, entry + ".reason") == "select SoundCloud tracks only"
    bridge.table.select(0)
    bridge.table.select(1, extend=True)
    assert qml(win, entry + ".enabled") and qml(win, entry + ".text") == "Undo reposts (2)"
    bridge.receive("busy", {"value": True, "text": ""})
    assert not qml(win, entry + ".enabled") and qml(win, entry + ".reason") == "wait for the current task"
    bridge.receive("busy", {"value": False, "text": ""})
    qml(win, entry + ".action.trigger()")
    assert [c["keys"] for c in calls(bridge, "unshare")] == [["a", "b"]]
    assert not qml(win, "dialog.visible")


def test_polish_words(window):
    win, bridge = window
    bridge.language("pl")
    assert [result(bridge, n)[0] for n in (1, 2, 12)] == ["Cofnięto 1 repost", "Cofnięto 2 reposty", "Cofnięto 12 repostów"]
    assert result(bridge, unknown=12, confirmed=False)[0] == "Wysłano 12, nie udało się potwierdzić"
