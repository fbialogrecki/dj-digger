"""Read-only, track-only search pages in an extension session."""

import json
import re
from contextlib import closing
from dataclasses import replace
from http.client import HTTPException, HTTPSConnection
from time import monotonic
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from ..cart_models import SecurityChallengeBlocked, UnsafeMatch
from ..http import USER_AGENT
from ..store_match import Candidate, _normalise, split_version
from ..store_parse import products_from_html
from ..store_urls import is_store_url
from ..webext.page import PageTimeout
from .bandcamp import SEARCH_FIELD, SEARCH_RESULTS
from .beatport import landed_url

PAGES = {"beatport": "https://www.beatport.com/search/tracks",
         "bandcamp": "https://bandcamp.com/search"}
CHALLENGE = re.compile(
    r"client challenge|just a moment|captcha|verify (?:that )?you are human|"
    r"access denied|too many requests|security check|checking your browser|attention required",
    re.I,
)


class Blocked(Exception):
    """Stop using this store for the rest of the batch."""


def product_url(store, url):
    if not is_store_url(url, store):
        raise ValueError
    pattern = (r"https://www\.beatport\.com/track/[\w-]+/[1-9][0-9]*/?"
               if store == "beatport" else r"https://[a-z0-9-]+\.bandcamp\.com/track/[\w-]+/?")
    if len(url) > 1024 or not re.fullmatch(pattern, url):
        raise ValueError
    return url.rstrip("/")


def _found_url(store, url, title, query):
    """The product's address. A label's Bandcamp on its own domain forwards to its bandcamp.com one, which is asked
    for only when the query names the title."""
    try:
        return product_url(store, url)
    except ValueError:
        if (store != "bandcamp" or urlsplit(url).scheme != "https"
                or not set(_normalise(split_version(title)[0]).split()) <= set(_normalise(query).split())):
            raise
        return product_url(store, landed_url(url))


def _readable(read, rows):
    """Every row that can be read. One odd row does not hide the rest, but when none can, the page has changed."""
    items = []
    for row in rows:
        try:
            items.append(read(row))
        except ValueError:
            continue
    if rows and not items:
        raise ValueError
    return items


def artwork_url(url):
    if isinstance(url, str) and len(url) <= 1024 and re.fullmatch(
        r"https://(?:f4\.bcbits\.com/img|geo-media\.beatport\.com/image_size)"
        r"(?:/[\w-][\w.-]*)+", url, re.ASCII
    ) and ".." not in url:
        return url
    return ""


_MAX_COVER = 1024 * 1024
_COVER_SIGNATURES = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n",
                     "image/webp": b"RIFF"}


