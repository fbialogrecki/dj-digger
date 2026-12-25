"""Offline evidence and resume rules for the combined acquisition worker."""

import asyncio
from dataclasses import replace
from decimal import Decimal
from threading import Event

import pytest

from dj_digger.cart_models import CartBatchOutcome, CartItem, CartPlan, CartProgress, CartResult
from dj_digger.gate_models import GateUnavailable
from dj_digger.gates.browser import _TabWatch
from dj_digger.links import categorise
from dj_digger.models import GOT, NEW, SKIP, Track
from dj_digger.rows import Row
from dj_digger.services import acquire
from dj_digger.services.acquire import AcquireLedger, AcquireRun, replayable
from dj_digger.services.acquire_holds import HoldUnavailable, digest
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
        **{name: options[name] for name in ("routes", "prefer", "stores") if name in options},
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


def record(run, key, kind, group="", *, sent=False, message=""):
    """One gate's outcome as DownloadWorkflow reports it, with or without something sent to the gate before."""
    if not sent:
        run.record_download(DownloadEvent("op", "gate_no_write", key=key))
    run.record_download(DownloadEvent("op", kind, key=key, group=group, message=message))


@pytest.mark.parametrize(
    ("event", "group", "sent", "expected", "bought"),
    [
        ("downloaded", "", False, "downloaded", False),
        # A certain no: there is no file at this gate.
        ("failed", "gone", False, "in_cart", True),
        ("failed", "rejected", False, "in_cart", True),
        # The gate failed with nothing sent: the store is next.
        ("failed", "navigation", False, "in_cart", True),
        ("failed", "protocol", False, "in_cart", True),
        ("failed", "download", False, "in_cart", True),
        # Anything else stops at the report.
        ("failed", "protocol", True, "gate_report", False),
        ("failed", "download", True, "gate_report", False),
        ("failed", "other", False, "gate_report", False),  # a full disk must not fill a cart
        ("failed", "rejected", True, "gate_report", False),
        ("failed", "consent", False, "gate_report", False),
        ("failed", "captcha", False, "gate_report", False),
        ("failed", "login", False, "gate_report", False),
        ("failed", "profile", False, "gate_report", False),
        ("failed", "gate_effect_unknown", False, "gate_report", False),
        ("cancelled", "", True, "gate_report", False),
        ("cancelled", "", False, "gate_not_started", False),
        ("unrecorded", "", False, "gate_report", False),
        ("waiting", "", True, "gate_report", False),
        ("not_started", "", False, "gate_not_started", False),
    ],
)
def test_free_first_buys_only_once_the_gate_is_over_with_nothing_sent(tmp_path, event, group, sent, expected, bought):
    rows = [row(1, store=True), row(2, gate=GATE), row(3, gate=GATE),
            row(4, store=True), row(5, gate=GATE, store=True), row(6)]
    status = lambda key: {"1": GOT, "2": SKIP}.get(key, NEW)  # noqa: E731
    run = new_run(rows, tmp_path, status=status, order=("6", "3", "1", "4", "5", "2"))
    assert run.keys == ("6", "3", "1", "4", "5", "2")
    assert tuple(run.roles.values()) == ("neither", "gate_only", "owned", "store_only", "both", "skip")
    assert [track.key for track, _ in run.download_items()] == ["3", "5"]
    record(run, "3", "failed", "gone")
    record(run, "5", event, group, sent=sent)
    run.seal_gates()
    store = Store()
    asyncio.run(run.run_cart(store, reversed(rows), asyncio.Event(), status=status))

    assert store.adds == (["4", "5"] if bought else ["4"])
    assert [run.dispositions[key].kind for key in run.keys] == [
        "neither", "gone", "owned", "in_cart", expected, "skip",
    ]


