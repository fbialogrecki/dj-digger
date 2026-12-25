"""Offline release choice and exact-track revalidation through the cart batch."""

import asyncio
import json
import re
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from test_beatport_cart import FakePage, Loc, use_fake_store_clock
from test_cart import track

from dj_digger.beatport_playlist import _beatport_playlist_lines
from dj_digger.cart_models import CartPlan, CartRequest, UnsafeMatch
from dj_digger.config import AppConfig
from dj_digger.services.runtime import ApplicationServices
from dj_digger.store_match import _remember_exact_beatport_links
from dj_digger.stores import bandcamp, beatport

FIXTURES = Path(__file__).parent / "fixtures"
MIXES = ("Original Mix", "Extended Mix", "Other Artist Remix")


class ReleaseShop:
    def __init__(self, store):
        self.store = store
        self.base = "https://artist.bandcamp.com" if store == "bandcamp" else "https://www.beatport.com"
        self.release = self.base + ("/album/signal-ep" if store == "bandcamp" else "/release/signal-ep/9001")
        paths = ("/track/signal-original-mix", "/track/signal-extended-mix", "/track/signal-remix")
        self.tracks = tuple(self.base + path + (f"/{100001 + i}" if store == "beatport" else "")
                            for i, path in enumerate(paths))
        self.release_html = (FIXTURES / store / "release_versions.html").read_text(encoding="utf-8")
        self.clicked = []
        self.visited = []
        self.count = 0
        self.late = 0
        self.logged_in = True
        self.album_only = False
        self.not_for_sale = False
        self.album_form = False
        self.duplicate_form = False
        self.hide_price = False
        self.price = "1.49"
        self.suggested_price = ""
        self.dialog_open = False
        self.filled_price = ""
        self.added_ids = []
        self.bare_original = False
        self.mixes = list(MIXES)
        self.conflict = ""
        self.slug_redirect = ""
        self.drift = ""
        self.drift_by_product = {}
        self.offer = {}  # what the page's own data says about a free download
        self.free_page = None

    def on_click(self, element):
        label = element.get("aria-label", "")
        if label == "Buy Digital Track":
            self.dialog_open = True
        elif label == "Add to cart":
            self.added_ids.append(element.find_parent("form").select_one('[name="item_id"]')["value"])
            self.count += 1
        elif label.startswith("Add track"):
            self.added_ids.append(element["data-fixture-product"])
            self.count += 1

    def html(self, url):
        if url == self.release:
            return self.release_html
        if url not in self.tracks:
            return '<a data-testid="header-mainnav-link-cart" aria-label="Open cart, 0 items"></a>'
        index = self.tracks.index(url)
        drift = self.drift_by_product.get(index, self.drift)
        mix = self.mixes[index]
        if index == 0 and self.bare_original:
            mix = ""
        artist = "Other Artist" if index == 2 else "Test Artist"
        price, currency, product_id = self.price, "EUR", 100001 + index
        if drift == "artist":
            artist = "Foreign Artist"
        elif drift == "price":
            price = "2.49"
        elif drift == "currency":
            currency = "GBP"
        elif drift == "version":
            mix = "Radio Mix"
        elif drift == "missing version":
            mix = ""
        elif drift == "id":
            product_id += 100
        if self.store == "beatport":
            if drift == "missing proof":
                return f'<a href="{url}">Signal (Extended Mix)</a>'
            label_mix = f" ({mix})" if mix else ""
            next_data = {"props": {"pageProps": {"track": {
                "id": product_id, "name": "Signal", "mix_name": mix,
                "artists": [{"name": artist}],
                "price": {"code": "GBP", "value": "2.49"} if self.conflict == "offer" else {
                    "code": currency, "value": price,
                },
            }}}}
            return (
                f'<script id="__NEXT_DATA__">{json.dumps(next_data)}</script>'
                f'<a data-testid="header-mainnav-link-cart" aria-label="Open cart, {self.count} items"></a>'
                f'<button aria-label="Add track \'Signal\'{label_mix} by {artist} to cart. '
                f'Price: {currency} {price}" data-fixture-product="{product_id}">Add</button>'
            )
        title = f"Signal ({mix})" if mix else "Signal"
        tralbum = {
            "current": {"id": product_id, "title": title, "artist": artist, "minimum_price": price, **self.offer},
            "freeDownloadPage": self.free_page,
            "trackinfo": [{"track_id": product_id, "title": title, "artist": artist, "title_link": url}],
        }
        structured = {
            "@id": url, "name": "Wrong track" if self.conflict == "title" else title,
            "byArtist": {"name": "Wrong artist" if self.conflict == "artist" else artist},
            "additionalProperty": [{"name": "track_id", "value": product_id}],
            "offers": {"price": price, "priceCurrency": currency},
        }
        buy = "Buy Digital Album" if self.album_only else "Share" if self.not_for_sale else "Buy Digital Track"
        row = '<div class="item"></div>' if self.count else ""
        rows = f'<div id="sidecart"><div id="item_list">{row}</div></div>'
        own = "" if drift == "missing proof" else f"<script data-tralbum='{json.dumps(tralbum)}'></script>"
        form_id, kind = (9001, "album") if self.album_form else (product_id, "track")
        form_price, form_currency = ("2.49" if drift == "form price" else price,
                                     "GBP" if drift == "form currency" else currency)
        value = self.filled_price or self.suggested_price or form_price
        price_field = "" if self.hide_price else f'<input id="userPrice" value="{value}">'
        dialog = (
            '<div id="download-panel-vm" class="buy-dlg"><form id="fan_email">'
            f'<input type="hidden" name="item_type" value="{kind}">'
            f'<input type="hidden" name="item_id" value="{form_id}">'
            f'<div class="price">{price_field}'
            f'<span class="nyp-summary"><span class="symbol">{form_currency}</span>'
            f'<span class="nyp-summary-price">{form_price}</span></span></div>'
            '<button type="button" aria-label="Add to cart" data-bind="click: addToCart">Add to cart</button>'
            '</form></div>'
        )
        return (
            f'<meta property="og:title" content="{title}">{own}'
            f'<script type="application/ld+json">{json.dumps(structured)}</script>'
            '<ul class="tralbumCommands"><li class="buyItem digital">'
            f'<h4 class="compound-button main-button"><button aria-label="{buy}">{buy}</button>'
            f' {currency} {price}</h4></li></ul>'
            + (dialog * (2 if self.duplicate_form else 1) if self.dialog_open else "") + rows
        )


