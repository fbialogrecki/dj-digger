"""Safe, user-initiated store cart automation."""

import asyncio
import contextlib
import json
import logging
import re
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from dj_digger.automation_errors import AutomationError

from ..beatport_playlist import _beatport_playlist_result
from ..cart_models import (
    MANUAL_AFTER_UNVERIFIED,
    MANUAL_TABS_MAX,
    VERIFY_BUDGET_SECONDS,
    AddIdentityConflict,
    AddPriceConflict,
    AlreadyPurchased,
    ApprovalCallback,
    CartBatchOutcome,
    CartCancelled,
    CartItem,
    CartPlan,
    CartProgress,
    CartRequest,
    CartResult,
    CartResultCode,
    CartScope,
    CartStatus,
    CartUnverified,
    ManualCallback,
    ProductUnavailable,
    ProgressCallback,
    SecurityChallengeBlocked,
    StoreStructureError,
    UnsafeMatch,
    UnsafeRedirect,
    UserActionTimeout,
    _display_text,
)
from ..config import CART_VERSIONS, AppConfig
from ..links import automatic_store_link, redact_url
from ..store_urls import (
    _direct_beatport_track_url,
    canonical_store_url,
)
from ..stores import bandcamp, beatport
from ..webext import page as webpage
from ..webext.link import ExtensionMissing

LOGGER = logging.getLogger(__name__)


def _failed(item: CartItem, reason: str, code: CartResultCode) -> CartResult:
    return CartResult(item.track_key, item.track_label, item.store, "failed", reason, code)


def _cancelled_result(item: CartItem) -> CartResult:
    return _failed(item, "cart operation was cancelled", "cancelled")


def _request_failed(request: CartRequest, store: str, reason: str, code: CartResultCode) -> CartResult:
    """A request that never became a cart item; its label is shown as one line."""
    return CartResult(request.track.key, _display_text(request.track.label), store, "failed", reason, code)


BEATPORT_BY_TITLE = "Beatport will match this track by artist and title"
BEATPORT_EXACT = "ready for Beatport playlist transfer"


def _beatport_fallback(request: CartRequest, label: str, url: str, reason: str = "") -> CartResult:
    """The playlist entry for a Beatport link that did not become a cart item.

    An exact track link stays exact; the rest is matched by artist and title there.
    """

    exact = _direct_beatport_track_url(url)
    return _beatport_playlist_result(
        request, label, reason or (BEATPORT_EXACT if exact else BEATPORT_BY_TITLE), exact or url
    )


# How a failed preflight lookup is reported, by its most specific exception
# type; anything not listed is an unexpected browser failure.
_PREFLIGHT_FAILURES: dict[type[Exception], tuple[CartStatus, CartResultCode]] = {
    UnsafeMatch: ("skipped", "unsafe_match"),
    UnsafeRedirect: ("failed", "unsafe_redirect"),
    SecurityChallengeBlocked: ("failed", "browser_failure"),
    UserActionTimeout: ("failed", "user_action_timeout"),
    StoreStructureError: ("failed", "store_structure"),
    CartCancelled: ("failed", "cancelled"),
    AutomationError: ("failed", "browser_failure"),
}


def _preflight_failure(
    request: CartRequest, label: str, store: str, url: str, exc: Exception
) -> CartResult:
    """The result for one link that could not be resolved.

    Beatport lookup is best effort and the playlist
    matches by artist and title instead - unless the person stopped the batch
    or a manual step timed out, or the browser extension is missing, which end
    every store the same way. A contradicted discovery must not become an exact playlist link.
    """

    conflict = isinstance(exc, UnsafeMatch) and automatic_store_link(request.track, url)
    if store == "beatport" and not conflict and not isinstance(
        exc, (UserActionTimeout, CartCancelled, ExtensionMissing)
    ):
        reason = str(exc) if isinstance(exc, SecurityChallengeBlocked) else ""
        # A link that redirected off Beatport is not one worth keeping.
        kept_url = "" if isinstance(exc, UnsafeRedirect) else url
        return _beatport_fallback(request, label, kept_url, reason)
    spec = next(
        (_PREFLIGHT_FAILURES[cls] for cls in type(exc).__mro__ if cls in _PREFLIGHT_FAILURES),
        None,
    )
    if spec is None:
        return _request_failed(request, store, "unexpected store interaction failure", "browser_failure")
    status, code = spec
    shown_url = ""
    if isinstance(exc, SecurityChallengeBlocked):
        shown_url = canonical_store_url(url, store) or ""
    return CartResult(request.track.key, label, store, status, str(exc), code, shown_url)


