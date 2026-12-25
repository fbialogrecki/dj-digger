import asyncio
import contextlib
import html
import json
import logging
import threading
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_webext_page import HOLD, private_home  # noqa: F401
from test_webext_page import world as webext_world  # noqa: F401  (fixture, requested by name)

from dj_digger import automation_errors, cart_models, store_match, store_parse, store_urls
from dj_digger.diagnostics import log_safe_text
from dj_digger.links import redact_url
from dj_digger.models import Track
from dj_digger.services import purchases as cart
from dj_digger.stores import bandcamp as bandcamp_adapter
from dj_digger.webext import page as webpage
from dj_digger.webext.link import ExtensionMissing


def test_only_canonical_https_store_urls_are_safe():
    safe = {
        "https://bandcamp.com/track/a": "bandcamp",
        "https://artist.bandcamp.com/album/a": "bandcamp",
        "https://www.beatport.com/release/a/2": "beatport",
    }
    unsafe = {
        "http://artist.bandcamp.com/track/a": "bandcamp",
        "https://evilbandcamp.com/track/a": "bandcamp",
        "https://bandcamp.com.evil.test/track/a": "bandcamp",
        "https://user:pass@bandcamp.com/track/a": "bandcamp",
        "https://bandcamp.com:444/track/a": "bandcamp",
        "javascript:https://bandcamp.com/track/a": "bandcamp",
        "https://notbeatport.com/track/a/1": "beatport",
        "https://bandcamp.com/track/b": "beatport",
    }
    assert [url for url, store in safe.items() if not store_urls.is_store_url(url, store)] == []
    assert [url for url, store in unsafe.items() if store_urls.is_store_url(url, store)] == []


@pytest.mark.parametrize("url, store, expected", [
    ("http://artist.bandcamp.com/album/release?from=embed", "bandcamp",
     "https://artist.bandcamp.com/album/release?from=embed"),
    ("https://pro.beatport.com/track/who-am-i/7008154?from=old", "beatport",
     "https://www.beatport.com/track/who-am-i/7008154?from=old"),
    ("http://bandcamp.com.evil.test/a", "bandcamp", None),
    ("http://user:pass@bandcamp.com/a", "bandcamp", None),
])
def test_a_store_link_is_canonicalized_only_after_domain_validation(url, store, expected):
    assert store_urls.canonical_store_url(url, store) == expected


def test_cart_log_text_redacts_queries_and_obvious_secret_fields():
    safe = log_safe_text(
        "failed https://www.beatport.com/login?state=secret oauth_token=also-secret"
    )

    assert safe == "failed https://www.beatport.com/login oauth_token=<redacted>"
    assert redact_url("https://user:pass@bandcamp.com/track/a?token=secret#frag") == "https://bandcamp.com/track/a"


def product(title, *, artist="Artist", product_id="1"):
    return cart_models.StoreProduct(
        store="bandcamp",
        url=f"https://artist.bandcamp.com/track/{product_id}",
        product_id=product_id,
        title=title,
        artist=artist,
    )


def track(title, *, artist="Artist"):
    return Track(
        title=title,
        artist=artist,
        permalink_url="https://soundcloud.com/artist/track",
        id=10,
    )


def named(*rows):
    """Products from (title, artist) pairs or plain titles, numbered from 1."""

    pairs = [row if isinstance(row, tuple) else (row, "Artist") for row in rows]
    return [product(title, artist=artist, product_id=str(n)) for n, (title, artist) in enumerate(pairs, 1)]


@pytest.mark.parametrize("wanted, products, chosen", [
    pytest.param(track("Artist - Signal (VIP) [PREMIERE]"), named("Signal", "Signal (VIP)"), "2", id="promo tag"),
    pytest.param(track("Signal", artist="Right Artist"),
                 named(("Signal", "Other Artist"), ("Signal", "Right Artist")), "2", id="artist breaks a tie"),
    pytest.param(track("Phil:osophy - Remember", artist="UKF"),
                 named(("Philth Tangent - Remember", "Philth Tangent")), "1", id="artist alias"),
    pytest.param(track("Impak // Fractals // C4CDIGUK045", artist="Cause4Concern"), named("No Time", "Fractals"), "2",
                 id="double slash"),
    pytest.param(track("PREMIERE: Rohaan 'I Found You' [Mad Zoo]", artist="dtdnb"),
                 named("City of Ezra", "I Found You"), "2", id="quoted title"),
    pytest.param(track("Aristide - Check It Out [TX006]", artist="Tx Records"), named("Check It Out"), "1",
                 id="catalogue number"),
    pytest.param(track("Philth - Ravanelli (ft. Sense MC)", artist="Drum&BassArena"),
                 named("Ravanelli (feat. Sense MC)"), "1", id="feat and ft"),
])
def test_one_exact_product_is_matched(wanted, products, chosen):
    assert store_match.match_product(wanted, products).product_id == chosen


@pytest.mark.parametrize("wanted, products, error, reason", [
    pytest.param(track("Signal (VIP)"), named("Signal (Original Mix)"), cart_models.UnsafeMatch, "version",
                 id="other version"),
    pytest.param(track("Alias - Signal (VIP)"), named("Other Alias - Signal (Original Mix)"),
                 cart_models.UnsafeMatch, "version", id="other version, trailing title"),
    pytest.param(track("Arkaik & Creatures - Stroboscope (NOISIA RADIO S6E29 Cut)"), named("Stroboscope"),
                 cart_models.UnsafeMatch, "version", id="radio cut"),
    pytest.param(track("Signal", artist="Uploader"), named(("Signal", "One"), ("Signal", "Two")),
                 cart_models.UnsafeMatch, "ambiguous", id="unresolved duplicate"),
    # A word every artist shares proves nothing.
    pytest.param(track("Signal", artist="The Right Artist"),
                 named(("Signal", "The Wrong Artist"), ("Signal", "Someone Else")),
                 cart_models.UnsafeMatch, "ambiguous", id="common artist word"),
    pytest.param(track("Alias - Remember"), named("First Artist - Remember", "Second Artist - Remember"),
                 cart_models.UnsafeMatch, "trailing", id="duplicate trailing title"),
    pytest.param(track("Signal"), named("Another Track"), cart_models.ProductUnavailable, "exact", id="no such title"),
])
def test_anything_less_than_one_exact_product_is_refused(wanted, products, error, reason):
    with pytest.raises(error, match=reason):
        store_match.match_product(wanted, products)


def bandcamp_html(*, structured_price="1.10", tralbum_price=1.1):
    tralbum = {
        "current": {"artist": "Right Artist", "minimum_price": tralbum_price},
        "trackinfo": [
            {"track_id": 12, "title": "Signal", "title_link": "/track/signal"},
            {"track_id": 13, "title": "Signal (VIP)", "title_link": "/track/signal-vip"},
        ],
    }
    structured = {
        "@type": "MusicRecording",
        "@id": "https://right.bandcamp.com/track/signal",
        "name": "Signal",
        "byArtist": {"name": "Right Artist"},
        "additionalProperty": [{"name": "track_id", "value": 12}],
        "offers": {
            "@type": "Offer",
            "priceCurrency": "GBP",
            "price": structured_price,
            "priceSpecification": {"minPrice": structured_price},
        },
    }
    return (
        '<div data-tralbum="'
        + html.escape(json.dumps(tralbum), quote=True)
        + '"></div><script type="application/ld+json">'
        + json.dumps(structured)
        + "</script>"
    )


@pytest.mark.parametrize("page, title, path, price", [
    ("album/release", "Signal (VIP)", "track/signal-vip", None),
    ("track/signal", "Signal", "track/signal", Decimal("1.10")),
])
def test_bandcamp_page_resolves_canonical_tracks_and_a_cross_checked_price(page, title, path, price):
    products = store_parse.products_from_html(bandcamp_html(), f"https://right.bandcamp.com/{page}", "bandcamp")

    chosen = store_match.match_product(track(title, artist="Right Artist"), products)
    assert (chosen.url, chosen.price) == (f"https://right.bandcamp.com/{path}", price)
    assert chosen.product_id == ("12" if price else "13") and chosen.currency == ("GBP" if price else "")


