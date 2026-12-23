"""Offline restart and concurrency coverage for durable acquisition holds."""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from types import SimpleNamespace

import pytest
from test_acquire import Store, candidate, new_run, row
from test_cart import track
from test_cart_versions import MIXES, ReleasePage
from test_cart_versions import shop as release_shop

from dj_digger.automation_errors import AutomationError
from dj_digger.cart_models import CartBatchOutcome, CartPlan
from dj_digger.gate_models import (
    GateAuthenticationRequired,
    GateGone,
    GateSocialActionsDisabled,
    mark_gate_write,
)
from dj_digger.gates import browser
from dj_digger.gates.providers import _post_unlock
from dj_digger.models import NEW, Cancelled, LinkRecord
from dj_digger.rows import Row
from dj_digger.services import acquire_holds
from dj_digger.services.acquire import AcquireLedger, replayable
from dj_digger.services.acquire_holds import (
    AcquireHolds,
    HoldUnavailable,
    gate_target,
    product_target,
)
from dj_digger.services.downloads import DownloadRequest, DownloadWorkflow
from dj_digger.services.runtime import ApplicationServices
from dj_digger.state import TrackState
from dj_digger.stores import bandcamp, beatport
from dj_digger.webext.link import ExtensionMissing

GATE = "https://hypeddit.com/track/private-artist?token=sensitive-query"
shop = release_shop


def services_at(tmp_path):
    return ApplicationServices(state=TrackState(tmp_path / "library.db"))


def run_gates(services, run, client):
    items = run.download_items()
    if items:
        handle = services.operations.start("Downloading")
        workflow = DownloadWorkflow(
            services.downloads, DownloadRequest("", run.generation, run.directory, 1), handle,
            client=lambda: client(handle.cancel), config=services.config, emit=run.record_download,
            prerequisites=lambda *_: [], acquire=True,
        )
        try:
            workflow.run_batch(items)
        finally:
            run.seal_gates()
            services.operations.finish(handle)
    return items


def test_published_gate_file_survives_missing_library_record_with_its_hold(tmp_path, monkeypatch, caplog):
    holds = tmp_path / "holds.sqlite3"
    selected = row(1, gate=GATE, store=True)
    path = tmp_path / "published.wav"

    def publish(*args, **kwargs):
        mark_gate_write(GATE)
        path.write_bytes(b"audio")
        return path

    def fail_record(*args):
        raise OSError("library unavailable")

    with services_at(tmp_path) as app:
        monkeypatch.setattr(app.downloads.state, "set_local_file", fail_record)
        run = new_run([selected], tmp_path, ledger=AcquireLedger(holds))
        assert run_gates(app, run, lambda _: SimpleNamespace(download_track=publish))
        event = run.dispositions["1"].download
        assert (event.kind, event.path) == ("unrecorded", path)
        assert path.read_bytes() == b"audio" and str(path) not in caplog.text
        assert run.handoff_urls() == ((), 0) and replayable(run) == ()
        assert not new_run([selected], tmp_path, ledger=AcquireLedger(holds)).download_items()


@pytest.mark.parametrize("error", [Cancelled, OSError])
def test_cancel_or_lost_http_reply_holds_track_and_gate_alias_after_restart(tmp_path, error):
    holds = tmp_path / "holds.sqlite3"
    selected = row(1, gate=GATE, store=True)
    selected.track.id = None
    selected.track.permalink_url = "https://soundcloud.com/private-person/private-song"
    selected.track.title = "PRIVATE TRACK LABEL"
    sent = []

    class Provider:
        def __init__(self, cancel):
            self.cancel = cancel

        def download_track(self, *_args, **_kwargs):
            def post(_url, **_options):
                sent.append("POST")
                if error is Cancelled:
                    self.cancel.set()
                # Check persistence through a fresh connection before simulating the lost reply.
                assert len(AcquireHolds(holds).snapshot()[0]) == 1
                raise error()
            _post_unlock(SimpleNamespace(post=post), {}, {}, 1)

    with services_at(tmp_path) as app:
        run = new_run([selected], tmp_path, ledger=AcquireLedger(holds))
        assert run_gates(app, run, Provider)
        disposition = run.dispositions[selected.track.key]
        assert disposition.kind == "gate_report" and disposition.unproven
        assert (disposition.download.kind, disposition.download.group) == (
            ("cancelled", "") if error is Cancelled else ("failed", "gate_effect_unknown")
        )
        assert run.handoff_urls() == ((), 0) and replayable(run) == ()
        assert not run.download_items(resume=True)
    with services_at(tmp_path) as restarted:
        same_track = new_run([selected], tmp_path, ledger=AcquireLedger(holds))
        assert run_gates(restarted, same_track, Provider) == []
        held = same_track.dispositions[selected.track.key]
        assert not held.unproven and not held.download.operation_id
        alias = row(2, gate="https://www.hypeddit.com/track/private-artist/?another=token")
        alias_run = new_run([alias], tmp_path, ledger=AcquireLedger(holds))
        assert run_gates(restarted, alias_run, Provider) == []
        store = Store()
        asyncio.run(same_track.run_cart(store, [selected], asyncio.Event(), status=lambda _: NEW))
        assert not store.requests
    assert sent == ["POST"]
    contents = holds.read_bytes()
    for value in (b"https://", b"private-person", b"sensitive-query", b"PRIVATE TRACK LABEL"):
        assert value not in contents
    if os.name != "nt":
        assert holds.stat().st_mode & 0o777 == 0o600