class ReleasePage(FakePage):
    async def goto(self, url, **kwargs):
        self.shop.visited.append(url)
        self.shop.dialog_open = False
        self.shop.filled_price = ""
        if url == self.shop.slug_redirect:
            url = self.shop.tracks[0]
        if self.shop.drift == "path" and url in self.shop.tracks:
            url = url.replace("/track/", "/track/moved-") if self.shop.store == "bandcamp" else url[:-1] + "9"
        if self.shop.drift == "host" and url in self.shop.tracks:
            host = "other.bandcamp.com" if self.shop.store == "bandcamp" else "pro.beatport.com"
            url = url.replace(self.shop.base, f"https://{host}")
        response = await super().goto(url, **kwargs)
        if url.endswith("/album/gone"):
            response.status = 404
        return response

    def get_by_role(self, role, name=None, exact=False):
        if isinstance(name, re.Pattern):
            tag = "a" if role == "link" else role
            return Loc(self, [
                el for el in self._soup().find_all(tag)
                if name.fullmatch(el.get("aria-label", el.get_text(strip=True)))
            ])
        return super().get_by_role(role, name, exact)


@pytest.fixture(params=("bandcamp", "beatport"))
def shop(request, monkeypatch):
    use_fake_store_clock(monkeypatch)

    async def count(page):
        return page.shop.count

    async def no_banner(_page):
        pass

    monkeypatch.setattr(beatport, "settled_count_async", count)
    monkeypatch.setattr(bandcamp, "_dismiss_bandcamp_cookie_banner", no_banner)
    return ReleaseShop(request.param)


async def approve_unchanged(plan):
    return plan