def test_bandcamp_conflicting_visible_and_structured_prices_are_refused():
    with pytest.raises(cart_models.UnsafeMatch, match="price"):
        store_parse.products_from_html(
            bandcamp_html(structured_price="1.20"),
            "https://right.bandcamp.com/track/signal",
            "bandcamp",
        )


def beatport_products(page):
    return store_parse.products_from_html(page, "https://www.beatport.com/release/release/123", "beatport")


def test_beatport_json_ld_keeps_the_numeric_track_id_and_decimal_price():
    structured = {
        "@type": "MusicRecording",
        "url": "https://www.beatport.com/track/signal/987",
        "name": "Signal",
        "byArtist": {"name": "Right Artist"},
        "offers": {"price": "2.49", "priceCurrency": "EUR"},
    }

    products = beatport_products(f'<script type="application/ld+json">{json.dumps(structured)}</script>')

    assert products == [
        cart_models.StoreProduct(
            store="beatport",
            url="https://www.beatport.com/track/signal/987",
            product_id="987",
            title="Signal",
            artist="Right Artist",
            price=Decimal("2.49"),
            currency="EUR",
        )
    ]


def test_conflicting_structured_offers_are_not_reduced_to_the_first_price():
    structured = {
        "@type": "MusicRecording",
        "url": "https://www.beatport.com/track/signal/987",
        "name": "Signal",
        "offers": [
            {"price": "1.69", "priceCurrency": "USD"},
            {"price": "2.49", "priceCurrency": "USD"},
        ],
    }

    products = beatport_products(f'<script type="application/ld+json">{json.dumps(structured)}</script>')

    assert products[0].price is None
    assert products[0].currency == ""


def test_beatport_release_can_resolve_semantic_track_links_before_visiting_the_track():
    products = beatport_products('<a href="/track/signal/987" aria-label="Signal">Signal</a>')

    assert products == [
        cart_models.StoreProduct(
            store="beatport",
            url="https://www.beatport.com/track/signal/987",
            product_id="987",
            title="Signal",
        )
    ]


def test_beatport_release_slug_does_not_identify_an_exact_remix():
    products = beatport_products("""
        <a href="/track/signal-original-mix/986" aria-label="Signal">Signal</a>
        <a href="/track/signal-rido-remix/987" aria-label="Signal">Signal</a>
        """)

    with pytest.raises(cart_models.UnsafeMatch, match="version"):
        store_match.match_release_product(track("Signal (Rido Remix)"), products)


def test_name_your_price_takes_the_minimum_unless_the_suggested_price_is_chosen():
    assert store_parse.purchase_price(Decimal("1"), Decimal("3"), None) == Decimal("1")
    assert store_parse.purchase_price(Decimal("1"), Decimal("3"), None, suggested=True) == Decimal("3")
    assert store_parse.purchase_price(Decimal("2"), Decimal("1"), None, suggested=True) == Decimal("2")
    # A free minimum needs some positive amount: the default, else one step, and never a guess.
    assert store_parse.purchase_price(Decimal("0"), Decimal("1.00"), Decimal("0.01")) == Decimal("1.00")
    assert store_parse.purchase_price(Decimal("0"), None, Decimal("0.01")) == Decimal("0.01")
    with pytest.raises(automation_errors.AutomationError, match="positive"):
        store_parse.purchase_price(Decimal("0"), None, None)


def request(*stores):
    return cart_models.CartRequest(
        track=track("Signal"),
        links=tuple(
            (store, f"https://{'artist.bandcamp.com' if store == 'bandcamp' else 'www.beatport.com'}/track/signal/1")
            for store in stores
        ),
    )


def resolved_item(store, *, already=False, price="1.25", currency="GBP"):
    return cart_models.CartItem(
        track_key="10",
        track_label="Artist - Signal",
        store=store,
        source_url=f"https://{'artist.bandcamp.com' if store == 'bandcamp' else 'www.beatport.com'}/track/signal/1",
        product_url=f"https://{'artist.bandcamp.com' if store == 'bandcamp' else 'www.beatport.com'}/track/signal/1",
        product_id="1",
        product_title="Signal",
        price=Decimal(price),
        currency=currency,
        already_in_cart=already,
    )


def test_cart_stage_key_uses_only_the_phase():
    assert cart_models.CartProgress("adding", 1, 2, store="bandcamp", track_label="private").stage == "cart_adding"


def test_preflight_summary_separates_currencies_and_excludes_existing_items():
    plan = cart_models.CartPlan(
        items=(
            resolved_item("bandcamp", price="1.25", currency="GBP"),
            resolved_item("beatport", price="2.49", currency="EUR"),
            resolved_item("bandcamp", already=True, price="9.00", currency="GBP"),
        ),
        results=(cart_models.CartResult("20", "Missing", "bandcamp", "skipped", "no exact track"),),
    )

    summary = plan.summary()

    assert "GBP 1.25" in summary
    assert "EUR 2.49" in summary
    assert "GBP 10.25" not in summary
    assert "already in cart" in summary
    assert "Missing" in summary


def test_preflight_summary_flattens_untrusted_track_labels():
    item = replace(resolved_item("bandcamp"), track_label="Track\nGBP 999 [bold]")

    summary = cart_models.CartPlan(items=(item,)).summary()

    assert "Track GBP 999 [bold] — bandcamp" in summary
    assert "Track\nGBP 999" not in summary


class VisibilityNode:
    def __init__(self, index, visible):
        self.index = index
        self.visible = visible

    async def is_visible(self):
        return self.visible


class MultiLocator:
    def __init__(self, visibility):
        self.visibility = visibility

    async def count(self):
        return len(self.visibility)

    def nth(self, index):
        return VisibilityNode(index, self.visibility[index])


def test_locator_accepts_one_visible_control_among_responsive_duplicates():
    chosen = asyncio.run(bandcamp_adapter._first_visible_async(MultiLocator([False, True])))

    assert chosen.index == 1


def async_requests(count=6):
    return tuple(
        cart_models.CartRequest(
            replace(track(f"Track {index}"), id=index),
            (("bandcamp", f"https://label.bandcamp.com/track/{index}"),),
        )
        for index in range(1, count + 1)
    )


def preflight(session, requests):
    return asyncio.run(session._preflight(requests, [object(), object()], asyncio.Event(), None))


def resolved_for(candidate, store, url, **kwargs):
    return replace(resolved_item(store, **kwargs), track_key=candidate.key, track_label=candidate.label,
                   source_url=url, product_url=url)


async def two_pages(_count=2):
    return [object(), object()]


async def approve_plan(plan):
    return plan


async def navigate(page, url, _store):
    page.url = url
    return 200


def run_planned(monkeypatch, session, plan, execute, *stores):
    """Run a batch whose preflight already produced ``plan``, approved unchanged."""

    async def planned(_requests, _pages, _cancel, _progress):
        return plan

    monkeypatch.setattr(session, "_work_pages", two_pages)
    monkeypatch.setattr(session, "_preflight", planned)
    monkeypatch.setattr(session, "_execute_store", execute)
    return asyncio.run(session.run_batch((request(*stores),), asyncio.Event(), approve=approve_plan))


def test_async_preflight_has_two_real_workers_not_one_task_per_track(monkeypatch):
    active = 0
    peak = 0
    finished = []
    second_done = asyncio.Event()

    async def resolve(_page, candidate, store, url, _cancel):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if candidate.id == 1:
            await asyncio.wait_for(second_done.wait(), timeout=2)
        elif candidate.id == 2:
            second_done.set()
        await asyncio.sleep(0)
        finished.append(candidate.id)
        active -= 1
        return resolved_for(candidate, store, url)

    monkeypatch.setattr(bandcamp_adapter, "_resolve_cart_item_async", resolve)
    session = cart.CartBrowserSession()

    plan = preflight(session, async_requests(8))

    assert finished[0] == 2
    assert [item.track_key for item in plan.items] == [str(i) for i in range(1, 9)]
    assert peak == 2


