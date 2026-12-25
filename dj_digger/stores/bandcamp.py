"""Safe, user-initiated store cart automation."""

import asyncio
import contextlib
import json
import logging
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

from dj_digger.automation_errors import AutomationError
from dj_digger.diagnostics import log_safe_text

from ..cart_models import (
    CART_DIAGNOSTICS_KEEP,
    VERIFY_STAGES,
    AddIdentityConflict,
    AddPriceConflict,
    BrowserNavigationError,
    CartCancelled,
    CartItem,
    CartProgress,
    CartResult,
    CartUnverified,
    PriceConflict,
    PriceQuote,
    ProductUnavailable,
    ProgressCallback,
    SecurityChallengeBlocked,
    StoreProduct,
    StoreStructureError,
    UnsafeMatch,
    UnsafeRedirect,
    VerifyOutcome,
    _display_text,
)
from ..config import CART_VERSIONS
from ..links import automatic_store_link, redact_url
from ..models import Track
from ..paths import data_dir
from ..store_match import (
    Candidate,
    _conflicting_products,
    _normalise,
    _release_choice,
    _same_product,
    _same_track_target,
    _same_track_url,
    _track_title,
    clean_title,
    match_release_product,
    match_search,
    same_length,
)
from ..store_parse import (
    MAX_HTML_BYTES,
    _currency_from_text,
    _decimal,
    products_from_html,
    purchase_price,
)
from ..store_urls import (
    STORE_HOME,
    _beatport_track_id,
    _direct_beatport_track_url,
    canonical_store_url,
    is_store_url,
)
from ..webext.page import ACTION_TIMEOUT_MS

LOGGER = logging.getLogger(__name__)
# The cart batch's name-your-price choice (config.nyp_price); set by CartBrowserSession.run_batch for
# the tasks it starts, so every quote of that batch reads it without another parameter.
NYP_PRICE: ContextVar[str] = ContextVar("nyp_price", default="minimum")
CART_VERSION: ContextVar[str] = ContextVar("cart_version", default=CART_VERSIONS[0])
NAVIGATION_TIMEOUT_MS = 30_000
# A Cloudflare-style "Just a moment..." check usually clears itself in the user's own browser
# within a few seconds; only one that outlasts this needs a person.
CHALLENGE_GRACE_SECONDS = 20.0
BANDCAMP_CART_URL = "https://bandcamp.com/cart"


def _emit_progress(callback: ProgressCallback | None, progress: CartProgress) -> None:
    if callback is not None:
        callback(progress)


def _log_cart_result(phase: str, result: CartResult) -> None:
    log = LOGGER.warning if result.status == "failed" else LOGGER.info
    log(
        "Cart %s result: store=%s status=%s code=%s track=%r reason=%s url=%s",
        phase,
        result.store or "none",
        result.status,
        result.code or "none",
        result.track_label,
        log_safe_text(result.reason) if result.reason else "none",
        redact_url(result.url) if result.url else "none",
    )


def _async_cancelled(cancel: asyncio.Event) -> None:
    if cancel.is_set():
        raise CartCancelled("cart operation was cancelled")


async def _poll_async(check: Callable[[], Awaitable[bool]], seconds: float) -> bool:
    """Whether *check* came true within *seconds*, asking every 0.2s."""

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if await check():
            return True
        await asyncio.sleep(0.2)
    return False


def _role_pair(page: Any, name: re.Pattern[str]) -> tuple[Any, Any]:
    """The button and the link a store may render one control as."""

    return page.get_by_role("button", name=name), page.get_by_role("link", name=name)


async def _visible_async(locator: Any) -> list[Any]:
    matches = []
    for index in range(min(await locator.count(), 500)):
        match = locator.nth(index)
        if await match.is_visible():
            matches.append(match)
    return matches


async def _only_visible_async(locator: Any) -> Any | None:
    try:
        matches = await _visible_async(locator)
    except Exception:
        return None
    return matches[0] if len(matches) == 1 else None


async def _first_visible_async(*locators: Any) -> Any | None:
    for locator in locators:
        match = await _only_visible_async(locator)
        if match is not None:
            return match
    return None


async def _first_visible_match_async(locator: Any) -> Any | None:
    try:
        matches = await _visible_async(locator)
    except Exception:
        return None
    return matches[0] if matches else None


async def _dismiss_bandcamp_cookie_banner(page: Any) -> None:
    """Choose necessary cookies so Bandcamp's footer cannot cover purchase controls."""

    necessary = page.get_by_role(
        "button", name=re.compile(r"^accept necessary only$", re.IGNORECASE)
    )
    try:
        await necessary.first.wait_for(state="visible", timeout=1500)
        await necessary.first.click(timeout=1500)
    except Exception:
        # An existing persistent profile normally has this choice already.
        pass


