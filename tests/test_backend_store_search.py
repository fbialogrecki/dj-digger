"""Desktop discovery through the production worker, repository and a fake extension."""

import asyncio
import threading
from dataclasses import replace

import pytest

pytest.importorskip("PySide6")

from qt import run_in, wait_event

from dj_digger.automation_errors import AutomationError
from dj_digger.config import AppConfig
from dj_digger.crate_models import CrateRecord
from dj_digger.models import Track
from dj_digger.services import store_search as service
from tests.test_backend_imports import ID, dispatch
from tests.test_store_search import BANDCAMP, BC, BEATPORT, BP, Tab, browser  # noqa: F401


def test_preference_fails_closed(tmp_path):
    path = tmp_path / "prefs"
    config = AppConfig(path)
    assert config.store_search == "ask"
    for mode in ("always", "never"):
        config.store_search = mode
        assert config.save() and AppConfig(path).store_search == mode
    config.store_search = "all"
    assert not config.save()
    path.write_text('{"store_search":true}')
    assert AppConfig(path).store_search == "ask"


def add_csv(worker, tmp_path):
    path = tmp_path / "tracks.csv"
    path.write_text(f"ID,Title,Artist\n{ID},Orbit (Original Mix),Supra\n"
                    f"{ID},Orbit (Original Mix),Supra\n")
    dispatch(worker, "import_csv", path=str(path), provider="spotify")
    return dict(generation=worker.generation, source=worker.record.source)


def test_offer_overlay_open_and_single_use(backend, browser, tmp_path, monkeypatch):  # noqa: F811
    worker, events = backend
    scope = add_csv(worker, tmp_path)
    assert wait_event(events, "view")["rows"][0]["storeSearch"]
    offer = wait_event(events, "storeOffer")
    assert offer["count"] == 1 and not browser.visits
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    dispatch(worker, "store_search", **offer)
    rows = wait_event(events, "rows")["rows"]
    assert len(rows) == 2 and all(r["storeSaved"] for r in rows)
    event = wait_event(events, "storeResults")
    assert event["code"] == "ok" and len(event["results"]) == 2
    assert BP not in str(event) and BC not in str(event)
    assert all({r.link_url for r in row.records} == {BP, BC} for row in worker.rows)
    dispatch(worker, "store_search", **offer)
    assert wait_event(events, "storeResults")["code"] == "stale"
    first = event["results"][0]
    dispatch(worker, "store_decide", **scope, token=first["token"], choice=0, url="https://evil.invalid/")
    assert wait_event(events, "storeDecision")["status"] == "manual"
    dispatch(worker, "store_decide", **scope, token=first["token"], choice="forget")
    assert wait_event(events, "storeResults")["code"] == "stale"
    dispatch(worker, "load", source=scope["source"])
    scope["generation"] = worker.generation
    keys = [first["key"]]
    opened = []
    monkeypatch.setattr(worker.services.opening, "open_one", lambda url, *_: opened.append(url) or True)
    dispatch(worker, "open", **scope, keys=keys, stores=["beatport"])
    assert opened and set(opened) == {BP}
    dispatch(worker, "store_review", **scope, keys=keys)
    entry = next(r for r in wait_event(events, "storeResults")["results"] if r["store"] == "beatport")
    assert entry["status"] == "manual"
    dispatch(worker, "store_decide", **scope, token=entry["token"], choice="forget")
    assert wait_event(events, "storeDecision")["status"] == ""
    assert all(row.categories == ["bandcamp"] for row in worker.rows)


@pytest.mark.parametrize("mode", ["always", "never"])
def test_mode_and_manual_bypass(backend, browser, tmp_path, mode):  # noqa: F811
    worker, events = backend
    worker.services.config.store_search = mode
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    scope = add_csv(worker, tmp_path)
    assert bool(browser.visits) == (mode == "always")
    if mode == "always":
        assert wait_event(events, "storeResults")["code"] == "ok"
    key = worker.rows[0].track.key
    service.decide(worker.services.state.db, key, "beatport", None)
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    dispatch(worker, "store_search", **scope, keys=[key])
    assert wait_event(events, "storeResults")["results"][0]["status"] == "certain"


def test_only_a_current_choice_is_decided(backend, browser, tmp_path):  # noqa: F811
    worker, events = backend
    scope = add_csv(worker, tmp_path)
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    dispatch(worker, "store_search", **wait_event(events, "storeOffer"))
    a, b = wait_event(events, "storeResults")["results"]
    for change in ({"source": "other"}, {"generation": scope["generation"] + 1}):
        dispatch(worker, "store_decide", **(scope | change), token=a["token"], choice="forget")
        assert wait_event(events, "storeResults")["code"] == "stale"
    dispatch(worker, "store_decide", **scope, token=a["token"], choice=-1)
    assert wait_event(events, "storeResults")["code"] == "blocked"
    dispatch(worker, "store_decide", **scope, token=b["token"], choice="reject")
    assert wait_event(events, "storeDecision")["status"] == "rejected"
    assert all(row.categories == ["beatport"] for row in worker.rows)
    # Decided meanwhile, then another view: neither choice changes what is saved.
    dispatch(worker, "store_review", **scope, keys=[a["key"]])
    tokens = {r["store"]: r["token"] for r in wait_event(events, "storeResults")["results"]}
    db = worker.services.state.db
    service.decide(db, a["key"], a["store"], None)
    dispatch(worker, "store_decide", **scope, token=tokens[a["store"]], choice=0)
    assert wait_event(events, "storeResults")["code"] == "stale"
    dispatch(worker, "load", source=scope["source"])
    dispatch(worker, "store_decide", **scope, token=tokens[b["store"]], choice="forget")
    assert wait_event(events, "storeResults")["code"] == "stale"
    assert {store: value[0] for (_, store), value in db.store_decisions([a["key"]]).items()} == {
        "beatport": "rejected", "bandcamp": "rejected"}