def test_cancel_before_preflight_does_not_count_untouched_requests():
    cancel = asyncio.Event()
    cancel.set()
    updates = []
    session = cart.CartBrowserSession()
    plan = asyncio.run(session._preflight(async_requests(3), [object()], cancel, updates.append))
    assert len(plan.results) == 3
    assert [(p.phase, p.completed, p.total) for p in updates] == [("preflight", 0, 3)]


def test_two_distinct_structural_failures_stop_pending_navigation(monkeypatch):
    calls = []

    async def broken(_page, candidate, store, _url, _cancel):
        calls.append((candidate.key, store))
        raise cart_models.StoreStructureError("same missing product marker")

    async def replace_page(_page):
        return object()

    monkeypatch.setattr(bandcamp_adapter, "_resolve_cart_item_async", broken)
    session = cart.CartBrowserSession()
    monkeypatch.setattr(session, "_replace_page", replace_page)

    plan = preflight(session, async_requests(10))

    assert not plan.items
    assert len(plan.results) == 10
    # Two workers each make one fresh-page retry. The remaining queue is drained
    # as failed without loading another product.
    assert len(calls) == 4
    assert all(result.code == "store_structure" for result in plan.results)


BANDCAMP, BEATPORT = "https://label.bandcamp.com/track/signal", "https://www.beatport.com/track/signal/1"


@pytest.mark.parametrize(("error", "tried", "absent"), [
    (cart_models.UnsafeMatch("version"), 2, True),
    (cart_models.ProductUnavailable("no Buy button"), 2, True),
    (cart_models.StoreStructureError("page out of shape"), 2, True),
    # Not an answer about the track: the second store is not asked instead.
    (cart_models.PriceConflict("price"), 1, False),
    (cart_models.AddIdentityConflict("cart"), 1, False),
    (cart_models.BrowserNavigationError("offline"), 1, False),
    (cart_models.SecurityChallengeBlocked("check"), 1, False),
    (cart_models.CartCancelled("stop"), 1, False),
])
def test_the_second_store_is_read_once_the_first_does_not_sell_the_track(monkeypatch, error, tried, absent):
    asked = []

    async def resolve(_page, candidate, store, url, _cancel):
        if store not in asked:
            asked.append(store)
        if store == "bandcamp" or not sells:
            raise error if store == "bandcamp" else cart_models.ProductUnavailable("not there")
        return resolved_for(candidate, store, url)

    async def replace_page(page):
        return page

    monkeypatch.setattr(bandcamp_adapter, "_resolve_cart_item_async", resolve)
    for sells in (True, False):
        asked.clear()
        session = cart.CartBrowserSession()
        monkeypatch.setattr(session, "_replace_page", replace_page)
        plan = preflight(session, (cart_models.CartRequest(
            track("Signal"), (("bandcamp", BANDCAMP), ("beatport", BEATPORT))),))
        assert len(asked) == tried
        if tried == 2 and sells:
            assert [item.store for item in plan.items] == ["beatport"]
        else:
            result, = plan.results
            assert result.absent == absent


def test_a_beatport_page_that_is_gone_does_not_sell_the_track(monkeypatch):
    async def gone(_page, _url, _store):
        return 404

    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", gone)
    with pytest.raises(cart_models.ProductUnavailable, match="no longer"):
        asyncio.run(bandcamp_adapter._resolve_cart_item_async(
            SimpleNamespace(url=BEATPORT), track("Signal"), "beatport", BEATPORT, asyncio.Event()))


def test_preflight_failure_is_logged_without_url_query_credentials(monkeypatch, caplog):
    async def blocked(_page, _candidate, _store, _url, _cancel):
        raise cart_models.SecurityChallengeBlocked("automated browser rejected")

    candidate = cart_models.CartRequest(
        track("Signal"),
        (("beatport", "https://www.beatport.com/track/signal/1?token=secret"),),
    )
    monkeypatch.setattr(bandcamp_adapter, "_resolve_cart_item_async", blocked)
    session = cart.CartBrowserSession()

    with caplog.at_level(logging.INFO, logger="dj_digger"):
        plan = preflight(session, (candidate,))

    assert plan.results[0].code == "playlist_ready"
    assert plan.results[0].status == "playlist_ready"
    assert "Cart preflight result" in caplog.text
    assert "https://www.beatport.com/track/signal/1" in caplog.text
    assert "token=secret" not in caplog.text


class FakePage:
    def __init__(self, context):
        self.context = context
        self.url = "about:blank"
        self.closed = False
        self.focused = 0
        self.released = False

    def is_closed(self):
        return self.closed

    async def close(self):
        self.closed = True

    async def bring_to_front(self):
        self.focused += 1

    async def release(self):
        self.released = True


class FakeContext:
    """What AsyncExtensionContext offers the cart session: one window, shown or hidden."""

    def __init__(self):
        self.visible = False
        self.closed = False
        self.pages = []
        self.shows = 0
        self.hides = 0
        self.listeners = {}

    def on(self, event, callback):
        self.listeners.setdefault(event, []).append(callback)

    def is_closed(self):
        return self.closed

    async def new_page(self):
        page = FakePage(self)
        self.pages.append(page)
        return page

    async def show(self):
        self.visible = True
        self.shows += 1

    async def hide(self):
        self.visible = False
        self.hides += 1

    async def close(self, reason=None):
        self.closed = True
        for callback in self.listeners.get("close", ()):
            callback(self)


@pytest.fixture
def opened_contexts(monkeypatch):
    """Every window the session opens, in order; nothing reaches a browser."""

    contexts = []

    async def open_context(visible=False, listener=None, *, background=False):
        context = FakeContext()
        context.visible = visible
        context.background = background
        contexts.append(context)
        return context

    monkeypatch.setattr(cart.webpage.AsyncExtensionContext, "open", open_context)
    return contexts


def test_cart_session_opens_one_hidden_window_and_reuses_it(opened_contexts):
    session = cart.CartBrowserSession()

    async def scenario():
        await session._ensure_context()
        await session._ensure_context()
        pages = await session._work_pages(2)
        again = await session._work_pages(2)
        assert pages == again
        await session.close()

    asyncio.run(scenario())

    assert len(opened_contexts) == 1, "one session, reused, never reopened"
    assert opened_contexts[0].background, "tabs of the person's own window, no window of its own"
    assert not opened_contexts[0].shows
    assert opened_contexts[0].closed


def test_every_batch_closes_its_work_tabs_however_it_ends(opened_contexts, monkeypatch):
    """The work tabs (lookups, a skipped item's page) never outlive their batch; released carts are not theirs."""

    session = cart.CartBrowserSession()

    async def nothing_ready(*_args, **_kwargs):
        raise cart_models.ProductUnavailable("linked release has no exact track")

    async def broken(*_args, **_kwargs):
        raise RuntimeError("the page fell over")

    async def scenario():
        monkeypatch.setattr(bandcamp_adapter, "_resolve_cart_item_async", nothing_ready)
        outcome = await session.run_batch(async_requests(2), asyncio.Event(), approve=None)  # ends at preflight
        assert not outcome.cart_stores
        monkeypatch.setattr(session, "_preflight", broken)
        with pytest.raises(RuntimeError):
            await session.run_batch(async_requests(1), asyncio.Event(), approve=None)
        async def view_fails(_store, _verified):
            await (await session._shown_context()).new_page()  # the cart tab, never handed over
            raise RuntimeError("the cart did not load")

        monkeypatch.setattr(session, "_show_store_cart", view_fails)
        session._cart_stores = ("bandcamp",)
        with pytest.raises(RuntimeError):
            await session.focus_carts()

    asyncio.run(scenario())

    assert len(opened_contexts) == 3, "each batch has a session of its own"
    assert all(context.closed for context in opened_contexts), "no work tab survives a batch"
    assert session._context is None and session._owned_pages == []


def test_a_lost_window_is_replaced_and_its_pages_forgotten(opened_contexts):
    session = cart.CartBrowserSession()

    async def scenario():
        await session._work_pages(2)
        await opened_contexts[0].close()  # the browser went away
        assert session._owned_pages == []
        await session._work_pages(2)

    asyncio.run(scenario())

    assert len(opened_contexts) == 2