@pytest.mark.parametrize(("status", "code", "absent", "next_step"), [
    ("skipped", "unavailable", True, "gate_ready"),
    ("playlist_ready", "playlist_ready", True, "gate_ready"),  # Beatport does not sell the linked track
    ("added", "", False, "in_cart"),
    # A sign-in, a changed price, a page out of shape, an unclear match: the report, never the gate.
    ("playlist_ready", "playlist_ready", False, "store_report"),
    ("failed", "price_conflict", False, "store_report"),
    ("failed", "store_structure", False, "store_report"),
    ("skipped", "unsafe_match", False, "store_report"),
    ("skipped", "unavailable", False, "store_report"),  # bought already
    ("failed", "browser_failure", False, "store_not_started"),
    ("failed", "cart_unverified", False, "cart_uncertain"),
])
def test_store_first_opens_the_gate_only_when_no_store_sells_the_track(tmp_path, status, code, absent, next_step):
    rows = [row(1, gate=GATE, store=True), row(2, gate="https://hypeddit.com/track/free-only"), row(3, store=True)]
    run = new_run(rows, tmp_path, prefer="buy")

    class Answers(Store):
        async def run_batch(self, requests, cancel, *, approve, **options):
            self.requests.append(tuple(r.track.key for r in requests))
            await approve(CartPlan())
            return CartBatchOutcome(tuple(CartResult(r.track.key, r.track.label, "beatport", status, code=code,
                                                     absent=absent) for r in requests))

    store = Answers()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
    assert store.requests == [("1", "3")]
    assert run.dispositions["1"].kind == next_step
    assert run.dispositions["3"].kind == (next_step if next_step != "gate_ready" else "store_report")  # no gate to try
    gates = [track.key for track, _ in run.download_items()]
    assert gates == (["1", "2"] if next_step == "gate_ready" else ["2"])
    if next_step == "gate_ready":
        # And from a gate without a file there is no way back to the store that said no.
        record(run, "1", "failed", "gone")
        asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
        assert store.requests == [("1", "3")] and run.dispositions["1"].kind == "gone"


def test_an_overloaded_gate_has_not_refused(tmp_path):
    run = new_run([row(1, gate=GATE, store=True), row(2, gate="https://hypeddit.com/track/b", store=True)], tmp_path)
    run.download_items()
    record(run, "1", "failed", "rejected", message="Hypeddit download returned HTTP 429")
    record(run, "2", "failed", "rejected", message="Hypeddit download returned HTTP 403")
    assert [d.kind for d in run.dispositions.values()] == ["gate_report", "refused"]
    assert replayable(run) == ("1",)


def test_a_gate_stopped_by_a_passing_fault_gets_one_second_try(tmp_path):
    names = {"1": "navigation", "2": "rejected", "3": "protocol", "4": "download", "5": "other", "6": "captcha"}
    run = new_run([row(int(key), gate=f"https://hypeddit.com/track/{key}") for key in names], tmp_path)
    run.download_items()
    for key, group in names.items():
        record(run, key, "failed", group, message="HTTP 503" if group == "rejected" else "", sent=key == "4")
    run.seal_gates()
    assert run.second_try()  # not a changed gate, a local fault, a CAPTCHA or one that may have got something
    assert [track.key for track, _ in run.download_items()] == ["1", "2"]
    for key in "12":
        record(run, key, "failed", "navigation")
    assert not run.second_try() and run.download_items() == []


@pytest.mark.parametrize("group", ["protocol", "captcha"])
def test_a_failed_gate_is_looked_for_in_the_stores(tmp_path, group):
    gates = [f"https://hypeddit.com/track/{name}" for name in "abcd"]
    rows = [row(n, gate=url) for n, url in enumerate(gates, 1)]
    run = new_run(rows, tmp_path)
    run.download_items()
    for key in "1234":
        record(run, key, "failed", group)
    assert run.search_keys() == ("1", "2", "3", "4")
    found = [row(1, gate=gates[0], store=True), *rows[1:]]
    run.searched(found, {"1": "found", "2": "choose", "3": "none", "4": "unfinished"})
    store = Store()
    asyncio.run(run.run_cart(store, found, asyncio.Event(), status=lambda _: NEW))
    assert run.unsold == {"3"} and run.search_keys() == (("4",) if group == "captcha" else ())
    if group == "captcha":  # the person decides: the gate or the store
        assert store.adds == [] and run.person_keys() == ("1", "2", "3", "4")
        assert run.cart_keys(run.person_keys()) == ("1",) and run.choices == {"2"}
    else:
        assert store.adds == ["1"]
        assert [d.kind for d in run.dispositions.values()] == ["in_cart", "choose", "gate_report", "search_not_started"]


