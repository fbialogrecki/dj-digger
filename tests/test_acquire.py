"""Offline evidence and resume rules for the combined acquisition worker."""

import asyncio
from dataclasses import replace
from decimal import Decimal

import pytest

from dj_digger.cart_models import CartBatchOutcome, CartItem, CartPlan, CartResult
from dj_digger.links import categorise
from dj_digger.models import GOT, NEW, SKIP, Track
from dj_digger.rows import Row
from dj_digger.services.acquire import LEDGER_LIMIT, AcquireLedger, AcquireRun, replayable
from dj_digger.services.downloads import DownloadEvent
from dj_digger.webext.link import ExtensionMissing

GATE = "https://hypeddit.com/track/artist-track"


def row(key, *, gate=None, store=False):
    track = Track(str(key), f"https://soundcloud.com/test/{key}", id=key, purchase_url=gate)
    if store:
        track.extra_links = [(f"https://www.beatport.com/track/track{key}/{key}", "Buy")]
    return Row(key, track, categorise(track))


def new_run(rows, tmp_path, **options):
    return AcquireRun(
        rows, order=options.get("order", ()), source="crate", generation="gen", directory=tmp_path,
        status=options.get("status", lambda _: NEW), ledger=options.get("ledger", AcquireLedger()),
    )


def candidate(request, product_id=None):
    track = request.track
    store, url = request.links[0]
    return CartItem(track.key, track.label, store, url, url, product_id or track.key,
                    track.title, Decimal("1.00"), "USD")


class Store:
    def __init__(self):
        self.requests = []
        self.adds = []

    async def run_batch(self, requests, cancel, *, approve, on_click, on_result, **options):
        self.requests.append(tuple(request.track.key for request in requests))
        plan = await approve(CartPlan(tuple(candidate(request) for request in requests)))
        results = []
        for item in plan.items:
            on_click(item, None)
            self.adds.append(item.product_id)
            result = CartResult(item.track_key, item.track_label, item.store, "added", add_attempted=True)
            on_result(result)
            results.append(result)
        return CartBatchOutcome(plan.results + tuple(results))


@pytest.mark.parametrize(
    ("event", "group", "allow_gone", "expected", "adds"),
    [
        ("downloaded", "", False, "downloaded", ["4"]),
        ("failed", "gone", False, "gone", ["4"]),
        ("failed", "gone", True, "in_cart", ["4", "5"]),
        ("failed", "consent", False, "gate_report", ["4"]),
        ("failed", "browser", False, "gate_report", ["4"]),
        ("failed", "protocol", True, "gate_report", ["4"]),
        ("failed", "download", True, "gate_report", ["4"]),
        ("failed", "gate_effect_unknown", True, "gate_report", ["4"]),
        ("cancelled", "", True, "gate_report", ["4"]),
        ("unrecorded", "", True, "gate_report", ["4"]),
        ("waiting", "", True, "gate_report", ["4"]),
        ("not_started", "", True, "gate_not_started", ["4"]),
    ],
)
def test_six_roles_and_only_explicit_gone_fallback(tmp_path, event, group, allow_gone, expected, adds):
    rows = [row(1, store=True), row(2, gate=GATE), row(3, gate=GATE),
            row(4, store=True), row(5, gate=GATE, store=True), row(6)]
    status = lambda key: {"1": GOT, "2": SKIP}.get(key, NEW)  # noqa: E731
    run = new_run(rows, tmp_path, status=status, order=("6", "3", "1", "4", "5", "2"))
    assert run.keys == ("6", "3", "1", "4", "5", "2")
    assert tuple(run.roles.values()) == ("neither", "gate_only", "owned", "store_only", "both", "skip")
    assert [track.key for track, _ in run.download_items()] == ["3", "5"]
    run.record_download(DownloadEvent("op", "failed", key="3", group="gone"))
    run.record_download(DownloadEvent("op", event, key="5", group=group))
    run.seal_gates()
    store = Store()
    asyncio.run(run.run_cart(store, reversed(rows), asyncio.Event(), status=status, allow_gone=allow_gone))

    assert store.adds == adds
    assert [run.dispositions[key].kind for key in run.keys] == [
        "neither", "gone", "owned", "in_cart", expected, "skip",
    ]
    assert replayable(run) == (("5",) if event == "not_started" else ())