def test_browser_transport_after_binding_is_unknown_only_in_acquisition(tmp_path, monkeypatch):
    holds = tmp_path / "holds.sqlite3"
    selected = row(1, gate=GATE, store=True)
    landing = "https://hypeddit.com/track/redirected"
    calls = []

    class Provider:
        def __init__(self, _cancel):
            pass

        def download_track(self, *_args, **_kwargs):
            raise GateAuthenticationRequired("browser sign-in required")

    def lost(_items, _directory, _cancel, *, bind, **_kwargs):
        calls.append(bind is not None)
        if bind is not None:
            bind("1", landing)
            assert gate_target(landing) in AcquireHolds(holds).snapshot()[1]
        raise AutomationError("browser reply lost")

    monkeypatch.setattr(browser, "download_hypeddit_batch_in_browser", lost)
    with services_at(tmp_path) as app:
        run = new_run([selected], tmp_path, ledger=AcquireLedger(holds))
        assert run_gates(app, run, Provider)
        disposition = run.dispositions["1"]
        assert disposition.kind == "gate_report" and disposition.unproven
        assert disposition.download.group == "gate_effect_unknown"
        assert disposition.download.message.startswith("The browser did not confirm the gate outcome")
        assert run.handoff_urls() == ((), 0) and replayable(run) == ()
        assert not run.download_items(resume=True)
        store = Store()
        asyncio.run(run.run_cart(store, [selected], asyncio.Event(), status=lambda _: NEW, allow_gone=True))
        assert not store.requests

        alias = row(2, gate=landing)
        restarted = new_run([alias], tmp_path, ledger=AcquireLedger(holds))
        assert not run_gates(app, restarted, Provider)
        held = restarted.dispositions["2"]
        assert held.kind == "gate_report" and not held.unproven and not held.download.operation_id

        events = []
        handle = app.operations.start("Downloading")
        try:
            workflow = DownloadWorkflow(
                app.downloads, DownloadRequest("", "gen", tmp_path, 1), handle,
                client=lambda: Provider(handle.cancel), config=app.config, emit=events.append,
                prerequisites=lambda *_: [],
            )
            workflow.run_batch([(selected.track, GATE)])
        finally:
            app.operations.finish(handle)
    assert calls == [True, False]
    failed, = (event for event in events if event.kind == "failed")
    assert failed.group == "protocol" and failed.message.startswith("browser reply lost")


def test_proven_pre_dispatch_denial_releases_only_its_own_hold(tmp_path):
    path = tmp_path / "holds.sqlite3"
    selection = [row(1, gate=GATE)]
    calls = []

    class Denied:
        def __init__(self, _cancel):
            pass

        def download_track(self, *_args, **_kwargs):
            calls.append(1)
            def guard():
                assert run.dispositions["1"].unproven  # bound before the consent recheck
                raise GateSocialActionsDisabled("consent withheld before any submission")

            _post_unlock(object(), {}, {}, 1, gate_url=GATE, guard=guard)

    for _ in range(2):
        with services_at(tmp_path) as app:
            run = new_run(selection, tmp_path, ledger=AcquireLedger(path))
            assert run_gates(app, run, Denied)
            assert AcquireHolds(path).snapshot()[0] == {}
            disposition = run.dispositions["1"]
            assert disposition.kind == "gate_report" and not disposition.unproven
            assert disposition.download.operation_id and disposition.download.group == "consent"
    assert calls == [1, 1]


