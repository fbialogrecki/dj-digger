"""Beatport cart through the user's own signed-in browser.

The page states it relies on are reproduced in tests/fixtures/beatport. The
product is never found by artist and title here: the track is the exact id from
a direct link or from the release page's own rows, and the add control is the
one of that id (spec section 3.6).
"""

import asyncio
import contextlib
import json
import re
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from ..cart_models import (
    VERIFY_STAGES,
    AddIdentityConflict,
    AddPriceConflict,
    AlreadyPurchased,
    CartItem,
    CartUnverified,
    NotLoggedIn,
    PriceConflict,
    StoreProduct,
    StoreStructureError,
    UnsafeMatch,
    VerifyOutcome,
)
from ..http import REQUEST_HEADERS, UnsafeRedirect, follow_redirects
from ..links import host_of
from ..soundcloud import create_requests_session
from ..store_match import _conflicting_products, _normalise, _same_track_url
from ..store_parse import _currency_from_text, _decimal, beatport_title, release_track_count
from ..store_urls import _beatport_track_id, _direct_beatport_track_url, is_store_url
from ..webext.page import ACTION_TIMEOUT_MS
from . import bandcamp

BEATPORT_CART_URL = "https://www.beatport.com/cart"
# Release rows (narrow windows render list items) and the cart page's rows.
# The last one is the redesign seen live on 2026-12-25; an account may still get the pages before it.
ROWS = '[data-testid="tracks-table-row"], [data-testid="tracks-list-item"], .row:has([data-overlayfor^="track-"])'
# The add control, or what it turns into once the track is in the cart.
ADD = 'button[aria-label^="Add track"], button[aria-label$="is already in your cart"]'
# A track page's own control; the recommendations below it are rows with theirs.
MAIN_ADD = (f':is({ADD}):not([data-testid="tracks-table-row"] *):not([data-testid="tracks-list-item"] *)'
            ':not([data-overlayfor] *)')
CART_LINK = 'a[data-testid="header-mainnav-link-cart"]'
# A real cart row has a "Move to cart" control; a recommendation has "Add track ...".
CART_ROW_MARK = '[aria-label="Move to cart"]'
# Add track 'SPACESHIP' (Original Mix) by Artist, Other to cart. Price: $1.49
ADD_LABEL = re.compile(r"Add track '(.*)'(?: \((.*)\))? by (.*) to cart\. Price: (.+)", re.DOTALL)
IN_CART_LABEL = re.compile(r"Track '.*' is already in your cart", re.DOTALL)
MAX_ROWS = 200
CONTROL_WAIT_SECONDS = 10.0
# The header hydrates showing "0 items" and loads the account's cart a moment later (0.6-1.4 s live,
# 2026-10-08); a click before that does nothing and the count it jumps to looks like a verified add.
# A count is trusted once it held this long.
COUNT_SETTLE_SECONDS = 2.0
# Adding a track the account already bought opens "You've previously purchased Track 'T'. Are you sure
# you'd like to repurchase it again?" with Add to cart / Cancel (live 2026-10-08): the answer is Cancel.
REPURCHASE = re.compile(r"previously purchased", re.IGNORECASE)


def parse_add_label(label: str) -> tuple[str, str, Decimal, str] | None:
    """(title, artist, price, currency) of an add control's label, None when it is not one."""

    match = ADD_LABEL.fullmatch((label or "").strip())
    amount = re.search(r"\d+(?:[.,]\d+)?", match.group(4)) if match else None
    price = _decimal(amount.group().replace(",", ".")) if amount else None
    currency = _currency_from_text(match.group(4)) if match else ""
    if match is None or price is None or not currency:
        return None
    title, version, artist, _price = match.groups()
    return beatport_title(title, version), artist, price, currency


def _on_track_page(page: Any, product_id: str) -> bool:
    return bool(_direct_beatport_track_url(page.url) and _beatport_track_id(page.url) == product_id)


async def _label(buttons: Any) -> str:
    info = await buttons.all_texts_and_attrs(["aria-label"], text=False, limit=1)
    return (info[0]["attrs"].get("aria-label") or "") if info else ""


async def _row_tracks(page: Any, row: Any) -> list[tuple[str, str]]:
    """(url, numeric id) of every track link in a row."""

    anchors = await row.locator('a[href*="/track/"]').all_texts_and_attrs(
        ["href"], text=False, limit=10
    )
    urls = [urljoin(page.url, a["attrs"].get("href") or "").split("#", 1)[0] for a in anchors]
    return [(url, _beatport_track_id(url)) for url in urls]


async def add_control_async(page: Any, product_id: str) -> tuple[Any, str] | None:
    """The add button of exactly this product with its label, None when the page has none."""

    if _on_track_page(page, product_id):
        button = await bandcamp._only_visible_async(page.locator(MAIN_ADD))
        label = await _label(button) if button is not None else ""
        return (button, label) if label else None
    rows = page.locator(ROWS)
    for index in range(min(await rows.count(), MAX_ROWS)):
        row = rows.nth(index)
        if product_id not in [found for _url, found in await _row_tracks(page, row)]:
            continue
        buttons = row.locator(ADD)
        label = await _label(buttons)
        if label:
            return buttons.first, label
    return None