def batch(shop, monkeypatch, requested=None, *, config=None, approve=approve_unchanged, url=None):
    session = ApplicationServices(config=config).cart
    request = CartRequest(requested or track("Signal", artist="Test Artist"), ((shop.store, url or shop.release),))

    async def pages(_count):
        return [ReleasePage(shop), ReleasePage(shop)]

    async def carts(_successful, _uncertain):
        return (), ()

    async def replace_page(_old):
        return ReleasePage(shop)

    monkeypatch.setattr(session, "_work_pages", pages)
    monkeypatch.setattr(session, "_open_final_carts", carts)
    monkeypatch.setattr(session, "_replace_page", replace_page)
    outcome = asyncio.run(session.run_batch((request,), asyncio.Event(), approve=approve))
    return request, outcome


@pytest.mark.parametrize(
    ("preference", "title", "direct", "index"),
    (
        ("extended", "Signal", False, 1),
        ("original", "Signal", False, 0),
        ("extended", "Signal", True, 0),
        ("extended", "Signal [Extended Mix]", True, 0),
        ("original", "Signal [Extended Mix]", False, 1),
        ("extended", "Signal [Original Mix]", False, 0),
    ),
)
def test_release_choice_and_pins(shop, monkeypatch, tmp_path, preference, title, direct, index):
    path = tmp_path / "config.json"
    config = AppConfig(path)
    config.cart_version = preference
    assert config.save()
    config = AppConfig(path)

    async def approve(plan):
        item, = plan.items
        assert (item.product_url, item.product_id) == (shop.tracks[index], str(100001 + index))
        assert item.product_artist == "Test Artist"
        config.cart_version = "original" if index == 1 else "extended"
        shop.visited.clear()
        return plan

    _, outcome = batch(
        shop, monkeypatch, track(title, artist="  TEST ARTIST "), config=config,
        approve=approve, url=shop.tracks[0] if direct else None,
    )
    assert [result.status for result in outcome.results] == ["added"]
    assert [url for url in shop.visited if "/track/" in url] == [shop.tracks[index]] * 2
    assert shop.count == 1
    assert shop.added_ids == [str(100001 + index)]


@pytest.mark.parametrize(
    "drift", ("host", "path", "id", "artist", "price", "currency", "version", "missing version", "missing proof")
)
def test_release_choice_drift_stops_before_any_click(shop, monkeypatch, drift):
    async def approve(plan):
        assert plan.items[0].product_url == shop.tracks[1]
        shop.clicked.clear()
        shop.drift = drift
        return plan

    _, outcome = batch(shop, monkeypatch, approve=approve)
    assert [result.code for result in outcome.results] == ["price_changed"]
    assert shop.clicked == []


@pytest.mark.parametrize("problem", ("foreign", "bare", "other release", "duplicate", "empty source", "loose source"))
def test_uncertain_release_family_stops_before_track_navigation(shop, problem):
    artist, title = "Test Artist", "Signal"
    if problem == "foreign":
        if shop.store == "beatport":
            shop.release_html = shop.release_html.replace("(Extended Mix) by Test Artist", "(Extended Mix) by Another")
        else:
            shop.release_html = shop.release_html.replace(
                '"Signal (Extended Mix)", "artist": "Test Artist"', '"Signal (Extended Mix)", "artist": "Another"'
            )
    elif problem == "bare":
        shop.release_html = shop.release_html.replace("Signal (Extended Mix)", "Signal").replace(
            "Add track 'Signal' (Extended Mix)", "Unknown control"
        )
    elif problem == "other release":
        if shop.store == "beatport":
            rows = shop.release_html.split('href="/release/signal-ep/9001"')
            shop.release_html = 'href="/release/signal-ep/9001"'.join(rows[:2]) + (
                'href="/release/other/1234"' + 'href="/release/signal-ep/9001"'.join(rows[2:])
            )
        else:
            shop.release_html = shop.release_html.replace(
                '"/track/signal-extended-mix"', '"https://other.bandcamp.com/track/signal-extended-mix"'
            )
    elif problem == "duplicate":
        if shop.store == "beatport":
            row = shop.release_html.split('  <div data-testid="tracks-table-row">')[2].split("</div>")[0]
            shop.release_html = shop.release_html.replace(
                "</main>", '  <div data-testid="tracks-table-row">' + row.replace("100002", "100004") + "</div></main>"
            )
        else:
            start = shop.release_html.index('    {"track_id": 100002')
            end = shop.release_html.index("\n", start)
            shop.release_html = shop.release_html[:end] + "\n" + shop.release_html[start:end].replace(
                "100002", "100004"
            ).replace("signal-extended-mix", "signal-extended-mix-duplicate") + shop.release_html[end:]
    elif problem == "empty source":
        artist = ""
    else:
        title = "Uploader Alias - Signal"
    with pytest.raises(UnsafeMatch):
        asyncio.run(bandcamp._resolve_cart_item_async(
            ReleasePage(shop), track(title, artist=artist), shop.store, shop.release, asyncio.Event()
        ))
    assert shop.visited == [shop.release]
    assert shop.clicked == []


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
def test_bandcamp_album_only_cannot_use_album_buy(shop, monkeypatch):
    shop.album_only = True

    async def approve(_plan):
        pytest.fail("album-only offer reached approval")

    _, outcome = batch(shop, monkeypatch, approve=approve)
    result, = outcome.results
    assert result.code == "unavailable" and "full album" in result.reason
    assert shop.clicked == []