async def _navigate_async(page: Any, url: str, store: str) -> int | None:
    destination = canonical_store_url(url, store)
    if destination is None:
        LOGGER.warning(
            "Cart navigation refused: store=%s url=%s", store, redact_url(url)
        )
        raise UnsafeRedirect("refusing a non-canonical store URL")
    LOGGER.debug(
        "Cart navigation started: store=%s url=%s", store, redact_url(destination)
    )
    response = None
    for attempt in (1, 2):
        try:
            response = await page.goto(
                destination, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS
            )
            break
        except Exception as exc:
            if attempt == 1:
                LOGGER.debug(
                    "Cart navigation retry: store=%s url=%s error=%s",
                    store,
                    redact_url(destination),
                    type(exc).__name__,
                )
                continue
            LOGGER.warning(
                "Cart navigation failed: store=%s url=%s error=%s",
                store,
                redact_url(destination),
                type(exc).__name__,
            )
            raise BrowserNavigationError(f"could not load {store} product page") from exc
    if not is_store_url(page.url, store):
        LOGGER.warning(
            "Cart navigation escaped store: store=%s final_url=%s",
            store,
            redact_url(page.url),
        )
        raise UnsafeRedirect(f"{store} redirected outside its canonical HTTPS domain")
    status = getattr(response, "status", None)
    LOGGER.debug(
        "Cart navigation finished: store=%s status=%s final_url=%s",
        store,
        status if status is not None else "unknown",
        redact_url(page.url),
    )
    if store == "bandcamp":
        await _dismiss_bandcamp_cookie_banner(page)
    return status


async def _bandcamp_dom_products(page: Any) -> list[StoreProduct]:
    """Bounded DOM fallback when Bandcamp omits the historical metadata blobs."""

    products: dict[str, StoreProduct] = {}
    try:
        data = await page.evaluate(
            """() => {
                const t = globalThis.TralbumData || {};
                const current = t.current || {};
                return {
                    id: String(current.track_id || current.id || ""),
                    title: String(current.title || "").slice(0, 500),
                    artist: String(current.artist || t.artist || "").slice(0, 500),
                    minimum: current.minimum_price,
                    currency: String(current.currency || t.currency || "").slice(0, 12),
                };
            }"""
        )
    except Exception:
        data = {}
    if isinstance(data, dict):
        title = str(data.get("title") or "").strip()
        product_id = str(data.get("id") or "")
        currency = str(data.get("currency") or "").upper()
        minimum = _decimal(data.get("minimum"))
        price_text = ""
        price_region = page.locator("li.buyItem.digital h4.compound-button.main-button").first
        try:
            price_text = await price_region.inner_text()
        except Exception:
            pass
        currency = currency or _currency_from_text(price_text)
        if minimum is None:
            match = re.search(r"(?<!\d)(\d+(?:[.,]\d+)?)(?!\d)", price_text)
            minimum = _decimal(match.group(1).replace(",", ".")) if match else None
        if title and "/track/" in urlparse(page.url).path:
            products[page.url] = StoreProduct(
                "bandcamp",
                page.url.split("#", 1)[0],
                product_id if product_id.isdigit() else "",
                title,
                str(data.get("artist") or ""),
                minimum,
                currency,
                own_track=product_id.isdigit(),
            )

    try:
        anchors = await page.locator('a[href*="/track/"]').all_texts_and_attrs(["href"], limit=500)
    except Exception:
        anchors = []
    for anchor in anchors:
        href = anchor["attrs"].get("href")
        title = anchor["text"].strip()[:500]
        url = urljoin(page.url, href or "").split("#", 1)[0]
        if title and is_store_url(url, "bandcamp") and "/track/" in urlparse(url).path:
            products.setdefault(url, StoreProduct("bandcamp", url, "", title))

    if not products and "/track/" in urlparse(page.url).path:
        meta = page.locator('meta[property="og:title"]')
        try:
            title = (await meta.first.get_attribute("content") or "").strip()[:500]
        except Exception:
            title = ""
        if title:
            title = title.split(" | ", 1)[0].strip()
            products[page.url] = StoreProduct("bandcamp", page.url, "", title)
    return list(products.values())


# The search box of Bandcamp's home page, before and after its 2026 redesign, and the suggestions under it.
SEARCH_FIELD = re.compile("search (?:for artist|and discover)", re.IGNORECASE)
SEARCH_RESULTS = 'a[href*="search_item_id"]'