def _product(
    label: str, url: str, product_id: str, *, release_member: bool = False, own_track: bool = False
) -> StoreProduct | None:
    parsed = parse_add_label(label)
    match = ADD_LABEL.fullmatch(label.strip())
    if parsed is None or match is None or not _direct_beatport_track_url(url):
        return None
    title, artist, price, currency = parsed
    url = urlparse(url)._replace(query="", fragment="").geturl()
    return StoreProduct(
        "beatport", url, product_id, title, artist, price, currency, match[2] or "",
        release_member, own_track,
    )


async def with_labels_async(page: Any, products: list[StoreProduct]) -> list[StoreProduct]:
    """The page's products with the version, artists and price its add controls state.

    Release anchors only carry the bare title, so every mix of a release looks
    alike and has no price until its row's own control is read.
    """

    by_id = {product.product_id: product for product in products}
    found: list[StoreProduct | None] = []
    try:
        pid = _beatport_track_id(page.url)
        if _on_track_page(page, pid):
            found.append(_product(await _label(page.locator(MAIN_ADD)), page.url, pid, own_track=True))
        else:
            rows = page.locator(ROWS)
            count = await rows.count()
            # Rows of the redesign do not name their release: they are its tracks when the page has just as many.
            whole = 0 < count == release_track_count(await page.content(), page.url)
            for index in range(min(count, MAX_ROWS)):
                row = rows.nth(index)
                tracks = set(await _row_tracks(page, row))
                if len(tracks) != 1:
                    continue
                releases = await row.locator('a[href*="/release/"]').all_texts_and_attrs(
                    ["href"], text=False, limit=10
                )
                release_urls = {urljoin(page.url, a["attrs"].get("href") or "") for a in releases}
                member = urlparse(page.url).path.startswith("/release/") and all(
                    is_store_url(url, "beatport") and _same_track_url(page.url, url)
                    for url in release_urls
                ) and (bool(release_urls) or whole)
                found.append(_product(await _label(row.locator(ADD)), *tracks.pop(), release_member=member))
    except Exception:
        pass  # the anchors alone still identify; the quote then reports the missing price
    for product in found:
        if product is not None:
            earlier = by_id.get(product.product_id)
            if earlier and (earlier.release_member or earlier.own_track):
                if not _same_track_url(earlier.url, product.url) or _conflicting_products(earlier, product):
                    raise UnsafeMatch("Beatport track page or release row disagrees with product identity or offer")
            if product.own_track and earlier and not earlier.own_track:
                earlier = None
            by_id[product.product_id] = product.merged_over(earlier) if earlier else product
    return list(by_id.values())


def landed_url(url: str) -> str:
    """Where a link's redirects end, or the link as it is when that cannot be read safely."""

    session = create_requests_session(max_retries=1)
    try:
        response, landed = follow_redirects(session, url, headers=REQUEST_HEADERS, timeout=10, stream=True)
        response.close()
        return landed
    except (UnsafeRedirect, requests.RequestException):
        return url
    finally:
        session.close()


def expand_short_link(url: str) -> str:
    """The Beatport page behind a btprt.dj link; any other link, or one that leads nowhere, as it is."""

    if host_of(url) != "btprt.dj":
        return url
    landed = landed_url(url)
    # A dead short link lands on the home page, which says nothing about the track.
    return landed if is_store_url(landed, "beatport") and urlparse(landed).path.strip("/") else url


async def _cart_rows(page: Any, product_id: str) -> tuple[bool, int]:
    """Whether a real cart row holds the product, and how many real rows there are."""

    rows = page.locator(ROWS)
    real = 0
    for index in range(min(await rows.count(), MAX_ROWS)):
        row = rows.nth(index)
        if not await row.locator(CART_ROW_MARK).count():
            continue
        real += 1
        if product_id in [found for _url, found in await _row_tracks(page, row)]:
            return True, real
    return False, real


async def _in_cart_here(page: Any, product_id: str) -> bool:
    """Whether the product's own page says it is in the cart.

    Only a yes counts: before the page hydrates the control offers "Add" either way.
    """

    if not _on_track_page(page, product_id):
        return False
    found = await add_control_async(page, product_id)
    return bool(found and IN_CART_LABEL.fullmatch(found[1].strip()))


async def open_cart(page: Any) -> None:
    """The cart page; /cart moves on to /cart/cart/<id> client-side, or home when signed out."""

    await bandcamp._navigate_async(page, BEATPORT_CART_URL, "beatport")

    async def settled() -> bool:
        return urlparse(page.url).path != "/cart"

    await bandcamp._poll_async(settled, 8.0)
    if not urlparse(page.url).path.startswith("/cart/"):
        raise NotLoggedIn("not logged in to Beatport")