def test_the_artists_own_file_is_never_replaced_by_a_purchase(tmp_path):
    rows = [row(1, store=True), row(2, gate=GATE, store=True)]
    for item in rows:
        item.track.downloadable = item.track.has_downloads_left = True
    run = new_run(rows, tmp_path)
    run.download_items()
    for key in "12":
        record(run, key, "failed", "download")
    store = Store()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
    assert store.requests == [] and run.search_keys() == () and replayable(run) == ("1", "2")


@pytest.mark.parametrize("prefer", ["free", "buy"])
def test_a_dead_store_link_is_replaced_by_what_the_search_finds(tmp_path, prefer):
    dead, live = "https://night.bandcamp.com/track/gone", "https://night.bandcamp.com/track/here"
    rows = [link_row(1, dead), link_row(2, GATE, dead), link_row(3, dead)]
    run = new_run(rows, tmp_path, prefer=prefer)

    class Shop(Store):
        async def run_batch(self, requests, cancel, *, approve, **options):
            sells = [r for r in requests if r.links[0][1] == live]
            gone = tuple(CartResult(r.track.key, r.track.label, "bandcamp", "skipped", code="unavailable", absent=True)
                         for r in requests if r not in sells)
            outcome = await super().run_batch(sells, cancel, approve=approve, **options)
            return CartBatchOutcome(outcome.results + gone)

    if prefer == "free":
        run.download_items()
        record(run, "2", "failed", "gone")
    store = Shop()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
    assert store.adds == [] and run.search_keys() == ("1", "2", "3")
    found = [link_row(1, dead), link_row(2, GATE, dead), link_row(3, dead)]
    for hit, url in zip(found, (live, live, dead), strict=False):
        hit.track.store_links = ((url, "certain"),)
        hit.records = categorise(hit.track)
    run.searched(found, {"1": "found", "2": "found", "3": "found"})
    asyncio.run(run.run_cart(store, found, asyncio.Event(), status=lambda _: NEW))
    assert store.adds == ["1", "2"] and run.dispositions["3"].kind == "store_report"
    assert run.search_keys() == ()


def test_the_route_of_the_click_limits_what_a_run_does(tmp_path):
    rows = [row(1, gate=GATE, store=True), row(2, gate="https://hypeddit.com/track/b"), row(3, store=True), row(4)]

    def kinds(**options):
        return [d.kind for d in new_run(rows, tmp_path, **options).dispositions.values()]

    assert kinds(routes="download") == ["gate_ready", "gate_ready", "neither", "neither"]
    assert kinds(routes="cart") == ["store_ready", "neither", "store_ready", "neither"]
    assert kinds(routes="cart", stores=["gate", "bandcamp"]) == ["neither"] * 4
    assert kinds(prefer="buy") == ["store_ready", "gate_ready", "store_ready", "neither"]
    # A download-only run never buys, whatever the gate says.
    run = new_run(rows, tmp_path, routes="download")
    run.download_items()
    record(run, "1", "failed", "gone")
    store = Store()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
    assert store.requests == [] and not run.search_keys()