FREE_PAGE = "https://bandcamp.com/download?fsig=0a&id=100001&ts=1.0&type=track"


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
@pytest.mark.parametrize(("offer", "page", "sold", "free", "absent"), [
    # Free: the price is what it once cost. Pay what you want: a cart price too.
    ({"download_pref": 1, "minimum_price": 1.5}, FREE_PAGE, False, FREE_PAGE, False),
    ({"download_pref": 2, "minimum_price": 0}, FREE_PAGE, True, FREE_PAGE, False),
    ({"download_pref": 1, "require_email": 1}, None, False, "email", True),
    ({"download_pref": 2, "minimum_price": 0, "require_email_0": 1}, None, True, "email", False),
    ({"download_pref": 2, "minimum_price": 0}, "https://evil.example/download?id=1", True, "", False),
    ({"download_pref": 2, "minimum_price": 0}, "https://artist.bandcamp.com/download", True, "", False),
    ({"minimum_price": 0}, None, False, "", True),
])
def test_what_a_bandcamp_page_gives_away_is_known_before_the_cart(
        shop, monkeypatch, offer, page, sold, free, absent):
    shop.price, shop.suggested_price = "0", "1.00"
    shop.offer, shop.free_page, shop.not_for_sale = offer, page, not sold
    planned = []

    async def approve(plan):
        planned.extend(plan.items)
        return CartPlan((), plan.results)

    _, outcome = batch(shop, monkeypatch, approve=approve, url=shop.tracks[0])
    if sold:
        assert [(item.free, str(item.price)) for item in planned] == [(free, "1.00")]
    else:
        result, = outcome.results
        assert not planned and (result.free, result.absent, result.code) == (free, absent, "unavailable")
    assert "fsig" not in repr((planned, outcome))


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
def test_a_bandcamp_track_without_a_buy_button_is_that_tracks_own_problem(shop, monkeypatch):
    shop.not_for_sale = True

    _, outcome = batch(shop, monkeypatch)

    result, = outcome.results
    assert (result.code, result.reason) == ("unavailable", "exact Bandcamp track has no Buy button")
    assert shop.clicked == []


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
def test_bandcamp_autocomplete_album_does_not_apply_cart_preference(shop, monkeypatch):
    async def autocomplete(_page, _track, _cancel):
        return [], [shop.release]

    monkeypatch.setattr(bandcamp, "_bandcamp_search_candidates_async", autocomplete)
    with pytest.raises(UnsafeMatch, match="version"):
        asyncio.run(bandcamp._resolve_cart_item_async(
            ReleasePage(shop), track("Signal", artist="Test Artist"), "bandcamp",
            f"{shop.base}/album/gone", asyncio.Event(),
        ))
    assert shop.visited == [f"{shop.base}/album/gone", shop.release]
    assert shop.clicked == []