@pytest.mark.parametrize("interrupt", ["cancel", "reload", "refresh"])
def test_inflight_guard_and_resume(backend, browser, tmp_path, monkeypatch, interrupt):  # noqa: F811
    worker, events = backend
    scope = add_csv(worker, tmp_path)
    offer = wait_event(events, "storeOffer")
    started, release = threading.Event(), threading.Event()
    read = service.read_page

    def pause(tab, store, query, cancel):
        if store == "bandcamp":
            started.set()
            assert release.wait(5)
        return read(tab, store, query, cancel)

    monkeypatch.setattr(service, "read_page", pause)
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    task = run_in(worker, worker.dispatch("store_search", offer))
    assert started.wait(5)
    db = worker.services.state.db
    try:
        job = worker.services.operations.snapshot()
        assert job["stage"] == "store_search" and (job["done"], job["total"]) == (1, 2)
        # It runs beside downloads and carts and does not claim the window.
        assert worker.services.operations.active() is None
        assert not any(name == "busy" and data["text"] == "store_search" for name, data in list(events.queue))
        if interrupt == "cancel":
            dispatch(worker, "cancel", id=job["id"])
        elif interrupt == "reload":
            dispatch(worker, "load", source=scope["source"])
        else:
            raw = db.load_crate(scope["source"])
            raw["tracks"][0]["title"] = "Another"
            db.save_crate(raw)
    finally:
        release.set()
    task.result(timeout=5)
    key = worker.rows[0].track.key
    assert set(db.store_decisions([key])) == {(key, "beatport")}
    if interrupt == "cancel":
        event = wait_event(events, "storeResults")
        assert event["code"] == "cancelled" and event["resume"]
        browser.pages = [(200, BANDCAMP)]
        dispatch(worker, "store_search", **scope, token=event["resume"])
        assert [x["store"] for x in wait_event(events, "storeResults")["results"]] == ["bandcamp"]


def test_mixed_youtube_guard_even_if_csv(backend, browser, monkeypatch):  # noqa: F811
    worker, events = backend
    api = Track("Private", "", provider="youtube", provider_track_id="api:opaque")
    csv = replace(api, provider_track_id="abc", title="Orbit (Original Mix)", artist="Supra")
    record = CrateRecord("csv:youtube:fixture", "Test", [api, csv], provider="youtube")
    db = worker.services.state.db
    monkeypatch.setattr(worker, "load_with_providers", lambda source: record)
    assert service.eligible(db, [api], manual=True, user_supplied=True) == []
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    dispatch(worker, "load", source=record.source)
    dispatch(worker, "store_search", generation=worker.generation, keys=[api.key, csv.key])
    assert {r["key"] for r in wait_event(events, "storeResults")["results"]} == {csv.key}
    assert "Private" not in repr(browser.visits)


def test_soundcloud_partial_and_refresh_never_offer(backend, browser, monkeypatch):  # noqa: F811
    worker, events = backend
    source = "https://soundcloud.com/user/sets/test"
    record = CrateRecord(source, "Set", [Track("Orbit", "", id=10)], partial=True)
    monkeypatch.setattr(worker.services.collection, "collect", lambda *a: record)
    dispatch(worker, "dig", target=source, add=True)
    assert worker.store_pending is None
    record.partial = False
    dispatch(worker, "dig", target=source)
    assert worker.store_pending is None
    dispatch(worker, "dig", target=source, add=True)
    assert wait_event(events, "storeOffer")["count"] == 1


def test_missing_extension_explicit_resume_only(backend, browser, tmp_path, monkeypatch):  # noqa: F811
    from dj_digger.webext.link import ExtensionMissing
    worker, events = backend
    scope = add_csv(worker, tmp_path)
    with monkeypatch.context() as patch:
        def missing(**kwargs):
            raise ExtensionMissing("test")

        patch.setattr(service.page, "session", missing)
        dispatch(worker, "store_search", **wait_event(events, "storeOffer"))
    event = wait_event(events, "storeResults")
    assert event["code"] == "missing" and event["resume"] and not browser.visits
    browser.pages = [(200, BEATPORT), (403, "Just a moment")]
    dispatch(worker, "store_search", **scope, token=event["resume"])
    assert [r["status"] for r in wait_event(events, "storeResults")["results"]] == ["certain", "blocked"]