async def _bandcamp_search_candidates_async(
    page: Any, track: Track, cancel: asyncio.Event
) -> tuple[list[StoreProduct], list[str]]:
    """Use Bandcamp's visible autocomplete without entering its CAPTCHA search page."""

    _async_cancelled(cancel)
    search = await _first_visible_match_async(page.get_by_placeholder(SEARCH_FIELD))
    if search is None:
        await _navigate_async(page, STORE_HOME["bandcamp"], "bandcamp")
        search = await _first_visible_match_async(page.get_by_placeholder(SEARCH_FIELD))
    if search is None:
        return [], []
    query = clean_title(track.title, track.artist, track.label_name)[:200]
    try:
        await search.fill(query)
    except Exception:
        return [], []
    anchors = page.locator(SEARCH_RESULTS)

    async def suggestions_shown() -> bool:
        _async_cancelled(cancel)
        return await anchors.count() > 0

    await _poll_async(suggestions_shown, 5.0)

    tracks: dict[str, StoreProduct] = {}
    albums: dict[str, None] = {}
    try:
        suggestions = await anchors.all_texts_and_attrs(["href"], limit=40)
    except Exception:
        suggestions = []
    for suggestion in suggestions:
        href = suggestion["attrs"].get("href") or ""
        lines = [line.strip() for line in suggestion["text"].splitlines() if line.strip()]
        parsed = urlparse(urljoin(page.url, href))
        url = urlunparse(("https", parsed.hostname or "", parsed.path, "", "", ""))
        if not lines or not is_store_url(url, "bandcamp"):
            continue
        if parsed.path.startswith("/track/"):
            artist = next((line[3:].strip() for line in lines[1:] if line.casefold().startswith("by ")), "")
            tracks.setdefault(
                url,
                StoreProduct("bandcamp", url, "", lines[0][:500], artist[:500]),
            )
        elif parsed.path.startswith("/album/"):
            albums.setdefault(url, None)
    LOGGER.debug(
        "Bandcamp autocomplete candidates: tracks=%d albums=%d query=%r",
        len(tracks),
        len(albums),
        query,
    )
    return list(tracks.values()), list(albums)


async def _resolve_bandcamp_product_async(
    page: Any, track: Track, source_url: str, cancel: asyncio.Event
) -> StoreProduct:
    status = await _navigate_async(page, source_url, "bandcamp")
    source = canonical_store_url(source_url, "bandcamp")
    if source and urlparse(source).path.startswith("/track/"):
        moved = not _same_track_url(source, page.url)
        landed = urlparse(page.url)
        if status in {404, 410} or moved and (
            landed.hostname != urlparse(source).hostname or not landed.path.startswith("/track/")
        ):
            raise ProductUnavailable("linked Bandcamp track is no longer available at its exact URL")
        products = await _page_products_async(page, "bandcamp", cancel)
        if not moved:
            return _track_product(page, source, products, "bandcamp")
        # A renamed track redirects from its old address; the new one has to prove it is the same track.
        return match_release_product(
            track, [_track_product(page, page.url, products, "bandcamp")], linked=False
        )
    unavailable: ProductUnavailable | None = None
    if status not in {404, 410}:
        try:
            products = await _page_products_async(page, "bandcamp", cancel)
            if source and urlparse(source).path.startswith("/album/") and urlparse(page.url).path.startswith("/album/"):
                chosen = _release_choice(track, products, CART_VERSION.get(), source, page.url)
                if chosen is not None:
                    return chosen
            return match_release_product(track, products)
        except ProductUnavailable as exc:
            unavailable = exc
    else:
        unavailable = ProductUnavailable("linked Bandcamp release is no longer available")

    search_tracks, album_urls = await _bandcamp_search_candidates_async(
        page, track, cancel
    )
    try:
        chosen = match_release_product(track, search_tracks, linked=False) if search_tracks else None
    except ProductUnavailable:
        chosen = None
    if chosen is not None:
        LOGGER.info(
            "Bandcamp autocomplete resolved track=%r product=%s",
            track.label,
            redact_url(chosen.url),
        )
        return chosen

    for album_url in album_urls[:3]:
        _async_cancelled(cancel)
        status = await _navigate_async(page, album_url, "bandcamp")
        if status in {404, 410}:
            continue
        try:
            chosen = match_release_product(
                track, await _page_products_async(page, "bandcamp", cancel), linked=False
            )
        except ProductUnavailable:
            continue
        LOGGER.info(
            "Bandcamp autocomplete album resolved track=%r product=%s",
            track.label,
            redact_url(chosen.url),
        )
        return chosen
    raise unavailable or ProductUnavailable("linked release has no exact track")