def _execution_failure(store: str, item: CartItem, exc: Exception) -> CartResult:
    if isinstance(exc, CartCancelled):
        return _cancelled_result(item)
    if isinstance(exc, UnsafeRedirect):
        return _failed(item, str(exc), "unsafe_redirect")
    if isinstance(exc, ExtensionMissing):
        return _failed(item, str(exc), "browser_failure")
    if isinstance(exc, AutomationError):
        return _failed(item, str(exc), "store_structure")
    LOGGER.error(
        "Unexpected cart execution error: store=%s track=%r error=%s",
        store,
        item.track_label,
        type(exc).__name__,
    )
    return _failed(item, "unexpected store interaction failure", "browser_failure")


async def _cart_scope(page: Any, store: str, *, product_page: bool = False) -> CartScope | None:
    context = getattr(page, "context", None)
    if context is None:
        return None
    instance = getattr(context, "browser_instance", None)
    if not isinstance(instance, str) or not instance or not canonical_store_url(page.url, store):
        if store == "beatport":
            raise AddIdentityConflict("Store cart changed before Add")
        return None
    if store == "beatport":
        # A counter must refer to one cart, even on a cart page reached by redirect.
        links = page.locator(beatport.CART_LINK)
        href = await links.first.get_attribute("href") if await links.count() == 1 else None
        cart_url = canonical_store_url(urljoin(page.url, href), store) if href else None
        path = urlparse(cart_url).path if cart_url else ""
        match = re.fullmatch(r"/cart/cart/([1-9][0-9]*)/?", path)
        if not match or (not product_page and path.rstrip("/") != urlparse(page.url).path.rstrip("/")):
            raise AddIdentityConflict("Store cart changed before Add")
        return CartScope(instance, match[1])
    if store != "bandcamp" or (
        not product_page and not bandcamp._same_track_url(page.url, bandcamp.BANDCAMP_CART_URL)
    ):
        return None
    try:
        data = page.locator("#pagedata[data-blob]")
        if await data.count() != 1:
            return None
        blob = await data.first.get_attribute("data-blob")
        if not blob or len(blob) > bandcamp.MAX_HTML_BYTES:
            return None
        fan = json.loads(blob)["identities"]["fan"]
        fan_id = str(fan["id"])
    except (KeyError, TypeError, ValueError):
        return None
    return CartScope(instance, fan_id) if re.fullmatch(r"[1-9][0-9]*", fan_id) else None


async def _inspected_scope(page: Any, store: str, present: bool) -> CartScope | None:
    # Beatport can prove membership on the product page without visiting /cart.
    direct = present and store == "beatport" and urlparse(page.url).path.startswith("/track/")
    return await _cart_scope(page, store, product_page=direct)


ClickObserver = Callable[[CartItem, CartScope | None], None]
ResultObserver = Callable[[CartResult], None]


class _StructureFailures:
    """Stores whose pages keep losing their shape.

    The same structural error on two different tracks means the store, not
    the track, changed: it is marked broken and the rest of its links are
    reported without another lookup.
    """

    def __init__(self) -> None:
        self._seen: dict[str, tuple[str, set[str]]] = {}
        self.broken: set[str] = set()

    def record(self, store: str, signature: str, track_key: str) -> None:
        earlier, keys = self._seen.get(store, (signature, set()))
        keys = {track_key} if earlier != signature else keys | {track_key}
        self._seen[store] = (signature, keys)
        if len(keys) >= 2:
            self.broken.add(store)

    def clear(self, store: str) -> None:
        self._seen.pop(store, None)


def _partition_outcomes(
    approved: CartPlan, results: list[CartResult]
) -> tuple[dict[str, list[CartItem]], dict[str, list[CartItem]]]:
    """Approved items by store: those in the cart, and those whose click is uncertain."""

    successful_keys = {
        (result.track_key, result.store)
        for result in results
        if result.status in {"added", "already_in_cart"}
    }
    uncertain_keys = {
        (result.track_key, result.store)
        for result in results
        if result.code == "cart_unverified"
    }
    successful: dict[str, list[CartItem]] = defaultdict(list)
    uncertain: dict[str, list[CartItem]] = defaultdict(list)
    for item in approved.items:
        target = (item.track_key, item.store)
        if target in successful_keys:
            successful[item.store].append(item)
        elif target in uncertain_keys:
            uncertain[item.store].append(item)
    return successful, uncertain


def _merge_manual(
    results: list[CartResult],
    settled: list[CartResult],
    successful: dict[str, list[CartItem]],
    uncertain: dict[str, list[CartItem]],
) -> list[CartResult]:
    """Fold the manual results in: settled items leave uncertain, verified ones join successful."""

    settled_keys = {(result.track_key, result.store) for result in settled}
    for store, items in list(uncertain.items()):
        uncertain[store] = [
            item for item in items if (item.track_key, item.store) not in settled_keys
        ]
        for item in items:
            if (item.track_key, item.store) in settled_keys and any(
                result.track_key == item.track_key and result.code == "manual_verified"
                for result in settled
            ):
                successful[item.store].append(item)
    return [
        result for result in results if (result.track_key, result.store) not in settled_keys
    ] + settled


