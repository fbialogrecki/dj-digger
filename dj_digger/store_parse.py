"""Reading products, prices and currencies out of a store page.

Structured metadata, Bandcamp's TralbumData, and the visible DOM are merged by
canonical product path; the HTML size is bounded before parsing.
"""

import json
import re
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from dj_digger.automation_errors import AutomationError

from .cart_models import SecurityChallengeBlocked, StoreProduct, UnsafeMatch
from .store_match import _conflicting_products, _normalise, _same_track_url
from .store_urls import _beatport_track_id, _direct_beatport_track_url, is_free_page, is_store_url

MAX_HTML_BYTES = 2_000_000


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() and result >= 0 else None


def _milliseconds(value: Any, unit: int = 1) -> int | None:
    number = _decimal(value)
    return round(number * unit) or None if number is not None and number < 10**9 else None


def purchase_price(
    minimum: Decimal, default: Decimal | None, step: Decimal | None, *, suggested: bool = False
) -> Decimal:
    """Choose a declared positive price without probing the seller's form: the minimum, or with
    ``suggested`` the seller's own higher default when there is one."""

    if suggested and default is not None and default > minimum:
        return default
    if minimum > 0:
        return minimum
    if default is not None and default > 0:
        return default
    if step is not None and step > 0:
        return step
    raise AutomationError("store did not declare a positive purchase price")