def test_unexpanded_hub_beside_a_store_blocks_cart_until_resolution(tmp_path):
    rows = [row(1, gate="https://unknown.example/wrapper", store=True)]
    run = new_run(rows, tmp_path)
    assert run.roles == {"1": "both"}
    assert run.download_items()[0][1] == rows[0].track.purchase_url
    run.record_download(DownloadEvent("op", "no_download", key="1"))

    store = Store()

    async def execute():
        await run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW)
        assert store.adds == []
        fresh = row(1, store=True)
        await run.run_cart(store, [fresh, row(2, store=True)], asyncio.Event(), status=lambda _: NEW)

    asyncio.run(execute())
    assert store.adds == ["1"]
    assert run.keys == ("1",)


def test_gone_approval_is_tied_to_the_gate_discovered_during_expansion(tmp_path):
    original = row(1, gate="https://unknown.example/wrapper", store=True)
    run = new_run([original], tmp_path)
    run.download_items()
    run.record_download(DownloadEvent("op", "metadata", key="1", fields={"purchase_url": GATE}))
    run.record_download(DownloadEvent("op", "failed", key="1", group="gone"))
    store = Store()

    async def execute():
        await run.run_cart(store, [original], asyncio.Event(), status=lambda _: NEW, allow_gone=True)
        assert store.adds == []
        await run.run_cart(store, [row(1, gate=GATE, store=True)], asyncio.Event(),
                           status=lambda _: NEW, allow_gone=True)

    asyncio.run(execute())
    assert store.adds == ["1"]


def test_refreshed_ownership_and_skip_stop_store_preflight(tmp_path):
    rows = [row(1, store=True), row(2, store=True), row(3, store=True)]
    run = new_run(rows, tmp_path)
    rows[0].track.local_path = "/music/already-have.wav"
    store = Store()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda key: SKIP if key == "2" else NEW))

    assert store.requests == [("3",)]
    assert [result.kind for result in run.dispositions.values()] == ["owned", "skip", "in_cart"]


def test_partial_disconnect_preserves_success_and_holds_missing_approved_results(tmp_path):
    rows = [row(1, gate=GATE), *(row(key, store=True) for key in (2, 3, 4, 5)), row(6)]
    run = new_run(rows, tmp_path)
    run.download_items()
    run.record_download(DownloadEvent("op", "downloaded", key="1"))

    class Interrupted(Store):
        async def run_batch(self, requests, cancel, *, approve, on_click, on_result, **options):
            self.requests.append(tuple(r.track.key for r in requests))
            plan = await approve(CartPlan(tuple(candidate(request) for request in requests)))
            first, unknown, untouched, _missing = plan.items
            on_click(first, None)
            on_result(CartResult(first.track_key, first.track_label, first.store, "added", add_attempted=True))
            on_click(unknown, None)
            on_result(CartResult(untouched.track_key, untouched.track_label, untouched.store, "failed",
                                 code="not_started"))
            raise ExtensionMissing("disconnected")

    status = lambda _: NEW  # noqa: E731
    store = Interrupted()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=status))
    assert store.requests == [("2", "3", "4", "5")]
    assert run.browser_missing and replayable(run) == ("4",)
    assert run.dispositions["3"].cart.add_attempted
    assert not run.dispositions["5"].cart.add_attempted
    assert run.dispositions["5"].kind == "cart_uncertain"

    resumed = Store()
    asyncio.run(run.run_cart(resumed, rows, asyncio.Event(), status=status, resume=True))
    assert resumed.requests == [("4",)]
    assert run.download_items(resume=True) == []
    assert [result.kind for result in run.dispositions.values()] == [
        "downloaded", "in_cart", "cart_uncertain", "in_cart", "cart_uncertain", "neither",
    ]

    # Both an already successful product and an unresolved product suppress later preflight matches.
    class Duplicates(Store):
        async def run_batch(self, requests, cancel, *, approve, **options):
            plan = await approve(CartPlan(tuple(
                candidate(request, product_id=product_id)
                for request, product_id in zip(requests, ("2", "3"), strict=True)
            )))
            assert not plan.items
            return CartBatchOutcome(plan.results)

    fresh = [row(7, store=True), row(8, store=True)]
    another = new_run(fresh, tmp_path, ledger=run.ledger)
    asyncio.run(another.run_cart(Duplicates(), fresh, asyncio.Event(), status=status))
    assert [r.kind for r in another.dispositions.values()] == ["duplicate", "duplicate"]
    assert [r.cart.duplicate_of for r in another.dispositions.values()] == ["2", "3"]
    assert "as 2" in another.dispositions["7"].cart.reason
    assert "as 3" in another.dispositions["8"].cart.reason
    unknown = new_run([row(3, store=True)], tmp_path, ledger=run.ledger)
    assert unknown.dispositions["3"].kind == "cart_uncertain"