def test_beatport_lookup_failure_still_prepares_a_metadata_playlist(monkeypatch):
    async def unavailable(*_args, **_kwargs):
        raise cart_models.ProductUnavailable("linked release has no exact track")

    candidate = cart_models.CartRequest(
        track("Signal"),
        (("beatport", "https://www.beatport.com/release/signal/1"),),
    )
    monkeypatch.setattr(bandcamp_adapter, "_resolve_cart_item_async", unavailable)
    session = cart.CartBrowserSession()

    plan = preflight(session, (candidate,))

    assert not plan.items
    assert plan.results == (
        cart_models.CartResult(
            candidate.track.key,
            candidate.track.label,
            "beatport",
            "playlist_ready",
            "Beatport will match this track by artist and title",
            "playlist_ready",
            candidate.links[0][1],
            absent=True,
        ),
    )


def test_direct_beatport_track_without_a_login_stays_an_exact_playlist_entry(monkeypatch):
    candidate = cart_models.CartRequest(
        track("Signal"),
        (("beatport", "https://www.beatport.com/track/signal/987?token=secret"),),
    )
    session = cart.CartBrowserSession()

    async def logged_out(*_args, **_kwargs):
        raise cart_models.NotLoggedIn("not logged in to Beatport")

    async def no_approval(_plan):
        pytest.fail("a playlist entry needs no cart approval")

    monkeypatch.setattr(session, "_work_pages", two_pages)
    monkeypatch.setattr(bandcamp_adapter, "_resolve_cart_item_async", logged_out)

    outcome = asyncio.run(
        session.run_batch((candidate,), asyncio.Event(), approve=no_approval)
    )

    assert outcome.results == (
        cart_models.CartResult(
            candidate.track.key,
            candidate.track.label,
            "beatport",
            "playlist_ready",
            "not signed in to Beatport in the browser",
            "playlist_ready",
            "https://www.beatport.com/track/signal/987",
        ),
    )


class ChallengePage:
    url = "https://www.beatport.com/track/signal/1"
    focused = False

    async def content(self):
        return "<title>Just a moment...</title>Performing security verification"

    async def bring_to_front(self):
        self.focused = True


def test_a_known_security_challenge_stops_without_looping_or_structure_retry(monkeypatch):
    monkeypatch.setattr(bandcamp_adapter, "CHALLENGE_GRACE_SECONDS", 0)
    page = ChallengePage()
    with pytest.raises(cart_models.SecurityChallengeBlocked, match="did not clear on its own"):
        asyncio.run(bandcamp_adapter._page_products_async(page, "beatport", asyncio.Event()))

    assert page.focused


def test_a_security_check_that_clears_itself_is_waited_out(monkeypatch):
    # Seen live on Beatport: "Just a moment..." passes in the user's browser after a few seconds.
    monkeypatch.setattr(bandcamp_adapter.asyncio, "sleep", _no_sleep)
    real = store_parse.products_from_html
    calls = []

    def products(content, url, store):
        calls.append(content)
        return real(content, url, store) if len(calls) < 3 else ["product"]

    monkeypatch.setattr(bandcamp_adapter, "products_from_html", products)

    async def labels(page, found):
        return found

    from dj_digger.stores import beatport
    monkeypatch.setattr(beatport, "with_labels_async", labels)
    page = ChallengePage()
    assert asyncio.run(bandcamp_adapter._page_products_async(page, "beatport", asyncio.Event())) == ["product"]
    assert len(calls) == 3 and not page.focused


async def _no_sleep(_seconds):
    return None


def test_bandcamp_storefront_without_a_release_is_not_a_structure_failure(monkeypatch):
    class StorefrontPage:
        url = "https://label.bandcamp.com/"

        async def content(self):
            return "<html><title>Label</title><body>music</body></html>"

    async def no_dom_products(_page):
        return []

    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_dom_products", no_dom_products)

    with pytest.raises(cart_models.ProductUnavailable, match="storefront"):
        asyncio.run(
            bandcamp_adapter._page_products_async(StorefrontPage(), "bandcamp", asyncio.Event())
        )


def test_bandcamp_dom_price_merges_by_product_path_not_download_query(monkeypatch):
    class ProductPage:
        url = "https://label.bandcamp.com/track/signal"

        async def content(self):
            return "<html><title>Signal</title></html>"

    parsed = cart_models.StoreProduct(
        "bandcamp",
        "https://label.bandcamp.com/track/signal?action=download",
        "999",
        "full digital discography",
    )
    current = cart_models.StoreProduct(
        "bandcamp",
        "https://label.bandcamp.com/track/signal",
        "123",
        "Signal",
        price=Decimal("1.99"),
        currency="GBP",
    )

    monkeypatch.setattr(bandcamp_adapter, "products_from_html", lambda *_args: [parsed])

    async def dom_products(_page):
        return [current]

    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_dom_products", dom_products)

    products = asyncio.run(
        bandcamp_adapter._page_products_async(ProductPage(), "bandcamp", asyncio.Event())
    )

    assert products == [current]


def test_bandcamp_storefront_search_moves_to_the_global_homepage(monkeypatch):
    class Search:
        async def fill(self, _query):
            pass

    class Anchor:
        async def get_attribute(self, _name):
            return "https://label.bandcamp.com/album/signal?from=search"

        async def inner_text(self):
            return "Signal\nby Artist"

    class Anchors:
        async def count(self):
            return 1

        async def all_texts_and_attrs(self, attrs, text=True, limit=500):
            assert attrs == ["href"]
            return [{"attrs": {"href": await Anchor().get_attribute("href")},
                     "text": await Anchor().inner_text()}]

    class Page:
        url = "https://label.bandcamp.com/"

        def get_by_placeholder(self, _name):
            return object()

        def locator(self, _selector):
            return Anchors()

    matches = iter((None, Search()))
    visited = []

    async def visible(_locator):
        return next(matches)

    async def navigate(page, url, _store):
        visited.append(url)
        page.url = url
        return 200

    monkeypatch.setattr(bandcamp_adapter, "_first_visible_match_async", visible)
    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", navigate)

    _tracks, albums = asyncio.run(
        bandcamp_adapter._bandcamp_search_candidates_async(
            Page(), track("Artist - Signal"), asyncio.Event()
        )
    )

    assert visited == [store_urls.STORE_HOME["bandcamp"]]
    assert albums == ["https://label.bandcamp.com/album/signal"]


def test_bandcamp_autocomplete_album_is_bounded_and_inspected_for_exact_track(
    monkeypatch,
):
    candidate = track("Artist - Signal", artist="Uploader")
    found = product("Signal", artist="Artist")
    visited = []

    async def navigate(_page, url, _store):
        visited.append(url)
        return 404 if len(visited) == 1 else 200

    async def search(_page, _track, _cancel):
        return [], [
            "https://label.bandcamp.com/album/one",
            "https://label.bandcamp.com/album/two",
            "https://label.bandcamp.com/album/three",
            "https://label.bandcamp.com/album/not-visited",
        ]

    async def products(_page, _store, _cancel):
        return [found]

    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", navigate)
    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_search_candidates_async", search)
    monkeypatch.setattr(bandcamp_adapter, "_page_products_async", products)

    chosen = asyncio.run(
        bandcamp_adapter._resolve_bandcamp_product_async(
            object(),
            candidate,
            "https://label.bandcamp.com/album/missing",
            asyncio.Event(),
        )
    )

    assert chosen == found
    assert visited == [
        "https://label.bandcamp.com/album/missing",
        "https://label.bandcamp.com/album/one",
    ]