def _json_objects(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _json_objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _json_objects(child)


def _property_value(item: dict[str, Any], *names: str) -> str:
    wanted = set(names)
    properties = item.get("additionalProperty") or []
    if isinstance(properties, dict):
        properties = [properties]
    for prop in properties:
        if isinstance(prop, dict) and prop.get("name") in wanted:
            value = prop.get("value")
            if value is not None:
                return str(value)
    return ""


def _artist_name(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return str(value.get("name") or "").strip()
    if isinstance(value, list):
        return ", ".join(filter(None, (_artist_name(item) for item in value)))
    return ""


def _offer_values(offer: dict[str, Any]) -> tuple[Decimal | None, str]:
    specification = offer.get("priceSpecification") or {}
    minimum = specification.get("minPrice") if isinstance(specification, dict) else None
    price = _decimal(minimum if minimum is not None else offer.get("price"))
    currency = str(offer.get("priceCurrency") or "").upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        currency = ""
    return price, currency


def _offer(item: dict[str, Any]) -> tuple[Decimal | None, str]:
    offers = item.get("offers") or {}
    if isinstance(offers, list):
        values = {_offer_values(offer) for offer in offers if isinstance(offer, dict)}
        return values.pop() if len(values) == 1 else (None, "")
    if not isinstance(offers, dict):
        return None, ""
    return _offer_values(offers)


def _structured_products(soup: BeautifulSoup, store: str) -> list[StoreProduct]:
    products: list[StoreProduct] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.get_text() or "")
        except (TypeError, ValueError):
            continue
        for item in _json_objects(data):
            url = str(item.get("url") or item.get("@id") or "").split("#", 1)[0]
            if not is_store_url(url, store) or "/track/" not in urlparse(url).path:
                continue
            if store == "beatport":
                product_id = _beatport_track_id(url)
                if not product_id.isdigit():
                    continue
            else:
                # Bandcamp album, discography and merchandise offers can reuse the track page URL.
                if _property_value(item, "item_type") in {"a", "b", "p"} and not _property_value(item, "track_id"):
                    continue
                product_id = _property_value(item, "track_id", "item_id")
            title = str(item.get("name") or "").strip()
            if not product_id.isdigit() or not title:
                continue
            price, currency = _offer(item)
            products.append(
                StoreProduct(
                    store=store,
                    url=url,
                    product_id=product_id,
                    title=title,
                    artist=_artist_name(item.get("byArtist")),
                    price=price,
                    currency=currency,
                )
            )
    return products


def products_from_html(html: str, page_url: str, store: str) -> list[StoreProduct]:
    """Extract bounded, public product metadata from an already loaded store page."""

    if not is_store_url(page_url, store):
        raise AutomationError("store redirected outside its canonical HTTPS domain")
    if len((html or "").encode("utf-8")) > MAX_HTML_BYTES:
        raise AutomationError("store page is too large to inspect safely")

    soup = BeautifulSoup(html or "", "html.parser")
    title = soup.title.get_text(" ", strip=True).casefold() if soup.title else ""
    visible_text = soup.get_text(" ", strip=True).casefold()
    if (
        "just a moment" in title
        or "client challenge" in title
        or "captcha" in title
        or "performing security verification" in visible_text
        or "verify you are human" in visible_text
        or "cf-turnstile" in (html or "").casefold()
        or "/_fs-ch-" in (html or "").casefold()
    ):
        raise SecurityChallengeBlocked(
            "the store's security check did not clear on its own; complete it in the browser"
        )
    by_id: dict[str, StoreProduct] = {}
    tralbum_minimum: Decimal | None = None
    page_credited: set[str] = set()
    if store == "bandcamp":
        by_id, tralbum_minimum, page_credited = _bandcamp_tralbum_products(soup, page_url)

    for product in _structured_products(soup, store):
        if product.product_id in page_credited:
            # The page shows "by <artist>" itself; byArtist is then only the label whose page it is.
            product = replace(product, artist="")
        earlier = by_id.get(product.product_id)
        if earlier is not None:
            if store == "bandcamp" and (
                not _same_track_url(earlier.url, product.url) or _conflicting_products(earlier, product)
            ):
                raise UnsafeMatch("Bandcamp track data disagrees with structured metadata")
            product = (
                earlier.merged_over(product)
                if earlier.release_member or earlier.own_track
                else product.merged_over(earlier)
            )
        by_id[product.product_id] = product

    if store == "beatport":
        for product_id, product in _beatport_data_products(soup, page_url).items():
            earlier = by_id.get(product_id)
            if earlier and (product.own_track or product.release_member) and _conflicting_products(earlier, product):
                raise UnsafeMatch("Beatport track data disagrees with structured metadata")
            by_id[product_id] = product.merged_over(earlier) if earlier else product
        for product_id, product in _beatport_anchor_products(soup, page_url).items():
            by_id.setdefault(product_id, product)

    products = list(by_id.values())
    if store == "bandcamp" and "/track/" in urlparse(page_url).path and tralbum_minimum is not None:
        current = next((item for item in products if urlparse(item.url).path == urlparse(page_url).path), None)
        if current is not None and current.price is not None and current.price != tralbum_minimum:
            raise UnsafeMatch("Bandcamp price metadata disagrees with the product page")
    return products


def _bandcamp_tralbum_products(
    soup: Any, page_url: str
) -> tuple[dict[str, StoreProduct], Decimal | None, set[str]]:
    """Products and the page minimum price out of Bandcamp's data-tralbum blob, and the IDs of
    the products credited only by the page's own "by" line."""

    by_id: dict[str, StoreProduct] = {}
    page_credited: set[str] = set()
    tralbum_node = soup.find(attrs={"data-tralbum": True})
    if tralbum_node is None:
        return by_id, None, page_credited
    try:
        tralbum = json.loads(tralbum_node.get("data-tralbum") or "{}")
    except (TypeError, ValueError) as exc:
        raise AutomationError("Bandcamp product metadata is invalid") from exc
    current = tralbum.get("current") or {}
    artist = _artist_name(current.get("artist"))
    is_release = urlparse(page_url).path.startswith("/album/")
    current_id = str(current.get("id") or current.get("track_id") or "")
    # A free download (1) keeps the price it once had in minimum_price; the offer says 0.
    minimum = Decimal(0) if current.get("download_pref") == 1 else _decimal(current.get("minimum_price"))
    free = str(tralbum.get("freeDownloadPage") or "")
    if not is_free_page(free):
        free = "email" if minimum == 0 and (current.get("require_email") or current.get("require_email_0")) else ""
    for item in tralbum.get("trackinfo") or []:
        product_id = str(item.get("track_id") or item.get("id") or "")
        url = urljoin(page_url, str(item.get("title_link") or ""))
        title = str(item.get("title") or "").strip()
        if product_id.isdigit() and title and is_store_url(url, "bandcamp") and urlparse(url).path.startswith("/track/"):
            own = product_id == current_id and _same_track_url(url, page_url)
            track_artist = _artist_name(item.get("artist"))
            credit = (artist or track_artist) if own else (track_artist or artist)
            if not credit and (credit := _artist_name(tralbum.get("artist"))):
                page_credited.add(product_id)
            product = StoreProduct(
                "bandcamp", url, product_id, str(current.get("title") or title) if own else title,
                credit,
                release_member=is_release and urlparse(url).hostname == urlparse(page_url).hostname,
                own_track=own,
                duration=_milliseconds(item.get("duration"), 1000),
                free=free if own else "",
            )
            earlier = by_id.get(product_id)
            if is_release and earlier and (
                not _same_track_url(earlier.url, url)
                or _normalise(earlier.title) != _normalise(title)
                or _normalise(earlier.artist) != _normalise(product.artist)
            ):
                raise UnsafeMatch("Bandcamp release has conflicting tracks for one product ID")
            by_id[product_id] = product
    return by_id, minimum, page_credited


def beatport_title(name: str, mix: str | None) -> str:
    """A Beatport title as SoundCloud writes it: the default mix is left out."""

    return f"{name} ({mix})" if mix and mix.casefold() != "original mix" else name


def release_track_count(html: str, page_url: str) -> int:
    """How many tracks a Beatport release page's own data says the release in its address has; 0 when it does not."""

    script = BeautifulSoup(html, "html.parser").find("script", id="__NEXT_DATA__")
    try:
        release = json.loads(script.string)["props"]["pageProps"]["release"]
        same = urlparse(page_url).path.rstrip("/").endswith(f"/{release['release_id']}")
        return release["track_count"] if same and type(release["track_count"]) is int else 0
    except (AttributeError, KeyError, TypeError, ValueError):
        return 0


def _beatport_data_products(soup: Any, page_url: str) -> dict[str, StoreProduct]:
    """Tracks from the page's server-rendered data (``__NEXT_DATA__``).

    Unlike the add controls, it is there before the page hydrates and still has
    the price once the track is in the cart (the control then states none).
    Release rows and recommendations are whole track objects; a track page's
    own track is split over ``pageProps.track`` (price, mix, artists) and the
    ``track_name`` of its details. Since the redesign (live 2026-12-25) that track
    has it all, under ``track_`` names, and rows are no longer in the data.
    """

    script = soup.find("script", id="__NEXT_DATA__")
    try:
        data = json.loads(script.string or "") if script else None
    except ValueError:
        return {}

    release_page = re.fullmatch(r"/release/[^/]+/([0-9]+)/?", urlparse(page_url).path)

    def product(url: str, product_id: str, node: dict, name: Any, *, own=False) -> StoreProduct | None:
        price = node.get("price")
        if not (isinstance(price, dict) and isinstance(name, str) and name and product_id.isdigit()):
            return None
        artists = ", ".join(
            str(a.get("name")) for a in node.get("artists") or []
            if isinstance(a, dict) and a.get("name") and a.get("type") != "Remixer"  # as the add control credits it
        )
        currency = str(price.get("code") or price.get("currency") or "").upper()
        release = node.get("release")
        mix = node.get("mix_name")
        mix = mix.strip() if isinstance(mix, str) else ""
        return StoreProduct(
            "beatport", url, product_id, beatport_title(name, mix), artists,
            _decimal(price.get("value")), currency, mix,
            release_member=bool(
                release_page and isinstance(release, dict) and str(release.get("id")) == release_page[1]
            ),
            own_track=own,
            duration=_milliseconds(node.get("length_ms") or node.get("track_length_ms")),
            isrc=str(node.get("isrc") or ""),
        )

    by_id: dict[str, StoreProduct] = {}
    stack, details = [data], {}
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
            continue
        if not isinstance(node, dict):
            continue
        stack.extend(node.values())
        if isinstance(node.get("track_id"), int):
            details[str(node["track_id"])] = node.get("track_name")
        slug = node.get("slug")
        if isinstance(node.get("id"), int) and "mix_name" in node and isinstance(slug, str):
            url = f"https://www.beatport.com/track/{slug}/{node['id']}"
            found = product(url, str(node["id"]), node, node.get("name")) if is_store_url(url, "beatport") else None
            if found is not None:
                earlier = by_id.get(found.product_id)
                if found.release_member and earlier and earlier.release_member and (
                    not _same_track_url(earlier.url, found.url)
                    or _conflicting_products(earlier, found)
                ):
                    raise UnsafeMatch("Beatport release has conflicting tracks for one product ID")
                if not earlier or found.release_member or not earlier.release_member:
                    by_id[found.product_id] = found
    page_id = _beatport_track_id(page_url) if _direct_beatport_track_url(page_url) else ""
    own = ((data or {}).get("props") or {}).get("pageProps", {}).get("track") if isinstance(data, dict) else None
    if page_id:
        by_id.pop(page_id, None)  # recommendations have no authority over this track's identity
    if page_id and isinstance(own, dict):
        own_id = own.get("id", own.get("track_id"))
        if own_id is None:
            return by_id
        if str(own_id) != page_id:
            raise UnsafeMatch("Beatport track metadata disagrees with the URL's product ID")
        url = urlparse(page_url)._replace(query="", fragment="").geturl()
        found = product(url, page_id, own, own.get("name") or details.get(page_id), own=True)
        if found is not None:
            by_id[page_id] = found
    return by_id


def _beatport_anchor_products(soup: Any, page_url: str) -> dict[str, StoreProduct]:
    """Track products scraped straight off Beatport anchors."""

    by_id: dict[str, StoreProduct] = {}
    for anchor in soup.find_all("a", href=True):
        if str(anchor.get("href")).startswith("#"):
            continue  # "Skip to main content" points into the page itself
        url = urljoin(page_url, str(anchor.get("href") or "")).split("#", 1)[0]
        if not is_store_url(url, "beatport") or "/track/" not in urlparse(url).path:
            continue
        product_id = _beatport_track_id(url)
        title = str(
            anchor.get("aria-label") or anchor.get("title") or anchor.get_text(" ", strip=True)
        ).strip()
        if product_id.isdigit() and title and product_id not in by_id:
            by_id[product_id] = StoreProduct("beatport", url, product_id, title)
    return by_id


def _currency_from_text(value: str) -> str:
    match = re.search(r"\b(GBP|USD|EUR|AUD|CAD|JPY|PLN|CHF|SEK|NOK|DKK)\b", value.upper())
    if match:
        return match.group(1)
    for symbol, currency in (("£", "GBP"), ("€", "EUR"), ("$", "USD")):
        if symbol in value:
            return currency
    return ""