async def _page_products_async(
    page: Any, store: str, cancel: asyncio.Event | None = None
) -> list[StoreProduct]:
    if not is_store_url(page.url, store):
        raise UnsafeRedirect(f"{store} page left its canonical domain")
    deadline = time.monotonic() + 5.0
    challenge_deadline = time.monotonic() + CHALLENGE_GRACE_SECONDS
    last_error: AutomationError | None = None
    while True:
        if cancel is not None:
            _async_cancelled(cancel)
        try:
            content = await page.content()
            products = products_from_html(content, page.url, store)
        except SecurityChallengeBlocked:
            if time.monotonic() < challenge_deadline:
                # The check reloads the page when it passes; the structure clock restarts then.
                deadline = time.monotonic() + 5.0
                await asyncio.sleep(0.5)
                continue
            with contextlib.suppress(Exception):
                await page.bring_to_front()
            LOGGER.warning(
                "Cart security challenge blocked automation: store=%s url=%s", store, redact_url(page.url)
            )
            raise
        except AutomationError as exc:
            last_error = exc
            products = []
        except UnsafeMatch:
            raise
        except Exception as exc:
            last_error = StoreStructureError(f"could not inspect {store} product page")
            last_error.__cause__ = exc
            products = []
        if store == "bandcamp":
            dom_products = await _bandcamp_dom_products(page)
            by_identity: dict[tuple[str, str], StoreProduct] = {}
            for product in products:
                identity = (urlparse(product.url).hostname or "", urlparse(product.url).path)
                if identity in by_identity and by_identity[identity].product_id != product.product_id:
                    raise UnsafeMatch("Bandcamp product IDs disagree for one track URL")
                by_identity[identity] = product
            for product in dom_products:
                identity = (urlparse(product.url).hostname or "", urlparse(product.url).path)
                earlier = by_identity.get(identity)
                if product.own_track and earlier and (
                    (earlier.product_id and product.product_id != earlier.product_id)
                    or _conflicting_products(earlier, product)
                ):
                    raise UnsafeMatch("Bandcamp current track disagrees with page metadata")
                by_identity[identity] = (
                    product if earlier is None
                    else earlier.merged_over(product) if earlier.release_member or earlier.own_track
                    else product.merged_over(earlier)
                )
            products = list(by_identity.values())
        if store == "beatport":
            # ponytail: beatport imports this module, so it is imported at call time
            from . import beatport

            products = await beatport.with_labels_async(page, products)
        if products:
            LOGGER.debug(
                "Cart products found: store=%s count=%d url=%s",
                store,
                len(products),
                redact_url(page.url),
            )
            return products[:500]
        if store == "bandcamp" and urlparse(page.url).path in ("", "/"):
            raise ProductUnavailable(
                "linked Bandcamp page is a storefront, not a release or track"
            )
        if time.monotonic() >= deadline:
            raise StoreStructureError(
                f"{store} product structure changed or is unavailable"
            ) from last_error
        await asyncio.sleep(0.2)


BUY_CONTROL = re.compile(r"^buy digital track$", re.IGNORECASE)
PRICE_INPUT = 'input#userPrice, input[name="userPrice"]'


async def _buy_control_async(page: Any) -> Any | None:
    return await _first_visible_async(
        *_role_pair(page, BUY_CONTROL), page.get_by_text(BUY_CONTROL, exact=True)
    )


def _track_form(page: Any, product_id: str) -> Any:
    if not re.fullmatch(r"[0-9]+", product_id):
        raise StoreStructureError("Bandcamp track purchase form requires a verified track ID")
    return page.locator(
        '#download-panel-vm form#fan_email:has(input[type="hidden"][name="item_type"][value="track"])'
        f':has(input[type="hidden"][name="item_id"][value="{product_id}"])'
        ':not(:has(input[name="item_type"]:not([value="track"])))'
        f':not(:has(input[name="item_id"]:not([value="{product_id}"])))'
    )


async def _expand_buy_async(page: Any, product_id: str, *, force: bool) -> Any | None:
    """The price field, opening the Buy dialog first when it is not shown yet.

    None when the dialog has no price field; StoreStructureError when there
    is no Buy control to open it with.
    """

    control = await _buy_control_async(page)
    if control is None:
        raise StoreStructureError("Bandcamp purchase control changed or is unavailable")
    form = await _only_visible_async(_track_form(page, product_id))
    if form is None:
        await control.click(timeout=ACTION_TIMEOUT_MS, force=force)
        form = await _only_visible_async(_track_form(page, product_id))
    return await _only_visible_async(form.locator(PRICE_INPUT)) if form is not None else None