def test_pre_write_gone_cannot_fall_back_to_cart_when_hold_release_fails(tmp_path, monkeypatch):
    class Gone:
        def __init__(self, _cancel):
            pass

        def download_track(self, *_args, **_kwargs):
            raise GateGone("gate read returned 410")

    selected = row(1, gate=GATE, store=True)
    with services_at(tmp_path) as app:
        run = new_run([selected], tmp_path)
        monkeypatch.setattr(run.ledger.holds, "release", lambda _: False)
        assert run_gates(app, run, Gone)
        disposition = run.dispositions["1"]
        assert disposition.kind == "gate_report" and disposition.unproven
        assert disposition.download.group == "gone" and run.ledger.holds.snapshot()[0]
        assert run.handoff_urls() == ((), 0) and replayable(run) == ()
        store = Store()
        asyncio.run(run.run_cart(store, [selected], asyncio.Event(), status=lambda _: NEW, allow_gone=True))
        assert not store.requests


def test_a_person_can_try_a_held_gate_again_after_a_restart(tmp_path):
    path = tmp_path / "holds.sqlite3"
    AcquireHolds(path).reserve([("1", "gate", gate_target(GATE)), ("9", "gate", gate_target("https://hypd.it/other"))])
    selection = [row(1, gate=GATE), row(2, gate="https://gaterush.me/free")]
    sent = []

    class Client:
        def __init__(self, _cancel):
            pass

        def download_track(self, track, *_args, **_kwargs):
            sent.append(track.key)
            published = tmp_path / f"{track.key}.wav"
            published.write_bytes(b"audio")
            return published

    with services_at(tmp_path) as app:
        run = new_run(selection, tmp_path, ledger=AcquireLedger(path))
        run_gates(app, run, Client)
        assert sent == ["2"] and run.retry_keys() == ("1",)
        run.retry_held()
        assert run.retry_keys() == () and replayable(run) == ("1",)
        assert len(AcquireHolds(path).snapshot()[0]) == 1  # another track's hold stays
        [(again, _url)] = run.download_items(resume=True)
        assert again.key == "1" and len(AcquireHolds(path).snapshot()[0]) == 2


def store_row(shop, key, index):
    local = track(f"Signal ({MIXES[index]})", artist="Other Artist" if index == 2 else "Test Artist")
    local.id = key
    return Row(index, local, [LinkRecord(shop.store, local, shop.tracks[index], "")])


def test_lost_add_is_persisted_before_dispatch_and_aliases_stay_held_after_restart(shop, monkeypatch, tmp_path):
    path = tmp_path / "holds.sqlite3"
    selection = [store_row(shop, 1, 0)]

    async def pages(_count):
        return [ReleasePage(shop), ReleasePage(shop)]

    async def lost(*_args):
        assert len(AcquireHolds(path).snapshot()[0]) == 1
        raise ExtensionMissing("reply lost after Add")

    monkeypatch.setattr(beatport, "verify_click_async", lost)
    monkeypatch.setattr(bandcamp, "_verify_bandcamp_click_async", lost)
    with services_at(tmp_path) as app:
        monkeypatch.setattr(app.cart, "_work_pages", pages)
        run = new_run(selection, tmp_path, ledger=AcquireLedger(path))
        asyncio.run(run.run_cart(app.cart, selection, asyncio.Event(), status=lambda _: NEW))
        assert run.dispositions["1"].cart.add_attempted

    reads = []

    class OtherAccount(Store):
        async def run_batch(self, requests, cancel, *, approve, **_options):
            plan = await approve(CartPlan(tuple(
                replace(candidate(request, product_id="100001"), already_in_cart=True)
                for request in requests
            )))
            assert not plan.items
            return CartBatchOutcome(plan.results)

        async def reconcile(self, *_args):
            reads.append("read")

    with services_at(tmp_path) as restarted:
        alias = store_row(shop, 2, 0)
        ledger = AcquireLedger(path)
        same = new_run(selection, tmp_path, ledger=ledger)
        asyncio.run(same.reconcile(OtherAccount(), asyncio.Event()))
        assert not reads
        current = new_run([alias], tmp_path, ledger=ledger)
        asyncio.run(current.run_cart(OtherAccount(), [alias], asyncio.Event(), status=lambda _: NEW))
        assert current.dispositions["2"].cart.code == "pending_review"
        monkeypatch.setattr(restarted.cart, "_work_pages", pages)
        asyncio.run(same.run_cart(restarted.cart, selection, asyncio.Event(), status=lambda _: NEW))
    assert shop.added_ids == ["100001"]
    assert len(AcquireHolds(path).snapshot()[0]) == 1