@pytest.mark.parametrize("prefer", ["free", "buy"])
def test_the_store_search_is_last_for_free_and_before_the_gates_for_buy(tmp_path, prefer):
    gates = [f"https://hypeddit.com/track/{name}" for name in "abcd"]
    rows = [row(n, gate=url) for n, url in enumerate(gates, 1)] + [row(5), row(6)]
    run = new_run(rows, tmp_path, prefer=prefer)
    if prefer == "free":
        assert run.search_keys() == ("5", "6")  # nothing the gates may still bring is looked for
        assert len(run.download_items()) == 4
        record(run, "1", "failed", "gone")
        for key in "234":
            record(run, key, "downloaded")
        assert run.search_keys() == ("1", "5", "6")
    else:
        assert run.search_keys() == ("1", "2", "3", "4", "5", "6")
    found = [row(1, gate=gates[0], store=True), *rows[1:4], row(5, store=True), rows[5]]
    run.searched(found, {"1": "found", "2": "none", "3": "choose", "4": "unfinished", "5": "found", "6": "none"})
    store = Store()
    asyncio.run(run.run_cart(store, found, asyncio.Event(), status=lambda _: NEW))
    assert store.adds == ["1", "5"]
    if prefer == "buy":
        # Only a certain "not in the stores" goes on to its gate; the rest waits in the report.
        assert [track.key for track, _ in run.download_items()] == ["2"]
        assert [run.dispositions[key].kind for key in "346"] == ["choose", "search_not_started", "neither"]
        assert replayable(run) == ("4",)
        run.resume()
        assert run.search_keys() == ("4",)  # the others have their answer


def test_three_hundred_gates_run_in_batches_and_a_lost_browser_leaves_the_rest_not_started(tmp_path):
    """The hold store refuses more than 256 holds at once; a run never holds more than its batch."""
    def gates(prefix, count):
        return [row(n, gate=f"https://hypeddit.com/track/{prefix}{n}") for n in range(1, count + 1)]

    path = tmp_path / "holds.sqlite3"
    run = new_run(gates("a", 300), tmp_path, ledger=AcquireLedger(path))
    sizes = []
    while items := run.download_items():
        sizes.append(len(items))
        assert len(run.ledger.holds.snapshot()[0]) == len(items)
        for track, _ in items:
            record(run, track.key, "downloaded")
        run.seal_gates()
    assert sum(sizes) == 300 and set(sizes) == {8, 4}
    assert {d.kind for d in run.dispositions.values()} == {"downloaded"}

    rows = gates("b", 300) + [row(301), row(302, store=True)]
    rows[300].track.downloadable = rows[300].track.has_downloads_left = True
    run = new_run(rows, tmp_path, ledger=AcquireLedger(path))
    for track, _ in run.download_items():
        record(run, track.key, "downloaded")
    items = run.download_items()
    record(run, items[0][0].key, "failed", "browser")
    record(run, items[1][0].key, "cancelled")
    run.seal_gates()
    # SoundCloud's own free download needs no browser; every gate left does, and waits.
    assert [track.key for track, _ in run.download_items()] == ["301"]
    record(run, "301", "downloaded")
    store = Store()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
    run.stop()
    assert run.browser_missing and not store.requests
    kinds = [d.kind for d in run.dispositions.values()]
    assert kinds.count("downloaded") == 9 and kinds.count("store_not_started") == 1
    assert kinds.count("gate_not_started") == 286 and kinds.count("gate_report") == 6  # their batch never answered
    assert len(replayable(run)) == 287
    run.resume()
    assert [track.key for track, _ in run.download_items()] == ["9", "10", *map(str, range(17, 23))]


def test_more_store_tracks_than_the_hold_store_takes_go_in_batches(tmp_path):
    rows = [row(n, store=True) for n in range(1, 301)]
    ledger = AcquireLedger(tmp_path / "holds.sqlite3")
    ledger.holds.reserve([(f"old{n}", "cart", digest("old", str(n))) for n in range(200)])
    run, store, seen = new_run(rows, tmp_path, ledger=ledger), Store(), []

    class Progress(Store):
        async def run_batch(self, requests, cancel, *, progress, **options):
            progress(CartProgress("adding", len(requests), len(requests)))
            return await store.run_batch(requests, cancel, **options)

    asyncio.run(run.run_cart(Progress(), rows, asyncio.Event(), status=lambda _: NEW, progress=seen.append))
    assert [len(batch) for batch in store.requests] == [50] * 6 and len(store.adds) == 300
    assert [(p.completed, p.total) for p in seen] == [(done, 300) for done in range(50, 301, 50)]
    assert {d.kind for d in run.dispositions.values()} == {"in_cart"}