@pytest.mark.parametrize("length, taken", [(300_000, True), (None, True), (420_000, False)])
def test_an_autocomplete_track_is_checked_by_the_length_on_its_own_page(monkeypatch, length, taken):
    candidate = replace(track("Artist - Signal", artist="Uploader"), duration=302_000)
    found = cart_models.StoreProduct("bandcamp", "https://artist.bandcamp.com/track/signal", "", "Signal", "Artist")

    class Page:
        url = "about:blank"

    async def go(page, url, _store):
        page.url = url
        return 200 if url == found.url else 404

    async def search(*_args):
        return [found], []

    async def products(*_args):
        return [replace(found, product_id="7", price=Decimal("1"), currency="EUR", duration=length)]

    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", go)
    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_search_candidates_async", search)
    monkeypatch.setattr(bandcamp_adapter, "_page_products_async", products)

    class Quoted(Exception):
        pass

    async def quote(*_args):
        raise Quoted

    monkeypatch.setattr(bandcamp_adapter, "_quote_async", quote)
    with pytest.raises(Quoted if taken else cart_models.UnsafeMatch):
        asyncio.run(bandcamp_adapter._resolve_cart_item_async(
            Page(), candidate, "bandcamp", "https://label.bandcamp.com/album/missing", asyncio.Event()))


def test_beatport_release_rejects_a_different_mix_on_the_target_page(monkeypatch):
    candidate = track("Signal (Rido Remix)")
    release_product = cart_models.StoreProduct(
        "beatport",
        "https://www.beatport.com/track/signal-rido-remix/987",
        "987",
        "Signal (Rido Remix)",
        "Artist",
        release_member=True,
    )
    changed_product = replace(
        release_product,
        title="Signal (Original Mix)",
        price=Decimal("2.49"),
        currency="EUR",
        own_track=True,
    )

    class Page:
        url = "about:blank"

    page = Page()
    snapshots = iter(([release_product], [changed_product]))

    async def products(*_args):
        return next(snapshots)

    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", navigate)
    monkeypatch.setattr(bandcamp_adapter, "_page_products_async", products)

    with pytest.raises(cart_models.UnsafeMatch, match="title or version"):
        asyncio.run(
            bandcamp_adapter._resolve_cart_item_async(
                page,
                candidate,
                "beatport",
                "https://www.beatport.com/release/signal/123",
                asyncio.Event(),
            )
        )


def test_bandcamp_click_is_verified_by_cart_count_without_reload(monkeypatch):
    counts = iter((2, 3))
    monkeypatch.setattr(bandcamp_adapter, "asyncio", SimpleNamespace(sleep=_no_sleep, wait_for=asyncio.wait_for))

    async def count(_page):
        return next(counts)

    async def no_reload(*_args, **_kwargs):
        pytest.fail("a changed cart count must not trigger reload verification")

    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_cart_count_async", count)
    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", no_reload)

    assert asyncio.run(
        bandcamp_adapter._verify_bandcamp_click_async(object(), resolved_item("bandcamp"), 2)
    )


@pytest.mark.parametrize(
    "visible,removable,expected",
    [(False, True, False), (True, False, False), (True, True, True)],
)
def test_async_bandcamp_membership_requires_a_visible_removable_row(
    visible, removable, expected, monkeypatch
):
    """The side cart row: a product anchor plus the "x" delete anchor, both visible."""

    class Element:
        def __init__(self, shown=True, href=None):
            self.shown, self.href = shown, href

        async def is_visible(self):
            return self.shown

        async def get_attribute(self, _name):
            return self.href

        async def count(self):
            return 1

        def nth(self, _index):
            return self

        @property
        def first(self):
            return self

    class Nodes:
        def __init__(self, nodes):
            self.nodes = nodes

        async def count(self):
            return len(self.nodes)

        def nth(self, index):
            return self.nodes[index]

        @property
        def first(self):
            return self.nodes[0]

    class Row(Element):
        def locator(self, selector):
            if selector == "a[href]":
                return Nodes([Element(href="https://artist.bandcamp.com/track/signal/1")])
            if selector == bandcamp_adapter.SIDECART_REMOVE:
                return Nodes([Element(shown=True)]) if removable else Nodes([])
            return Nodes([])

        def get_by_role(self, _role, *, name):
            return Nodes([])

    class Page:
        url = "https://artist.bandcamp.com/track/signal/1"

        def locator(self, selector):
            if selector == bandcamp_adapter.SIDECART_ROWS:
                return Nodes([Row(shown=visible)])
            return Nodes([])

    async def cart_closed(_page):
        return False

    monkeypatch.setattr(bandcamp_adapter, "_open_bandcamp_cart_async", cart_closed)

    assert (
        asyncio.run(bandcamp_adapter._bandcamp_cart_contains_async(Page(), resolved_item("bandcamp")))
        is expected
    )


def test_beatport_and_bandcamp_are_added_serially_per_store_without_a_playlist(monkeypatch):
    bandcamp = resolved_item("bandcamp")
    beatport = resolved_item("beatport", price="2.49", currency="EUR")
    plan = cart_models.CartPlan((bandcamp, beatport))
    session = cart.CartBrowserSession()
    executed = []

    async def execute(store, items, *_args, **_kwargs):
        executed.append((store, items))
        return [cart_models.CartResult("10", items[0].track_label, store, "added")]

    async def final(successful, _uncertain=None):
        assert successful == {"bandcamp": [bandcamp], "beatport": [beatport]}
        return ("bandcamp", "beatport"), ()

    monkeypatch.setattr(session, "_open_final_carts", final)

    outcome = run_planned(monkeypatch, session, plan, execute, "bandcamp", "beatport")

    assert executed == [("bandcamp", [bandcamp]), ("beatport", [beatport])]
    assert {result.store for result in outcome.results if result.status == "added"} == {
        "bandcamp",
        "beatport",
    }
    assert not outcome.beatport_playlist_ready


def test_merged_product_keeps_its_own_zero_price_and_either_flag():
    ours = cart_models.StoreProduct("bandcamp", "", "1", "Signal", price=Decimal("0"))
    earlier = cart_models.StoreProduct(
        "bandcamp", "https://a.bandcamp.com/track/s", "1", "Old", "Artist", Decimal("2"), own_track=True
    )
    assert ours.merged_over(earlier) == cart_models.StoreProduct(
        "bandcamp", earlier.url, "1", "Signal", "Artist", Decimal("0"), own_track=True
    )


def test_a_cart_that_shows_nothing_and_then_fails_is_warned_about_twice(monkeypatch):
    session = cart.CartBrowserSession()

    async def show(_store, verified):
        return object(), verified  # nothing shown, and no tab to bring forward

    monkeypatch.setattr(session, "_show_store_cart", show)
    opened, warnings = asyncio.run(session._open_final_carts({"bandcamp": [resolved_item("bandcamp")]}))
    assert opened == ()
    assert [w.code for w in warnings] == ["cart_view_incomplete", "cart_view_failed"]


def test_unverified_bandcamp_click_is_kept_open_for_manual_inspection(monkeypatch):
    item = resolved_item("bandcamp")
    plan = cart_models.CartPlan((item,))
    session = cart.CartBrowserSession()
    kept = []

    async def execute(*_args, **_kwargs):
        return [
            cart_models.CartResult(
                item.track_key,
                item.track_label,
                "bandcamp",
                "failed",
                "uncertain",
                "cart_unverified",
            )
        ]

    async def final(successful, uncertain):
        kept.append((successful, uncertain))
        return ("bandcamp",), ()

    monkeypatch.setattr(session, "_open_final_carts", final)

    outcome = run_planned(monkeypatch, session, plan, execute, "bandcamp")

    assert kept == [({}, {"bandcamp": [item]})]
    assert outcome.cart_stores == ("bandcamp",)


def test_final_bandcamp_cart_is_one_tab_handed_over_to_the_person(monkeypatch, opened_contexts):
    item = resolved_item("bandcamp")
    session = cart.CartBrowserSession()

    async def opened(_page):
        return True

    async def contains(_page, _item):
        return True

    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", navigate)
    monkeypatch.setattr(bandcamp_adapter, "_open_bandcamp_cart_async", opened)
    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_cart_contains_async", contains)

    async def scenario():
        work = await session._work_pages(2)
        stores, warnings = await session._open_final_carts({"bandcamp": [item]})
        return work, stores, warnings

    work, stores, warnings = asyncio.run(scenario())

    assert len(opened_contexts) == 1, "no second browser"
    context = opened_contexts[0]
    [cart_page] = [page for page in context.pages if page not in work]
    assert stores == ("bandcamp",) and session._cart_stores == ("bandcamp",)
    assert not warnings
    assert cart_page.url == bandcamp_adapter.BANDCAMP_CART_URL
    assert cart_page.focused == 1 and cart_page.released


