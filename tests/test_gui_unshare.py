"""Desktop repost job with real service boundaries and offline transports."""

# ruff: noqa: F811
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from test_gui import app, backend, wait_event  # noqa: E402,F401
from test_gui_acquire import Cart, Client, setup, track_row  # noqa: E402

from dj_digger import browser  # noqa: E402
from dj_digger.config import AppConfig  # noqa: E402
from dj_digger.models import Cancelled  # noqa: E402
from dj_digger.services import unshare  # noqa: E402
from dj_digger.soundcloud import SoundCloudError  # noqa: E402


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


@pytest.mark.parametrize(
    "changes",
    [
        dict(ids=["2"]),
        dict(ids=[1]),
        dict(ids=["1", "1"]),
        dict(accountId="8"),
        dict(action="open"),
        dict(ids=[]),
    ],
)
def test_review_rejects_mismatched_selection(desktop, changes):
    worker, events, state = desktop
    state.submit("unshare")
    review = wait_event(events, "unshareReview")
    answer(worker, review, **changes)
    assert wait_event(events, "unshareResult")["reason"] == "selection"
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


@pytest.mark.parametrize("action", ["open", "remove"])
def test_browser_fallback_only_by_explicit_consent(desktop, action):
    worker, events, state = desktop
    worker.services.client.oauth_token = None
    state.submit("unshare")
    review = wait_event(events, "unshareReview")
    assert review["reason"] == "session" and review["accountId"] == ""
    assert not state.calls and not state.opened
    review["items"][0]["url"] = "https://evil.example"
    answer(worker, review, action=action)
    result = wait_event(events, "unshareResult")
    assert result["reason"] == ("opened" if action == "open" else "selection")
    assert state.opened == (["https://soundcloud.com/example/t1"] if action == "open" else [])
    assert not state.calls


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