def test_the_one_question_offers_gates_a_person_can_finish_and_the_store_instead(tmp_path):
    urls = [GATE, "https://hypeddit.com/track/b", "https://wump.io/x", "https://hypeddit.com/track/d"]
    rows = [row(n, gate=url, store=n != 2) for n, url in enumerate(urls, 1)]
    run = new_run(rows, tmp_path)
    run.download_items()
    for key, group, sent in (("1", "captcha", False), ("2", "auth", False), ("3", "captcha", False), ("4", "manual", True)):
        record(run, key, "failed", group, sent=sent)
    run.seal_gates()
    waiting = run.person_keys()
    assert waiting == ("1", "2")  # no driver opens wump.io, so "3" goes on; "4" may have been sent already
    assert run.cart_keys(waiting) == ("1",)
    run.buy_instead(run.cart_keys(waiting))
    store = Store()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
    assert store.adds == ["1", "3"]
    run.open_gates(run.person_keys())
    assert [track.key for track, _ in run.download_items()] == ["2"]


def test_gates_wait_until_the_person_agrees_and_free_downloads_do_not(tmp_path):
    rows = [row(1, gate=GATE, store=True), row(2)]
    rows[1].track.downloadable = rows[1].track.has_downloads_left = True
    run = new_run(rows, tmp_path)
    assert run.needs_consent and not new_run(rows[1:], tmp_path).needs_consent
    assert not new_run(rows, tmp_path, routes="cart").needs_consent
    run.declined = True
    assert [track.key for track, _ in run.download_items()] == ["2"]
    store = Store()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
    assert run.dispositions["1"].kind == "gate_not_started" and not store.requests


def test_a_gate_found_behind_a_hub_waits_for_the_agreement_and_gets_its_own_hold(tmp_path):
    free = row(1)
    free.track.downloadable = free.track.has_downloads_left = True
    run = new_run([free], tmp_path, ledger=AcquireLedger(tmp_path / "holds.sqlite3"))
    assert run.download_items()[0][1] is None and not run.needs_consent
    run.record_download(DownloadEvent("op", "metadata", key="1", fields={"purchase_url": GATE}))
    record(run, "1", "failed", "agreement")
    run.seal_gates()
    assert run.dispositions["1"].kind == "gate_not_started" and run.needs_consent
    assert run.ledger.holds.snapshot()[0] == {}
    run.resume()
    assert run.download_items()[0][1] == GATE
    # A gate found while it runs is held before anything can be sent to it.
    run.ledger.holds.forget("1")
    run = new_run([free], tmp_path, ledger=run.ledger)
    run.download_items()
    run.record_download(DownloadEvent("op", "metadata", key="1", fields={"purchase_url": GATE}))
    run.record_download(DownloadEvent("op", "gate_write", key="1", fields={"url": GATE}))
    assert run.dispositions["1"].unproven and len(run.ledger.holds.snapshot()[0]) == 1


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


def test_the_way_to_the_store_is_tied_to_the_gate_discovered_during_expansion(tmp_path):
    original = row(1, gate="https://unknown.example/wrapper", store=True)
    run = new_run([original], tmp_path)
    run.download_items()
    run.record_download(DownloadEvent("op", "metadata", key="1", fields={"purchase_url": GATE}))
    run.record_download(DownloadEvent("op", "failed", key="1", group="gone"))
    store = Store()

    async def execute():
        await run.run_cart(store, [original], asyncio.Event(), status=lambda _: NEW)
        assert store.adds == []
        await run.run_cart(store, [row(1, gate=GATE, store=True)], asyncio.Event(),
                           status=lambda _: NEW)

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
    run.resume()
    asyncio.run(run.run_cart(resumed, rows, asyncio.Event(), status=status))
    assert resumed.requests == [("4",)]
    assert run.download_items() == []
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
    assert "as 2" in another.dispositions["7"].cart.reason
    assert "as 3" in another.dispositions["8"].cart.reason
    unknown = new_run([row(3, store=True)], tmp_path, ledger=run.ledger)
    assert unknown.dispositions["3"].kind == "cart_uncertain"