async def cart_contains_async(page: Any, item: CartItem, *, navigate: bool = True) -> bool:
    """Whether the signed-in account's cart holds the item; NotLoggedIn when it is not signed in."""

    if navigate:
        if await _in_cart_here(page, item.product_id):
            return True
        await open_cart(page)
    count = await settled_count_async(page)
    if count == 0:
        return False
    deadline = time.monotonic() + 8.0
    while True:
        found, real = await _cart_rows(page, item.product_id)
        # The rows render after the counter; stop once all of them are there.
        if found or (real and real >= (count or 1)) or time.monotonic() >= deadline:
            return found
        await asyncio.sleep(0.2)


async def cart_count_async(page: Any) -> int | None:
    """The header counter ("Open cart, 1 items"), None where the page has none."""

    try:
        match = re.search(r"(\d+) items?", await _label(page.locator(CART_LINK)))
    except Exception:
        return None
    return int(match.group(1)) if match else None


async def settled_count_async(page: Any) -> int | None:
    """The header counter once the account's cart has loaded into it (see COUNT_SETTLE_SECONDS);
    None when the page shows no counter within CONTROL_WAIT_SECONDS."""

    deadline = time.monotonic() + CONTROL_WAIT_SECONDS
    seen, since = None, time.monotonic()
    while time.monotonic() < deadline:
        count = await cart_count_async(page)
        if count != seen:
            seen, since = count, time.monotonic()
        elif count is not None and time.monotonic() - since >= COUNT_SETTLE_SECONDS:
            return count
        await asyncio.sleep(0.2)
    return seen


async def add_to_cart_async(
    page: Any, item: CartItem, cancel: asyncio.Event, *, on_click: Callable[[], None] | None = None
) -> None:
    """Click the control of this product, after its label still matches the preflight snapshot."""

    found = None

    async def rendered() -> bool:
        # The page hydrates after it loaded: until then the control is missing or unlabelled.
        nonlocal found
        found = await add_control_async(page, item.product_id)
        return bool(found and (parse_add_label(found[1]) or IN_CART_LABEL.fullmatch(found[1].strip())))

    await bandcamp._poll_async(rendered, CONTROL_WAIT_SECONDS)
    product = _product(found[1], page.url, item.product_id) if found else None
    if found is None or product is None:
        raise StoreStructureError("Beatport add-to-cart control changed or is unavailable")
    if (
        _normalise(product.title) != _normalise(item.product_title)
        or (item.quoted_price is not None and (
            _normalise(product.artist) != _normalise(item.product_artist)
            or _normalise(product.mix) != _normalise(item.product_mix)
        ))
    ):
        raise AddIdentityConflict("Beatport add-to-cart control no longer matches the preflight")
    if (product.price, product.currency) != (item.price, item.currency):
        raise AddPriceConflict("Beatport add-to-cart control no longer matches the preflight")
    if not is_store_url(page.url, "beatport") or not _same_track_url(item.product_url, page.url):
        raise StoreStructureError("Beatport product page changed before the cart click")
    try:
        published = bandcamp._track_product(
            page, item.product_url, bandcamp.products_from_html(await page.content(), page.url, "beatport"),
            "beatport",
        )
        if not published.own_track or _conflicting_products(published, product):
            raise UnsafeMatch("Beatport current track and add control disagree")
        bandcamp._current_track_product(page, item, [product.merged_over(published)])
    except PriceConflict as exc:
        raise AddPriceConflict("Beatport add-to-cart control no longer matches the preflight") from exc
    except UnsafeMatch as exc:
        raise AddIdentityConflict("Beatport add-to-cart control no longer matches the preflight") from exc
    label = json.dumps(found[1], ensure_ascii=False)
    button = await bandcamp._only_visible_async(page.locator(f"{MAIN_ADD}[aria-label={label}]"))
    if button is None:
        raise StoreStructureError("Beatport add-to-cart control changed before the cart click")
    bandcamp._async_cancelled(cancel)
    if on_click is not None:
        on_click()
    try:
        await button.click(timeout=ACTION_TIMEOUT_MS)
    except Exception as exc:
        raise CartUnverified("beatport cart click could not be verified") from exc


async def verify_click_async(
    page: Any, item: CartItem, count_before: int | None
) -> VerifyOutcome:
    """The header counter first, then the cart page, each on its own clock."""

    started = time.monotonic()
    stages = dict(VERIFY_STAGES)

    async def by_count() -> bool:
        async def grew() -> bool:
            if await page.get_by_text(REPURCHASE).count():
                with contextlib.suppress(Exception):
                    await page.get_by_role("button", name="Cancel", exact=True).first.click(timeout=ACTION_TIMEOUT_MS)
                raise AlreadyPurchased("bought on this Beatport account already; not added again")
            after = await cart_count_async(page)
            return count_before is not None and after is not None and after > count_before

        return await bandcamp._poll_async(grew, stages["count"])

    async def by_cart() -> bool:
        await open_cart(page)
        return await cart_contains_async(page, item, navigate=False)

    for name, check, seconds in (
        ("count", by_count, stages["count"]),
        ("cart", by_cart, stages["reload"]),
    ):
        try:
            verified = await asyncio.wait_for(check(), timeout=seconds)
        except TimeoutError:
            continue
        if verified:
            return VerifyOutcome(True, name, time.monotonic() - started)
    return VerifyOutcome(False, "cart", time.monotonic() - started)