@pytest.mark.parametrize("shop", ["beatport"], indirect=True)
def test_beatport_preferred_release_choice_stays_unpinned_in_playlist(shop, monkeypatch):
    shop.logged_in = False
    source = track("Signal", artist="Test Artist")
    source.purchase_url = shop.release

    async def approve(_plan):
        pytest.fail("signed-out Beatport reached cart approval")

    request, outcome = batch(shop, monkeypatch, source, approve=approve)
    assert shop.tracks[1] in shop.visited
    assert outcome.results[0].url == shop.release
    assert _beatport_playlist_lines([request], outcome) == ("Test Artist - Signal",)
    assert not _remember_exact_beatport_links(SimpleNamespace(tracks=[source]), outcome)
    assert source.purchase_url == shop.release
    assert shop.clicked == []


def keep_release_track(shop, index, *, title=None):
    soup = BeautifulSoup(shop.release_html, "html.parser")
    if shop.store == "bandcamp":
        tag = soup.select_one("[data-tralbum]")
        data = json.loads(tag["data-tralbum"])
        data["trackinfo"] = [data["trackinfo"][index]]
        if title:
            data["trackinfo"][0]["title"] = title
        tag["data-tralbum"] = json.dumps(data)
    else:
        for row_index, row in enumerate(soup.select(beatport.ROWS)):
            if row_index != index:
                row.decompose()
    shop.release_html = str(soup)


@pytest.mark.parametrize(
    ("shop", "case"),
    [("bandcamp", "foreign remix"), ("bandcamp", "absent mix"), ("beatport", "misleading slug")],
    indirect=["shop"],
)
def test_explicit_release_request_cannot_add_another_recording(shop, monkeypatch, case):
    title = "Signal [Other Artist Remix]"
    if case == "absent mix":
        title = "Signal [Festival Mix]"
        shop.bare_original = True
        keep_release_track(shop, 0, title="Signal")
    elif case == "misleading slug":
        title = "Signal [Festival Remix]"
        path = shop.tracks[0].replace("signal-original-mix", "signal-festival-remix")
        shop.release_html = shop.release_html.replace(shop.tracks[0].removeprefix(shop.base), path.removeprefix(shop.base))
        shop.tracks = (path, *shop.tracks[1:])
    batch(shop, monkeypatch, track(title, artist="Test Artist"))
    assert shop.added_ids == []


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
def test_bandcamp_track_buy_cannot_add_the_album_form(shop, monkeypatch):
    shop.album_form = True
    batch(shop, monkeypatch)
    assert shop.added_ids == []
    assert shop.filled_price == ""


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
def test_ambiguous_bandcamp_track_forms_cannot_be_filled_or_clicked(shop, monkeypatch):
    shop.duplicate_form = True
    batch(shop, monkeypatch)
    assert shop.filled_price == ""
    assert shop.added_ids == []


def test_exact_explicit_full_qualifier_can_add_the_verified_recording(shop, monkeypatch, tmp_path):
    shop.mixes[1] = "Festival Mix"
    shop.release_html = shop.release_html.replace("Extended Mix", "Festival Mix")
    config = AppConfig(tmp_path / "config.json")
    config.cart_version = "original"
    _, outcome = batch(shop, monkeypatch, track("Signal [Festival Mix]", artist="Test Artist"), config=config)
    assert outcome.results[0].status == "added"
    assert shop.added_ids == ["100002"]


@pytest.mark.parametrize(
    ("shop", "drift"),
    [("bandcamp", "id"), ("beatport", "id"), ("bandcamp", "form price"), ("bandcamp", "form currency")],
    indirect=["shop"],
)
def test_drift_after_final_refresh_cannot_reach_add(shop, monkeypatch, drift):
    refresh = bandcamp._revalidated
    calls = 0

    async def drift_after_refresh(*args):
        nonlocal calls
        result = await refresh(*args)
        calls += 1
        if calls == 2:
            shop.drift = drift
        return result

    monkeypatch.setattr(bandcamp, "_revalidated", drift_after_refresh)
    batch(shop, monkeypatch)
    assert calls == 2
    assert shop.added_ids == []


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
def test_raised_bandcamp_price_is_never_ignored_when_the_field_disappears(shop, monkeypatch):
    async def approve(plan):
        return replace(plan, items=(replace(plan.items[0], price=Decimal("3")),))

    refresh = bandcamp._revalidated

    async def remove_price_after_refresh(page, item, cancel, reason):
        result = await refresh(page, item, cancel, reason)
        if "cart inspection" in reason:
            shop.hide_price = True
        return result

    monkeypatch.setattr(bandcamp, "_revalidated", remove_price_after_refresh)
    _, outcome = batch(shop, monkeypatch, approve=approve)
    assert "editable price field" in outcome.results[0].reason
    assert shop.added_ids == []