def test_before_approval_disconnect_can_resume_and_ledger_refuses_overflow(tmp_path, monkeypatch):
    rows = [row(1, store=True)]
    run = new_run(rows, tmp_path)

    class Missing(Store):
        async def run_batch(self, *args, **kwargs):
            raise ExtensionMissing("browser not connected")

    status = lambda _: NEW  # noqa: E731
    asyncio.run(run.run_cart(Missing(), rows, asyncio.Event(), status=status))
    assert run.browser_missing and replayable(run) == ("1",)

    store = Store()
    run.resume()
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=status))
    assert store.adds == ["1"]
    monkeypatch.setattr(acquire, "SESSION_LIMIT", 20)
    rows = [row(key, store=True) for key in range(10, 30)]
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


def test_one_cart_request_per_track_with_bandcamp_first_and_only_the_ticked_stores():
    from dj_digger.services.acquire import cart_requests

    item = row(9, store=True)
    bp = "beatport", item.track.extra_links[0][0]
    bc = "bandcamp", "https://artist.bandcamp.com/track/nine"
    item.track.store_links = ((bc[1], "certain"),)
    item.records = categorise(item.track)
    for stores in ((), ("beatport", "bandcamp"), ("gate",)):
        assert [r.links for r in cart_requests([item], stores)] == [(bc, bp)]
    for target in (bp, bc):
        assert [r.links for r in cart_requests([item, row(8)], [target[0]])] == [(target,), ()]
    first = next(r for r in item.records if r.category == "beatport")
    item.records.extend([first, replace(first, link_url=first.link_url + "0")])
    request, = cart_requests([item, item], ("beatport",))
    assert request.links == (bp, ("beatport", first.link_url + "0"))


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


FREE = "https://bandcamp.com/download?fsig=0a&id=1"


class GivesAway(Store):
    """A store whose pages give the track away; ``sold`` ones can also be bought."""

    def __init__(self, free, sold):
        super().__init__()
        self.free, self.sold = free, sold

    async def run_batch(self, requests, cancel, *, approve, on_click, on_result, **options):
        self.requests.append(tuple(request.track.key for request in requests))
        items = [replace(candidate(request), free=self.free) for request in requests] if self.sold else []
        plan = await approve(CartPlan(tuple(items)))
        results = [] if self.sold else [
            CartResult(r.track.key, r.track.label, "bandcamp", "skipped", "no Buy button", "unavailable", free=self.free,
                       absent=self.free == "email") for r in requests]
        for item in plan.items:
            on_click(item, None)
            self.adds.append(item.track_key)
            results.append(CartResult(item.track_key, item.track_label, item.store, "added", add_attempted=True))
            on_result(results[-1])
        return CartBatchOutcome(plan.results + tuple(results))


@pytest.mark.parametrize(("options", "sold", "fetched"), [
    ({}, True, True), ({}, False, True),
    # Asked to buy, or only for the cart: what can be bought is bought.
    ({"prefer": "buy"}, True, False), ({"routes": "cart"}, True, False),
    ({"prefer": "buy"}, False, True), ({"routes": "cart"}, False, True),
])
def test_a_file_a_store_page_gives_away_is_downloaded_once(tmp_path, options, sold, fetched):
    rows = [row(1, store=True)]
    run = new_run(rows, tmp_path, **options)
    run.declined = run.browser_missing = False
    store = GivesAway(FREE, sold)
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
    if not fetched:
        assert store.adds == ["1"] and not run.downloads_waiting()
        return
    run.declined = True  # no gate, so nothing to agree to
    assert not store.adds and not run.needs_consent and run.downloads_waiting(given_away=True) == ("1",)
    assert [url for _track, url in run.download_items(True)] == [FREE]
    record(run, "1", "failed", "protocol")
    run.seal_gates()
    # It did not come: bought when it can be, and never fetched in a circle.
    asyncio.run(run.run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))
    assert not run.downloads_waiting() and len(store.requests) == 2
    assert run.dispositions["1"].kind == ("in_cart" if sold else "store_report")


def test_a_file_bandcamp_only_emails_is_bought_or_told(tmp_path):
    rows = [row(1, store=True)]
    for sold, kind in ((True, "in_cart"), (False, "store_report")):
        run = new_run(rows, tmp_path)
        asyncio.run(run.run_cart(GivesAway("email", sold), rows, asyncio.Event(), status=lambda _: NEW))
        assert run.dispositions["1"].kind == kind and run.by_email == {"1"} and not run.downloads_waiting()


