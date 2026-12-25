"""Beatport cart steps against the synthetic page states in tests/fixtures/beatport.

The fake page answers the extension's locator calls from the fixture HTML, so
the selectors run against real markup; nothing here opens a browser.
"""

import asyncio
import json
import re
from functools import cache, lru_cache
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from test_cart import track

from dj_digger import cart_models
from dj_digger.gui.acquire import cart_status
from dj_digger.gui.backend import line_text
from dj_digger.services import purchases as cart
from dj_digger.store_match import Candidate, match_release_product
from dj_digger.stores import bandcamp as bandcamp_adapter
from dj_digger.stores import beatport

FIXTURES = Path(__file__).parent / "fixtures" / "beatport"
BASE = "https://www.beatport.com"
RELEASE = f"{BASE}/release/test-release/9001"
TRACK = f"{BASE}/track/signal/100001"
CART = f"{BASE}/cart/cart/111"
LOGIN = f"{BASE}/?next=/cart"


@cache
def fixture_html(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class Loc:
    def __init__(self, page, elements):
        self.page, self.elements = page, elements

    @property
    def first(self):
        return Loc(self.page, self.elements[:1])

    def nth(self, index):
        return Loc(self.page, self.elements[index : index + 1])

    def locator(self, css):
        found = {}
        for element in self.elements:
            found.update({id(match): match for match in element.select(css)})
        return Loc(self.page, list(found.values()))

    async def count(self):
        return len(self.elements)

    async def is_visible(self):
        return bool(self.elements)

    async def get_attribute(self, name, timeout=None):
        return self.elements[0].get(name)

    async def inner_text(self):
        return self.elements[0].get_text(" ", strip=True)

    async def input_value(self, timeout=None):
        return self.page.shop.filled_price or self.elements[0].get("value", "")

    async def fill(self, value, timeout=None):
        self.page.shop.filled_price = value

    async def click(self, timeout=None, force=False):
        self.page.shop.clicked.append(self.elements[0].get("aria-label"))
        if self.page.cart_loaded:  # before the cart has loaded the page ignores the click
            self.page.shop.on_click(self.elements[0])

    async def all_texts_and_attrs(self, attrs, text=True, limit=500):
        return [
            {"text": el.get_text(" ", strip=True), "attrs": {name: el.get(name) for name in attrs}}
            for el in self.elements[:limit]
        ]


class Shop:
    """What Beatport shows: the page states, the account and the cart."""

    def __init__(self, *, logged_in=True, update_count=True, update_cart=True, price="$1.49", late=0, bought=False):
        self.logged_in, self.update_count, self.update_cart = logged_in, update_count, update_cart
        self.bought, self.dialog = bought, False
        self.price, self.in_cart, self.count, self.clicked = price, False, 0, []
        # How many counter reads after a load still show the hydrated header's "0 items"
        self.late = late

    def on_click(self, element):
        if element.get_text(strip=True) == "Cancel":
            self.dialog = False
            return
        if self.bought and "'Signal' (Original Mix)" in element.get("aria-label", ""):
            self.dialog = True  # Beatport asks before a repurchase
            return
        if "'Signal' (Original Mix)" in element.get("aria-label", ""):
            self.count += self.update_count
            self.in_cart = self.in_cart or self.update_cart

    def html(self, url):
        if url == RELEASE:
            return fixture_html("release_page.html")
        if url == TRACK:
            text = fixture_html("track_page.html").replace("Price: $1.49", f"Price: {self.price}", 1)
            if self.in_cart:  # the control then names no price; the page data still does
                text = text.replace(
                    f"Add track 'Signal' (Original Mix) by Test Artist to cart. Price: {self.price}",
                    "Track 'Signal' is already in your cart", 1)
            if self.dialog:
                text = text.replace("</body>", "<div role='dialog'><p>You've previously purchased Track \"Signal\". "
                                    "Are you sure you'd like to repurchase it again?</p><button>Add to cart</button>"
                                    "<button>Cancel</button></div></body>", 1)
            return text.replace("Open cart, 0 items", f"Open cart, {self.count} items")
        if url == CART:
            return fixture_html("cart_page.html" if self.in_cart else "cart_page_without_item.html")
        return "<html><body><a data-testid='header-login-button'>Log in</a></body></html>"


class FakePage:
    def __init__(self, shop, url="about:blank"):
        self.shop, self.url, self.reads = shop, url, 0
        # Locators read the same DOM until a click, fill or navigation changes its HTML.
        self._parse = lru_cache(maxsize=1)(BeautifulSoup)

    @property
    def cart_loaded(self):
        return self.reads >= self.shop.late

    async def goto(self, url, wait_until=None, timeout=None):
        if url == f"{BASE}/cart":
            url = CART if self.shop.logged_in else LOGIN
        self.url, self.reads = url, 0
        return SimpleNamespace(status=200)

    async def content(self):
        return self.shop.html(self.url)

    def locator(self, css):
        html = self.shop.html(self.url)
        if css == beatport.CART_LINK and not self.cart_loaded:
            self.reads += 1
            html = re.sub(r"Open cart, \d+ items", "Open cart, 0 items", html)
        return Loc(self, self._parse(html, "html.parser").select(css))

    async def bring_to_front(self):
        pass

    def _soup(self):
        return self._parse(self.shop.html(self.url), "html.parser")

    def get_by_text(self, pattern, exact=False):
        return Loc(self, [el.parent for el in self._soup().find_all(string=pattern)])

    def get_by_role(self, role, name=None, exact=False):
        return Loc(self, [el for el in self._soup().find_all(role) if el.get_text(strip=True) == name])


def use_fake_store_clock(monkeypatch):
    elapsed = 0.0

    async def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds
        await asyncio.sleep(0)

    async def no_diagnostics(*_args):
        return None

    # Advance the fake page's polling clock, including the loop deadlines used by wait_for.
    clock = SimpleNamespace(monotonic=lambda: monotonic() + elapsed)
    monkeypatch.setattr(asyncio.BaseEventLoop, "time", lambda self: clock.monotonic())
    for adapter in (beatport, bandcamp_adapter):
        monkeypatch.setattr(adapter, "time", clock)
        monkeypatch.setattr(adapter, "asyncio", SimpleNamespace(sleep=sleep, wait_for=asyncio.wait_for))
    monkeypatch.setattr(bandcamp_adapter, "save_cart_diagnostics", no_diagnostics)


@pytest.fixture(autouse=True, params=["october", "redesign"])
def quick_and_private(monkeypatch, request):
    """Every test on both: the pages of October 2026 and those of the redesign, seen live on 2026-12-25."""
    use_fake_store_clock(monkeypatch)
    if request.param == "redesign":
        monkeypatch.setitem(globals(), "fixture_html", lambda name, old=fixture_html: old(
            f"redesign/{name}" if (FIXTURES / "redesign" / name).exists() else name))


def resolve(shop, url, title="Signal"):
    page = FakePage(shop)
    item = asyncio.run(
        bandcamp_adapter._resolve_cart_item_async(
            page, track(title, artist="Test Artist"), "beatport", url, asyncio.Event()
        )
    )
    return page, item


def test_label_gives_title_artists_price_and_currency():
    assert beatport.parse_add_label(
        "Add track 'Don't Stop' (Rido Remix) by A, B to cart. Price: €2,49"
    ) == ("Don't Stop (Rido Remix)", "A, B", cart_models.Decimal("2.49"), "EUR")
    # the default mix is left out, as in SoundCloud titles
    assert beatport.parse_add_label(
        "Add track 'Signal' (Original Mix) by Test Artist to cart. Price: $1.49"
    )[0] == "Signal"
    assert beatport.parse_add_label("Choose a cart for this item") is None


def test_release_row_is_matched_by_its_track_id_not_by_position():
    page = FakePage(Shop(), RELEASE)

    control, label = asyncio.run(beatport.add_control_async(page, "100002"))

    assert "(Rido Remix)" in label and "$1.79" in label
    assert asyncio.run(beatport.add_control_async(page, "999")) is None


def test_rows_that_name_no_release_are_its_tracks_only_when_the_page_has_no_others():
    page = (FIXTURES / "redesign/release_page.html").read_text(encoding="utf-8")

    def members(html):
        shown = FakePage(SimpleNamespace(html=lambda _url: html, late=0), RELEASE)
        return [p.release_member for p in asyncio.run(bandcamp_adapter._page_products_async(shown, "beatport"))]

    assert members(page) == [True] * 3
    assert members(page.replace('"track_count":3', '"track_count":2')) == [False] * 3
    assert members(page.replace('"release_id":9001', '"release_id":9002')) == [False] * 3


def test_the_track_page_proves_an_automatic_link_by_its_own_isrc_and_length(request):
    if "redesign" not in request.node.name:
        pytest.skip("the October pages had no ISRC")
    found = Candidate("beatport", TRACK, "Signal", "Test Artist", "Original Mix", 300000, "GBABC2512345")
    wanted = track("Another Name", artist="Test Artist")
    wanted.duration, wanted.isrc = 300000, "GBABC2512345"
    wanted.store_links, wanted.automatic_products = ((TRACK, "certain"),), (found,)

    def resolved():
        return asyncio.run(bandcamp_adapter._resolve_cart_item_async(
            FakePage(Shop()), wanted, "beatport", TRACK, asyncio.Event()))

    assert resolved().product_id == "100001"
    wanted.isrc = "GBABC2500000"
    with pytest.raises(cart_models.UnsafeMatch):
        resolved()


def test_release_link_resolves_the_exact_track_from_the_page_code():
    page, item = resolve(Shop(), RELEASE)

    assert (item.product_id, str(item.price), item.currency) == ("100001", "1.49", "USD")
    assert page.url == CART  # the track page was revalidated by id, then the cart was read
    # the rows state their mix, so a remix is told apart from the original
    page = FakePage(Shop(), RELEASE)
    products = asyncio.run(bandcamp_adapter._page_products_async(page, "beatport"))
    chosen = match_release_product(track("Signal (Rido Remix)", artist="Test Artist"), products)
    assert (chosen.product_id, str(chosen.price)) == ("100002", "1.79")


def test_track_page_main_button_is_chosen_over_look_alike_recommendations():
    page = FakePage(Shop(), TRACK)

    _control, label = asyncio.run(beatport.add_control_async(page, "100001"))

    assert "Test Artist" in label and "$1.49" in label  # not the $2.99 "Signal" below it
    # a direct link needs no title match: the id in the link is the product
    _page, item = resolve(Shop(), TRACK, "Some Other Title")
    assert (item.product_id, str(item.price)) == ("100001", "1.49")


def test_a_track_already_in_the_cart_is_told_by_its_page_and_keeps_the_data_price():
    shop = Shop()
    shop.in_cart = True

    page, item = resolve(shop, TRACK)

    assert item.already_in_cart and (str(item.price), item.currency) == ("1.49", "USD")
    assert page.url == TRACK  # its own control said so; the cart page was not needed


def test_not_logged_in_is_a_playlist_fallback_that_keeps_an_exact_link():
    page = FakePage(Shop(logged_in=False))
    direct = cart_models.CartRequest(track("Signal"), (("beatport", TRACK),))
    release = cart_models.CartRequest(track("Signal", artist="Test Artist"), (("beatport", RELEASE),))

    with pytest.raises(cart_models.NotLoggedIn):
        asyncio.run(
            bandcamp_adapter._resolve_cart_item_async(page, direct.track, "beatport", TRACK, asyncio.Event())
        )
    session = cart.CartBrowserSession()
    for asked, url in ((direct, TRACK), (release, RELEASE)):
        result, _page = asyncio.run(
            session._preflight_one(FakePage(Shop(logged_in=False)), asked, asyncio.Event(), cart._StructureFailures())
        )
        assert (result.status, result.reason, result.url) == (
            "playlist_ready", "not signed in to Beatport in the browser", url
        )


def test_a_signed_out_beatport_is_asked_once_and_bandcamp_carries_on(monkeypatch):
    looked_up = []

    async def resolve_item(_page, asked, store, _url, _cancel):
        looked_up.append((asked.title, store))
        if store == "beatport":
            raise cart_models.NotLoggedIn("not logged in to Beatport")
        raise cart_models.ProductUnavailable("no exact track")

    monkeypatch.setattr(bandcamp_adapter, "_resolve_cart_item_async", resolve_item)
    session, failures = cart.CartBrowserSession(), cart._StructureFailures()
    album = "https://artist.bandcamp.com/album/signal"
    automatic = track("Found")
    automatic.store_links = ((RELEASE, "certain"),)
    results = [
        asyncio.run(session._preflight_one(object(), cart_models.CartRequest(asked, links), asyncio.Event(), failures))[0]
        for asked, links in (
            (track("One"), (("beatport", RELEASE),)),
            (track("Two"), (("bandcamp", album), ("beatport", RELEASE))),
            (automatic, (("beatport", RELEASE),)),
        )
    ]

    # Only a link the app found itself is still read: its page has to confirm it.
    assert looked_up == [("One", "beatport"), ("Two", "bandcamp"), ("Found", "beatport")]
    assert {(r.code, r.reason) for r in results} == {("playlist_ready", "not signed in to Beatport in the browser")}


@pytest.mark.parametrize(("location", "expected"), [
    ("https://www.beatport.com/de/release/signal/9001?utm=x", "https://www.beatport.com/de/release/signal/9001?utm=x"),
    ("https://beatport.com/", None),  # a dead code
    ("https://beatport.com.evil.example/release/signal/9001", None),
    ("http://127.0.0.1/release/signal/9001", None),
])
def test_a_short_beatport_link_counts_only_when_it_leads_to_a_beatport_page(monkeypatch, location, expected):
    asked = []

    class Session:
        def get(self, url, **_kwargs):
            asked.append(url)
            short = url == "https://btprt.dj/abc"
            return SimpleNamespace(status_code=302 if short else 200, close=lambda: None,
                                   headers={"Location": location} if short else {})

        def close(self):
            pass

    monkeypatch.setattr(beatport, "create_requests_session", lambda **_kwargs: Session())

    assert beatport.expand_short_link("https://btprt.dj/abc") == (expected or "https://btprt.dj/abc")
    assert not any("127.0.0.1" in url for url in asked)
    asked.clear()
    assert beatport.expand_short_link(TRACK) == TRACK and not asked


def test_a_beatport_link_in_another_language_is_the_same_page():
    from dj_digger.store_urls import _direct_beatport_track_url, canonical_store_url

    assert canonical_store_url("https://www.beatport.com/fr/release/signal/9001?a=1", "beatport") == (
        "https://www.beatport.com/release/signal/9001?a=1")
    assert _direct_beatport_track_url("https://www.beatport.com/de/track/signal/100001") == (
        "https://www.beatport.com/track/signal/100001")
    assert canonical_store_url("https://artist.bandcamp.com/de/track/x", "bandcamp").endswith("/de/track/x")


def test_no_exact_track_in_the_page_code_is_never_searched_for():
    page = FakePage(Shop())
    asked = cart_models.CartRequest(track("Missing Song"), (("beatport", RELEASE),))

    result, _page = asyncio.run(
        cart.CartBrowserSession()._preflight_one(page, asked, asyncio.Event(), cart._StructureFailures())
    )

    assert result.code == "playlist_ready"
    assert page.url == RELEASE  # no search page was ever opened


def test_cart_membership_needs_a_real_cart_row_not_a_recommendation():
    shop = Shop()
    page = FakePage(shop, CART)
    _page, item = resolve(shop, TRACK)
    remix = cart_models.CartItem(**{**item.__dict__, "product_id": "100002"})
    shop.in_cart = True

    assert asyncio.run(beatport.cart_contains_async(page, item, navigate=False))
    # 100002 is only a recommendation on that page
    assert not asyncio.run(beatport.cart_contains_async(page, remix, navigate=False))
    assert resolve(shop, TRACK)[1].already_in_cart


def test_price_change_after_preflight_skips_and_never_clicks():
    shop = Shop()
    page, item = resolve(shop, TRACK)
    shop.price = "$1.99"

    current = asyncio.run(bandcamp_adapter._revalidated(page, item, asyncio.Event(), "changed"))
    assert isinstance(current, cart_models.CartResult) and current.code == "price_changed"

    # and even a page that changes between revalidation and the click is refused
    asyncio.run(page.goto(TRACK))
    with pytest.raises(cart_models.StoreStructureError, match="no longer matches"):
        asyncio.run(beatport.add_to_cart_async(page, item, asyncio.Event()))
    assert shop.clicked == []


def test_a_verified_click_is_added_by_the_counter_or_by_the_cart_page():
    for shop, stage in ((Shop(), "count"), (Shop(update_count=False), "cart")):
        page, item = resolve(shop, TRACK)
        result, missed = asyncio.run(
            cart.CartBrowserSession()._execute_item("beatport", item, page, asyncio.Event())
        )
        assert (result.status, missed, len(shop.clicked)) == ("added", 0, 1)
        # the same state settles at the stage that can see it
        asyncio.run(page.goto(TRACK))
        outcome = asyncio.run(beatport.verify_click_async(page, item, shop.count - 1 if shop.count else 0))
        assert (outcome.verified, outcome.stage) == (True, stage)


def test_a_cart_that_loads_late_is_waited_for_and_never_taken_for_an_add():
    shop = Shop(late=3)
    shop.count = 2  # two other items, shown only once the account's cart has loaded
    page, item = resolve(shop, TRACK)

    result, missed = asyncio.run(
        cart.CartBrowserSession()._execute_item("beatport", item, page, asyncio.Event())
    )

    assert (result.status, missed) == ("added", 0)
    assert shop.in_cart and shop.count == 3, "the click came after the cart had loaded"


def test_a_track_bought_before_is_not_added_again_and_its_question_is_cancelled():
    shop = Shop(bought=True)
    page, item = resolve(shop, TRACK)

    result, missed = asyncio.run(
        cart.CartBrowserSession()._execute_item("beatport", item, page, asyncio.Event())
    )

    assert (result.status, result.code, missed) == ("skipped", "unavailable", 0)
    assert "bought on this Beatport account" in result.reason
    assert shop.clicked[-1] is None and not shop.dialog and not shop.in_cart, "Cancel, never Add to cart"


def test_an_item_already_in_the_cart_is_not_clicked():
    shop = Shop()
    page, item = resolve(shop, TRACK)
    shop.in_cart = True

    result, _missed = asyncio.run(
        cart.CartBrowserSession()._execute_item("beatport", item, page, asyncio.Event())
    )

    assert result.status == "already_in_cart" and shop.clicked == []


def test_uncertain_verification_is_reported_and_the_click_is_not_repeated():
    shop = Shop(update_count=False, update_cart=False)
    page, item = resolve(shop, TRACK)

    result, missed = asyncio.run(
        cart.CartBrowserSession()._execute_item("beatport", item, page, asyncio.Event())
    )

    assert (result.code, missed) == ("cart_unverified", 1)
    assert "not retried" in result.reason
    assert len(shop.clicked) == 1


def test_billing_pages_are_forbidden_to_the_extension():
    group = json.loads(
        (Path(__file__).parents[1] / "dj_digger/webext/extension/allowlist.json").read_text(encoding="utf-8")
    )["groups"]["beatport"]

    assert {"/checkout", "/account/billing", "/subscriptions/billing"} <= set(group["forbiddenPaths"])


def test_results_log_tells_the_beatport_cart_from_the_playlist():
    def shown(status, store="beatport"):
        return line_text(cart_status(cart_models.CartResult("1", "x", store, status)))

    assert shown("added") == "in Beatport cart"
    assert shown("already_in_cart") == "already in Beatport cart"
    assert shown("playlist_ready") == "to playlist"
    assert shown("failed") == "failed"


@pytest.mark.parametrize("disconnect_at", ("dispatch", "verification"))
def test_disconnect_after_add_is_uncertain_and_reconciliation_only_reads(monkeypatch, disconnect_at):
    from dj_digger.automation_errors import AutomationError
    from dj_digger.webext.link import ExtensionMissing

    shop = Shop()
    page, item = resolve(shop, TRACK)
    page.context = SimpleNamespace(browser_instance="original-browser")
    session = cart.CartBrowserSession()
    attempts = []
    original_click = Loc.click

    async def click(locator, *args, **kwargs):
        await original_click(locator, *args, **kwargs)
        if disconnect_at == "dispatch":
            raise ExtensionMissing("lost the reply after the click landed")

    async def verify(*args):
        raise AutomationError("lost the browser during verification")

    async def pages(_count):
        return [page]

    monkeypatch.setattr(Loc, "click", click)
    monkeypatch.setattr(beatport, "verify_click_async", verify)
    monkeypatch.setattr(session, "_work_pages", pages)

    async def check():
        result, unverified = await session._execute_item(
            "beatport", item, page, asyncio.Event(), on_click=lambda *args: attempts.append(args)
        )
        assert (result.code, result.add_attempted, unverified) == ("cart_unverified", True, 1)
        assert len(shop.clicked) == 1 and shop.in_cart
        assert len(attempts) == 1 and attempts[0][1] == cart.CartScope("original-browser", "111")

        page.context.browser_instance = "other-browser"
        assert await session.reconcile(attempts, asyncio.Event()) == ()
        page.context.browser_instance = "original-browser"
        wrong_scope = [(item, cart.CartScope("original-browser", "222"))]
        assert await session.reconcile(wrong_scope, asyncio.Event()) == ()
        shop.in_cart = False
        assert await session.reconcile(attempts, asyncio.Event()) == ()
        shop.logged_in = False
        assert await session.reconcile(attempts, asyncio.Event()) == ()
        shop.logged_in, shop.in_cart = True, True
        results = await session.reconcile(attempts, asyncio.Event())
        assert [(r.status, r.add_attempted) for r in results] == [("already_in_cart", True)]
        assert len(shop.clicked) == 1

    asyncio.run(check())


@pytest.mark.parametrize("change", ["before", "counter", "row", "missing"])
def test_account_change_cannot_authorise_or_confirm_add(change):
    shop = Shop(update_count=change != "row")
    page, item = resolve(shop, TRACK)
    page.context = SimpleNamespace(browser_instance="original")
    html = shop.html

    def switched(url):
        text = html(url.replace("/222", "/111"))
        if change == "before" or shop.clicked:
            return text.replace("/cart/cart/111", "" if change == "missing" else "/cart/cart/222")
        return text

    shop.html = switched
    goto = page.goto

    async def navigate(url, **options):
        response = await goto(url, **options)
        if page.url == CART and shop.clicked:
            page.url = CART.replace("111", "222")
        return response

    page.goto = navigate
    result, missed = asyncio.run(
        cart.CartBrowserSession()._execute_item("beatport", item, page, asyncio.Event())
    )
    if change == "before":
        assert not shop.clicked and not result.add_attempted
    else:
        assert len(shop.clicked) == missed == 1
        assert result.add_attempted and result.code == "cart_unverified"


@pytest.mark.parametrize("change", ["absent", "ambiguous", "conflict", "lost", "duplicated", "unknown"])
def test_connected_beatport_requires_one_consistent_cart_reference(change):
    shop = Shop(update_count=change != "lost")
    page, item = resolve(shop, TRACK)
    page.context = SimpleNamespace(browser_instance="original")
    html = shop.html

    def references(url):
        text = html(url)
        if change in ("absent", "unknown") or (change == "lost" and shop.clicked):
            return text.replace('href="/cart/cart/111"', "")
        if change == "ambiguous" or (change == "duplicated" and shop.clicked):
            return text.replace("</header>", '<a data-testid="header-mainnav-link-cart" href="/cart/cart/222"></a></header>')
        if change == "conflict" and url == CART:
            return text.replace("/cart/cart/111", "/cart/cart/222")
        return text

    shop.html = references
    goto = page.goto

    async def navigate(url, **options):
        response = await goto(url, **options)
        if change == "unknown" and page.url == CART:
            page.url = BASE + "/cart/unknown"
        return response

    page.goto = navigate
    result, missed = asyncio.run(
        cart.CartBrowserSession()._execute_item("beatport", item, page, asyncio.Event())
    )
    if change in ("lost", "duplicated"):
        assert missed == len(shop.clicked) == 1
        assert result.add_attempted and result.code == "cart_unverified"
    else:
        assert not shop.clicked and not result.add_attempted


def test_item_already_in_cart_at_preflight_does_not_authorise_a_later_add():
    shop = Shop()
    shop.in_cart = True
    page, item = resolve(shop, TRACK)
    page.context = SimpleNamespace(browser_instance="original")
    assert item.already_in_cart
    shop.in_cart = False
    result, _ = asyncio.run(
        cart.CartBrowserSession()._execute_item("beatport", item, page, asyncio.Event())
    )
    assert not shop.clicked and not result.add_attempted