@pytest.mark.parametrize(("index", "preference"), [(0, "extended"), (1, "original")])
def test_preference_keeps_a_proven_lone_variant(shop, monkeypatch, tmp_path, index, preference):
    keep_release_track(shop, index)
    config = AppConfig(tmp_path / "config.json")
    config.cart_version = preference
    _, outcome = batch(shop, monkeypatch, config=config)
    assert outcome.results[0].status == "added"
    assert shop.added_ids == [str(100001 + index)]


@pytest.mark.parametrize("shop", ["beatport"], indirect=True)
def test_direct_beatport_uses_trusted_same_id_slug_redirect(shop, monkeypatch):
    shop.slug_redirect = f"{shop.base}/track/retired-title/100001"
    legacy = shop.slug_redirect.replace("www.beatport.com", "pro.beatport.com")
    _, outcome = batch(shop, monkeypatch, track("Different title"), url=legacy)
    assert outcome.results[0].status == "added"
    assert shop.added_ids == ["100001"]


def test_bandcamp_track_form_selectors_match_the_archived_dialog():
    html = (FIXTURES / "bandcamp" / "track_page_buy_open.html").read_text(encoding="utf-8")
    parsed = BeautifulSoup(html, "html.parser")
    product_id = parsed.select_one('#download-panel-vm form input[name="item_id"]')["value"]
    page = ReleasePage(SimpleNamespace(html=lambda _url: html))
    form = bandcamp._track_form(page, product_id)
    assert asyncio.run(form.count()) == 1
    assert asyncio.run(form.locator(bandcamp.PRICE_INPUT).count()) == 1
    assert asyncio.run(form.locator('button[data-bind="click: addToCart"]').count()) == 1
    assert asyncio.run(form.locator(".nyp-summary-price").count()) == 1
    assert asyncio.run(form.locator(".nyp-summary .symbol").count()) == 1


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
@pytest.mark.parametrize(
    ("minimum", "suggested", "editable", "selected"),
    [("1.49", "2.00", False, "1.49"), ("0.00", "2.00", True, "2.00")],
)
def test_bandcamp_quotes_the_price_from_the_verified_track_form(shop, minimum, suggested, editable, selected):
    shop.price, shop.suggested_price = minimum, suggested
    shop.hide_price = not editable
    page = ReleasePage(shop, url=shop.tracks[1])

    async def quote():
        product, = await bandcamp._page_products_async(page, "bandcamp")
        return await bandcamp._bandcamp_quote_async(page, product)

    offer = asyncio.run(quote())
    assert (offer.minimum, offer.selected) == (Decimal(minimum), Decimal(selected))
    assert shop.clicked == ["Buy Digital Track"]
    assert shop.added_ids == []


@pytest.mark.parametrize(
    ("shop", "conflict"),
    [("bandcamp", "title"), ("bandcamp", "artist"), ("beatport", "offer")],
    indirect=["shop"],
)
def test_conflicting_sources_cannot_reach_add(shop, monkeypatch, conflict):
    shop.conflict = conflict
    batch(shop, monkeypatch)
    assert shop.added_ids == []