def test_only_the_given_away_files_leave_before_the_gates(tmp_path):
    rows = [row(1, gate=GATE), row(2, store=True)]
    run = new_run(rows, tmp_path, prefer="buy")
    asyncio.run(run.run_cart(GivesAway(FREE, False), rows, asyncio.Event(), status=lambda _: NEW))
    assert run.downloads_waiting() == ("1", "2") and run.downloads_waiting(given_away=True) == ("2",)
    assert [track.key for track, _url in run.download_items(True)] == ["2"]
    record(run, "2", "downloaded")
    assert run.dispositions["2"].kind == "downloaded" and run.dispositions["1"].kind == "gate_ready"


def link_row(key, *links):
    track = Track(str(key), f"https://soundcloud.com/test/{key}", id=key, purchase_url=links[0],
                  extra_links=[(url, "Buy") for url in links[1:]])
    return Row(key, track, categorise(track))


@pytest.mark.parametrize("options, bought", [({}, True), ({"stores": ["bandcamp"]}, False), ({"routes": "download"}, False)])
def test_a_store_link_found_behind_a_hub_is_bought_in_the_same_run(tmp_path, options, bought):
    run = new_run([link_row(1, "https://unknown.example/wrapper")], tmp_path, **options)
    run.download_items()
    fields = {"purchase_url": "https://www.beatport.com/track/x/1", "extra_links": []}
    run.record_download(DownloadEvent("op", "metadata", key="1", fields=fields))
    record(run, "1", "no_download")
    store = Store()
    asyncio.run(run.run_cart(store, [link_row(1, fields["purchase_url"])], asyncio.Event(), status=lambda _: NEW))
    assert store.adds == (["1"] if bought else [])


@pytest.mark.parametrize("search", [True, False])
def test_a_label_page_is_searched_and_not_bought_from(tmp_path, search):
    rows = [link_row(1, "https://night.bandcamp.com"), link_row(2, GATE, "https://www.beatport.com/label/night/7")]
    run = AcquireRun(rows, order=(), source="crate", generation="gen", directory=tmp_path, status=lambda _: NEW,
                     ledger=AcquireLedger(), prefer="buy", search=search)
    # Without a search the cart's own look at that page is the only chance.
    assert tuple(run.roles.values()) == (("neither", "gate_only") if search else ("store_only", "both"))
    assert run.search_keys() == (("1", "2") if search else ())


def test_a_gate_that_said_no_gets_only_its_store_search_again(tmp_path):
    rows = [row(1, gate=GATE), row(2, gate="https://hypeddit.com/track/b")]
    run = new_run(rows, tmp_path)
    run.download_items()
    record(run, "1", "failed", "gone")
    record(run, "2", "failed", "rejected")
    run.searched(rows[:1], {"1": "unfinished"})  # the search stopped before the second track
    run.stop()
    assert replayable(run) == ("1", "2")
    run.resume()
    assert run.download_items() == [] and run.search_keys() == ("1", "2")


def write(run, key, url):
    run.record_download(DownloadEvent("op", "gate_write", key=key, fields={"url": url}))


def test_a_gate_is_used_once_in_a_run(tmp_path):
    rows = [row(1, gate=GATE), row(2, gate=GATE + "?utm=x"), row(3, gate="https://hypeddit.com/track/b"),
            *(row(n, gate=f"https://hypeddit.com/track/o{n}") for n in range(4, 9)), row(9, gate=GATE)]
    run = new_run(rows, tmp_path)
    assert len(run.download_items()) == 8
    write(run, "1", GATE)
    record(run, "1", "downloaded", sent=True)
    with pytest.raises(HoldUnavailable):
        write(run, "2", GATE)
    record(run, "2", "failed", "other")
    # A gate that took nothing is still free for another track.
    write(run, "3", "https://hypeddit.com/track/b")
    record(run, "3", "failed", "rejected")
    write(run, "4", "https://hypeddit.com/track/b")
    for key in "45678":
        record(run, key, "downloaded")
    assert run.download_items() == []
    kinds = {key: d.kind for key, d in run.dispositions.items()}
    assert kinds["2"] == kinds["9"] == "shared_gate" and run.shared == {"2": "1", "9": "1"}
    assert kinds["3"] == "refused" and run.ledger.holds.snapshot()[0] == {}