def test_existing_bandcamp_item_is_checked_in_the_global_cart(monkeypatch):
    item = resolved_item("bandcamp")

    class Page:
        url = item.product_url

    page = Page()

    async def contains(_page, _item):
        return _page.url == bandcamp_adapter.BANDCAMP_CART_URL

    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", navigate)
    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_cart_contains_async", contains)

    assert asyncio.run(bandcamp_adapter._cart_contains_async(page, item, asyncio.Event()))
    assert page.url == bandcamp_adapter.BANDCAMP_CART_URL


def test_showing_the_carts_again_opens_a_fresh_cart_tab(monkeypatch, opened_contexts):
    session = cart.CartBrowserSession()
    session._cart_stores = ("bandcamp",)

    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", navigate)
    asyncio.run(session.focus_carts())

    [page] = opened_contexts[0].pages
    assert page.url == bandcamp_adapter.BANDCAMP_CART_URL
    assert page.focused == 1 and page.released


def test_a_new_batch_hides_the_window_the_carts_were_shown_in(opened_contexts):
    session = cart.CartBrowserSession()

    async def scenario():
        context = await session._shown_context()
        assert context.visible
        await session._work_pages(2)
        return context

    context = asyncio.run(scenario())

    assert not context.visible and context.hides == 1


def test_final_cart_view_failure_keeps_verified_results(monkeypatch):
    """A relaunch race used to throw away a batch whose clicks had all verified."""

    item = resolved_item("bandcamp")
    plan = cart_models.CartPlan((item,))
    session = cart.CartBrowserSession()

    async def execute(store, items, *_args, **_kwargs):
        return [cart_models.CartResult(item.track_key, item.track_label, store, "added")]

    async def no_window():
        raise automation_errors.AutomationError("the window could not be shown")

    monkeypatch.setattr(session, "_shown_context", no_window)

    outcome = run_planned(monkeypatch, session, plan, execute, "bandcamp")

    statuses = {(r.track_key, r.code): r.status for r in outcome.results}
    assert statuses[(item.track_key, "")] == "added"
    assert any(r.code == "cart_view_failed" for r in outcome.results)
    assert outcome.cart_stores == ()


def test_verification_stage_timeouts_fit_inside_the_outer_budget():
    assert sum(seconds for _name, seconds in cart_models.VERIFY_STAGES) <= cart_models.VERIFY_BUDGET_SECONDS


def test_slow_reload_stage_reports_its_stage_name(monkeypatch):
    item = resolved_item("bandcamp")
    monkeypatch.setattr(bandcamp_adapter, "VERIFY_STAGES", (("count", 0.01), ("sidecart", 0.01), ("reload", 0.05)))

    async def count(_page):
        return None

    async def contains(_page, _item):
        return False

    async def slow_navigate(_page, _url, _store):
        await asyncio.sleep(60)

    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_cart_count_async", count)
    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_cart_contains_async", contains)
    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", slow_navigate)

    outcome = asyncio.run(bandcamp_adapter._verify_bandcamp_click_async(object(), item, None))

    assert outcome.verified is False
    assert outcome.stage == "reload"
    assert outcome.elapsed < 30, "the reload stage stopped on its own clock"


class DiagnosticPage:
    url = "https://label.bandcamp.com/track/one?fan_id=42"

    def __init__(self):
        self.shots = []

    async def screenshot(self, path, full_page=False):
        self.shots.append(path)
        open(path, "wb").write(b"png")

    async def content(self):
        return (
            "<html><script>var fan = {\"id\": 42}</script>"
            "<a href=\"/track/one?action=download&token=x\">x</a></html>"
        )


def test_diagnostics_strip_query_strings_and_scripts(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    page = DiagnosticPage()

    folder = asyncio.run(
        bandcamp_adapter.save_cart_diagnostics(page, "bandcamp", page.url, "cart_unverified")
    )

    assert folder is not None and folder.parent == tmp_path / "dj-digger" / "cart-diagnostics"
    html_text = (folder / "page.html").read_text(encoding="utf-8")
    assert "fan" not in html_text and "token=x" not in html_text
    assert "<script></script>" in html_text
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    assert "fan_id" not in meta["product_url"] and meta["code"] == "cart_unverified"
    assert (folder / "page.png").exists()


def test_diagnostics_redact_email_addresses_of_the_signed_in_account():
    html_text = (
        '<a href="mailto:dj.name+x@example.co.uk">dj.name+x@example.co.uk</a>'
        '<span data-fan="&quot;fan@mail.example&quot;">Signed in as Fan_1@Mail.example.</span>'
    )

    redacted = bandcamp_adapter.redact_diagnostic_html(html_text)

    assert "@" not in redacted
    assert redacted.count("<email>") == 4
    assert "Signed in as <email>." in redacted


def test_diagnostics_survive_a_screenshot_the_hidden_window_cannot_take(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))

    class HiddenPage(DiagnosticPage):
        async def screenshot(self, path, full_page=False):
            raise automation_errors.AutomationError("the window is not visible")

    folder = asyncio.run(
        bandcamp_adapter.save_cart_diagnostics(HiddenPage(), "bandcamp", HiddenPage.url, "x")
    )

    assert folder is not None and (folder / "page.html").exists()
    assert not (folder / "page.png").exists()