def test_before_approval_disconnect_can_resume_and_ledger_refuses_overflow(tmp_path):
    rows = [row(1, store=True)]
    run = new_run(rows, tmp_path)

    class Missing(Store):
        async def run_batch(self, *args, **kwargs):
            raise ExtensionMissing("browser not connected")

    status = lambda _: NEW  # noqa: E731
    asyncio.run(run.run_cart(Missing(), rows, asyncio.Event(), status=status))
    assert run.browser_missing and replayable(run) == ("1",)

    store = Store()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=status, resume=True))
    assert store.adds == ["1"]
    rows = [row(key, store=True) for key in range(10, 10 + LEDGER_LIMIT)]
    overflow = new_run(rows, tmp_path, ledger=run.ledger)
    asyncio.run(overflow.run_cart(store, rows, asyncio.Event(), status=status))
    assert store.adds == ["1"]
    assert {r.cart.code for r in overflow.dispositions.values()} == {"ledger_full"}


def test_duplicate_inside_batch_references_first_preflight_product(tmp_path):
    class SharedProduct(Store):
        async def run_batch(self, requests, cancel, *, approve, **options):
            async def force_same(plan):
                first, second = plan.items
                return await approve(CartPlan((first, replace(second, product_url=first.product_url,
                                                              product_id=first.product_id))))
            return await super().run_batch(requests, cancel, approve=force_same, **options)

    rows = [row(1, store=True), row(2, store=True)]
    run = new_run(rows, tmp_path)
    store = SharedProduct()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
    assert store.adds == ["1"]
    assert run.dispositions["2"].kind == "duplicate"
    assert not run.dispositions["2"].cart.add_attempted


def test_cart_selection_prefers_bandcamp_and_splits_explicit_stores():
    from dj_digger.services.acquire import cart_requests

    item = row(9, store=True)
    bp = "beatport", item.track.extra_links[0][0]
    bc = "bandcamp", "https://artist.bandcamp.com/track/nine"
    item.track.store_links = ((bc[1], "certain"),)
    item.records = categorise(item.track)
    assert [r.links for r in cart_requests([item])] == [(bc, bp)]
    for target in (bp, bc):
        assert [r.links for r in cart_requests([item], [target[0]])] == [(target,)]
    requests = cart_requests([item, row(8)], ["beatport", "bandcamp"])
    assert [r.links for r in requests] == [(bc,), (bp,), ()]


def test_cart_selection_never_splits_same_store_variants_or_duplicate_rows():
    from dj_digger.services.acquire import cart_requests

    item = row(9, store=True)
    first, = item.records
    item.records.extend([first, replace(first, link_url=first.link_url + "0")])
    for stores in ((), ("beatport",), ("bandcamp", "beatport")):
        request, = cart_requests([item, item], stores)
        assert request.links == (("beatport", first.link_url), ("beatport", first.link_url + "0"))


@pytest.mark.parametrize(("status", "kind"), [(GOT, "owned"), (SKIP, "skip")])
def test_last_status_change_blocks_dispatch_and_releases_unstarted_hold(tmp_path, monkeypatch, status, kind):
    from test_beatport_cart import TRACK, FakePage, Shop, use_fake_store_clock

    from dj_digger.services.purchases import CartBrowserSession

    use_fake_store_clock(monkeypatch)
    shop = Shop()
    session = CartBrowserSession()
    current = NEW
    item = row(9, store=True)
    item.track.extra_links = [(TRACK, "Buy")]
    item.records = categorise(item.track)
    run = new_run([item], tmp_path, ledger=AcquireLedger(tmp_path / "holds"))

    async def pages(count):
        return [FakePage(shop) for _ in range(count)]

    def progress(event):
        nonlocal current
        if event.stage == "cart_adding":
            current = status

    monkeypatch.setattr(session, "_work_pages", pages)
    asyncio.run(run.run_cart(session, [item], asyncio.Event(), status=lambda _: current, progress=progress))
    assert not shop.clicked and not replayable(run)
    assert run.dispositions["9"].kind == kind
    assert not run.ledger.holds.snapshot()[0]