async def _price_field_values(
    price_input: Any,
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Bandcamp's price field as (minimum, current value, step); None where unset."""

    try:
        return (
            _decimal(await price_input.get_attribute("min")),
            _decimal(await price_input.input_value()),
            _decimal(await price_input.get_attribute("step")),
        )
    except Exception as exc:
        raise StoreStructureError("Bandcamp price field could not be inspected") from exc


async def _check_form_offer(form: Any, item: CartItem, price_input: Any | None) -> None:
    amounts = await _visible_async(form.locator(".nyp-summary-price"))
    currencies = await _visible_async(form.locator(".nyp-summary .symbol"))
    if len(amounts) > 1 or len(currencies) > 1:
        raise StoreStructureError("Bandcamp track form offer is ambiguous")
    if amounts:
        number = re.search(r"\d+(?:[.,]\d+)?", await amounts[0].inner_text())
        if number is None or _decimal(number[0].replace(",", ".")) != item.minimum_price:
            raise AddPriceConflict("Bandcamp track form price changed before the cart click")
    if currencies and _currency_from_text(await currencies[0].inner_text()) != item.currency:
        raise AddPriceConflict("Bandcamp track form currency changed before the cart click")
    if price_input is not None:
        minimum, _value, _step = await _price_field_values(price_input)
        if minimum is not None and minimum != item.minimum_price:
            raise AddPriceConflict("Bandcamp track form minimum changed before the cart click")


async def _bandcamp_quote_async(page: Any, product: StoreProduct) -> PriceQuote:
    minimum = product.price or Decimal(0)
    control = await _buy_control_async(page)
    if control is None:
        album_only = re.compile(r"^buy (?:the full )?digital album$", re.IGNORECASE)
        if await _first_visible_async(
            *_role_pair(page, album_only),
            page.get_by_text(album_only, exact=True),
        ):
            raise ProductUnavailable(
                "exact Bandcamp track is sold only as part of a full album"
            )
        # A track that is not for sale says nothing about the next one, so the store carries on.
        raise ProductUnavailable("exact Bandcamp track has no Buy button")
    try:
        region = control.locator("xpath=ancestor::h4[1]")
        control_text = await region.inner_text()
    except Exception:
        try:
            control_text = await control.inner_text()
        except Exception:
            control_text = ""
    try:
        price_input = await _expand_buy_async(page, product.product_id, force=True)
    except Exception:
        price_input = None

    try:
        suggested = _decimal(
            await page.evaluate(
                "() => (globalThis.TralbumData || {}).current?.set_price ?? null"
            )
        )
    except Exception:
        suggested = None
    step = None
    if price_input is not None:
        input_minimum, input_suggested, step = await _price_field_values(price_input)
        if input_minimum is not None:
            minimum = input_minimum
        if input_suggested is not None:
            suggested = input_suggested
    try:
        selected = purchase_price(minimum, suggested, step, suggested=NYP_PRICE.get() == "suggested")
    except AutomationError as exc:
        raise ProductUnavailable(
            "Bandcamp item has no positive cart price; open this name-your-price item manually"
        ) from exc
    currency = product.currency or _currency_from_text(control_text)
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise StoreStructureError("Bandcamp did not expose a verifiable currency")
    return PriceQuote(currency, minimum, selected)


async def _quote_async(page: Any, store: str, product: StoreProduct) -> PriceQuote:
    if store == "bandcamp":
        return await _bandcamp_quote_async(page, product)
    if product.price is None or not product.currency:
        raise StoreStructureError("beatport did not expose a verifiable price and currency")
    return PriceQuote(product.currency, product.price, product.price)


async def _open_bandcamp_cart_async(page: Any) -> bool:
    sidecart = page.locator("#sidecart")
    try:
        if await sidecart.count() and await sidecart.is_visible():
            return True  # artist pages keep it open once something is in it
    except Exception:
        pass
    cart_link = await _first_visible_match_async(
        page.locator('[data-test="mb-cart"] a[title="cart"], a[href="https://bandcamp.com/cart"]')
    )
    if cart_link is None:
        return False
    try:
        await cart_link.click(timeout=ACTION_TIMEOUT_MS)
    except Exception:
        return False

    async def cart_shown() -> bool:
        try:
            return await sidecart.is_visible() or (
                urlparse(page.url).hostname == "bandcamp.com"
                and urlparse(page.url).path == "/cart"
            )
        except Exception:
            return False

    await _poll_async(cart_shown, 3.0)
    return True


# The side cart as Bandcamp renders it (recorded in tests/fixtures/bandcamp):
#   <div id="sidecart_item_N" class="item"> <a class="itemName" href=PRODUCT>…</a>
#   <a class="delete" href="#"><span>x</span></a> <span class="price">…</span>
# The remove control is an anchor with class "delete" and the text "x", not a
# link named "remove" - which is what every verification looked for until the
# first diagnostics dump showed the rows sitting there unrecognised.
SIDECART_ROWS = "#sidecartContents #item_list .item, #item_list .item"
SIDECART_REMOVE = "a.delete"


async def _bandcamp_cart_contains_async(
    page: Any, item: CartItem, *, open_menu: bool = True
) -> bool:
    async def contains_row() -> bool:
        remove_name = re.compile(r"^(remove|x)$", re.IGNORECASE)
        expected = urlparse(item.product_url)
        rows = page.locator(SIDECART_ROWS)
        for index in range(min(await rows.count(), 500)):
            row = rows.nth(index)
            try:
                if not await row.is_visible():
                    continue
                anchors = row.locator("a[href]")
                matched = False
                for position in range(min(await anchors.count(), 10)):
                    href = await anchors.nth(position).get_attribute("href") or ""
                    url = urljoin(page.url, href)
                    found = urlparse(url)
                    if is_store_url(url, "bandcamp") and (found.hostname, found.path) == (
                        expected.hostname,
                        expected.path,
                    ):
                        matched = True
                        break
                if not matched:
                    continue
                removable = row.locator(SIDECART_REMOVE)
                if await removable.count() and await removable.first.is_visible():
                    return True
                if await _first_visible_async(row.get_by_role("link", name=remove_name)):
                    return True
            except Exception:
                continue
        return False

    if await contains_row():
        return True

    if open_menu and not await _open_bandcamp_cart_async(page):
        return False
    return await _poll_async(contains_row, 3.0)


async def _bandcamp_cart_count_async(page: Any) -> int | None:
    """How many rows the side cart shows; the menubar badge as a fallback.

    Artist pages have no menubar cart badge at all, so the badge-only count
    was always None there and the count stage never ran.
    """

    try:
        rows = page.locator(SIDECART_ROWS)
        total = await rows.count()
        if total or await page.locator("#sidecart").count():
            return total
    except Exception:
        pass
    locator = page.locator('[data-test="mb-cart"] .menubar-cart-icon text')
    try:
        values = []
        for index in range(min(await locator.count(), 5)):
            text = (await locator.nth(index).text_content() or "").strip()
            match = re.search(r"\d+", text)
            if match:
                values.append(int(match.group()))
        return max(values) if values else None
    except Exception:
        return None


async def _verify_bandcamp_click_async(
    page: Any, item: CartItem, count_before: int | None
) -> VerifyOutcome:
    """Three stages, each on its own clock: the cart count, the side cart, a reload.

    The outer budget (VERIFY_BUDGET_SECONDS) is at least the sum of the stage
    budgets, so a slow reload lands as "reload stage timed out" rather than as
    an anonymous timeout that hides which step was slow.
    """

    started = time.monotonic()
    stages = dict(VERIFY_STAGES)

    async def count_grew() -> bool:
        count_after = await _bandcamp_cart_count_async(page)
        return count_before is not None and count_after is not None and count_after > count_before

    async def by_count() -> bool:
        return await _poll_async(count_grew, stages["count"])

    async def by_sidecart() -> bool:
        return await _bandcamp_cart_contains_async(page, item)

    async def by_reload() -> bool:
        await _navigate_async(page, item.product_url, "bandcamp")
        return await _bandcamp_cart_contains_async(page, item)

    for name, check in (("count", by_count), ("sidecart", by_sidecart), ("reload", by_reload)):
        try:
            verified = await asyncio.wait_for(check(), timeout=stages[name])
        except TimeoutError:
            LOGGER.debug("Bandcamp verification stage %s timed out: track=%r", name, item.track_label)
            continue
        if verified:
            LOGGER.debug("Bandcamp cart verified at stage %s: track=%r", name, item.track_label)
            return VerifyOutcome(True, name, time.monotonic() - started)
    return VerifyOutcome(False, "reload", time.monotonic() - started)


async def _cart_contains_async(
    page: Any, item: CartItem, cancel: asyncio.Event, *, navigate: bool = True
) -> bool:
    _async_cancelled(cancel)
    if item.store == "beatport":
        from . import beatport

        return await beatport.cart_contains_async(page, item, navigate=navigate)
    if item.store != "bandcamp":
        raise StoreStructureError(f"{item.store} carts are not automated")
    if navigate:
        # A storefront side cart may expose only that seller's items. Use the
        # global cart before deciding that a purchase can safely be skipped.
        await _navigate_async(page, BANDCAMP_CART_URL, item.store)
    try:
        return await _bandcamp_cart_contains_async(page, item)
    except AutomationError:
        raise
    except Exception as exc:
        raise StoreStructureError(f"could not verify the {item.store} cart") from exc


def _track_product(
    page: Any, url: str, products: list[StoreProduct], store: str
) -> StoreProduct:
    if (
        not is_store_url(page.url, store)
        or not urlparse(url).path.startswith("/track/")
        or not _same_track_target(url, page.url, store)
    ):
        raise UnsafeMatch(f"{store} did not load the exact track URL")
    candidates = [
        p for p in products if p.store == store and is_store_url(p.url, store) and _same_track_url(page.url, p.url)
    ]
    if len(candidates) != 1:
        raise UnsafeMatch(f"{store} track identity is missing or ambiguous on its page")
    if store == "beatport" and candidates[0].product_id != _beatport_track_id(url):
        raise UnsafeMatch("Beatport track ID disagrees with its exact URL")
    product = candidates[0]
    return replace(product, url=urlparse(product.url)._replace(query="", fragment="").geturl())


async def _resolve_cart_item_async(
    page: Any, track: Track, store: str, source_url: str, cancel: asyncio.Event
) -> CartItem:
    _async_cancelled(cancel)
    require_own_track = False
    if store == "bandcamp":
        chosen = await _resolve_bandcamp_product_async(
            page, track, source_url, cancel
        )
        require_own_track = chosen.release_member
    else:
        if await _navigate_async(page, source_url, store) in {404, 410}:
            raise ProductUnavailable("linked Beatport page is no longer available")
        products = await _page_products_async(page, store, cancel)
        # A direct track link is exact by its id; otherwise the track is matched in the page code.
        direct = _direct_beatport_track_url(source_url) if store == "beatport" else None
        if direct is None:
            source = canonical_store_url(source_url, store)
            preferred = (
                _release_choice(track, products, CART_VERSION.get(), source, page.url)
                if source and urlparse(source).path.startswith("/release/") and urlparse(page.url).path.startswith("/release/")
                else None
            )
            chosen = preferred or match_release_product(track, products)
            require_own_track = chosen.release_member
        else:
            chosen = _track_product(page, direct, products, store)
    if not _same_track_url(page.url, chosen.url):
        await _navigate_async(page, chosen.url, store)
        if not _same_track_target(chosen.url, page.url, store):
            raise UnsafeMatch(f"{store} did not load the exact track URL")
        verified = _track_product(page, chosen.url, await _page_products_async(page, store, cancel), store)
        if (
            not _same_product(chosen, verified)
            or _normalise(_track_title(chosen.title, chosen.artist))
            != _normalise(_track_title(verified.title, verified.artist))
            or (chosen.mix and _normalise(chosen.mix) != _normalise(verified.mix))
            or (chosen.artist and _normalise(chosen.artist) != _normalise(verified.artist))
            or (require_own_track and not verified.own_track)
            or (chosen.price is not None and chosen.price != verified.price)
            or (chosen.currency and chosen.currency != verified.currency)
            # A track found by the autocomplete states its length only here.
            or (store == "bandcamp" and not chosen.release_member and track.duration and verified.duration
                and not same_length(track, verified))
        ):
            raise UnsafeMatch(f"{store} track identity, artist, title or version changed after release lookup")
        chosen = verified
    if not is_store_url(page.url, store) or not urlparse(page.url).path.startswith("/track/"):
        raise UnsafeMatch(f"{store} did not load an exact track page")
    if automatic_store_link(track, source_url):
        saved = [c for c in track.automatic_products if c.store == store and c.url == source_url]
        # The search read the length on this page; a page that no longer states it proves the rest.
        length = chosen.duration or next((c.duration for c in saved), 0)
        actual = Candidate(store, chosen.url, chosen.title, chosen.artist, chosen.mix, length, chosen.isrc,
                           seller=next((c.seller for c in saved), ""))
        if match_search(track, saved)[0] != "certain" or match_search(track, [actual])[0] != "certain":
            raise UnsafeMatch("Store product ID or identity changed before Add")
    try:
        quote = await _quote_async(page, store, chosen)
    except ProductUnavailable as exc:
        exc.free = chosen.free
        raise
    unresolved = CartItem(
        track.key,
        _display_text(track.label),
        store,
        source_url,
        chosen.url,
        chosen.product_id,
        chosen.title,
        quote.selected,
        quote.currency,
        False,
        quote.minimum,
        product_artist=chosen.artist,
        product_mix=chosen.mix,
        require_own_track=require_own_track,
        quoted_price=quote.selected,
        listed_price=chosen.price,
        free=chosen.free,
    )
    return replace(unresolved, already_in_cart=await _cart_contains_async(
        page, unresolved, cancel
    ))


async def _refresh_item_async(
    page: Any, expected: CartItem, cancel: asyncio.Event
) -> CartItem:
    _async_cancelled(cancel)
    await _navigate_async(page, expected.product_url, expected.store)
    if not _same_track_target(expected.product_url, page.url, expected.store):
        raise UnsafeMatch(f"{expected.store} did not reload the exact track URL")
    products = await _page_products_async(page, expected.store, cancel)
    product = _current_track_product(page, expected, products)
    quote = await _quote_async(page, expected.store, product)
    return replace(
        expected,
        product_url=product.url,
        product_id=product.product_id or expected.product_id,
        product_title=product.title,
        currency=quote.currency,
        minimum_price=quote.minimum,
        quoted_price=quote.selected,
    )


def _current_track_product(page: Any, expected: CartItem, products: list[StoreProduct]) -> StoreProduct:
    product = _track_product(page, expected.product_url, products, expected.store)
    if (
        not _same_product(expected, product)
        or _normalise(expected.product_title) != _normalise(product.title)
        or _normalise(expected.product_artist) != _normalise(product.artist)
        or _normalise(expected.product_mix) != _normalise(product.mix)
        or (expected.require_own_track and not product.own_track)
    ):
        raise UnsafeMatch(f"{expected.store} product identity or listed price changed after preflight")
    if (expected.listed_price is not None and expected.listed_price != product.price) or (
        product.currency and expected.currency != product.currency
    ):
        raise PriceConflict(f"{expected.store} product identity or listed price changed after preflight")
    return product


def _same_async_snapshot(expected: CartItem, current: CartItem) -> bool:
    current_minimum = current.minimum_price
    return (
        expected.store == current.store
        and _same_product(expected, current)
        and _normalise(expected.product_title) == _normalise(current.product_title)
        and expected.minimum_price == current_minimum
        and expected.currency == current.currency
        and expected.quoted_price == current.quoted_price
        and expected.price >= (current_minimum or Decimal(0))
    )


async def _revalidated(
    page: Any, item: CartItem, cancel: asyncio.Event, reason: str
) -> CartItem | CartResult:
    """The item as the page shows it now, or the skip result when it no longer matches."""

    try:
        current = await _refresh_item_async(page, item, cancel)
    except PriceConflict:
        conflict = "price"
    except UnsafeMatch:
        conflict = "identity"
    else:
        if _same_async_snapshot(item, current):
            return current
        conflict = "price"
    return CartResult(
        item.track_key, item.track_label, item.store, "skipped", reason, "price_changed", conflict=conflict
    )


async def _add_to_cart_async(
    page: Any, item: CartItem, cancel: asyncio.Event, *, on_click: Callable[[], None] | None = None
) -> None:
    _async_cancelled(cancel)
    if not is_store_url(page.url, item.store) or not _same_track_url(item.product_url, page.url):
        raise StoreStructureError(f"{item.store} product page changed before the cart click")
    if item.store == "beatport":
        from . import beatport

        return await beatport.add_to_cart_async(page, item, cancel, on_click=on_click)
    if item.store != "bandcamp":
        raise StoreStructureError(f"{item.store} carts are not automated")
    try:
        _current_track_product(page, item, await _page_products_async(page, item.store, cancel))
    except PriceConflict as exc:
        raise AddPriceConflict("Bandcamp track no longer matches the preflight") from exc
    except UnsafeMatch as exc:
        raise AddIdentityConflict("Bandcamp track no longer matches the preflight") from exc
    await _expand_buy_async(page, item.product_id, force=False)
    form = await _only_visible_async(_track_form(page, item.product_id))
    if form is None:
        raise AddIdentityConflict("Bandcamp exact track purchase form is missing or ambiguous")
    add_button = await _only_visible_async(form.locator('button[data-bind="click: addToCart"]'))
    if add_button is None or (await add_button.inner_text()).strip().casefold() != "add to cart":
        raise StoreStructureError("Bandcamp track form add-to-cart control changed or is unavailable")
    prices = await _visible_async(form.locator(PRICE_INPUT))
    if len(prices) > 1:
        raise StoreStructureError("Bandcamp track form price input is ambiguous")
    price_input = prices[0] if prices else None
    await _check_form_offer(form, item, price_input)
    if price_input is not None:
        await price_input.fill(format(item.price, "f"), timeout=ACTION_TIMEOUT_MS)
        await _check_form_offer(form, item, price_input)
        try:
            entered = _decimal(await price_input.input_value(timeout=ACTION_TIMEOUT_MS))
        except Exception as exc:
            raise StoreStructureError("Bandcamp track form approved amount could not be read back") from exc
        if entered != item.price:
            raise AddPriceConflict("Bandcamp track form did not retain the approved amount")
    elif item.price > (item.minimum_price or Decimal(0)):
        raise StoreStructureError(
            "Bandcamp no longer exposes the editable price field"
        )
    if not is_store_url(page.url, item.store) or not _same_track_url(item.product_url, page.url):
        raise StoreStructureError(f"{item.store} product page changed before the cart click")
    _async_cancelled(cancel)
    if on_click is not None:
        on_click()
    try:
        await add_button.click(timeout=ACTION_TIMEOUT_MS)
    except Exception as exc:
        raise CartUnverified(f"{item.store} cart click could not be verified") from exc


_SCRIPT_BODY = re.compile(r"<script\b[^>]*>.*?</script>", re.IGNORECASE | re.DOTALL)
_QUERY_STRING = re.compile(r"\?[^\s\"'<>]*")
# The diagnostics now come from the user's own signed-in browser, so an account's e-mail
# address can be on the page.
_EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")


def redact_diagnostic_html(html_text: str) -> str:
    """What is safe to keep of a page: no script bodies, query strings or e-mail addresses, bounded."""

    text = _SCRIPT_BODY.sub("<script></script>", html_text or "")
    text = _QUERY_STRING.sub("?<redacted>", text)
    text = _EMAIL.sub("<email>", text)
    return text[:MAX_HTML_BYTES]


def _prune_diagnostics(root: Path) -> None:
    folders = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name)
    for stale in folders[:-CART_DIAGNOSTICS_KEEP]:
        shutil.rmtree(stale, ignore_errors=True)


