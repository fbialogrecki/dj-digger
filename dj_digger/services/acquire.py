"""Selection, order and evidence of one "Download / add to cart" run.

Keep one AcquireLedger per desktop session and one AcquireRun per click. Point
each launch at the same private SQLite holds file: holds that survive a restart
have no browser or account proof left, so only the person can free them
(retry_held). The backend moves the run forward in passes: download_items() gives
the next batch of gates, whose DownloadWorkflow events go to record_download() and
which seal_gates() closes; run_cart() does the store pass; searched() takes in what a
store search found. Which row waits for which pass is decided here alone:
``prefer`` picks the first route of a track that has both, and the other route
follows once the first one is over with nothing sent (gone, refused, no file, a
gate that gave nothing; or no certain match in the store). A store page that gives
the track away is a download too, taken once at files_waiting(). Never after a sign-in, a
changed price, a fault of this computer or an unknown outcome. stop() leaves the
rest "not started" and resume() takes it up again. The ordered dispositions are
the cumulative report. Never wrap a pass in a browser reconnect/retry loop.
"""

import re
from asyncio import Event
from collections.abc import Callable, Iterable
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from ..automation_errors import AutomationError
from ..cart_models import (
    MANUAL_TABS_MAX,
    CartBatchOutcome,
    CartCancelled,
    CartItem,
    CartPlan,
    CartRequest,
    CartResult,
    CartResultCode,
    ProgressCallback,
)
from ..diagnostics import log_safe_text
from ..links import categorise, names_release, store_for_url
from ..models import GOT, SKIP, Track
from ..paths import data_dir
from ..rows import Row
from ..store_urls import canonical_store_url, is_free_page
from ..webext.handoff import handoff_key
from ..webext.link import ExtensionMissing
from .acquire_holds import (
    AcquireHolds,
    Hold,
    HoldUnavailable,
    digest,
    gate_target,
    product_target,
)
from .downloads import (
    BROWSER_BATCH_MAX,
    DownloadEvent,
    acquisition_download_link,
    downloadable,
    finished_in_browser,
)
from .purchases import CartBrowserSession, CartScope
from .store_search import permitted

StoreKey = tuple[str, str]
Role = Literal["owned", "skip", "gate_only", "store_only", "both", "neither"]
DispositionKind = Literal[
    "owned", "skip", "neither", "gate_ready", "gate_running", "gate_report",
    "downloaded", "gate_not_started", "gone", "refused", "no_download", "store_ready",
    "store_not_started", "store_report", "cart_uncertain", "in_cart", "duplicate",
    "search_not_started", "choose", "shared_gate",
]
Route = Literal["download", "cart", "both"]

STORES = ("bandcamp", "beatport")
# The gate side's certain answers that there is no file to get; the store may follow them.
NO_FILE = frozenset({"gone", "refused", "no_download"})
# A gate that is overloaded or down has not refused anything (gates/providers.py).
_BUSY = re.compile(r"HTTP (?:429|5\d\d)")
# The gate, its file or its server failed; "rejected" gets here only from an overloaded server (after_gate).
# "other" is not one of them: a full disk or an unknown fault says nothing about the gate.
GAVE_NOTHING = frozenset({"protocol", "navigation", "download", "rejected"})
# Gates only a person can finish, asked about once when the run has done everything else.
PERSON_GROUPS = frozenset({"auth", "captcha", "consent", "manual"})
# Store tracks per browser batch: small enough that older holds and a full batch fit the hold store.
CART_CHUNK = 50
# Products one session remembers, so a track is never added twice; the hold store has its own limit.
SESSION_LIMIT = 4096


def cart_requests(rows: Iterable[Row], stores: Iterable[str] = ()) -> list[CartRequest]:
    """One request per track over its store links, Bandcamp first; ``stores`` keeps only the ticked ones."""
    selected = [store for store in STORES if store in stores] or STORES
    unique = {}
    for row in rows:
        unique.setdefault(row.track.key, row)
    return [CartRequest(row.track, tuple(dict.fromkeys(
        (store, r.link_url) for store in selected for r in row.records if r.category == store)))
        for row in unique.values()]


def route(row: Row, status: str, routes: Route = "both", stores: Iterable[str] = ()) -> Role:
    if status == SKIP:
        return "skip"
    if status == GOT or row.track.local_path:
        return "owned"
    gate = routes != "cart" and downloadable(row.track, acquisition_download_link(row.track, row.records))
    store = routes != "download" and bool(cart_requests((row,), stores)[0].links)
    if gate:
        return "both" if store else "gate_only"
    return "store_only" if store else "neither"


def after_gate(event: DownloadEvent) -> DispositionKind:
    if event.kind == "failed" and event.group == "gone":
        return "gone"
    if event.kind == "failed" and event.group == "rejected" and not _BUSY.search(event.message):
        return "refused"
    return {"downloaded": "downloaded", "no_download": "no_download",
            "not_started": "gate_not_started"}.get(event.kind, "gate_report")


def after_cart(result: CartResult) -> DispositionKind:
    if result.status in {"added", "already_in_cart"}:
        return "in_cart"
    if result.code == "cart_unverified":
        return "cart_uncertain"
    if result.code == "duplicate_product":
        return "duplicate"
    if result.retryable:
        return "store_not_started"
    return "store_report"