def test_mixed_conflicts_are_distinct_and_terminal_in_combined_report(shop, monkeypatch, tmp_path):
    selection = [store_row(shop, i + 1, i) for i in range(3)]

    async def pages(_count):
        return [ReleasePage(shop), ReleasePage(shop)]

    with services_at(tmp_path) as app:
        session = app.cart
        original = session.run_batch

        async def batch(requests, cancel, *, approve, **kwargs):
            async def change_after_approval(plan):
                approved = await approve(plan)
                shop.drift_by_product = {1: "id", 2: "price"}
                return approved
            return await original(requests, cancel, approve=change_after_approval, **kwargs)

        monkeypatch.setattr(session, "_work_pages", pages)
        monkeypatch.setattr(session, "run_batch", batch)
        run = new_run(selection, tmp_path, ledger=AcquireLedger(tmp_path / "holds.sqlite3"))
        asyncio.run(run.run_cart(session, selection, asyncio.Event(), status=lambda _: NEW))
    assert shop.added_ids == ["100001"]
    assert replayable(run) == ()
    assert run.dispositions["2"].cart.code == "unsafe_match"
    assert "ID or identity" in run.dispositions["2"].cart.reason
    assert run.dispositions["3"].cart.code == "price_conflict"
    assert "price or currency" in run.dispositions["3"].cart.reason
    assert not any(run.dispositions[key].cart.add_attempted for key in ("2", "3"))
    assert not any(run.dispositions[key].cart.retryable for key in ("2", "3"))
    assert AcquireHolds(tmp_path / "holds.sqlite3").snapshot()[0] == {}


def test_cross_connection_collision_capacity_and_owner_only_release(tmp_path, monkeypatch):
    path = tmp_path / "holds.sqlite3"
    store = AcquireHolds(path)
    target = product_target("beatport", "100001")
    assert store.snapshot()[0] == {}
    ready = Barrier(2)

    def reserve(key):
        ready.wait()
        return AcquireHolds(path).reserve([(key, "cart", target)])[0]

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(reserve, ["first", "second"]))
    [winner] = [hold for hold in results if hold]
    store.release(replace(winner, token="0" * 32))
    assert len(store.snapshot()[0]) == 1
    monkeypatch.setattr(acquire_holds, "LEDGER_LIMIT", 2)
    with pytest.raises(HoldUnavailable, match="full"):
        store.reserve([("a", "gate", gate_target(GATE)), ("b", "cart", product_target("bandcamp", "2"))])
    assert len(store.snapshot()[0]) == 1  # the attempted batch rolled back in full
    store.release(winner)
    assert store.snapshot()[0] == {}


@pytest.mark.parametrize("block", ["corrupt", "unavailable", "full"])
def test_unusable_holds_block_gate_and_cart_mutations(tmp_path, monkeypatch, block):
    path = tmp_path / "holds.sqlite3"
    if block == "corrupt":
        path.write_bytes(b"not sqlite")
        path.chmod(0o600)
    elif block == "unavailable":
        path.mkdir()
    else:
        monkeypatch.setattr(acquire_holds, "LEDGER_LIMIT", 1)
        AcquireHolds(path).reserve([("pending", "cart", product_target("beatport", "123"))])
    selection = [row(1, gate=GATE), row(2, store=True)]
    run = new_run(selection, tmp_path, ledger=AcquireLedger(path))
    assert run.download_items() == []
    store = Store()
    asyncio.run(run.run_cart(store, selection, asyncio.Event(), status=lambda _: NEW))
    assert not store.requests and not store.adds
    assert replayable(run) == ()