async def save_cart_diagnostics(
    page: Any, store: str, product_url: str, code: str
) -> Path | None:
    """Keep a screenshot and a redacted copy of the page when a cart step failed.

    Every "fix" to the Bandcamp flow so far was made without the DOM that
    broke it; this is what the next one starts from. Best effort: a failure
    here is logged and never changes the cart result.
    """

    try:
        root = data_dir() / "cart-diagnostics"
        root.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^A-Za-z0-9]+", "-", urlparse(product_url).path).strip("-")[:40] or "page"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder = root / f"{stamp}-{store}-{slug}"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            await page.screenshot(path=str(folder / "page.png"), full_page=False)
        except Exception as exc:
            LOGGER.debug("Cart diagnostics screenshot failed: %s", type(exc).__name__)
        try:
            html_text = await page.content()
            (folder / "page.html").write_text(redact_diagnostic_html(html_text), encoding="utf-8")
        except Exception as exc:
            LOGGER.debug("Cart diagnostics page copy failed: %s", type(exc).__name__)
        meta = {
            "store": store,
            "code": code,
            "product_url": redact_url(product_url),
            "page_url": redact_url(str(getattr(page, "url", "") or "")),
            "saved_at": stamp,
        }
        (folder / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        _prune_diagnostics(root)
        LOGGER.info("Cart diagnostics saved: %s", folder)
        return folder
    except Exception as exc:
        LOGGER.debug("Cart diagnostics could not be saved: %s", type(exc).__name__)
        return None