def test_valid_add_and_two_independent_zero_click_conflicts(shop, monkeypatch):
    session = ApplicationServices().cart

    async def pages(_count):
        return [ReleasePage(shop), ReleasePage(shop)]

    async def carts(_successful, _uncertain):
        return (), ()

    async def approve(plan):
        assert [item.product_id for item in plan.items] == ["100001", "100002", "100003"]
        shop.clicked.clear()
        shop.drift_by_product = {1: "id", 2: "price"}
        return plan

    monkeypatch.setattr(session, "_work_pages", pages)
    monkeypatch.setattr(session, "_open_final_carts", carts)
    tracks = [
        track(f"Signal ({mix})", artist="Other Artist" if index == 2 else "Test Artist")
        for index, mix in enumerate(MIXES)
    ]
    for index, candidate in enumerate(tracks, 1):
        candidate.id = index
    requests = [
        CartRequest(track, ((shop.store, url),))
        for track, url in zip(tracks, shop.tracks, strict=True)
    ]
    result = asyncio.run(session.run_batch(requests, asyncio.Event(), approve=approve))
    by_key = {r.track_key: r for r in result.results}
    assert shop.added_ids == ["100001"]
    assert [(by_key[t.key].status, by_key[t.key].code, by_key[t.key].add_attempted) for t in tracks] == [
        ("added", "", True),
        ("skipped", "price_changed", False),  # ID drift retains the standalone result code.
        ("skipped", "price_changed", False),  # Price drift on a different product.
    ]


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
def test_bandcamp_reconciliation_checks_account_product_id_and_exact_row_without_a_click(shop, monkeypatch):
    from dj_digger.services import purchases

    url = shop.tracks[0]
    cart_url = bandcamp.BANDCAMP_CART_URL
    fan_id, row_url = "42", url

    class CartPage(ReleasePage):
        def _soup(self):
            if self.url == cart_url:
                account = json.dumps({"identities": {"fan": {"id": fan_id}}})
                html = (
                    f"<div id='pagedata' data-blob='{account}'></div>"
                    f'<div id="item_list"><div class="item"><a href="{row_url}">Track</a>'
                    '<a href="#" class="delete">Remove</a></div></div>'
                )
                return BeautifulSoup(html, "html.parser")
            return super()._soup()

        def locator(self, css):
            return Loc(self, self._soup().select(css))

    page = CartPage(shop)
    page.context = SimpleNamespace(browser_instance="connected")
    session = purchases.CartBrowserSession()

    async def pages(_count):
        return [page]

    async def poll(check, _seconds):
        return await check()

    monkeypatch.setattr(session, "_work_pages", pages)
    monkeypatch.setattr(bandcamp, "_poll_async", poll)

    async def check():
        nonlocal fan_id, row_url
        item = await bandcamp._resolve_cart_item_async(page, track("Signal"), shop.store, url, asyncio.Event())
        shop.clicked.clear()
        attempts = [(item, purchases.CartScope("connected", "42"))]
        fan_id = "99"
        assert await session.reconcile(attempts, asyncio.Event()) == ()
        fan_id = "42"
        row_url = shop.tracks[1]
        assert await session.reconcile(attempts, asyncio.Event()) == ()
        row_url = url
        shop.drift = "id"
        assert await session.reconcile(attempts, asyncio.Event()) == ()
        shop.drift = ""
        [result] = await session.reconcile(attempts, asyncio.Event())
        assert (result.status, result.add_attempted) == ("already_in_cart", True)
        assert shop.clicked == []

    asyncio.run(check())


def test_csv_version_reaches_preflight_on_exact_track_and_linked_release(shop):
    request = replace(track("Signal (Extended Mix)", artist="Test Artist"),
                      provider="spotify", id=None, provider_track_id="0123456789abcdefghijAB",
                      version="Extended Mix")
    for url in (shop.tracks[1], shop.release):
        item = asyncio.run(bandcamp._resolve_cart_item_async(
            ReleasePage(shop), request, shop.store, url, asyncio.Event()
        ))
        assert (item.product_url, item.product_id) == (shop.tracks[1], "100002")
    assert not shop.added_ids


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
def test_csv_version_autocomplete_confirms_on_track_page_only(shop, monkeypatch):
    from dj_digger.cart_models import StoreProduct
    from dj_digger.store_match import match_release_product

    request = replace(track("Signal (Extended Mix)", artist="Test Artist"),
                      provider="spotify", id=None, provider_track_id="0123456789abcdefghijAB",
                      version="Extended Mix")
    hit = StoreProduct("bandcamp", shop.tracks[1], "", request.title, request.artist)
    with pytest.raises(UnsafeMatch):
        match_release_product(request, [hit])

    async def autocomplete(_page, _track, _cancel):
        return [hit], []

    monkeypatch.setattr(bandcamp, "_bandcamp_search_candidates_async", autocomplete)
    gone = f"{shop.base}/album/gone"
    item = asyncio.run(bandcamp._resolve_cart_item_async(
        ReleasePage(shop), request, shop.store, gone, asyncio.Event()
    ))
    assert (item.product_url, item.product_id) == (shop.tracks[1], "100002")
    assert shop.visited == [gone, shop.tracks[1], bandcamp.BANDCAMP_CART_URL] and not shop.added_ids