@dataclass(frozen=True)
class Disposition:
    kind: DispositionKind
    download: DownloadEvent | None = None
    cart: CartResult | None = None
    # This run cannot rule out a gate effect or clear its reservation.
    unproven: bool = False


@dataclass
class _Attempt:
    item: CartItem
    hold: Hold
    scope: CartScope | None = None
    dispatched: bool = False
    result: CartResult | None = None

    @property
    def unresolved(self) -> bool:
        return self.result is None or self.result.code == "cart_unverified"


def _identity(item: CartItem) -> StoreKey:
    return item.store, item.product_id.lstrip("0")


def _page(store: str, url: str) -> str:
    return (canonical_store_url(url, store) or url).partition("?")[0]


def _store_page_aliases(store: str, url: str) -> set[str]:
    canonical = canonical_store_url(url, store)
    key = handoff_key(canonical.partition("?")[0]) if canonical else None
    if not key:
        return set()
    aliases = {digest("page", key)}
    if store == "beatport" and "/track/" in key:
        aliases.add(product_target(store, key.rsplit("/", 1)[-1]))
    return aliases


def _item_result(item: CartItem, code: CartResultCode, reason: str, *, attempted=False) -> CartResult:
    return CartResult(item.track_key, item.track_label, item.store, "skipped", reason, code,
                      add_attempted=attempted)


class AcquireLedger:
    """Bounded session history. Unresolved or completed products are never evicted."""

    def __init__(self, path: Path | None = None):
        self._attempts: dict[StoreKey, _Attempt] = {}
        self._handoff_blocked: set[str] = set()
        self.holds = AcquireHolds(path if path is not None else data_dir() / "acquire-holds.sqlite3")

    def release(self, hold: Hold) -> bool:
        try:
            return self.holds.release(hold)
        except HoldUnavailable:
            # A failed release keeps the durable fence in place.
            return False

    @property
    def full(self) -> bool:
        return len(self._attempts) >= SESSION_LIMIT

    def added(self, product: StoreKey) -> bool:
        attempt = self._attempts.get(product)
        return bool(attempt and attempt.result and attempt.result.status in {"added", "already_in_cart"})

    def unresolved_for(self, key: str) -> CartResult | None:
        for attempt in self._attempts.values():
            if attempt.item.track_key == key and attempt.unresolved:
                return attempt.result or _item_result(
                    attempt.item, "cart_unverified", "approved Add has no result",
                    attempted=attempt.dispatched,
                )
        return None


ADDED_EARLIER = "already added to a cart since dj-digger started"


def unique_products(plan: CartPlan, ledger: AcquireLedger) -> CartPlan:
    """Keep the first preflight-proven store/product identity, including across runs."""
    seen = {key: entry.item for key, entry in ledger._attempts.items()}
    items, results = [], list(plan.results)
    for item in plan.items:
        key = _identity(item)
        if (not key[1] or not item.product_id.isascii() or not item.product_id.isdecimal()
                or not canonical_store_url(item.product_url, item.store)):
            results.append(_item_result(item, "unsafe_match", "no proven store product identity"))
        elif (earlier := seen.get(key)) and earlier.track_key != item.track_key:
            label = log_safe_text(earlier.track_label)[:120]
            results.append(_item_result(item, "duplicate_product", f"same store product as {label}"))
        elif earlier and not item.already_in_cart and ledger.added(key):
            # Gone from the cart since: removed or paid for. Another Add could buy it twice.
            results.append(_item_result(item, "duplicate_product", ADDED_EARLIER))
        else:
            seen[key] = item
            items.append(item)
    if len(seen) > SESSION_LIMIT:
        results.extend(_item_result(item, "ledger_full", "session cart limit reached") for item in items)
        items.clear()
    return CartPlan(tuple(items), tuple(results))


def _replayable(disposition: Disposition) -> bool:
    """Not started, or stopped by a passing fault with proof that nothing was sent."""
    event = disposition.download
    return disposition.kind in {"gate_not_started", "store_not_started", "search_not_started"} or bool(
        disposition.kind == "gate_report" and not disposition.unproven and event and event.operation_id
        and event.kind == "failed" and event.group in {"outdated", "navigation", "download", "rejected", "other"})


def replayable(run: "AcquireRun") -> tuple[str, ...]:
    """Keys an explicit same-session resume runs, in the original order."""
    return tuple(key for key in run.keys if _replayable(run.dispositions[key]))