def test_cart_receives_both_categories_only_on_explicit_command(backend, browser, tmp_path, monkeypatch):  # noqa: F811
    from dj_digger.cart_models import CartBatchOutcome

    worker, events = backend
    received = []

    async def batch(requests, *args, **kwargs):
        received.extend(requests)
        return CartBatchOutcome(())

    monkeypatch.setattr(worker.services.cart, "run_batch", batch)
    scope = add_csv(worker, tmp_path)
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    dispatch(worker, "store_search", **wait_event(events, "storeOffer"))
    assert not received
    worker.submit("acquire", dict(scope, keys=[worker.rows[0].track.key], routes="cart"))
    wait_event(events, "acquireReport")
    assert received and all(dict(r.links) == {"beatport": BP, "bandcamp": BC} for r in received)


def test_refreshed_metadata_invalidates_old_automatic_match(backend, browser, tmp_path):  # noqa: F811
    worker, events = backend
    scope = add_csv(worker, tmp_path)
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    dispatch(worker, "store_search", **wait_event(events, "storeOffer"))
    wait_event(events, "storeResults")
    path = tmp_path / "tracks.csv"
    path.write_text(f"ID,Title,Artist\n{ID},Orbit (Radio Edit),Supra\n")
    dispatch(worker, "import_csv", path=str(path), provider="spotify", target=scope["source"])
    assert worker.rows[0].categories == ["no-link"] and not worker.store_pending


def test_load_checks_owner_without_aggregating_track_capabilities(backend, monkeypatch):
    worker, events = backend
    record = CrateRecord("sc", "Saved", [Track("Song", "", id=1)], provider_id=3, owner_id=7)
    worker.services.state.db.save_crate(record.to_json())
    monkeypatch.setattr(CrateRecord, "capabilities", property(lambda self: pytest.fail("Scanned playlist")))

    async def started():
        await asyncio.gather(*worker.tasks)  # the start still reads the account, and with it the owner

    run_in(worker, started()).result(timeout=5)
    for owner in (8, 7):
        worker.playlist_owner = owner
        dispatch(worker, "load", source=record.source)
        view = wait_event(events, "view")
        assert view["refreshable"] and view["syncable"] is (owner == 7)


def test_incomplete_duplicate_cannot_confirm_product(backend, browser, tmp_path):  # noqa: F811
    worker, events = backend
    add_csv(worker, tmp_path)
    worker.rows[1].track.title = ""
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    dispatch(worker, "store_search", **wait_event(events, "storeOffer"))
    results = wait_event(events, "storeResults")["results"]
    assert [r["status"] for r in results] == ["choose", "choose"]
    assert all(not row.track.store_links for row in worker.rows)


def test_a_running_search_survives_new_links_and_lets_results_be_decided(backend, browser, tmp_path, monkeypatch):  # noqa: F811
    worker, events = backend
    scope = add_csv(worker, tmp_path)
    offer, db = wait_event(events, "storeOffer"), worker.services.state.db
    started, release = threading.Event(), threading.Event()
    read = service.read_page

    def pause(tab, store, query, cancel):
        if store == "bandcamp":
            started.set()
            assert release.wait(5)
        return read(tab, store, query, cancel)

    monkeypatch.setattr(service, "read_page", pause)
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    task = run_in(worker, worker.dispatch("store_search", offer))
    assert started.wait(5)
    key = worker.rows[0].track.key
    try:
        dispatch(worker, "store_review", **scope, keys=[key])
        event = wait_event(events, "storeResults")
        assert event["code"] == "ok"
        dispatch(worker, "store_decide", **scope, token=event["results"][0]["token"], choice="reject")
        assert wait_event(events, "storeDecision")["status"] == "rejected"
        dispatch(worker, "store_search", **scope, keys=[key])
        assert wait_event(events, "storeResults")["code"] == "busy"
        # A download beside it resolved the track's link.
        assert db.merge_track_metadata(scope["source"], db.crate_generation(scope["source"]),
                                       {key: {"purchase_url": "https://hypeddit.com/track/z"}})
    finally:
        release.set()
    task.result(timeout=5)
    assert wait_event(events, "storeResults")["code"] == "ok"
    assert {store: value[0] for (_, store), value in db.store_decisions([key]).items()} == {
        "beatport": "rejected", "bandcamp": "certain"}


def test_a_browser_lost_during_the_search_keeps_what_was_found(backend, browser, tmp_path, monkeypatch):  # noqa: F811
    worker, events = backend
    add_csv(worker, tmp_path)
    offer = wait_event(events, "storeOffer")
    error, goto = AutomationError("restarted"), Tab.goto
    browser.pages = [(200, BEATPORT), (200, error)]

    def lose(tab, *args, **options):
        if len(browser.pages) == 1:
            browser.lost = error
        return goto(tab, *args, **options)

    monkeypatch.setattr(Tab, "goto", lose)
    dispatch(worker, "store_search", **offer)
    event = wait_event(events, "storeResults")
    assert event["code"] == "missing" and event["resume"]
    assert [(r["store"], r["status"]) for r in event["results"]] == [("beatport", "certain")]