def _log_batch_summary(outcome: CartBatchOutcome, op: str, phase: str, elapsed: float) -> None:
    counts: dict[str, int] = defaultdict(int)
    for result in outcome.results:
        counts[result.status] += 1
    LOGGER.info(
        "Cart batch ended: op=%s outcome=%s elapsed=%.3fs added=%d already=%d playlist=%d skipped=%d "
        "failed=%d carts=%s",
        op,
        "cancelled" if outcome.cancelled else phase,
        elapsed,
        counts["added"],
        counts["already_in_cart"],
        counts["playlist_ready"],
        counts["skipped"],
        counts["failed"],
        ",".join(outcome.cart_stores) or "none",
    )


async def _manual_result(
    item: CartItem, page: Any, done: bool, cancel: asyncio.Event
) -> CartResult:
    """One read-only cart check decides what the person's own click achieved."""

    if not done or cancel.is_set():
        return _failed(item, "manual completion was given up", "cart_unverified")
    try:
        present = await bandcamp._cart_contains_async(page, item, asyncio.Event())
    except Exception:
        present = False
    return CartResult(
        item.track_key,
        item.track_label,
        item.store,
        "manual" if present else "failed",
        "added by hand in the browser" if present else "not found in the cart after manual completion",
        "manual_verified" if present else "manual_unverified",
    )