def test_diagnostics_keep_only_the_last_ten(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    root = tmp_path / "dj-digger" / "cart-diagnostics"
    root.mkdir(parents=True)
    for index in range(12):
        (root / f"2026010{index // 10}-00000{index % 10}-bandcamp-old").mkdir()

    asyncio.run(
        bandcamp_adapter.save_cart_diagnostics(DiagnosticPage(), "bandcamp", DiagnosticPage.url, "x")
    )

    assert len([p for p in root.iterdir() if p.is_dir()]) == cart_models.CART_DIAGNOSTICS_KEEP


def test_second_unverified_click_stops_the_store(monkeypatch):
    items = [
        replace(
            resolved_item("bandcamp"),
            track_key=str(10 + n),
            product_id=str(n),
            product_url=f"https://artist.bandcamp.com/track/{n}",
        )
        for n in range(4)
    ]
    session = cart.CartBrowserSession()
    clicks = []

    async def refresh(_page, item, _cancel):
        return item

    async def contains(_page, _item, _cancel, navigate=True):
        return False

    async def count(_page):
        return None

    async def add(_page, item, _cancel, *, on_click):
        on_click()
        clicks.append(item.product_id)

    async def verify(_page, _item, _before):
        return cart_models.VerifyOutcome(False, "reload", 1.0)

    async def no_diagnostics(*_args, **_kwargs):
        return None

    monkeypatch.setattr(bandcamp_adapter, "_refresh_item_async", refresh)
    monkeypatch.setattr(bandcamp_adapter, "_cart_contains_async", contains)
    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_cart_count_async", count)
    monkeypatch.setattr(bandcamp_adapter, "_add_to_cart_async", add)
    monkeypatch.setattr(bandcamp_adapter, "_verify_bandcamp_click_async", verify)
    monkeypatch.setattr(bandcamp_adapter, "save_cart_diagnostics", no_diagnostics)

    observed = []
    results = asyncio.run(
        session._execute_store("bandcamp", items, object(), asyncio.Event(), None, [0], 4, on_result=observed.append)
    )

    assert observed == results
    assert clicks == ["0", "1"], "the third and fourth are never clicked"
    assert [r.code for r in results] == ["cart_unverified"] * 2 + ["not_started"] * 2
    assert all(r.retryable for r in results[2:]), "nothing was sent for them"


def test_cancel_after_a_cart_click_finishes_verification_instead_of_clicking_again(
    monkeypatch,
):
    item = resolved_item("bandcamp")
    cancel = asyncio.Event()
    clicks = 0

    async def refresh(_page, candidate, _cancel):
        return candidate

    async def contains(_page, _candidate, _cancel, **_kwargs):
        return False

    async def add(_page, _candidate, _cancel, *, on_click):
        nonlocal clicks
        on_click()
        clicks += 1
        cancel.set()

    async def verify(_page, _candidate, _count):
        return cart_models.VerifyOutcome(True, "count", 0.1)

    async def count(_page):
        return 0

    monkeypatch.setattr(bandcamp_adapter, "_refresh_item_async", refresh)
    monkeypatch.setattr(bandcamp_adapter, "_cart_contains_async", contains)
    monkeypatch.setattr(bandcamp_adapter, "_add_to_cart_async", add)
    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_cart_count_async", count)
    monkeypatch.setattr(bandcamp_adapter, "_verify_bandcamp_click_async", verify)
    session = cart.CartBrowserSession()

    results = asyncio.run(
        session._execute_store(
            "bandcamp", [item], object(), cancel, None, [0], 1
        )
    )

    assert clicks == 1
    assert results[0].status == "added"


def test_cancel_after_first_cart_item_does_not_count_the_rest(monkeypatch):
    item = resolved_item("bandcamp")
    plan = cart_models.CartPlan((item, replace(item, track_key="20")))
    session = cart.CartBrowserSession()
    updates = []

    async def execute(store, item, page, cancel, **kwargs):
        cancel.set()
        return cart_models.CartResult(item.track_key, item.track_label, store, "added"), 0

    monkeypatch.setattr(session, "_execute_item", execute)
    observed = []
    outcome = asyncio.run(session._execute_approved(
        plan, [None], asyncio.Event(), updates.append,
        on_click=None, on_result=observed.append, show_carts=False,
    ))
    assert tuple(observed) == outcome.results and observed[-1].code == "cancelled"
    assert outcome.cancelled and len(outcome.results) == 2
    assert [(p.phase, p.completed, p.total) for p in updates] == [("adding", 0, 2), ("adding", 1, 2), ("ready", 1, 2)]


def test_soundiiz_limit_is_reported_apart_from_import_failures(tmp_path, monkeypatch):
    import asyncio

    from dj_digger import beatport_playlist
    from dj_digger.services.purchases import prepare_playlist

    lines = tuple(f"Artist - Track {index}" for index in range(201))
    monkeypatch.setattr(beatport_playlist, "_beatport_playlist_lines", lambda requests, outcome: lines)
    monkeypatch.setattr(beatport_playlist, "_beatport_playlist_requests", lambda requests, outcome: lines)
    def post(*args, **kwargs):
        raise AssertionError("an oversized import must not reach Soundiiz")
    monkeypatch.setattr(beatport_playlist.requests, "post", post)
    exported = asyncio.run(prepare_playlist((), None, "Big", tmp_path, ""))
    assert exported.limit_exceeded and exported.import_failed
    assert len(exported.path.read_text(encoding="utf-8").splitlines()) == 201


def test_a_missing_extension_is_reported_and_never_becomes_a_beatport_playlist(monkeypatch):
    missing = ExtensionMissing("The dj-digger browser extension is not connected")

    async def no_extension(visible=False, listener=None, *, background=False):
        raise missing

    monkeypatch.setattr(cart.webpage.AsyncExtensionContext, "open", no_extension)
    release = cart_models.CartRequest(
        track("Signal"), (("beatport", "https://www.beatport.com/release/signal/1"),)
    )
    session = cart.CartBrowserSession()

    async def approve(_plan):
        pytest.fail("nothing was looked up")

    with pytest.raises(ExtensionMissing, match="not connected") as caught:
        asyncio.run(session.run_batch((release,), asyncio.Event(), approve=approve))

    assert isinstance(caught.value, automation_errors.AutomationError)
    result = cart._preflight_failure(
        release, "Artist - Signal", "beatport", release.links[0][1], missing
    )
    assert (result.status, result.code) == ("failed", "browser_failure")
    assert "not connected" in result.reason


def test_a_cancelled_verification_stage_does_not_overlap_the_next_one(monkeypatch, request):
    """Real adapter, fake extension: stage two is only sent once stage one's late reply is in."""

    listener, ext = request.getfixturevalue("webext_world")
    item = resolved_item("bandcamp")
    monkeypatch.setattr(
        bandcamp_adapter, "VERIFY_STAGES", (("count", 0.05), ("sidecart", 2.0), ("reload", 0.05))
    )
    late = threading.Event()
    overlapped = []
    ext.handlers["dom.text"] = lambda args: HOLD  # the count stage hangs
    ext.handlers["dom.count"] = lambda args: overlapped.append(not late.is_set()) or 1

    async def count(page):
        await page.locator("#cart-count").inner_text()

    async def contains(page, _item):
        return await page.locator("#side-cart .item").count() > 0

    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_cart_count_async", count)
    monkeypatch.setattr(bandcamp_adapter, "_bandcamp_cart_contains_async", contains)

    async def scenario():
        async with webpage.async_session(False, listener) as context:
            page = await context.new_page()

            async def release_late_reply():
                while not ext.cancels:
                    await asyncio.sleep(0.005)
                await asyncio.sleep(0.05)  # time for a second command to slip out, if one would
                late.set()
                ext.fail(ext.commands("dom.text")[0]["id"], "cancelled", "command cancelled")

            releasing = asyncio.ensure_future(release_late_reply())
            outcome = await bandcamp_adapter._verify_bandcamp_click_async(page, item, 0)
            await releasing
            return outcome

    outcome = asyncio.run(scenario())

    assert outcome.verified and outcome.stage == "sidecart"
    assert overlapped == [False], "the sidecart command waited for the cancelled stage's reply"
    assert len(ext.cancels) == 1


@pytest.mark.parametrize("phase", ["preflight-only", "cancelled", "raised", "finished"])
def test_cart_batch_logs_one_correlated_result(monkeypatch, caplog, phase):
    from unittest.mock import AsyncMock

    session = cart.CartBrowserSession()
    partial = cart_models.CartBatchOutcome((
        cart_models.CartResult("id", "private title", "bandcamp", "failed", "private cause"),
    ))
    monkeypatch.setattr(session, "_work_pages", AsyncMock(return_value=[]))
    preflight = AsyncMock(return_value=partial if phase == "preflight-only" else cart_models.CartPlan())
    monkeypatch.setattr(session, "_preflight_batch", preflight)
    monkeypatch.setattr(session, "_execute_approved", AsyncMock(return_value=partial))
    if phase == "raised":
        preflight.side_effect = ValueError("private failure")
    approve = AsyncMock(return_value=None if phase == "cancelled" else cart_models.CartPlan())
    with caplog.at_level(logging.INFO, logger="dj_digger"), (
        pytest.raises(ValueError) if phase == "raised" else contextlib.nullcontext()
    ):
        asyncio.run(session.run_batch([], asyncio.Event(), approve=approve, op="abcd1234"))
    starts = [r.getMessage() for r in caplog.records if "Cart batch started:" in r.getMessage()]
    ends = [r.getMessage() for r in caplog.records if "Cart batch ended:" in r.getMessage()]
    assert len(starts) == len(ends) == 1 and "op=abcd1234" in starts[0]
    assert f"op=abcd1234 outcome={phase}" in ends[0] and "elapsed=" in ends[0]
    assert "private" not in ends[0]
    if phase == "raised":
        assert "type=ValueError" in ends[0]
    if phase in {"preflight-only", "finished"}:
        assert "failed=1" in ends[0]


@pytest.mark.parametrize("source, title", [
    ("Signal [Free DL - Extended]", "Signal"),
    ("Signal", "Signal [OUT NOW - Original]"),
    ("Signal [Premiere: Vocal]", "Signal"),
    ("Signal [Free DL feat. Ella]", "Signal [Free DL feat. Isa]"),
])
def test_release_match_does_not_discard_credits_inside_promo_tags(source, title):
    with pytest.raises((cart_models.UnsafeMatch, cart_models.ProductUnavailable)):
        store_match.match_release_product(track(source), [product(title)])


@pytest.mark.parametrize(("title", "uploader", "listed", "artist"), [
    # A label uploads "Artist - Title" and Bandcamp credits the artist, or the label with the name in the title.
    ("Steve Shaden - Feel The Beat (ALT8 Remix)", "Rave Alert", "Feel The Beat (ALT8 Remix)", "STEVE SHADEN"),
    ("Balrog - Electric Banshee (Original Mix)", "Thump Out", "Balrog - Electric Banshee (Original Mix)", "Thump Out Traxx"),
])
def test_a_label_upload_is_matched_by_the_artist_in_its_title(title, uploader, listed, artist):
    listed_track = replace(product(listed, artist=artist), release_member=True)
    other_mix = replace(product(listed.split(" (")[0] + " (VCL Remix)", artist=artist, product_id="2"), release_member=True)

    assert store_match.match_release_product(track(title, artist=uploader), [other_mix, listed_track]) == listed_track
    for wrong in (
        [other_mix],
        [replace(listed_track, artist="Somebody Else", title=listed.split(" - ")[-1])],
        [replace(listed_track, release_member=False)],
    ):
        with pytest.raises(cart_models.UnsafeMatch):
            store_match.match_release_product(track(title, artist=uploader), wrong)


def test_a_search_result_needs_the_artist_even_for_a_bare_title():
    asked, foreign = track("Artist - Signal", artist="Label"), product("Signal", artist="Somebody Else")

    assert store_match.match_release_product(asked, [foreign]) == foreign  # the artist linked this release
    with pytest.raises(cart_models.ProductUnavailable):
        store_match.match_release_product(asked, [foreign], linked=False)
    assert store_match.match_release_product(asked, [foreign, product("Signal")], linked=False).artist == "Artist"


def bandcamp_page(path, tralbum, *structured):
    page = f"<script data-tralbum='{json.dumps(tralbum)}'></script>" + "".join(
        f'<script type="application/ld+json">{json.dumps(item)}</script>' for item in structured)
    return store_parse.products_from_html(page, f"https://label.bandcamp.com{path}", "bandcamp")


def test_bandcamp_artist_line_wins_over_the_label_that_owns_the_page():
    url = "https://label.bandcamp.com/track/signal"
    recording = {"@id": url, "name": "Signal", "byArtist": {"name": "The Label"},
                 "additionalProperty": [{"name": "track_id", "value": 1}]}
    shirt = {"@id": url, "name": "T-shirt", "additionalProperty": [
        {"name": "item_type", "value": "p"}, {"name": "item_id", "value": 7}]}
    row = {"track_id": 1, "title": "Signal", "title_link": "/track/signal"}

    own, = bandcamp_page("/track/signal", {"current": {"id": 1, "title": "Signal"}, "artist": "Artist",
                                           "trackinfo": [row]}, recording, shirt)
    assert (own.title, own.artist, own.own_track) == ("Signal", "Artist", True)
    listed, = bandcamp_page("/album/ep", {"current": {"id": 9}, "artist": "Artist", "trackinfo": [row]}, recording)
    assert (listed.artist, listed.release_member) == ("Artist", True)
    # A credit of the track itself still has to agree.
    with pytest.raises(cart_models.UnsafeMatch):
        bandcamp_page("/album/ep", {"current": {"id": 9}, "trackinfo": [{**row, "artist": "Artist"}]}, recording)


def test_bandcamp_title_with_the_artist_in_it_does_not_disagree_with_itself():
    title = "Artist - Signal (Original Mix)"
    listed, = bandcamp_page(
        "/album/ep",
        {"current": {"id": 9}, "trackinfo": [
            {"track_id": 1, "title": title, "artist": "Artist", "title_link": "/track/signal"}]},
        {"@id": "https://label.bandcamp.com/track/signal", "name": title,
         "additionalProperty": [{"name": "track_id", "value": 1}]},
    )

    assert (listed.title, listed.artist) == (title, "Artist")


@pytest.mark.parametrize(("landed", "found", "error"), [
    ("https://label.bandcamp.com/track/signal-2", ("Signal (Rido Remix)", "Artist"), None),
    ("https://label.bandcamp.com/track/signal-2", ("Signal (Other Remix)", "Artist"), cart_models.UnsafeMatch),
    ("https://label.bandcamp.com/track/signal-2", ("Signal (Rido Remix)", "Somebody"), cart_models.UnsafeMatch),
    ("https://label.bandcamp.com/", ("Signal (Rido Remix)", "Artist"), cart_models.ProductUnavailable),
    ("https://label.bandcamp.com/album/signal", ("Signal (Rido Remix)", "Artist"), cart_models.ProductUnavailable),
    ("https://other.bandcamp.com/track/signal", ("Signal (Rido Remix)", "Artist"), cart_models.ProductUnavailable),
])
def test_a_renamed_bandcamp_track_is_followed_only_when_it_proves_itself(monkeypatch, landed, found, error):
    moved = cart_models.StoreProduct("bandcamp", landed, "1", *found, own_track=True)

    async def goto(page, _url, _store):
        page.url = landed
        return 200

    async def products(*_args):
        return [moved]

    monkeypatch.setattr(bandcamp_adapter, "_navigate_async", goto)
    monkeypatch.setattr(bandcamp_adapter, "_page_products_async", products)
    resolving = bandcamp_adapter._resolve_bandcamp_product_async(
        SimpleNamespace(url=""), track("Artist - Signal (Rido Remix)", artist="Label"),
        "https://label.bandcamp.com/track/signal", asyncio.Event())

    if error is None:
        assert asyncio.run(resolving) == moved
    else:
        with pytest.raises(error):
            asyncio.run(resolving)


def test_release_preference_does_not_override_a_mixed_promo_tag():
    url = "https://artist.bandcamp.com/album/signal"
    original = replace(product("Signal (Original Mix)"), release_member=True)
    with pytest.raises(cart_models.UnsafeMatch):
        store_match._release_choice(track("Signal [Free DL - Extended]"), [original], "original", url, url)


def test_release_preference_requires_consistent_separate_version_fields():
    url = "https://artist.bandcamp.com/album/signal"
    original = replace(product("Signal (Original Mix)"), release_member=True)
    with pytest.raises(cart_models.UnsafeMatch):
        store_match._release_choice(replace(track("Signal"), version="Extended Mix"),
                                    [original], "original", url, url)
    with pytest.raises(cart_models.UnsafeMatch):
        store_match._release_choice(track("Signal"), [replace(original, mix="Extended Mix")],
                                    "extended", url, url)


def test_cancel_after_second_unknown_add_reports_the_remaining_items_once(monkeypatch):
    session = cart.CartBrowserSession()
    items = [replace(resolved_item("bandcamp"), track_key=str(i)) for i in range(4)]
    observed = []
    attempts = []

    async def lost_result(store, item, page, cancel, **kwargs):
        attempts.append(item.track_key)
        if len(attempts) == 2:
            cancel.set()
        return cart_models.CartResult(item.track_key, item.track_label, store, "failed",
                                      "reply lost", "cart_unverified", add_attempted=True), 1

    monkeypatch.setattr(session, "_execute_item", lost_result)
    results = asyncio.run(session._execute_store(
        "bandcamp", items, object(), asyncio.Event(), None, [0], len(items), on_result=observed.append,
    ))
    assert attempts == ["0", "1"]
    assert results == observed
    assert [r.track_key for r in results] == ["0", "1", "2", "3"]
    assert [r.code for r in results] == ["cart_unverified", "cart_unverified", "cancelled", "cancelled"]


def test_products_carry_the_length_their_page_states():
    listed = bandcamp_page("/album/orbit", {"trackinfo": [
        {"track_id": 1, "title": "Orbit", "title_link": "/track/orbit", "duration": 301.48},
        {"track_id": 2, "title": "Hidden", "title_link": "/track/hidden", "duration": 0.0},
    ]})
    assert [product.duration for product in listed] == [301480, None]
    row = {"id": 7, "slug": "orbit", "name": "Orbit", "mix_name": "Original Mix", "length_ms": 301000,
           "price": {"value": 1.49, "code": "USD"}, "artists": [{"name": "Supra"}]}
    page = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"tracks": [row]}})}</script>'
    found = store_parse.products_from_html(page, "https://www.beatport.com/label/night/1", "beatport")
    assert [(product.product_id, product.duration) for product in found] == [("7", 301000)]