@pytest.mark.parametrize("order", ["21", "12"])
def test_a_refused_gate_goes_back_to_the_track_that_waited_for_it(tmp_path, order):
    run = new_run([row(1, gate=GATE), row(2, gate=GATE)], tmp_path)
    assert len(run.download_items()) == 2
    write(run, "1", GATE)
    with pytest.raises(HoldUnavailable):
        write(run, "2", GATE)
    for key in order:
        record(run, key, "failed", "rejected" if key == "1" else "other")
    assert [track.key for track, _ in run.download_items()] == ["2"]
    write(run, "2", GATE)
    record(run, "2", "downloaded", sent=True)
    assert run.download_items() == []
    assert {key: d.kind for key, d in run.dispositions.items()} == {"1": "refused", "2": "downloaded"}


def test_a_link_that_lands_on_a_gate_used_already_holds_nothing(tmp_path):
    link = "https://hypeddit.com/track/abc"
    run = new_run([row(1, gate=GATE), row(2, gate=link)], tmp_path)
    run.download_items()
    write(run, "1", GATE)
    record(run, "1", "downloaded", sent=True)
    run.record_download(DownloadEvent("op", "gate_no_write", key="2"))
    watch = _TabWatch({"2": (run.rows["2"].track, link)}, tmp_path, Event(), {}, bind=lambda key, url: write(run, key, url))
    with pytest.raises(GateUnavailable):
        watch.reserve("2", GATE)
    record(run, "2", "failed", "protocol")
    assert run.dispositions["2"].kind == "shared_gate" and run.ledger.holds.snapshot()[0] == {}


def test_a_track_bought_already_keeps_no_hold(tmp_path):
    class Bought(Store):
        async def run_batch(self, requests, cancel, *, approve, on_click, on_result, **options):
            item, = (await approve(CartPlan((candidate(requests[0]),)))).items
            on_click(item, None)
            on_result(CartResult(item.track_key, item.track_label, item.store, "skipped", "bought already",
                                 "unavailable", add_attempted=True))
            return CartBatchOutcome(())

    ledger = AcquireLedger(tmp_path / "holds.sqlite3")
    run = new_run([row(1, store=True)], tmp_path, ledger=ledger)
    asyncio.run(run.run_cart(Bought(), run.rows.values(), asyncio.Event(), status=lambda _: NEW))
    assert run.dispositions["1"].kind == "store_report" and not run.retry_keys()
    assert ledger.holds.snapshot()[0] == {}


@pytest.mark.parametrize("still_there, kind, reason", [
    (True, "in_cart", ""), (False, "duplicate", acquire.ADDED_EARLIER)])  # gone: removed, or paid for
def test_a_second_click_does_not_call_a_track_its_own_duplicate(tmp_path, still_there, kind, reason):
    ledger, rows = AcquireLedger(tmp_path / "holds.sqlite3"), [row(1, store=True)]
    store = Store()
    asyncio.run(new_run(rows, tmp_path, ledger=ledger).run_cart(store, rows, asyncio.Event(), status=lambda _: NEW))

    class Again(Store):
        async def run_batch(self, requests, cancel, *, approve, on_result, **options):
            plan = await approve(CartPlan((replace(candidate(requests[0]), already_in_cart=still_there),)))
            for item in plan.items:
                on_result(CartResult(item.track_key, item.track_label, item.store, "already_in_cart"))
            return CartBatchOutcome(plan.results)

    run = new_run(rows, tmp_path, ledger=ledger)
    asyncio.run(run.run_cart(Again(), rows, asyncio.Event(), status=lambda _: NEW))
    assert (run.dispositions["1"].kind, run.dispositions["1"].cart.reason) == (kind, reason)