class CartBrowserSession:
    """A lazy background session of the browser extension, one per cart batch.

    The work - product lookup, revalidation, the cart clicks - runs in inactive
    tabs of the person's own browser window: no window appears (plan Z1). The
    finished cart is one tab per store, made active and handed over to them;
    items to finish by hand open as tabs only when they ask. Every other tab
    closes when the batch ends (``_batch``). There is no second browser and no
    cookie copying.
    """

    def __init__(self, config: AppConfig | None = None) -> None:
        self._context: Any = None
        self._config = config
        self._owned_pages: list[Any] = []
        self._cart_stores: tuple[str, ...] = ()
        self._lock = asyncio.Lock()
        self._open_lock = asyncio.Lock()

    def _context_closed(self, _context: Any) -> None:
        self._context = None
        self._owned_pages.clear()

    async def _ensure_context(self) -> Any:
        # Several workers may ask at once after a lost window; only one opens it.
        async with self._open_lock:
            if self._context is not None and not self._context.is_closed():
                return self._context
            context = await webpage.AsyncExtensionContext.open(visible=False, background=True)
            context.on("close", self._context_closed)
            self._context = context
            self._owned_pages = []
            LOGGER.info("Store browser session ready")
            return context

    async def _shown_context(self) -> Any:
        """The same session, its tabs to be brought forward one by one (``bring_to_front``)."""

        context = await self._ensure_context()
        await context.show()  # a background session has nothing to show; an older extension's window does
        return context

    async def _work_pages(self, count: int = 2) -> list[Any]:
        context = await self._ensure_context()
        if context.visible:
            # A new batch works out of the way again; the carts stay in their tabs.
            with contextlib.suppress(Exception):
                await context.hide()
        pages = [page for page in self._owned_pages if not page.is_closed()]
        while len(pages) < count:
            pages.append(await context.new_page())
        self._owned_pages = pages
        return pages[:count]

    async def _replace_page(self, old: Any) -> Any:
        context = await self._ensure_context()
        with contextlib.suppress(Exception):
            await old.close()
        new = await context.new_page()
        self._owned_pages = [new if page is old else page for page in self._owned_pages]
        return new

    async def close(self) -> None:
        async with self._batch():
            pass

    @contextlib.asynccontextmanager
    async def _batch(self) -> AsyncIterator[None]:
        """One batch at a time. Its work tabs (lookups, skipped items, a cart view that failed)
        close with it however it ends; the released cart tabs are the person's and stay."""

        async with self._lock:
            try:
                yield
            finally:
                context, self._context = self._context, None
                if context is not None:
                    with contextlib.suppress(Exception):
                        await context.close(reason="dj-digger cart session closed")
                self._owned_pages.clear()

    async def _preflight_one(
        self,
        page: Any,
        request: CartRequest,
        cancel: asyncio.Event,
        failures: _StructureFailures,
    ) -> tuple[CartItem | CartResult, Any]:
        """Resolve one request over its links; the first eligible store wins.

        Returns the item, or the result that stands in for it, and the page to
        keep working on: a page that lost its shape is swapped for a fresh one.
        """

        label = _display_text(request.track.label)
        if cancel.is_set():
            store = request.links[0][0] if request.links else ""
            return _request_failed(request, store, "cart operation was cancelled", "cancelled"), page
        unavailable: list[str] = []
        for store, url in request.links:
            if store in failures.broken:
                if store == "beatport":
                    return _beatport_fallback(request, label, url), page
                return _request_failed(
                    request, store, "store automation stopped after repeated structural failures", "store_structure"
                ), page
            try:
                try:
                    item = await bandcamp._resolve_cart_item_async(
                        page, request.track, store, url, cancel
                    )
                except StoreStructureError:
                    await bandcamp.save_cart_diagnostics(page, store, url, "store_structure")
                    page = await self._replace_page(page)
                    item = await bandcamp._resolve_cart_item_async(
                        page, request.track, store, url, cancel
                    )
                item = replace(item, scope=await _inspected_scope(page, store, item.already_in_cart))
            except ProductUnavailable as exc:
                if store == "beatport":
                    return _beatport_fallback(request, label, url), page
                unavailable.append(str(exc))
                continue
            except Exception as exc:
                if not isinstance(exc, (UnsafeMatch, AutomationError)):
                    LOGGER.error(
                        "Unexpected cart preflight error: store=%s track=%r error=%s",
                        store,
                        label,
                        type(exc).__name__,
                    )
                elif isinstance(exc, StoreStructureError):
                    failures.record(store, str(exc), request.track.key)
                return _preflight_failure(request, label, store, url, exc), page
            failures.clear(store)
            return item, page
        return CartResult(
            request.track.key,
            label,
            request.links[-1][0] if request.links else "",
            "skipped",
            unavailable[-1] if unavailable else "no eligible Bandcamp or Beatport link",
            "unavailable",
        ), page

    async def _preflight(
        self,
        requests: tuple[CartRequest, ...],
        pages: list[Any],
        cancel: asyncio.Event,
        progress: ProgressCallback | None,
    ) -> CartPlan:
        queue: asyncio.Queue[tuple[int, CartRequest] | None] = asyncio.Queue()
        for index, request in enumerate(requests):
            queue.put_nowait((index, request))
        for _ in pages:
            queue.put_nowait(None)

        outcomes: list[CartItem | CartResult | None] = [None] * len(requests)
        failures = _StructureFailures()
        completed = 0
        bandcamp._emit_progress(progress, CartProgress("preflight", 0, len(requests)))

        async def worker(worker_index: int, page: Any) -> None:
            nonlocal completed
            while (entry := await queue.get()) is not None:
                index, request = entry
                try:
                    outcome, page = await self._preflight_one(page, request, cancel, failures)
                    pages[worker_index] = page
                    outcomes[index] = outcome
                    if isinstance(outcome, CartResult):
                        bandcamp._log_cart_result("preflight", outcome)
                    else:
                        LOGGER.info(
                            "Cart preflight ready: store=%s track=%r product=%s price=%s %s",
                            outcome.store,
                            outcome.track_label,
                            redact_url(outcome.product_url),
                            outcome.price,
                            outcome.currency,
                        )
                    if not isinstance(outcome, CartResult) or outcome.code != "cancelled":
                        completed += 1
                        bandcamp._emit_progress(progress, CartProgress(
                            "preflight", completed, len(requests), track_label=_display_text(request.track.label),
                        ))
                finally:
                    queue.task_done()
            queue.task_done()

        async with asyncio.TaskGroup() as group:
            for index, page in enumerate(pages):
                group.create_task(worker(index, page))
        return CartPlan(
            tuple(outcome for outcome in outcomes if isinstance(outcome, CartItem)),
            tuple(outcome for outcome in outcomes if isinstance(outcome, CartResult)),
        )

    async def _execute_item(
        self, store: str, item: CartItem, page: Any, cancel: asyncio.Event,
        *, on_click: ClickObserver | None = None,
    ) -> tuple[CartResult, int]:
        """Revalidate, check the cart, click and verify one item.

        Returns its result and how many of its clicks went unverified.
        """

        clicked = False
        scope = None

        def mark_clicked():
            nonlocal clicked
            if on_click is not None:
                on_click(item, scope)
            clicked = True

        try:
            current = await bandcamp._revalidated(
                page, item, cancel, "product identity or price changed after preflight"
            )
            if isinstance(current, CartResult):
                return current, 0
            present = await bandcamp._cart_contains_async(page, current, cancel)
            scope = await _inspected_scope(page, store, present)
            if item.scope is not None and scope != item.scope:
                raise AddIdentityConflict("Store cart changed after preflight")
            if present:
                return CartResult(item.track_key, item.track_label, store, "already_in_cart"), 0
            if item.already_in_cart:
                raise AddIdentityConflict("Store cart changed after preflight")
            ready = await bandcamp._revalidated(
                page, current, cancel, "product identity or price changed after cart inspection"
            )
            if isinstance(ready, CartResult):
                return ready, 0
            if store == "beatport":
                # the counter and the add control are right only once the account's cart has loaded
                count_before = await beatport.settled_count_async(page)
            else:
                count_before = await bandcamp._bandcamp_cart_count_async(page)
            if await _cart_scope(page, store, product_page=True) != scope:
                raise AddIdentityConflict("Store cart changed before Add")
            if store == "beatport" and await beatport._in_cart_here(page, ready.product_id):
                return CartResult(item.track_key, item.track_label, store, "already_in_cart"), 0
            await bandcamp._add_to_cart_async(page, ready, cancel, on_click=mark_clicked)
            async with asyncio.timeout(VERIFY_BUDGET_SECONDS):
                outcome = await (
                    bandcamp._verify_bandcamp_click_async
                    if store == "bandcamp"
                    else beatport.verify_click_async
                )(page, ready, count_before)
                if outcome.verified:
                    if await _cart_scope(page, store, product_page=outcome.stage != "cart") != scope:
                        raise CartUnverified("Store cart changed after Add")
                    return CartResult(item.track_key, item.track_label, store, "added", add_attempted=clicked), 0
            raise CartUnverified(
                f"cart click was not verified (gave up at the {outcome.stage} "
                f"stage after {outcome.elapsed:.0f}s); it was not retried"
            )
        except AlreadyPurchased as exc:
            # Beatport explicitly rejected the Add because the account owns it.
            return CartResult(item.track_key, item.track_label, store, "skipped", str(exc), "unavailable",
                              add_attempted=clicked), 0
        except Exception as exc:
            if not clicked:
                failure = _execution_failure(store, item, exc)
                if on_click is not None and isinstance(exc, (AddIdentityConflict, AddPriceConflict)):
                    failure = replace(failure, conflict="price" if isinstance(exc, AddPriceConflict) else "identity")
                return failure, 0
            with contextlib.suppress(Exception):
                await bandcamp.save_cart_diagnostics(page, store, item.product_url, "cart_unverified")
            reason = str(exc) if isinstance(exc, CartUnverified) else "cart state is uncertain after Add"
            return replace(_failed(item, reason, "cart_unverified"), add_attempted=True), 1

    async def _execute_store(
        self,
        store: str,
        items: list[CartItem],
        page: Any,
        cancel: asyncio.Event,
        progress: ProgressCallback | None,
        progress_state: list[int],
        total: int,
        *,
        on_click: ClickObserver | None = None,
        on_result: ResultObserver | None = None,
    ) -> list[CartResult]:
        results: list[CartResult] = []
        unverified = 0
        for index, item in enumerate(items):
            if cancel.is_set():
                pending_results = [_cancelled_result(pending) for pending in items[index:]]
                results.extend(pending_results)
                if on_result is not None:
                    for result in pending_results:
                        on_result(result)
                break
            if unverified >= MANUAL_AFTER_UNVERIFIED:
                # Two clicks this store would not confirm: stop clicking. The
                # rest go to the person at the window (see _finish_manually).
                pending_results = [
                    _failed(
                        pending,
                        "left for manual completion after repeated unverified clicks",
                        "cart_unverified",
                    )
                    for pending in items[index:]
                ]
                results.extend(pending_results)
                if on_result is not None:
                    for result in pending_results:
                        on_result(result)
                break
            result, missed = await self._execute_item(store, item, page, cancel, on_click=on_click)
            unverified += missed
            results.append(result)
            try:
                if on_result is not None:
                    on_result(result)
            finally:
                bandcamp._log_cart_result("execution", result)
                if result.code != "cancelled":
                    progress_state[0] += 1
                    bandcamp._emit_progress(progress, CartProgress(
                        "adding", progress_state[0], total, store, item.track_label,
                    ))
        return results

    async def _show_store_cart(
        self, store: str, items: list[CartItem], verified: list[CartItem]
    ) -> tuple[Any, list[CartItem]]:
        """A visible page on the store's cart, and the verified items it fails to show."""

        # A new tab of the same window, which is shown for it.
        context = await self._shown_context()
        page = await context.new_page()
        beatport_cart = store == "beatport"
        if beatport_cart:
            await beatport.open_cart(page)  # /cart reaches the account's cart client-side
        else:
            await bandcamp._navigate_async(page, bandcamp.BANDCAMP_CART_URL, store)
        missing: list[CartItem] = []

        async def all_shown() -> bool:
            nonlocal missing
            present = await asyncio.gather(
                *(
                    beatport.cart_contains_async(page, item, navigate=False)
                    if beatport_cart
                    else bandcamp._bandcamp_cart_contains_async(page, item)
                    for item in verified
                )
            )
            missing = [
                item for item, found in zip(verified, present, strict=True) if not found
            ]
            return not missing

        await bandcamp._poll_async(all_shown, 3.0)
        return page, missing

    async def _open_final_carts(
        self,
        successful: dict[str, list[CartItem]],
        keep_open: dict[str, list[CartItem]] | None = None,
    ) -> tuple[tuple[str, ...], tuple[CartResult, ...]]:
        opened: list[str] = []
        warnings: list[CartResult] = []
        targets: dict[str, list[CartItem]] = defaultdict(list)
        for source in (successful, keep_open or {}):
            for store, items in source.items():
                for item in items:
                    if item not in targets[store]:
                        targets[store].append(item)
        for store, items in targets.items():
            if not items:
                continue
            try:
                page, missing = await self._show_store_cart(
                    store, items, successful.get(store, [])
                )
                if missing:
                    warnings.append(
                        CartResult(
                            "",
                            f"{store.capitalize()} cart view",
                            store,
                            "failed",
                            f"final cart view did not expose {len(missing)} verified item(s)",
                            "cart_view_incomplete",
                        )
                    )
                await page.bring_to_front()
                await page.release()  # the person's tab now: it stays, and checkout from it is theirs
            except Exception as exc:
                LOGGER.warning(
                    "Could not expose final cart: store=%s error=%s",
                    store,
                    type(exc).__name__,
                )
                warnings.append(
                    CartResult(
                        "",
                        f"{store.capitalize()} cart view",
                        store,
                        "failed",
                        "the cart window could not be shown; the additions above still stand",
                        "cart_view_failed",
                    )
                )
                continue
            opened.append(store)
        self._cart_stores = tuple(opened)
        return tuple(opened), tuple(warnings)

    async def _preflight_batch(
        self,
        requests: list[CartRequest],
        pages: list[Any],
        cancel: asyncio.Event,
        progress: ProgressCallback | None,
    ) -> CartPlan | CartBatchOutcome:
        """The plan to approve, or the outcome when the batch ends at preflight."""

        try:
            plan = await self._preflight(
                tuple(requests), pages, cancel, progress
            )
        except UserActionTimeout as exc:
            return CartBatchOutcome(
                tuple(
                    _request_failed(
                        request, request.links[0][0] if request.links else "", str(exc), "user_action_timeout"
                    )
                    for request in requests
                )
            )
        if cancel.is_set():
            cancelled = tuple(_cancelled_result(item) for item in plan.items)
            return CartBatchOutcome(plan.results + cancelled, cancelled=True)
        if not plan.items:
            LOGGER.info(
                "Cart batch stopped after preflight: ready=0 results=%d",
                len(plan.results),
            )
            return CartBatchOutcome(plan.results)
        LOGGER.info(
            "Cart preflight completed: ready=%d results=%d",
            len(plan.items),
            len(plan.results),
        )
        return plan

    async def _execute_approved(
        self,
        approved: CartPlan,
        pages: list[Any],
        cancel: asyncio.Event,
        progress: ProgressCallback | None,
        manual: ManualCallback | None,
        *,
        on_click: ClickObserver | None,
        on_result: ResultObserver | None,
        show_carts: bool,
    ) -> CartBatchOutcome:
        """Add the approved items, hand the uncertain ones over, then show the carts."""

        by_store: dict[str, list[CartItem]] = defaultdict(list)
        for item in approved.items:
            by_store[item.store].append(item)
        store_pages = {
            store: pages[index]
            for index, store in enumerate(by_store)
        }
        progress_state = [0]
        bandcamp._emit_progress(progress, CartProgress("adding", 0, len(approved.items)))
        all_results = list(approved.results)
        tasks = [
            asyncio.create_task(self._execute_store(
                store,
                items,
                store_pages[store],
                cancel,
                progress,
                progress_state,
                len(approved.items),
                on_click=on_click,
                on_result=on_result,
            ))
            for store, items in by_store.items()
        ]
        try:
            for store_results in await asyncio.gather(*tasks):
                all_results.extend(store_results)
        finally:
            # A worker failure must settle its siblings before the caller seals
            # approved items with missing results as uncertain.
            pending = [task for task in tasks if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        successful, uncertain = _partition_outcomes(approved, all_results)
        if uncertain and manual is not None and not cancel.is_set():
            settled = await self._finish_manually(uncertain, manual, cancel, progress)
            all_results = _merge_manual(all_results, settled, successful, uncertain)
        if show_carts:
            opened, warnings = await self._open_final_carts(successful, uncertain)
            all_results.extend(warnings)
        else:
            opened = tuple(dict.fromkeys((*successful, *uncertain)))
            self._cart_stores = tuple(dict.fromkeys((*self._cart_stores, *opened)))
        bandcamp._emit_progress(progress, CartProgress("ready", progress_state[0], len(approved.items)))
        candidates = tuple(item for items in uncertain.values() for item in items)
        return CartBatchOutcome(tuple(all_results), opened, cancel.is_set(), candidates)

    async def run_batch(
        self,
        requests: Iterable[CartRequest],
        cancel: asyncio.Event,
        *,
        approve: ApprovalCallback,
        progress: ProgressCallback | None = None,
        manual: ManualCallback | None = None,
        nyp_price: str = "minimum",
        cart_version: str | None = None,
        op: str = "",
        on_click: ClickObserver | None = None,
        on_result: ResultObserver | None = None,
        show_carts: bool = True,
    ) -> CartBatchOutcome:
        request_list = tuple(requests)
        started = time.monotonic()
        LOGGER.info("Cart batch started: tracks=%d op=%s", len(request_list), op)
        if cart_version is None and self._config is not None:
            cart_version = self._config.cart_version
        nyp_token = bandcamp.NYP_PRICE.set(nyp_price)
        version_token = bandcamp.CART_VERSION.set(
            cart_version if cart_version in CART_VERSIONS else CART_VERSIONS[0]
        )
        phase = "preflight-only"
        try:
            async with self._batch():
                bandcamp._emit_progress(progress, CartProgress("starting", 0, len(request_list)))
                pages = await self._work_pages(2)
                context = self._context
                plan = await self._preflight_batch(list(request_list), pages, cancel, progress)
                if isinstance(plan, CartBatchOutcome):
                    outcome = plan
                else:
                    bandcamp._emit_progress(progress, CartProgress("approval", 0, len(plan.items)))
                    approved = await approve(plan)
                    if approved is None or cancel.is_set():
                        outcome = CartBatchOutcome(plan.results, cancelled=True)
                    else:
                        LOGGER.info("Cart plan approved: items=%d", len(approved.items))
                        phase = "finished"
                        outcome = await self._execute_approved(
                            approved, pages, cancel, progress, manual,
                            on_click=on_click, on_result=on_result, show_carts=show_carts,
                        )
                if getattr(context, "lost", None) is not None:
                    outcome = replace(outcome, browser_missing=True)
        except BaseException as exc:
            LOGGER.info("Cart batch ended: op=%s outcome=%s type=%s elapsed=%.3fs", op,
                        "cancelled" if isinstance(exc, (CartCancelled, asyncio.CancelledError)) else "raised",
                        type(exc).__name__, time.monotonic() - started)
            raise
        finally:
            bandcamp.CART_VERSION.reset(version_token)
            bandcamp.NYP_PRICE.reset(nyp_token)
        _log_batch_summary(outcome, op, phase, time.monotonic() - started)
        return outcome

    async def reconcile(
        self, items: Iterable[tuple[CartItem, CartScope | None]], cancel: asyncio.Event
    ) -> tuple[CartResult, ...]:
        """Return positive membership in the same browser and account, using only reads."""
        results = []
        async with self._batch():
            page = None
            for item, expected in items:
                if cancel.is_set():
                    break
                if expected is None:
                    continue
                if page is None:
                    page, = await self._work_pages(1)
                if getattr(getattr(page, "context", None), "browser_instance", None) != expected.instance:
                    continue
                try:
                    if item.store == "beatport":
                        await beatport.open_cart(page)
                    elif item.store == "bandcamp":
                        # The normal navigation helper may click the cookie banner.
                        await page.goto(item.product_url, timeout=webpage.GOTO_TIMEOUT_MS)
                        product = bandcamp._track_product(
                            page, item.product_url,
                            bandcamp.products_from_html(await page.content(), page.url, item.store),
                            item.store,
                        )
                        if not item.product_id or product.product_id != item.product_id:
                            continue
                        await page.goto(bandcamp.BANDCAMP_CART_URL, timeout=webpage.GOTO_TIMEOUT_MS)
                    else:
                        continue
                    if await _cart_scope(page, item.store) != expected:
                        continue
                    if item.store == "beatport":
                        found = await beatport.cart_contains_async(page, item, navigate=False)
                    else:
                        found = await bandcamp._bandcamp_cart_contains_async(page, item, open_menu=False)
                    if found and await _cart_scope(page, item.store) == expected:
                        results.append(CartResult(item.track_key, item.track_label, item.store,
                                                  "already_in_cart", add_attempted=True))
                except Exception:
                    # Absence, access loss and unreadable cart data prove nothing.
                    continue
        return tuple(results)

    async def _stage_manual_page(self, context: Any, item: CartItem) -> Any:
        """A visible tab on the product, Buy control expanded and the price filled in."""

        page = await context.new_page()
        try:
            await bandcamp._navigate_async(page, item.product_url, item.store)
            if item.store == "bandcamp" and bandcamp._same_track_url(item.product_url, page.url):
                price_input = await bandcamp._expand_buy_async(page, item.product_id, force=True)
                if price_input is not None:
                    await price_input.fill(format(item.price, "f"), timeout=webpage.ACTION_TIMEOUT_MS)
        except Exception as exc:
            LOGGER.debug(
                "Manual staging could not prepare %r: %s", item.track_label, type(exc).__name__
            )
        return page

    async def _finish_manually(
        self,
        uncertain: dict[str, list[CartItem]],
        manual: ManualCallback,
        cancel: asyncio.Event,
        progress: ProgressCallback | None,
    ) -> list[CartResult]:
        """Open the unverified products for the person at the window, then check.

        Each page gets its Buy control expanded and the price filled, exactly
        as preflight does; the Add-to-cart click is theirs. Once they say they
        are done, one read-only cart check per item decides the result.
        """

        items = [item for store_items in uncertain.values() for item in store_items]
        items = items[:MANUAL_TABS_MAX]
        if not items:
            return []
        bandcamp._emit_progress(progress, CartProgress("manual", 0, len(items)))
        try:
            context = await self._shown_context()
        except AutomationError as exc:
            return [_failed(item, f"could not open a browser window: {exc}", "cart_unverified") for item in items]
        staged: list[tuple[CartItem, Any]] = []
        for item in items:
            if cancel.is_set():
                break
            staged.append((item, await self._stage_manual_page(context, item)))
        if staged:
            with contextlib.suppress(Exception):
                await staged[0][1].bring_to_front()
        done = await manual([item for item, _page in staged])
        results: list[CartResult] = []
        completed = 0
        for item, page in staged:
            results.append(await _manual_result(item, page, done, cancel))
            if results[-1].code in {"manual_verified", "manual_unverified"}:
                completed += 1
                bandcamp._emit_progress(progress, CartProgress("manual", completed, len(items)))
            with contextlib.suppress(Exception):
                if not page.is_closed():
                    await page.close()
        for result in results:
            bandcamp._log_cart_result("manual", result)
        return results

    async def finish_manually(
        self, items: list[CartItem], manual: ManualCallback, cancel: asyncio.Event, *, progress: ProgressCallback | None = None
    ) -> list[CartResult]:
        """The result screen's 'Finish in browser' for items a batch left uncertain."""

        by_store: dict[str, list[CartItem]] = defaultdict(list)
        for item in items:
            by_store[item.store].append(item)
        async with self._batch():
            return await self._finish_manually(by_store, manual, cancel, progress)

    async def focus_carts(self) -> None:
        """The result screen's 'Show carts': the cart tabs were handed over, so each opens afresh."""

        async with self._batch():
            for store in self._cart_stores:
                page, _missing = await self._show_store_cart(store, [], [])
                await page.bring_to_front()
                await page.release()


async def prepare_playlist(requests, outcome, title, directory, browser, *, io=asyncio.to_thread):
    """Publish a local playlist before handing its metadata to Soundiiz."""
    from requests import RequestException

    from .. import beatport_playlist
    from .. import browser as browser_adapter
    from ..clipboard import copy_to_clipboard
    lines = beatport_playlist._beatport_playlist_lines(requests, outcome)
    if not lines:
        return PlaylistExport(0)
    path = await io(beatport_playlist._write_beatport_playlist, lines, directory)
    try:
        import_url = await io(
            beatport_playlist._create_soundiiz_import, requests, outcome,
            title or "DJ Digger Beatport playlist",
        )
    except beatport_playlist.SoundiizLimit:
        return PlaylistExport(len(lines), path, import_failed=True, limit_exceeded=True)
    except (OSError, ValueError, RequestException):
        return PlaylistExport(len(lines), path, import_failed=True)
    copied, opened = await asyncio.gather(
        io(copy_to_clipboard, "\n".join(lines)),
        io(browser_adapter.open_url, import_url, browser),
    )
    return PlaylistExport(len(lines), path, copied, opened)


@dataclass(frozen=True)
class PlaylistExport:
    count: int
    path: Path | None = None
    copied: bool = False
    opened: bool = False
    import_failed: bool = False
    limit_exceeded: bool = False