@pytest.mark.parametrize("source", ["certain", "manual", "artist"])
def test_only_automatic_store_choice_requires_search_evidence_on_first_page(shop, monkeypatch, source):
    from dj_digger.services.store_search import Result, apply_decisions
    from dj_digger.store_match import Candidate

    requested = track("Signal (Original Mix)", artist="Test Artist")
    url = shop.tracks[0]
    if source == "artist":
        requested.purchase_url = url
    candidate = Candidate(shop.store, url, "Signal", "Test Artist", "Original Mix")
    decision = Result(requested.key, shop.store, "manual" if source == "manual" else "certain", (candidate,))
    apply_decisions([requested], {(requested.key, shop.store): decision})
    shop.mixes[0] = "Rido Remix"
    _, outcome = batch(shop, monkeypatch, requested, url=url)
    if source == "certain":
        assert not shop.clicked and not shop.added_ids
        assert outcome.results[0].code == "unsafe_match"
    else:
        assert shop.added_ids == ["100001"]


@pytest.mark.parametrize(("length", "code"), [(300000, ""), (0, "unsafe_match"), (420000, "unsafe_match")])
def test_an_automatic_store_choice_needs_the_length_the_search_read(shop, monkeypatch, length, code):
    from dj_digger.services.store_search import Result, apply_decisions
    from dj_digger.store_match import Candidate

    requested = replace(track("Signal (Original Mix)", artist="Test Artist"), duration=301000)
    url = shop.tracks[0]
    candidate = Candidate(shop.store, url, "Signal", "Test Artist", "Original Mix", length, seller="Test Artist")
    apply_decisions([requested], {(requested.key, shop.store): Result(requested.key, shop.store, "certain", (candidate,))})
    _, outcome = batch(shop, monkeypatch, requested, url=url)
    assert outcome.results[0].code == code
    assert shop.added_ids == ([] if code else ["100001"])


def test_stale_automatic_prefix_match_cannot_reach_add(shop, monkeypatch):
    from dj_digger.services.store_search import Result, apply_decisions
    from dj_digger.store_match import Candidate

    requested = replace(track("Test Artist - Signal (Original Mix)", artist="Other Artist"),
                        provider="spotify", id=None, provider_track_id="0123456789abcdefghijAB")
    url = shop.tracks[0]
    candidate = Candidate(shop.store, url, "Signal", "Test Artist", "Original Mix")
    decision = Result(requested.key, shop.store, "certain", (candidate,))
    apply_decisions([requested], {(requested.key, shop.store): decision})
    _, outcome = batch(shop, monkeypatch, requested, url=url)
    assert not shop.clicked and not shop.added_ids
    assert outcome.results[0].code == "unsafe_match"


@pytest.mark.parametrize("shop", ["bandcamp"], indirect=True)
@pytest.mark.parametrize("failure", ["changed", "unreadable"])
def test_bandcamp_requires_an_exact_price_readback_before_add(shop, monkeypatch, failure):
    read = Loc.input_value
    amounts = []

    async def readback(self, timeout=None):
        value = await read(self, timeout)
        if shop.filled_price and timeout is not None:
            amounts.append(value)
            if failure == "unreadable":
                raise TimeoutError
            return "900.01"
        return value

    monkeypatch.setattr(Loc, "input_value", readback)
    _, outcome = batch(shop, monkeypatch)
    assert len(amounts) == 1 and amounts[0] == shop.filled_price
    assert "approved amount" in outcome.results[0].reason
    assert not outcome.results[0].add_attempted and shop.added_ids == []