class AcquireRun:
    def __init__(
        self, rows: Iterable[Row], *, order: Iterable[str], source: str,
        generation: str, directory: Path, status: Callable[[str], str], ledger: AcquireLedger,
        routes: Route = "both", prefer: str = "free", stores: Iterable[str] = (),
        search: bool = True,
    ):
        # Fixed at the click: later filters, settings and selections do not change a run.
        self.routes, self.prefer = routes, prefer
        # Whether the store search is part of the run, and the tracks it has answered for.
        self.search = search and routes != "download"
        self._searched: set[str] = set()
        # The search's answers a gate's own row keeps beside its reason: several matches, or none.
        self.choices: set[str] = set()
        self.unsold: set[str] = set()
        # Store links whose pages did not certainly sell the track; what the search finds takes their place.
        self._refused: dict[str, set[str]] = {}
        self._retried: set[str] = set()
        self.signed_in = True  # to SoundCloud; its own files need that
        # Bandcamp pages that give the proven track away, and the tracks whose file it only sends by email.
        self._free: dict[str, str] = {}
        self.by_email: set[str] = set()
        self.stores = tuple(store for store in STORES if store in stores)
        self.source, self.generation, self.directory = source, generation, directory
        self.ledger = ledger
        self.status = status
        self.rows = {row.track.key: deepcopy(row) for row in rows}
        # A selection can include keys omitted by a filtered order.
        self.keys = tuple(key for key in dict.fromkeys((*order, *self.rows)) if key in self.rows)
        # Which track used a gate address first, and the tracks left out because of it: a gate is used once a run.
        self._gate_users: dict[str, str] = {}
        self.shared: dict[str, str] = {}
        self.roles = {key: self._route(self.rows[key], status) for key in self.keys}
        self.dispositions: dict[str, Disposition] = {}
        self.cart_warnings: list[CartResult] = []
        self.cart_stores: tuple[str, ...] = ()
        self.browser_missing = False
        # The person refused the gate consent: gate rows stay "not started" until they agree.
        self.declined = False
        # Beatport tracks for a playlist instead of the cart, with the requests they came from.
        self._playlist: dict[str, tuple[CartRequest, CartResult]] = {}
        self._gate_links: dict[str, str | None] = {}
        self._gate_holds: dict[str, Hold] = {}
        self._gate_safe: set[str] = set()
        self._gate_handoff_excluded: set[str] = set()
        self._gate_pages: dict[str, set[str | None]] = {}
        self._gate_aliases: dict[str, set[str]] = {}
        self._handoff: dict[str, tuple[str, set[str]]] = {}
        self._handoff_used: set[str] = set()
        try:
            held, self._held_aliases = ledger.holds.snapshot()
        except HoldUnavailable as exc:
            held = {}
            self._held_aliases = set()
            blocked = str(exc)
        else:
            blocked = ""
        self._handoff_available = not blocked
        for key, role in self.roles.items():
            previous = ledger.unresolved_for(key)
            track_key = digest("track", key)
            if track_key in held:
                row = self.rows[key]
                self._held_aliases.add(track_key)
                if url := acquisition_download_link(row.track, row.records):
                    self._held_aliases.add(gate_target(url))
                for store, url in cart_requests((row,))[0].links:
                    self._held_aliases.update(_store_page_aliases(store, url))
            if role in {"owned", "skip"}:
                self.dispositions[key] = Disposition(role)
            elif previous is not None:
                self._record_cart(previous)
            elif kind := held.get(digest("track", key)):
                self._blocked(key, kind, "Previous attempt is held for review")
            elif blocked and role != "neither":
                self._blocked(key, "cart" if role == "store_only" else "gate", blocked)
            else:
                self.dispositions[key] = Disposition(self._first(role))

    def _route(self, row: Row, status: Callable[[str], str]) -> Role:
        role = route(row, status(row.track.key), self.routes, self.stores)
        if role in {"both", "store_only"} and not self._request(row).links:
            return "gate_only" if role == "both" else "neither"
        return role

    def _request(self, row: Row) -> CartRequest:
        """Its store links. An artist's or label's page is not one when the store search, which reads it, can run."""
        request, = cart_requests((row,), self.stores)
        if refused := self._refused.get(row.track.key):
            request = replace(request, links=tuple(
                (store, url) for url, _source in row.track.store_links
                if (store := store_for_url(url)) in (self.stores or STORES) and _page(store, url) not in refused))
        if self.search and permitted(row.track, self.source.startswith("csv:")):
            request = replace(request, links=tuple(
                (store, url) for store, url in request.links if names_release(url, store)))
        return request

    def _first(self, role: Role) -> DispositionKind:
        if role == "both":
            return "gate_ready" if self.prefer == "free" else "store_ready"
        return {"gate_only": "gate_ready", "store_only": "store_ready"}.get(role, role)

    def _change(self, key: str, kind: DispositionKind) -> None:
        self.dispositions[key] = replace(self.dispositions[key], kind=kind)

    def handoff_urls(self) -> tuple[tuple[str, ...], int]:
        """Next distinct public pages in selection order, and total still available."""
        if not self._handoff_available:
            return (), 0
        urls = {}
        for key in self.keys:
            target = self._handoff.get(key)
            if target is None or self.dispositions[key].kind not in {"gate_report", "store_report"}:
                continue
            url, aliases = target
            if self._held_aliases.isdisjoint(aliases) and self.ledger._handoff_blocked.isdisjoint(aliases):
                page = handoff_key(url)
                if page not in self._handoff_used:
                    urls.setdefault(page, url)
        return tuple(urls.values())[:MANUAL_TABS_MAX], len(urls)

    def handoff_consume(self, urls: Iterable[str]) -> None:
        """Remove the confirmed prefix, or the entire submitted batch if delivery is unknown."""
        self._handoff_used.update(page for url in urls if (page := handoff_key(url)))

    def _remember_gate(self, key: str, url: str) -> None:
        self._gate_aliases.setdefault(key, {digest("track", key)}).add(gate_target(url))

    def _blocked(self, key: str, kind: str, message: str) -> None:
        if kind == "gate":
            self.dispositions[key] = Disposition(
                "gate_report", download=DownloadEvent("", "failed", key=key, message=message),
            )
        else:
            self._record_cart(CartResult(key, self.rows[key].track.label, "", "skipped",
                                         message, "pending_review"))

    @property
    def needs_consent(self) -> bool:
        """Whether a gate may open in this run; SoundCloud's own free downloads are no gate."""
        return any(role in {"gate_only", "both"}
                   and (self._gate_links.get(key)
                        or acquisition_download_link(self.rows[key].track, self.rows[key].records))
                   for key, role in self.roles.items())

    def downloads_waiting(self, given_away: bool = False) -> tuple[str, ...]:
        """What the download pass has left, or only the files a store page gave away."""
        return tuple(key for key in self.keys if self.dispositions[key].kind == "gate_ready"
                     and (key in self._free or not given_away))

    def download_items(self, given_away: bool = False, *, limit: int = BROWSER_BATCH_MAX) -> list[tuple[Track, str | None]]:
        """Admit the next batch of the download pass, reserving only its gates; [] once none is left."""
        while ready := self.downloads_waiting(given_away)[:limit]:
            if admitted := self._admit(ready):
                return admitted
        return []

    def _give_away(self, key: str, free: str, instead: bool = True) -> bool:
        """The store gives this track away. True when its file is fetched now: once, and ``instead`` of buying it."""
        if free == "email":
            self.by_email.add(key)
        if not (is_free_page(free) and instead and key not in self._free):
            return False
        self._free[key] = free
        self.dispositions[key] = replace(self.dispositions[key], kind="gate_ready", cart=None)
        return True

    def _admit(self, keys: Iterable[str]) -> list[tuple[Track, str | None]]:
        items = []
        for key in keys:
            row = deepcopy(self.rows[key])
            if (role := self._route(row, self.status)) in {"owned", "skip"}:  # decided while the run was going
                self._change(key, role)
                continue
            url = self._free.get(key) or acquisition_download_link(row.track, row.records)
            if url and (user := self._gate_users.get(gate_target(url), key)) != key:
                self.shared[key] = user
                self._change(key, "shared_gate")
                continue
            if url and key not in self._free and (self.browser_missing or self.declined):
                # Any gate may need the browser: once the link is gone, the rest waits.
                self._change(key, "gate_not_started")
                continue
            items.append((row.track, url))
        entries = [(track.key, "gate", gate_target(url)) for track, url in items if url]
        if entries:
            try:
                claimed = self.ledger.holds.reserve(entries)
            except HoldUnavailable as exc:
                for key, _, _ in entries:
                    self._blocked(key, "gate", str(exc))
            else:
                for (key, _, _), hold in zip(entries, claimed, strict=True):
                    if hold is None:
                        self._blocked(key, "gate", "Previous gate attempt is held for review")
                    else:
                        self._gate_holds[key] = hold
        admitted = []
        for track, url in items:
            if url and track.key not in self._gate_holds:
                continue
            self._gate_links[track.key] = url
            self._gate_handoff_excluded.discard(track.key)
            self._gate_pages.pop(track.key, None)
            if url:
                self._remember_gate(track.key, url)
            self.dispositions[track.key] = Disposition("gate_running", cart=self.dispositions[track.key].cart)
            admitted.append((track, url))
        return admitted

    def record_download(self, event: DownloadEvent) -> None:
        row = self.dispositions.get(event.key)
        if row is None or row.kind != "gate_running":
            return
        if event.kind == "metadata":
            track = replace(self.rows[event.key].track, **event.fields)
            records = categorise(track)
            self.rows[event.key] = replace(self.rows[event.key], track=track, records=records)
            self.roles[event.key] = self._route(self.rows[event.key], self.status)
            url = acquisition_download_link(track, records)
            if url != self._gate_links[event.key]:
                self._gate_handoff_excluded.add(event.key)
            self._gate_links[event.key] = url
            if url:
                self._remember_gate(event.key, url)
                if event.key not in self._gate_holds:
                    # The track came for SoundCloud's own file; without a hold gate_write refuses its new gate.
                    with suppress(HoldUnavailable):
                        hold, = self.ledger.holds.reserve([(event.key, "gate", gate_target(url))])
                        if hold is not None:
                            self._gate_holds[event.key] = hold
        elif event.kind == "gate_page":
            self._gate_pages.setdefault(event.key, set()).add(event.fields["page"])
            self._gate_aliases.setdefault(event.key, {digest("track", event.key)}).add(event.fields["target"])
        elif event.kind == "gate_no_write":
            self._gate_safe.add(event.key)
            self.dispositions[event.key] = replace(row, unproven=False)
        elif event.kind == "gate_write":
            url = event.fields.get("url")
            hold = self._gate_holds.get(event.key)
            self._gate_handoff_excluded.add(event.key)
            if hold is None or not url:
                raise HoldUnavailable("The gate has no durable reservation")
            if (user := self._gate_users.setdefault(gate_target(url), event.key)) != event.key:
                self.shared[event.key] = user
                raise HoldUnavailable("Another track of this run already used the gate")
            self._remember_gate(event.key, url)
            self.ledger.holds.bind(hold, gate_target(url))
            self._gate_safe.discard(event.key)
            self.dispositions[event.key] = replace(row, unproven=True)
        elif event.kind in {
            "downloaded", "no_download", "not_started", "failed", "cancelled", "unrecorded",
        }:
            possible = row.unproven or event.group == "gate_effect_unknown"
            safe = event.key in self._gate_safe
            had_hold = event.key in self._gate_holds
            released = False
            if event.kind == "downloaded" or (not possible and (
                event.kind in {"no_download", "not_started"}
                or (event.kind == "failed" and event.group == "gone")
                or (safe and event.kind in {"cancelled", "failed"})
            )):
                released = self._release_gate(event.key)
            unproven = event.kind != "downloaded" and (possible or (had_hold and not released))
            kind = "gate_report" if unproven else after_gate(event)
            if not unproven and event.kind == "failed" and event.key in self.shared:
                kind = "shared_gate"
                if self.shared[event.key] not in self._gate_users.values():  # refused meanwhile: the gate is free
                    del self.shared[event.key]
                    kind = "gate_ready"
            if released and event.kind != "downloaded":  # the gate accepted nothing: another track may still use it
                for target, user in list(self._gate_users.items()):
                    if user == event.key:
                        del self._gate_users[target]
                for key, user in list(self.shared.items()):
                    if user == event.key and self.dispositions[key].kind == "shared_gate":
                        del self.shared[key]
                        self._change(key, "gate_ready")
            if not unproven and event.kind == "cancelled":
                kind = "gate_not_started"
            elif not unproven and event.group == "browser":
                kind, self.browser_missing = "gate_not_started", True
            elif not unproven and event.group == "agreement":  # a link hub turned out to hold a gate
                kind, self.declined = "gate_not_started", True
            self.dispositions[event.key] = Disposition(
                kind, cart=row.cart, unproven=unproven,
                download=replace(event, label=log_safe_text(event.label), message=log_safe_text(event.message)),
            )
            url = self._gate_links[event.key]
            aliases = self._gate_aliases.get(event.key, set())
            page = handoff_key(url) if url else None
            if (safe and released and event.key not in self._gate_handoff_excluded
                    and event.kind == "failed"
                    and event.group in {"auth", "captcha", "manual", "protocol"}
                    and page and self._gate_pages.get(event.key) == {page}):
                self._handoff[event.key] = (url, aliases)
            elif unproven or event.kind in {"downloaded", "unrecorded"}:
                self.ledger._handoff_blocked.update(aliases)

    def _release_gate(self, key: str) -> bool:
        self._gate_safe.discard(key)
        hold = self._gate_holds.pop(key, None)
        return hold is not None and self.ledger.release(hold)

    def seal_gates(self) -> None:
        """A provisional or missing gate outcome has no proof of safe replay."""
        for key, disposition in self.dispositions.items():
            if disposition.kind == "gate_running":
                had_hold = key in self._gate_holds
                released = not disposition.unproven and key in self._gate_safe and self._release_gate(key)
                unproven = disposition.unproven or (had_hold and not released)
                self.dispositions[key] = replace(
                    disposition, kind="gate_report" if unproven else "gate_not_started", unproven=unproven)
                self.ledger._handoff_blocked.update(self._gate_aliases.get(key, ()))

    def retry_keys(self) -> tuple[str, ...]:
        """Tracks this run left alone or unproven because of their own durable hold."""
        try:
            held, _aliases = self.ledger.holds.snapshot()
        except HoldUnavailable:
            return ()
        return tuple(key for key in self.keys if digest("track", key) in held
                     and self.dispositions[key].kind not in {"owned", "skip", "downloaded", "in_cart"})

    def retry_held(self) -> None:
        """The person accepts a possible second email, repost or Add: free those tracks for a resumed pass."""
        for key in self.retry_keys():
            self.ledger.holds.forget(key)
            self._gate_holds.pop(key, None)
            self._handoff.pop(key, None)
            for product, attempt in list(self.ledger._attempts.items()):
                if attempt.item.track_key == key and attempt.unresolved:
                    del self.ledger._attempts[product]
            # Back to the route the held attempt took, which with the store first may be either.
            disposition = self.dispositions[key]
            self.dispositions[key] = (
                Disposition("store_not_started") if disposition.kind in {"cart_uncertain", "store_report", "store_not_started"}
                else Disposition("gate_not_started", cart=disposition.cart))

    def stop(self) -> None:
        """Whatever did not get its turn (cancelled, or the browser link broke) is "not started"."""
        for key in self._unsearched():
            self._change(key, "search_not_started")
        for key, disposition in self.dispositions.items():
            if disposition.kind in {"gate_ready", "store_ready"}:
                self._change(key, "gate_not_started" if disposition.kind == "gate_ready" else "store_not_started")

    def resume(self) -> None:
        """Put the replayable tracks back in line at the person's request; the browser gets a new chance."""
        self.browser_missing = self.declined = False
        for key in replayable(self):
            kind, event = self.dispositions[key].kind, self.dispositions[key].download
            if kind == "store_not_started":
                self.dispositions[key] = replace(self.dispositions[key], kind="store_ready", cart=None)
            elif kind == "search_not_started":
                # A gate that said no is not asked again; only its store search is still open.
                answer = after_gate(event) if event else None
                self._change(key, answer if answer in NO_FILE else self._first(self.roles[key]))
            else:
                self._change(key, "gate_ready")

    def person_keys(self) -> tuple[str, ...]:
        """Gates that stopped, with nothing sent, at a step only a person can do in the browser."""
        return tuple(key for key in self.stopped_keys(PERSON_GROUPS)
                     if finished_in_browser(self._gate_links.get(key)))

    def stopped_keys(self, groups: Iterable[str]) -> tuple[str, ...]:
        """Downloads that stopped, with nothing sent, for one of these failure groups."""
        return tuple(key for key in self.keys if self._stopped(key, groups))

    def account_files(self) -> bool:
        """Whether a waiting download is the artist's own file on SoundCloud, which only an account gets."""
        return any(downloadable(self.rows[key].track, None) for key in self.downloads_waiting())

    def sign_in_keys(self) -> tuple[str, ...]:
        """Tracks a SoundCloud sign-in can still get: also those whose gate gave nothing while nobody was signed in."""
        return tuple(key for key in self.keys if self.needs_sign_in(key))

    def needs_sign_in(self, key: str) -> bool:
        return self._stopped(key, {"login"}) or (
            not self.signed_in and downloadable(self.rows[key].track, None)
            and (self.dispositions[key].kind in NO_FILE or self._stopped(key, GAVE_NOTHING)))

    def _stopped(self, key: str, groups: Iterable[str]) -> bool:
        disposition = self.dispositions[key]
        return (disposition.kind == "gate_report" and not disposition.unproven
                and disposition.download is not None and disposition.download.group in groups)

    def _gave_nothing(self, key: str) -> bool:
        """The gate side is over with no file and nothing sent, so the stores are next. Not over are a gate a
        person can finish in the browser, which waits for the one question, and SoundCloud's own file."""
        if self.needs_sign_in(key):
            return False
        return self.dispositions[key].kind in NO_FILE or not downloadable(self.rows[key].track, None) and (
            self._stopped(key, GAVE_NOTHING)
            or self._stopped(key, PERSON_GROUPS) and not finished_in_browser(self._gate_links.get(key)))

    def second_try(self) -> bool:
        """Put gates back in line, once a run, that a passing fault stopped with nothing sent."""
        keys = [] if self.browser_missing else [
            key for key in self.stopped_keys(GAVE_NOTHING - {"protocol"}) if key not in self._retried]
        self._retried.update(keys)
        self.open_gates(keys)
        return bool(keys)

    def open_gates(self, keys: Iterable[str]) -> None:
        """Run these stopped gates once more, now that the person is there for them."""
        for key in keys:
            self._change(key, "gate_ready")

    def cart_keys(self, keys: Iterable[str]) -> tuple[str, ...]:
        """Those of ``keys`` that also have a store link and did not try it yet."""
        return tuple(key for key in keys if self.roles[key] == "both" and self.dispositions[key].cart is None)

    def buy_instead(self, keys: Iterable[str]) -> None:
        """The person chose the store for these stopped gates."""
        for key in keys:
            self._change(key, "store_ready")

    def search_keys(self) -> tuple[str, ...]:
        """Tracks to look for in the stores next: those without a file and a link to buy, those the one
        question will ask about and, with the store first, those that would otherwise go on to their gate."""
        if self.browser_missing:
            return ()
        waiting = {*self.person_keys(), *(key for key in self.keys if self.prefer == "buy"
                                          and self.dispositions[key].kind == "gate_ready")}
        return self._unsearched(waiting)

    def _unsearched(self, waiting: Iterable[str] = ()) -> tuple[str, ...]:
        def over(key):
            disposition = self.dispositions[key]
            return (disposition.kind == "neither" or self._gave_nothing(key)
                    or disposition.kind == "store_report" and key in self._refused)

        return tuple(key for key in self.keys if self.search and key not in self._searched
                     and self.roles[key] in {"gate_only", "neither"} and (key in waiting or over(key)))

    def searched(self, rows: Iterable[Row], outcomes: dict[str, str]) -> None:
        """The store search's word per track: ``found`` (``rows`` carry the links), ``none``, ``choose`` or
        ``unfinished``. With the store first only a certain ``none`` lets a track go on to its gate."""
        asking = self.person_keys()
        for row in rows:
            key = row.track.key
            outcome, kind = outcomes.get(key), self.dispositions[key].kind
            if outcome != "unfinished":
                self._searched.add(key)
            if outcome == "found":
                self.rows[key] = deepcopy(row)
                self.roles[key] = self._route(row, self.status)
                if self.roles[key] in {"store_only", "both"} and kind in {"neither", "gate_ready", "store_report"}:
                    self.dispositions[key] = replace(self.dispositions[key], kind="store_ready", cart=None)
            elif outcome == "none":
                self.unsold.add(key)
            elif key in asking:
                if outcome == "choose":
                    self.choices.add(key)
            elif outcome == "choose":
                self._change(key, "choose")
            elif outcome == "unfinished":
                self._change(key, "search_not_started")

    def _record_cart(self, result: CartResult) -> None:
        if result.conflict == "identity":
            result = replace(result, code="unsafe_match", reason="Store product ID or identity changed before Add")
        elif result.conflict == "price":
            result = replace(result, code="price_conflict", reason="Store price or currency changed before Add")
        elif result.code == "price_changed":
            result = replace(result, code="price_conflict")
        result = replace(result, reason=log_safe_text(result.reason),
                         track_label=log_safe_text(result.track_label), url="")
        if not result.track_key:
            self.cart_warnings.append(result)
        elif result.track_key in self.rows:
            self.dispositions[result.track_key] = replace(
                self.dispositions.get(result.track_key, Disposition("store_report")),
                kind=after_cart(result),
                cart=result,
            )
            if result.status in {"added", "already_in_cart"} or result.add_attempted:
                self.cart_stores = tuple(dict.fromkeys((*self.cart_stores, result.store)))

    def _cart_requests(self, rows, status):
        requests = []
        for key in self.keys:
            disposition = self.dispositions[key]
            kind = disposition.kind
            if kind != "store_ready" and not (
                    self._gave_nothing(key) and disposition.cart is None
                    and self.roles[key] in {"store_only", "both"}):
                continue
            row = rows.get(key)
            if row is None:
                self._change(key, "store_report")
                continue
            role = self._route(row, status)
            if role in {"owned", "skip"}:
                self._change(key, role)
                continue
            if previous := self.ledger.unresolved_for(key):
                self._record_cart(previous)
                continue
            request = self._request(row)
            if not request.links:
                if kind == "store_ready":  # its store link went away since the click
                    self._change(key, "store_report")
                continue
            # The gate that gave nothing must still be the track's only way to a free file.
            if kind == "no_download" and role != "store_only":
                continue
            if kind not in {"store_ready", "no_download"} and role != "store_only" and (
                    downloadable(row.track, None)
                    or acquisition_download_link(row.track, row.records) != self._gate_links.get(key)):
                continue
            requests.append(request)
        return requests

    async def run_cart(
        self, session: CartBrowserSession, rows: Iterable[Row], cancel: Event, *,
        status: Callable[[str], str], progress: ProgressCallback | None = None,
        nyp_price: str = "minimum", op: str = "",
    ) -> None:
        """The store pass over every track waiting for it, in batches the hold store can take whole."""
        current = {row.track.key: deepcopy(row) for row in rows if row.track.key in self.rows}
        done = 0
        while not (cancel.is_set() or self.browser_missing):
            requests = self._cart_requests(current, status)
            if not requests:
                break

            def forward(update, done=done, total=done + len(requests)):
                if progress:
                    progress(replace(update, completed=done + update.completed, total=total))

            batch = requests[:CART_CHUNK]
            await self._cart_pass(session, current, batch, cancel, status=status, progress=forward,
                                  nyp_price=nyp_price, op=op)
            done += len(batch)
        for key in self.keys:
            disposition = self.dispositions[key]
            if disposition.kind == "store_report" and disposition.cart and disposition.cart.absent:
                self.roles[key] = self._route(self.rows[key], self.status)  # without the links that said no
                if disposition.download is None and self.roles[key] != "neither":
                    self._change(key, "gate_ready")  # on to the free route

    async def _cart_pass(self, session, current, requests, cancel, *, status, progress, nyp_price, op) -> None:
        """One batch with preflight, exact revalidation and no implicit reconnect."""
        try:
            if self.ledger.full:
                raise HoldUnavailable("Session cart limit reached")
            self.ledger.holds.ensure_room()
        except HoldUnavailable as exc:
            for request in requests:
                self._record_cart(CartResult(request.track.key, request.track.label, "", "skipped",
                                             str(exc), "ledger_full"))
            return

        approved = False
        reservations: dict[tuple[str, str], _Attempt] = {}
        reported = set()
        by_key = {request.track.key: request for request in requests}
        request_aliases: dict[tuple[str, str], set[str]] = {}

        def handoff_aliases(item):
            aliases = {digest("track", item.track_key), product_target(item.store, item.product_id)}
            for store, url in (*by_key[item.track_key].links, (item.store, item.source_url),
                               (item.store, item.product_url)):
                aliases.update(_store_page_aliases(store, url))
            return aliases

        def report(result):
            reported.add(result.track_key)
            if result.track_key in by_key and self._give_away(result.track_key, result.free):
                return
            self._record_cart(result)
            if result.absent and result.track_key in by_key:
                self._refused.setdefault(result.track_key, set()).update(
                    _page(store, url) for store, url in by_key[result.track_key].links)
            if result.code == "playlist_ready" and result.track_key in by_key:
                self._playlist[result.track_key] = by_key[result.track_key], result

        async def approve(plan):
            nonlocal approved
            approved = True
            ready = []
            for item in plan.items:
                if item.already_in_cart:
                    self.ledger._handoff_blocked.update(handoff_aliases(item))
                role = self._route(current[item.track_key], status)
                if role in {"owned", "skip"}:
                    self.dispositions[item.track_key] = replace(self.dispositions[item.track_key], kind=role)
                    reported.add(item.track_key)
                elif previous := self.ledger.unresolved_for(item.track_key):
                    report(previous)
                elif self._give_away(item.track_key, "" if item.already_in_cart else item.free,
                                     self.prefer == "free" and self.routes == "both"):
                    reported.add(item.track_key)
                else:
                    ready.append(item)
            plan = unique_products(CartPlan(tuple(ready), plan.results), self.ledger)
            admitted = []
            results = list(plan.results)
            if plan.items:
                entries = [(item.track_key, "cart", product_target(item.store, item.product_id))
                           for item in plan.items]
                try:
                    claimed = self.ledger.holds.reserve(entries)
                except HoldUnavailable as exc:
                    results.extend(_item_result(item, "ledger_full", str(exc)) for item in plan.items)
                else:
                    for item, hold in zip(plan.items, claimed, strict=True):
                        if hold is None:
                            self.ledger._handoff_blocked.update(handoff_aliases(item))
                            results.append(_item_result(item, "pending_review",
                                                        "Previous cart or gate attempt is held for review"))
                            continue
                        attempt = _Attempt(replace(item, source_url=""), hold)
                        self.ledger._attempts[_identity(item)] = attempt
                        reservations[item.track_key, item.store] = attempt
                        request_aliases[item.track_key, item.store] = handoff_aliases(item)
                        admitted.append(item)
            plan = CartPlan(tuple(admitted), tuple(results))
            for result in plan.results:
                report(result)
            return plan

        def on_click(item, scope):
            # Both adapters call this synchronously immediately before dispatch.
            latest = status(item.track_key)
            if latest in {GOT, SKIP}:
                self.dispositions[item.track_key] = Disposition("skip" if latest == SKIP else "owned")
                raise CartCancelled
            attempt = reservations[item.track_key, item.store]
            attempt.scope = scope
            attempt.dispatched = True

        def on_result(result):
            target = result.track_key, result.store
            attempt = reservations[target]
            if attempt.dispatched and not result.add_attempted:
                result = replace(result, add_attempted=True)
            if result.code == "cart_unverified" and not result.add_attempted:
                result = replace(result, code="not_started")
            attempt.result = result
            success = result.status in {"added", "already_in_cart"}
            untouched = not attempt.dispatched and not result.add_attempted
            refused = result.code == "unavailable"  # the store said it added nothing: bought already
            released = (success or untouched or refused) and self.ledger.release(attempt.hold)
            item = attempt.item
            aliases = request_aliases[target]
            if success or not released:
                self.ledger._handoff_blocked.update(aliases)
            elif (result.status == "failed" and not result.conflict
                    and result.code == "store_structure"
                    and handoff_key(item.product_url)):
                self._handoff[item.track_key] = (item.product_url, aliases)
            if not attempt.dispatched and not result.add_attempted and result.status != "already_in_cart":
                del self.ledger._attempts[_identity(attempt.item)]
                if released and self.dispositions[item.track_key].kind in {"skip", "owned"}:
                    reported.add(item.track_key)
                    return
            report(result)

        try:
            outcome = await session.run_batch(
                requests, cancel, approve=approve, on_click=on_click, on_result=on_result,
                show_carts=False, progress=progress, nyp_price=nyp_price, op=op,
            )
            self.browser_missing = outcome.browser_missing
            for result in outcome.results:
                if not result.track_key or result.track_key not in reported:
                    report(result)
        except ExtensionMissing:
            self.browser_missing = True
        except AutomationError:
            pass
        finally:
            for attempt in reservations.values():
                if attempt.result is None:
                    item = attempt.item
                    self.ledger._handoff_blocked.update(request_aliases[item.track_key, item.store])
                    attempt.result = _item_result(
                        attempt.item, "cart_unverified", "approved Add has no result",
                        attempted=attempt.dispatched,
                    )
                    report(attempt.result)
            for request in requests:
                if request.track.key not in reported:
                    code = "browser_failure" if approved else "not_started"
                    self._record_cart(CartResult(request.track.key, request.track.label, "", "failed",
                                                 "store phase stopped before Add", code))

    async def reconcile(self, session: CartBrowserSession, cancel: Event) -> None:
        """Resolve current unknowns read-only; absence leaves the original result intact."""
        attempts = {
            (a.item.track_key, a.item.store): a for a in self.ledger._attempts.values()
            if a.item.track_key in self.rows and a.unresolved and a.scope is not None
            and self.dispositions[a.item.track_key].kind == "cart_uncertain"
        }
        if not attempts:
            return
        try:
            results = await session.reconcile(((a.item, a.scope) for a in attempts.values()), cancel)
        except ExtensionMissing:
            self.browser_missing = True
            return
        except AutomationError:
            return
        for result in results:
            attempt = attempts[result.track_key, result.store]
            attempt.result = result
            self.ledger.release(attempt.hold)
            self._record_cart(result)

    def playlist(self) -> tuple[list[CartRequest], CartBatchOutcome]:
        """The Beatport tracks for a playlist, as the Soundiiz handoff and the crate's own memory take them."""
        pairs = [self._playlist[key] for key in self.keys
                 if key in self._playlist and self.dispositions[key].kind not in {"in_cart", "downloaded"}]
        return [request for request, _ in pairs], CartBatchOutcome(tuple(result for _, result in pairs))