def artwork_bytes(url: str) -> bytes:
    """Fetch one public search cover on a worker. The decoder must still check dimensions."""
    if not artwork_url(url):
        return b""
    target = urlsplit(url)
    headers = {"User-Agent": USER_AGENT, "Accept": ", ".join(_COVER_SIGNATURES),
               "Accept-Encoding": "identity"}
    deadline = monotonic() + 6
    try:
        # A fresh direct connection has no cookie jar, netrc, redirects or retries.
        with closing(HTTPSConnection(target.netloc, timeout=4)) as connection:
            connection.request("GET", target.path, headers=headers)
            with connection.getresponse() as response:
                mime = response.getheader("Content-Type", "").partition(";")[0].strip().lower()
                size = response.getheader("Content-Length")
                if (response.status != 200 or mime not in _COVER_SIGNATURES
                        or response.getheader("Content-Encoding", "identity").lower() != "identity"
                        or response.getheader("Transfer-Encoding", "").lower() not in ("", "chunked")
                        or size is not None and (not size.isdecimal() or int(size) > _MAX_COVER)):
                    return b""
                data = bytearray()
                while monotonic() < deadline:
                    chunk = response.read1(min(65536, _MAX_COVER + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > _MAX_COVER:
                        return b""
                else:
                    return b""
                if size is not None and len(data) != int(size):
                    return b""
                if mime == "image/webp" and data[8:16] not in (b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X"):
                    return b""
                return bytes(data) if data.startswith(_COVER_SIGNATURES[mime]) else b""
    except (OSError, HTTPException, ValueError, OverflowError):
        return b""


def _beatport_rows(soup, query):
    """The tracks Beatport's own page data lists for this query, best first (up to 150, live 2026-12-25)."""
    try:
        queries = json.loads(soup.find("script", id="__NEXT_DATA__").string)["props"]["pageProps"]["dehydratedState"]["queries"]
        rows = next(item["state"]["data"]["data"] for item in queries if item["state"]["status"] == "success"
                    and item["queryKey"][0] == "search-tracks" and item["queryKey"][1]["q"] == query)
    except (AttributeError, IndexError, KeyError, StopIteration, TypeError):
        raise ValueError from None
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError
    return rows


def _beatport_candidate(row):
    try:
        number, title, version, length = row["track_id"], row["track_name"], row["mix_name"] or "", row["length"] or 0
        artist = ", ".join(dict.fromkeys(
            person["artist_name"] for person in row["artists"] if person["artist_type_name"] != "Remixer"))
        isrc = row.get("isrc") or ""
        cover = str((row.get("release") or {}).get("release_image_dynamic_uri") or "")
    except (AttributeError, KeyError, TypeError):
        raise ValueError from None
    if (type(number) is not int or type(length) is not int or length < 0
            or not all(isinstance(text, str) and len(text) <= 500 for text in (title, version, artist, isrc))
            or not title.strip()):
        raise ValueError
    # Only the number counts; Beatport opens it under any name.
    slug = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-") or "track"
    return Candidate("beatport", product_url("beatport", f"https://www.beatport.com/track/{slug}/{number}"), title, artist,
                     version, length, isrc, artwork_url(cover.replace("{w}x{h}", "250x250")))


def _candidate(store, row, query):
    link = row.select_one(".heading a[href]")
    if link is None:
        raise ValueError
    title = link.get_text(" ", strip=True)
    sub = row.select_one(".subhead")
    artist = re.sub(r"^by\s+", "", sub.get_text(" ", strip=True)) if sub else ""
    if not title.strip() or max(map(len, (title, artist))) > 500:
        raise ValueError
    href = link["href"]
    if re.search(r"[\x00-\x20\\]", href):
        raise ValueError
    url = urljoin(PAGES[store], href).split("?")[0].split("#")[0]
    image = row.select_one("img[src]")
    artwork = artwork_url(image["src"]) if image else ""
    return Candidate(store, _found_url(store, url, title, query), title, artist, artwork=artwork)


def _document(page):
    html = page.content()
    if len(html.encode()) > 2_000_000:
        raise ValueError
    soup = BeautifulSoup(html, "html.parser")
    if CHALLENGE.search(soup.get_text(" ", strip=True)) or soup.select_one(
        '#challenge-form, .cf-turnstile, [class*="captcha"], iframe[src*="challenge"]'
    ):
        raise Blocked
    return soup


def _suggestions(page, query, cancel):
    """Use a fresh home document so prior suggestions cannot leak into this query."""
    home = "https://bandcamp.com/"
    response = page.goto(home, timeout=15000)
    if response.status in (401, 403, 429) or page.url != home:
        raise Blocked
    if cancel.is_set():
        raise ValueError
    _document(page)
    if response.status != 200:
        raise ValueError
    field = page.get_by_placeholder(SEARCH_FIELD).first
    try:
        field.wait_for(timeout=5000)  # the page can draw its search box a moment after it loads
    except PageTimeout:
        _document(page)
        return None  # No query sent. Use the regular search route.
    anchors = page.locator(SEARCH_RESULTS)
    if anchors.count() or cancel.is_set():
        raise ValueError
    field.fill(query, timeout=3000)
    for _ in range(20):
        if cancel.wait(0.25):
            raise ValueError
        if anchors.count():
            break
    _document(page)
    if page.url != home or field.input_value(timeout=1000) != query:
        raise ValueError
    if not anchors.count():
        # Nothing shown can also mean that the suggestions did not load, unless the list says so itself.
        return [], page.locator(".no-results").count() > 0
    if not anchors.first.is_visible():
        raise ValueError
    rows = anchors.all_texts_and_attrs(["href"], limit=41)
    if not 0 < len(rows) <= 40:
        raise ValueError

    def candidate(row):
        url = urlsplit(row["attrs"]["href"])._replace(query="", fragment="").geturl()
        lines = [text.strip() for text in row["text"].splitlines() if text.strip()]
        if not lines:
            raise ValueError
        artist = next((line[3:].strip() for line in lines[1:] if line.lower().startswith("by ")), "")
        return Candidate("bandcamp", _found_url("bandcamp", url, lines[0], query), lines[0], artist)

    return _readable(candidate, [row for row in rows if urlsplit(
        row["attrs"]["href"] or "").path.startswith("/track/")]), True


def read_products(page, store, url, cancel):
    """The tracks a store page names itself, with their length: the artist's own page or one product."""
    if cancel.is_set():
        raise ValueError
    response = page.goto(url, timeout=15000)
    if response.status in (401, 403, 429):
        raise Blocked
    soup = _document(page)
    if response.status != 200 or not is_store_url(page.url, store):
        raise ValueError
    found = {}
    band = ""
    if store == "bandcamp":
        host = urlsplit(page.url).hostname
        band = soup.select_one("#band-name-location .title")
        band = band.get_text(" ", strip=True) if band else ""
        for link in soup.select('.music-grid-item a[href*="/track/"]')[:200]:
            target = urlsplit(urljoin(page.url, link["href"]))
            name = link.select_one(".title")
            if target.hostname != host or name is None:
                continue
            credit = name.select_one(".artist-override")
            artist = credit.extract().get_text(" ", strip=True) if credit else band
            found[target.path] = Candidate(store, target._replace(query="", fragment="").geturl(),
                                           name.get_text(" ", strip=True), artist)
    try:
        products = products_from_html(page.content(), page.url, store)
    except SecurityChallengeBlocked:
        raise Blocked from None
    except UnsafeMatch as exc:
        raise ValueError from exc  # a page that contradicts itself says nothing about this track
    for product in products:
        found[urlsplit(product.url).path] = Candidate(
            store, product.url, product.title, product.artist, product.mix, product.duration or 0)
    items = []
    for item in found.values():
        try:
            items.append(replace(item, seller=band, url=product_url(store, item.url.split("?")[0].split("#")[0])))
        except ValueError:
            continue
    return items


def read_page(page, store, query, cancel):
    """Return candidates and whether the store answered, so that no match means not found."""
    if store == "bandcamp":
        suggestions = _suggestions(page, query, cancel)
        if suggestions is not None:
            return suggestions
    params = {"q": query}
    if store == "bandcamp":
        params["item_type"] = "t"
    if cancel.is_set():
        raise ValueError
    target = PAGES[store] + "?" + urlencode(params)
    response = page.goto(target, timeout=15000)
    if response.status in (401, 403, 429):
        raise Blocked
    if cancel.is_set():
        raise ValueError
    url = urlsplit(page.url)
    if url._replace(query="", fragment="").geturl() != PAGES[store] or (
        parse_qs(url.query) != {key: [val] for key, val in params.items()}
    ):
        raise Blocked
    soup = _document(page)
    if store == "beatport":
        if response.status != 200:
            raise ValueError
        return _readable(_beatport_candidate, _beatport_rows(soup, query)), True
    if response.status != 200 or soup.select_one(
        '[aria-busy="true"], [role=alert], .loading, .error, [data-testid="loading"]'
    ):
        raise ValueError
    scope = soup.select_one("#search-results, .searchresults")
    if scope is None or scope.select_one('a[rel="next"], [data-testid="next-page"]:not([disabled])'):
        raise ValueError
    rows = scope.select(".searchresult")
    empty = scope.select_one('.noresults, .no-results, [data-testid="no-results"]')
    if empty and not empty.has_attr("style") and not rows and re.fullmatch(
        r"no (?:tracks|results)(?: found)?[.!]?", empty.get_text(" ", strip=True), re.I
    ) and not scope.select_one('a[href*="/track/"], [hidden], [aria-hidden=true], template'):
        return [], True
    if not 0 < len(rows) <= 100 or empty:
        raise ValueError
    return _readable(lambda row: _candidate(store, row, query), rows), True
