"""Offline handoff selection from the combined worker's existing outcomes."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_acquire import candidate, new_run, row

from dj_digger.cart_models import CartBatchOutcome, CartPlan, CartResult
from dj_digger.gate_models import GateManualActionRequired
from dj_digger.gates import providers
from dj_digger.models import NEW, LinkRecord
from dj_digger.rows import Row
from dj_digger.services.acquire import AcquireLedger
from dj_digger.services.acquire_holds import HoldUnavailable, gate_target, product_target
from dj_digger.services.downloads import (
    DownloadEvent,
    DownloadRequest,
    DownloadWorkflow,
    FileBatchResult,
)
from dj_digger.webext.handoff import handoff_key

GATE = "https://hypeddit.com/track/public-page"
BANDCAMP = "https://artist.bandcamp.com"
BEATPORT = "https://www.beatport.com"
FAILED = ("failed", "store_structure")


def event(run, kind, key, **kwargs):
    run.record_download(DownloadEvent("op", kind, key=key, **kwargs))


def gate_page(run, key, url):
    event(run, "gate_page", key, fields={"page": handoff_key(url), "target": gate_target(url)})


def gate_failed(run, key, url):
    gate_page(run, key, url)
    event(run, "gate_no_write", key)
    event(run, "failed", key, group="protocol")


def stores_row(key, *links):
    track = row(key).track
    return Row(key, track, [LinkRecord(store, track, url, "") for store, url in links])


class SettledCart:
    def __init__(self, items, results, *, clicked=(), conflicts=None):
        self.items = items
        self.results = results
        self.clicked = clicked
        self.conflicts = conflicts or {}

    async def run_batch(self, requests, cancel, *, approve, on_click, on_result, **_):
        items = []
        for request in requests:
            if spec := self.items.get(request.track.key):
                store, source, product, pid = spec
                assert (store, source) in request.links
                items.append(replace(candidate(request), store=store, source_url=source,
                                     product_url=product, product_id=pid))
        plan = await approve(CartPlan(tuple(items)))
        for item in plan.items:
            key = item.track_key
            if key in self.clicked:
                on_click(item, None)
            if key in self.results:
                status, code = self.results[key]
                on_result(CartResult(key, item.track_label, item.store, status, code=code,
                                     add_attempted=key in self.clicked, conflict=self.conflicts.get(key, ""),
                                     url="https://hypeddit.com/track/wrong?secret=private"))
        return CartBatchOutcome(plan.results)


def run_cart(run, cart, rows):
    asyncio.run(run.run_cart(cart, rows, asyncio.Event(), status=lambda _: NEW))


def test_handoff_uses_observed_gate_and_approved_products_in_selection_order(tmp_path):
    bandcamp = BANDCAMP + "/track/exact"
    beatport = BEATPORT + "/track/exact/21"
    release = BANDCAMP + "/album/release"
    original = [stores_row(2, ("bandcamp", "https://old.bandcamp.com/track/stale")),
                row(1, gate=GATE), row(3, store=True)]
    latest = [stores_row(2, ("bandcamp", release)),
              stores_row(3, ("bandcamp", release + "-other"), ("beatport", beatport))]
    run = new_run(original, tmp_path, order=("3", "1", "2"))
    assert [(track.key, url) for track, url in run.download_items()] == [("1", GATE)]
    gate_failed(run, "1", GATE)
    run.seal_gates()
    run_cart(run, SettledCart({
        "2": ("bandcamp", release, bandcamp, "21"),
        "3": ("beatport", beatport, beatport, "21"),
    }, dict.fromkeys(("2", "3"), FAILED)), latest)
    before = (run.dispositions.copy(), run.ledger.holds.snapshot(), run.ledger._attempts.copy())
    assert run.handoff_urls() == ((beatport, GATE, bandcamp), 3)
    run.handoff_consume((beatport,))
    assert run.handoff_urls() == ((GATE, bandcamp), 2)
    run.handoff_consume((GATE, bandcamp))
    assert run.handoff_urls() == ((), 0)
    assert (run.dispositions, run.ledger.holds.snapshot(), run.ledger._attempts) == before


def test_handoff_deduplicates_gate_aliases_before_cap_and_suppresses_success_across_runs(tmp_path):
    previous = new_run([row(1, gate="https://hypd.it/short")], tmp_path)
    previous.download_items()
    gate_page(previous, "1", GATE)
    event(previous, "downloaded", "1")
    urls = [f"https://hypeddit.com/track/manual-{n}" for n in range(10)]
    www = "https://www.hypeddit.com/track/manual-0/"
    selected = [row(2, gate=GATE), row(3, gate=www)]
    selected += [row(n, gate=url) for n, url in enumerate(urls, 4)]
    current = new_run(selected, tmp_path, ledger=previous.ledger)
    for track, url in current.download_items(limit=99):
        gate_failed(current, track.key, url)
    expected = (www, *urls[1:])
    assert current.handoff_urls() == (expected[:8], 10)
    current.handoff_consume(expected[:8])
    assert current.handoff_urls() == (expected[8:], 2)


@pytest.mark.parametrize("case", [
    "missing_page", "metadata_change", "other_landing", "not_started", "no_download",
    "gone", "consent", "unknown", "cancelled", "unrecorded", "seal", "failed_release",
    "write", "secret_query",
])
def test_gate_handoff_needs_terminal_no_write_and_the_admitted_public_page(tmp_path, monkeypatch, case):
    url = GATE + "?token=private" if case == "secret_query" else GATE
    run = new_run([row(1, gate=url)], tmp_path)
    assert run.download_items()
    if case == "failed_release":
        def fail(*_):
            raise HoldUnavailable("release failed")
        monkeypatch.setattr(run.ledger.holds, "release", fail)
    if case == "metadata_change":
        event(run, "metadata", "1", fields={"purchase_url": "https://hypeddit.com/track/different"})
    if case != "missing_page":
        gate_page(run, "1", "https://hypeddit.com/track/redirect" if case == "other_landing" else url)
    if case == "write":
        event(run, "gate_write", "1", fields={"url": url})
    else:
        event(run, "gate_no_write", "1")
    if case != "seal":
        kind = case if case in {"cancelled", "no_download", "not_started", "unrecorded"} else "failed"
        group = {"gone": "gone", "consent": "consent", "unknown": "gate_effect_unknown"}.get(case, "protocol")
        event(run, kind, "1", group=group)
    run.seal_gates()
    assert run.handoff_urls() == ((), 0)


@pytest.mark.parametrize("no_write", [False, True])
def test_sealed_gate_preserves_uncertainty_after_binding_or_failed_release(tmp_path, monkeypatch, no_write):
    run = new_run([row(1, gate=GATE)], tmp_path)
    assert run.download_items()
    event(run, "gate_write", "1", fields={"url": GATE})
    assert run.dispositions["1"].unproven
    if no_write:
        event(run, "gate_no_write", "1")
        assert not run.dispositions["1"].unproven
        monkeypatch.setattr(run.ledger.holds, "release", lambda _: False)
    run.seal_gates()
    assert run.dispositions["1"].kind == "gate_report" and run.dispositions["1"].unproven
    assert run.ledger.holds.snapshot()[0] and run.handoff_urls() == ((), 0)
    run.resume()
    assert not run.download_items()


def test_hypeddit_landing_evidence_flows_from_production_workflow(tmp_path, monkeypatch):
    run = new_run([row(1, gate=GATE)], tmp_path)
    requests = []

    def read(_session, url, **_kwargs):
        requests.append(url)
        return SimpleNamespace(status_code=200, text="<html><main>Gate page</main></html>"), url

    monkeypatch.setattr(providers, "follow_redirects", read)
    events = []

    def emit(update):
        events.append(update)
        run.record_download(update)

    def fetch(_client, _track, _directory, *, gate_url, **_kwargs):
        return providers.resolve_hypeddit_download_url(gate_url, object())

    # The changed gate goes to the browser too, which stops at a step it does not know without sending anything.
    stopped = FileBatchResult(failures=(("1", GateManualActionRequired("the gate page has no step controls")),))
    workflow = DownloadWorkflow(
        SimpleNamespace(fetch=fetch, finish_gates=lambda *_a, **_k: stopped), DownloadRequest("", run.generation, run.directory, 1),
        SimpleNamespace(id="op", cancel=asyncio.Event()), client=object, emit=emit,
        config=SimpleNamespace(gates_agreed=True),
    )
    workflow.run_batch(run.download_items())
    run.seal_gates()
    assert requests == [GATE]
    assert next(update for update in events if update.kind == "gate_page").fields == {
        "page": handoff_key(GATE), "target": gate_target(GATE),
    }
    assert run.handoff_urls() == ((GATE,), 1)


@pytest.mark.parametrize("result,clicked,conflict", [
    (("skipped", "unavailable"), False, ""),
    (("playlist_ready", "playlist_ready"), False, ""),
    (("failed", "cart_unverified"), False, ""),
    (("failed", "cart_unverified"), True, ""),
    (("failed", "unsafe_redirect"), False, ""),
    (FAILED, False, "price"),
    (FAILED, False, "identity"),
    (("failed", "cancelled"), False, ""),
    (None, False, ""),
])
def test_untouched_skipped_conflicting_or_unknown_cart_results_stay_report_only(tmp_path, result, clicked, conflict):
    rows = [row(1, store=True)]
    url = BEATPORT + "/track/track1/1"
    run = new_run(rows, tmp_path)
    run_cart(run, SettledCart(
        {"1": ("beatport", url, url, "1")}, {"1": result} if result else {},
        clicked=("1",) if clicked else (), conflicts={"1": conflict},
    ), rows)
    assert run.handoff_urls() == ((), 0)


def test_handoff_suppresses_shared_release_and_durable_aliases_without_cross_store_id_collision(tmp_path):
    path = tmp_path / "holds.sqlite3"
    release = BANDCAMP + "/album/shared"
    candidate_url = BEATPORT + "/track/candidate/4"
    same_number = BEATPORT + "/track/same-number/1"
    tracked_release = release + "/?tracking=private"
    rows = [stores_row(1, ("bandcamp", release)), stores_row(2, ("bandcamp", tracked_release)),
            stores_row(3, ("beatport", same_number)),
            stores_row(4, ("beatport", BEATPORT + "/en-us/track/new-slug/00012/"), ("beatport", candidate_url))]
    AcquireLedger(path).holds.reserve([("older", "cart", product_target("beatport", "12"))])
    run = new_run(rows, tmp_path, ledger=AcquireLedger(path))
    run_cart(run, SettledCart({
        "1": ("bandcamp", release, BANDCAMP + "/track/success", "1"),
        "2": ("bandcamp", tracked_release, BANDCAMP + "/track/failure", "2"),
        "3": ("beatport", same_number, same_number, "1"),
        "4": ("beatport", candidate_url, candidate_url, "4"),
    }, {"1": ("added", ""), **dict.fromkeys(("2", "3", "4"), FAILED)}, clicked=("1",)), rows)
    assert run.handoff_urls() == ((same_number,), 1)
    assert release.encode() not in path.read_bytes()


def test_cart_release_must_be_confirmed_even_after_a_pre_add_failure(tmp_path, monkeypatch):
    url = BEATPORT + "/track/track1/1"
    rows = [row(1, store=True)]
    run = new_run(rows, tmp_path)
    monkeypatch.setattr(run.ledger.holds, "release", lambda *_: False)
    run_cart(run, SettledCart({"1": ("beatport", url, url, "1")}, {"1": FAILED}), rows)
    assert run.handoff_urls() == ((), 0)
    assert run.ledger.holds.snapshot()[0]
