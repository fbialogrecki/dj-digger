import json
from contextlib import contextmanager
from dataclasses import asdict, replace
from threading import Event, Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from dj_digger.automation_errors import AutomationError
from dj_digger.cart_models import UnsafeMatch
from dj_digger.db import Database
from dj_digger.links import candidate_links, categorise
from dj_digger.models import Track
from dj_digger.services import store_search as service
from dj_digger.services.playlist_csv import import_playlist_csv
from dj_digger.stores import search as pages
from dj_digger.webext.link import ExtensionMissing
from dj_digger.webext.page import PageTimeout, Response

BP = "https://www.beatport.com/track/orbit/123"
BC = "https://supra.bandcamp.com/track/orbit"


def beatport_row(number=123, title="Orbit", mix="Original Mix", artists=("Supra",), length=300000, isrc=None, **other):
    """One track of Beatport's search data, with the fields the live page had on 2026-12-25."""
    return {"track_id": number, "track_name": title, "mix_name": mix, "length": length, "isrc": isrc,
            "artists": [{"artist_id": 1, "artist_name": name, "artist_type_name": "Artist"} for name in artists],
            "release": {"release_id": 9, "release_name": title, "release_image_dynamic_uri":
                        "https://geo-media.beatport.com/image_size/{w}x{h}/4bbe73a8.jpg"},
            "price": {"code": "USD", "value": 1.49}, "sale_type": "purchase", **other}


def beatport_page(*rows, query="@query@", status="success"):
    """The results are drawn by script; what the page is sent with is this data. ``@query@``: whatever was asked."""
    data = {"props": {"pageProps": {"dehydratedState": {"queries": [{
        "queryKey": ["search-tracks", {"q": query, "count": "150", "preorder": True}, "PL"],
        "state": {"status": status, "data": {"data": list(rows)}}}]}}}, "page": "/search/[type]"}
    return f'<main></main><p role="alert"></p><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


BEATPORT = beatport_page(beatport_row())
BANDCAMP = """<div id="search-results"><li class="searchresult">
<div class="heading"><a href="https://supra.bandcamp.com/track/orbit?from=search">Orbit (Original Mix)</a></div>
<div class="subhead">by Supra</div><img src="https://f4.bcbits.com/img/abc.jpg"></li></div>"""


def bandcamp_page(title="Orbit (Original Mix)", artist="Supra", seconds=300, path="/track/orbit", number=5):
    """What Bandcamp's own track page states: the search results never carry a length."""
    data = {"artist": artist, "current": {"id": number, "title": title, "artist": artist},
            "trackinfo": [{"track_id": number, "title": title, "title_link": path, "duration": seconds}]}
    return f"<main data-tralbum='{json.dumps(data)}'></main>"


EMPTY = beatport_page() + '<div id="search-results"><p class="no-results">No results found</p></div>'


class Tab:
    def __init__(self, browser):
        self.browser = self.context = browser

    def goto(self, url, timeout):
        self.url = url
        if url == "https://bandcamp.com/":
            self.html = self.browser.home
            self.__dict__.pop("query", None)
            return Response(200, url)
        if "/track/" in url or url in self.browser.products:
            self.browser.opened.append(url)
            self.html = self.browser.products.get(url, "")
            return Response(200 if self.html else 404, url)
        self.browser.visits.append((self, url))
        status, self.html = self.browser.pages.pop(0)
        if isinstance(self.html, Exception):
            raise self.html
        self.html = self.html.replace("@query@", json.dumps(parse_qs(urlsplit(url).query)["q"][0])[1:-1])
        return Response(status, url)

    def get_by_placeholder(self, placeholder):
        self.first = self
        return self

    def is_visible(self):
        return bool(self.browser.suggestions)

    def wait_for(self, timeout):
        if not self.browser.suggestions and not self.browser.search_box:
            raise PageTimeout("timeout", "no search box")

    def locator(self, selector):
        return SimpleNamespace(count=lambda: int(bool(self.browser.silence))) if selector == ".no-results" else self

    def count(self):
        return len(self.browser.suggestions) if hasattr(self, "query") else 0

    def fill(self, query, timeout):
        self.query = query

    def input_value(self, timeout):
        return self.query

    def all_texts_and_attrs(self, attrs, limit):
        return self.browser.suggestions

    def content(self):
        return self.html


class Browser:
    def __init__(self):
        self.lost = None
        self.visits = []
        self.home = "<main>Bandcamp</main>"
        self.suggestions = []
        self.silence = ""
        self.search_box = False
        self.pages = []
        self.products = {BC: bandcamp_page()}
        self.opened = []
        self.open = False

    @contextmanager
    def session(self, *, background, listener):
        assert background and not self.open
        self.open = True
        try:
            yield self
        finally:
            self.open = False

    def new_page(self):
        return Tab(self)


@pytest.fixture
def browser(monkeypatch):
    instance = Browser()
    monkeypatch.setattr(service.page, "session", instance.session)
    monkeypatch.setattr(service, "_next", {})
    monkeypatch.setattr(service, "INTERVAL", 0)
    return instance


@pytest.fixture
def db(tmp_path):
    instance = Database(tmp_path / "db")
    yield instance
    instance.close()


@pytest.fixture
def track():
    return Track("Orbit (Original Mix)", "", id=10, artist="Supra", duration=300000)


def test_overlay_independent_and_survives_reload(db, browser, track):
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    hits = service.search(db, [track, track], Event())
    assert [r.status for r in hits] == ["certain", "certain"]
    assert hits[0].candidates[0].duration == 300000
    assert hits[1].candidates[0].artwork.endswith("abc.jpg")
    service.apply_decisions([track], service.decisions(db, [track]))
    assert {r.link_url for r in categorise(track)} == {BP, BC}
    assert "store_links" not in asdict(track)
    assert not service.eligible(db, [track])
    fresh = replace(track, purchase_url=BP + "4")
    service.decide(db, fresh.key, "beatport", hits[0].candidates[0])
    db.close()
    with_db = Database(db.path)
    try:
        service.apply_decisions([fresh], service.decisions(with_db, [fresh]))
        assert [x[0] for x in candidate_links(fresh)] == [BP, BP + "4", BC]
        assert {r.link_url for r in categorise(fresh)} == {BP, BC}
        service.forget(with_db, fresh.key, "beatport")
        service.apply_decisions([fresh], service.decisions(with_db, [fresh]))
        assert {r.link_url for r in categorise(fresh)} == {BP + "4", BC}
    finally:
        with_db.close()


@pytest.mark.parametrize("response", [
    (200, "<title>Client Challenge</title>"), (403, "<title>Just a moment…</title>"),
    (429, ""), (200, EMPTY + '<div class="g-recaptcha"></div>'),
])
def test_challenge_stops_only_one_store(db, browser, track, response):
    browser.pages = [response, (200, BANDCAMP), (200, BANDCAMP)]
    results = service.search(db, [track, replace(track, id=12)], Event())
    assert [r.status for r in results] == ["blocked", "certain"] * 2
    assert len(browser.visits) == 3 and browser.visits[1][0] is browser.visits[2][0]
    assert service.eligible(db, [track]) == [(track, "beatport")]


@pytest.mark.parametrize("response", [
    (500, EMPTY), (None, EMPTY), (200, ""), (200, "<main>No results</main>"), (200, OSError()),
    (200, beatport_page(beatport_row(), query="another search")), (200, beatport_page(status="error")),
    (200, beatport_page(*[beatport_row()] * 201)), (200, beatport_page(None)), (200, beatport_page({"track_id": 123})),
    (200, beatport_page(beatport_row(number="123"))), (200, beatport_page(beatport_row(number=-1))),
    (200, beatport_page(beatport_row(length="5:00"))), (200, beatport_page(beatport_row(title=" "))),
    (200, beatport_page(beatport_row(title="x" * 501))), (200, beatport_page(beatport_row(isrc=["x"]))),
])
def test_unverified_never_retries_or_caches_absence(db, browser, track, response):
    browser.pages = [response, (200, BANDCAMP)]
    hits = service.search(db, [track], Event())
    assert [r.status for r in hits] == ["unverified", "certain"]
    assert service.eligible(db, [track]) == [(track, "beatport")]
    assert not browser.open and len(browser.visits) == 2


def test_one_odd_row_does_not_hide_the_others(db, browser, track):
    odd = beatport_page({"track_id": 5}, beatport_row())
    browser.pages = [(200, odd), (200, BANDCAMP.replace("</div>", '<li class="searchresult"></li></div>'))]
    assert [r.status for r in service.search(db, [track], Event())] == ["certain", "certain"]


def test_beatports_own_data_gives_the_length_isrc_cover_and_artists_without_the_remixer(browser):
    remixer = {"artist_id": 2, "artist_name": "Mona", "artist_type_name": "Remixer"}
    row = beatport_row(7, "Só & It's / 100%", None, ("Supra", "Iko", "Supra"), isrc="GBABC2512345")
    row["artists"].append(remixer)
    browser.pages = [(200, beatport_page(row))]
    (item,), answered = pages.read_page(Tab(browser), "beatport", 'Supra "Só"', Event())
    assert answered and item == service.Candidate(
        "beatport", "https://www.beatport.com/track/s-it-s-100/7", "Só & It's / 100%", "Supra, Iko", "", 300000,
        "GBABC2512345", "https://geo-media.beatport.com/image_size/250x250/4bbe73a8.jpg")


def test_the_same_isrc_and_length_settle_a_beatport_track_with_another_title(db, browser, track):
    track.isrc, track.title = "GBABC2512345", "Orbit"
    browser.pages = [(200, beatport_page(beatport_row(5, "Orbit", "Lunar Remix"),
                                         beatport_row(123, "Orbit Pt. 1", isrc="GBABC2512345"))), (200, BANDCAMP)]
    result = service.search(db, [track], Event())[0]
    assert (result.status, result.candidates[0].url) == ("certain", BP.replace("orbit", "orbit-pt-1"))


def test_a_shop_on_its_own_domain_is_read_at_its_bandcamp_address(browser, bandcamp_only, track, monkeypatch):
    asked = []

    def landed(url):
        asked.append(url)
        return BC if url == "https://music.supra.example/track/orbit" else "https://evil.example/track/orbit"

    monkeypatch.setattr(pages, "landed_url", landed)
    browser.suggestions = suggested(
        ("https://music.supra.example/track/orbit", "Orbit (Original Mix)", "Supra"),
        ("https://shop.mona.example/track/another", "Another Track", "Mona"),
        ("https://bandcamp.com.evil.example/track/orbit", "Orbit (Original Mix)", "Supra"))
    result, = bandcamp_only(track)
    assert (result.status, result.candidates[0].url) == ("certain", BC)
    # Only a row with the wanted title is worth a request, and only an address on Bandcamp counts.
    assert asked == ["https://music.supra.example/track/orbit", "https://bandcamp.com.evil.example/track/orbit"]


def test_a_product_page_that_contradicts_itself_leaves_a_suggestion(browser, bandcamp_only, track, monkeypatch):
    def contradiction(*_args):
        raise UnsafeMatch("price")

    monkeypatch.setattr(pages, "products_from_html", contradiction)
    browser.suggestions = suggested((BC, "Orbit (Original Mix)", "Supra"))
    assert bandcamp_only(track)[0].status == "choose"


@pytest.mark.parametrize(("track", "queries"), [
    (Track("Orbit", "", artist="Supra"), ["Supra Orbit"]),
    (Track("Orbit", "", artist="Night Label", release_artist="Mona"), ["Night Label Orbit", "Mona Orbit"]),
    (Track("Orbit (Original Mix)", "", artist="Supra (UK)", label_name="Night", release_artist="Mona"),
     ["Supra (UK) Orbit (Original Mix)", "Supra (UK) Orbit", "Orbit Night"]),
])
def test_a_search_asks_at_most_three_things(track, queries):
    assert service._queries(track) == queries


def test_explicit_empty_only_fallback_and_expiry(db, browser, track, monkeypatch):
    track.label_name = "Night Label"
    browser.pages = [(200, EMPTY), (200, EMPTY), (200, EMPTY), (200, BANDCAMP)]
    hits = service.search(db, [track], Event())
    assert [r.status for r in hits] == ["none", "certain"]
    assert [parse_qs(urlsplit(url).query)["q"][0] for _, url in browser.visits[:3]] == [
        "Supra Orbit (Original Mix)", "Supra Orbit", "Orbit Night Label"]
    service.decide(db, track.key, "bandcamp", None)
    assert service.eligible(db, [track]) == []
    assert len(service.eligible(db, [track], manual=True)) == 2
    now = service.time.time()
    monkeypatch.setattr(service.time, "time", lambda: now + 30 * 86400)
    assert len(service.eligible(db, [track])) == 2


def test_cancel_resume_and_late_choice(db, browser, track, monkeypatch):
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    cancel = Event()
    def progress(result, done, total):
        assert (done, total) == (1, 2)
        cancel.set()

    service.search(db, [track], cancel, progress=progress)
    assert len(browser.visits) == 1 and not browser.open
    original = service.read_page

    def concurrent(*args):
        service.decide(db, track.key, "bandcamp", None)
        return original(*args)

    monkeypatch.setattr(service, "read_page", concurrent)
    assert len(service.search(db, [track], Event())) == 1
    assert service.decisions(db, [track])[track.key, "bandcamp"].status == "rejected"


def test_repeated_query_wait_can_be_cancelled(db, browser, track, monkeypatch):
    browser.pages = [(200, EMPTY)]
    monkeypatch.setattr(service, "INTERVAL", 3)
    cancel = Event()
    def wait(delay):
        if delay:
            assert 2 < delay <= 3
            cancel.set()
        return cancel.is_set()

    monkeypatch.setattr(cancel, "wait", wait)
    assert not service.search(db, [track], cancel)
    assert len(browser.visits) == 1 and not browser.open
    assert not service.decisions(db, [track])


def test_provider_boundary_and_metadata_eligibility(db, browser, track):
    remote = replace(track, provider="youtube", provider_track_id="test", id=None)
    music = replace(remote, provider="youtube_music")
    assert service.search(db, [remote, music], Event(), manual=True) == []
    assert len(service.eligible(db, [remote], user_supplied=True)) == 2
    linked = replace(track, purchase_url=BP)
    assert not service.eligible(db, [linked])
    dead = replace(track, purchase_url="https://toneden.io/a/post/b")  # a closed service: as if it had no link
    assert [store for _track, store in service.eligible(db, [dead])] == [store for _track, store in service.eligible(db, [track])] != []
    spotify = replace(remote, provider="spotify", purchase_url=BP)
    assert service.eligible(db, [spotify]) == [(spotify, "bandcamp")]


def test_reject_unsafe_decision(db, track):
    for url in (
        "https://beatport.com.evil.example/track/1/1", "https://evil@www.beatport.com/track/a/1",
        "https://www.beatport.com:555/track/a/1", BC, "file:///track/a/1",
        "https://www.beatport.com/track/../1", "https://www.beatport.com/release/a/1",
    ):
        with pytest.raises(ValueError):
            service.decide(db, track.key, "beatport", service.Candidate("beatport", url, "Orbit"))
    assert not service.decisions(db, [track])


@pytest.mark.parametrize(("title", "expected"), [
    ("Orbit (Original Mix)", "certain"), ("Orbit 2 (Original Mix)", "choose"), ("Somewhere Else", "none"), ("", "unverified")
])
def test_prefer_bandcamp_autocomplete_and_never_treat_its_silence_as_absence(
    db, browser, track, monkeypatch, title, expected
):
    browser.suggestions = [{"attrs": {"href": BC + "?from=search&search_item_id=1"},
                            "text": title + "\nby Supra"}] if title else []
    browser.search_box = True
    cancel = Event()
    monkeypatch.setattr(cancel, "wait", lambda _seconds: cancel.is_set())
    hits = service.search(db, [track], cancel, completed={(track.key, "beatport")})
    assert hits[0].status == expected and not browser.visits
    if expected == "unverified":
        assert not service.decisions(db, [track])
        browser.silence = "No matching results"
        assert service.search(db, [track], cancel, completed={(track.key, "beatport")})[0].status == "none"


def test_bandcamp_home_challenge_prevents_fill_and_search(db, browser, track):
    browser.home = "<title>Client Challenge</title>"
    browser.suggestions = [{"attrs": {"href": BC}, "text": "Orbit"}]
    hits = service.search(db, [track], Event(), completed={(track.key, "beatport")})
    assert hits[0].status == "blocked" and not browser.visits


def test_competing_rows_remain_proposals_and_manual_wins_on_rerun(db, browser, track):
    track.title = "Orbit"
    browser.pages = [(200, beatport_page(beatport_row(), beatport_row(124, mix="Extended Mix"))), (200, BANDCAMP)]
    hits = service.search(db, [track], Event())
    assert hits[0].status == "choose" and len(hits[0].candidates) == 2
    chosen = hits[0].candidates[1]
    service.decide(db, track.key, "beatport", chosen)
    browser.pages = [(200, BEATPORT)]
    service.search(db, [track], Event(), manual=True, completed={(track.key, "bandcamp")})
    saved = service.decisions(db, [track])[track.key, "beatport"]
    assert saved.status == "manual" and saved.candidates == (chosen,)


def test_playlist_transfer_does_not_replace_artist_metadata(db, track):
    from dj_digger.cart_models import CartBatchOutcome, CartResult
    from dj_digger.crate_models import CrateRecord

    track.purchase_url = BP + "4"
    db.save_crate(CrateRecord("saved", "Saved", [track]).to_json())
    service.decide(db, track.key, "beatport", service.Candidate("beatport", BP, "Orbit"))
    outcome = CartBatchOutcome((CartResult(track.key, track.title, "beatport", "playlist_ready",
                                           "", "playlist_ready", BP),))
    db.remember_beatport("saved", db.crate_generation("saved"), outcome)
    assert db.load_crate("saved")["tracks"][0]["purchase_url"] == BP + "4"


def test_empty_overlay_clears_stale_state_without_reading_keys(track, monkeypatch):
    track.store_saved = True
    track.store_links = ((BC, "manual"),)
    monkeypatch.setattr(Track, "key", property(lambda self: pytest.fail("No decisions to look up")))
    service.apply_decisions([track], {})
    assert not track.store_saved and track.store_links == ()


def test_nonempty_overlay_reads_key_once_across_stores(track, monkeypatch):
    reads = []
    key = track.key
    monkeypatch.setattr(Track, "key", property(lambda self: reads.append(self) or key))
    service.apply_decisions([track], {(key, "bandcamp"): service.Result(key, "bandcamp", "none")})
    assert reads == [track]
    assert track.store_saved and track.store_links == ()


@pytest.mark.parametrize("source, version, product, mix", [
    ("Orbit [Free DL - Extended]", "Original Mix", "Orbit", "Original Mix"),
    ("Orbit [Premiere: Vocal]", "Instrumental", "Orbit", "Instrumental"),
    ("Orbit", "Extended Mix", "Orbit [OUT NOW - Original]", "Extended Mix"),
    ("Orbit", "Original Mix [Free DL - Radio Edit]", "Orbit", "Original Mix"),
    ("Orbit", "Jade Remix", "Orbit", "Jade Remix [PREMIERE - Iko Dub]"),
    ("Orbit [Free DL feat. Jade]", "Original Mix", "Orbit [Free DL feat. Iko]", "Original Mix"),
])
def test_mixed_promo_is_not_proof_in_html_or_saved_results(
    db, browser, track, source, version, product, mix
):
    track.title, track.version = source, version
    item = service.Candidate("beatport", BP, product, "Supra", mix)
    db.save_store_decision(track.key, "beatport", "certain", [asdict(item)], 1)
    browser.pages = [(200, beatport_page(beatport_row(title=product, mix=mix)))]
    result = service._lookup(Tab(browser), "beatport", track, [track], Event(), "extended", None)
    assert result.status != "certain"
    assert not service.decisions(db, [track])


@pytest.mark.parametrize("change", [
    {"title": "Orbit (Lunar Remix)"}, {"duration": 500000}, {"artist": "Different Artist"},
    {"title": "Orbit (Extended Mix)"}, {"title": ""}, {"artist": ""},
])
@pytest.mark.parametrize("reverse", [False, True])
def test_certain_requires_every_occurrence(db, browser, track, change, reverse):
    tracks = [track, replace(track, **change)]
    if reverse:
        tracks.reverse()
    pair = track.key, "beatport"
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)] * 2
    hit = service.search(db, [track], Event())[0]
    assert hit.status == "certain"
    assert pair not in service.decisions(db, tracks)
    results = service.search(db, tracks, Event(), manual=True)
    assert len(browser.visits) == 4
    assert results[0].status == "choose"
    assert service.decisions(db, tracks)[pair].status == "choose"
    service.decide(db, *pair, hit.candidates[0])
    service.apply_decisions(tracks, service.decisions(db, tracks))
    assert all((BP, "manual") in t.store_links for t in tracks)


def test_two_unique_products_for_one_key_need_review(db, browser, track):
    browser.pages = [(200, beatport_page(beatport_row(), beatport_row(456, mix="Lunar Remix"))), (200, BANDCAMP)]
    tracks = [track, replace(track, title="Orbit (Lunar Remix)")]
    result = service.search(db, tracks, Event())[0]
    assert result.status == "choose"
    assert {item.url for item in result.candidates} == {BP, BP.replace("/123", "/456")}


@pytest.mark.parametrize(("provider", "identifier"), [
    ("spotify", "0123456789abcdefghijAB"), ("tidal", "123"),
    ("youtube", "Ab_cd-12345"), ("youtube_music", "Ab_cd-12345"),
])
def test_conflicting_prefix_invalidates_an_old_automatic_choice_only(db, browser, tmp_path, provider, identifier):
    path = tmp_path / "playlist.csv"
    path.write_text(f"ID,Artist,Title\n{identifier},Another DJ,Supra - Orbit (Original Mix)\n", encoding="utf-8")
    track, = import_playlist_csv(db, path, provider).tracks
    candidate = service.Candidate("beatport", BP, "Orbit", "Supra", "Original Mix")
    pair = track.key, "beatport"
    db.save_store_decision(*pair, "certain", [asdict(candidate)], 1)
    assert pair not in service.decisions(db, [track])
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    hits = service.search(db, [track], Event(), user_supplied=True)
    for _, url in browser.visits:
        assert parse_qs(urlsplit(url).query)["q"] == ["Another DJ Supra - Orbit (Original Mix)"]
    assert [r.status for r in hits] == ["choose", "choose"]
    service.decide(db, *pair, candidate)
    service.apply_decisions([track], service.decisions(db, [track]))
    assert track.store_links == ((BP, "manual"),)


def test_overlay_reuses_only_unchanged_validated_products():
    item = service.Candidate("beatport", BP, "Orbit", "Supra", "Original Mix")
    assert service._validated("beatport", item) is item
    dirty = replace(item, url=BP + "/", artwork="https://other.invalid/image.jpg")
    assert service._validated("beatport", dirty) == item
    with pytest.raises(ValueError):
        service._validated("beatport", replace(item, url=BC))


def test_overlay_shares_identity_only_within_one_comparison(db, track, monkeypatch):
    from dj_digger import store_match

    track.title, track.version = "Orbit", "Original Mix"
    item = service.Candidate("beatport", BP, track.title, track.artist, track.version, 300000)
    pair = track.key, item.store
    db.save_store_decision(*pair, "certain", [asdict(item)], 1)
    calls = []
    original = store_match._search_identity

    def counted(title, version):
        calls.append((title, version))
        return original(title, version)

    monkeypatch.setattr(store_match, "_search_identity", counted)
    assert service.decisions(db, [track, replace(track)])[pair].status == "certain"
    assert calls == [(track.title, track.version)] * 2
    assert not service.decisions(db, [track, replace(track, version="Extended Mix")])
    assert not service.decisions(db, [track, replace(track, title="Orbit [Free DL - Remix]")])
    db.save_store_decision(*pair, "certain", [asdict(replace(item, artist="Other"))], 1)
    assert not service.decisions(db, [track])


def suggested(*rows):
    return [{"attrs": {"href": f"{url}?from=search&search_item_id=1"}, "text": f"{title}\nby {artist}"}
            for url, title, artist in rows]


@pytest.fixture
def bandcamp_only(db, browser, monkeypatch):
    """Bandcamp alone, with instant waits, as (tracks, **options) -> results."""
    cancel = Event()
    monkeypatch.setattr(cancel, "wait", lambda _seconds: cancel.is_set())

    def search(*tracks, **options):
        return service.search(db, tracks, cancel, completed={(t.key, "beatport") for t in tracks}, **options)
    return search


@pytest.mark.parametrize(("page", "status"), [
    (bandcamp_page(), "certain"),
    (bandcamp_page(seconds=0), "choose"),
    (bandcamp_page(seconds=420), "choose"),
    (bandcamp_page("Orbit (Kira Remix)"), "none"),
    (bandcamp_page(path="/track/another"), "choose"),
    ("", "choose"),
])
def test_only_the_product_page_makes_a_suggestion_certain(browser, bandcamp_only, track, page, status):
    browser.suggestions = suggested((BC, "Orbit (Original Mix)", "Supra"))
    browser.products = {BC: page}
    result, = bandcamp_only(track)
    assert (result.status, browser.opened) == (status, [BC])
    assert not result.candidates or result.candidates[0].duration == (300000 if status == "certain" else
                                                                      420000 if "420" in page else 0)


def test_a_challenge_on_the_product_page_stops_the_store(db, browser, bandcamp_only, track):
    browser.suggestions = suggested((BC, "Orbit (Original Mix)", "Supra"))
    browser.products = {BC: "<title>Client Challenge</title>"}
    results = bandcamp_only(track, replace(track, id=11))
    assert [r.status for r in results] == ["blocked"] * 2 and browser.opened == [BC]
    assert not db.store_decisions([track.key])


def test_a_bare_title_is_certain_once_one_of_three_pages_states_its_length(browser, bandcamp_only, track):
    track.title = "Orbit"
    urls = [f"{BC}-{n}" for n in range(5)]
    browser.suggestions = suggested(*((url, "Orbit", "Supra") for url in urls))
    result, = bandcamp_only(track)
    assert result.status == "choose" and len(result.candidates) == 3 and browser.opened == urls[:3]
    browser.products = {urls[1]: bandcamp_page("Orbit", seconds=299, path="/track/orbit-1")}
    result, = bandcamp_only(track, manual=True)
    assert (result.status, [c.url for c in result.candidates]) == ("certain", [urls[1]])


def test_the_name_of_the_page_proves_its_seller(browser, bandcamp_only, track):
    page = "https://sprx.bandcamp.com/track/orbit"
    browser.suggestions = suggested((page, "Orbit (Original Mix)", "Supra"))
    for name, status in (("Supra", "certain"), ("Best Of Techno", "choose")):
        browser.products = {page: f'<p id="band-name-location"><span class="title">{name}</span></p>' + bandcamp_page()}
        result, = bandcamp_only(track, manual=True)
        assert (result.status, result.candidates[0].seller) == (status, name)


def test_a_label_upload_that_names_no_artist_gets_suggestions(browser, bandcamp_only, track):
    track.artist = "Night Records"
    ours = "https://nightrecords.bandcamp.com/track/orbit"
    browser.suggestions = suggested((BC, "Orbit (Original Mix)", "Supra"), (ours, "Orbit (Original Mix)", "Mona"))
    result, = bandcamp_only(track)
    assert result.status == "choose" and [item.url for item in result.candidates] == [ours]


def test_the_linked_store_page_is_read_before_any_search(browser, bandcamp_only, track):
    home = "https://supra.bandcamp.com/"
    track.purchase_url = home
    browser.products[home] = """<div id="band-name-location"><span class="title">Supra</span></div>
        <li class="music-grid-item"><a href="/album/orbit"><p class="title">Orbit (Original Mix)</p></a></li>
        <li class="music-grid-item"><a href="https://mona.bandcamp.com/track/orbit"><p class="title">Orbit</p></a></li>
        <li class="music-grid-item"><a href="/track/orbit"><p class="title">Orbit (Original Mix)</p></a></li>"""
    result, = bandcamp_only(track)
    assert (result.status, result.candidates[0].url) == ("certain", BC)
    assert browser.opened == [home, BC] and not browser.visits
    # A page that does not list the track, or does not open, leads on to the search.
    for page in ("<main></main>", ""):
        browser.products[home] = page
        browser.suggestions = suggested((BC, "Orbit (Original Mix)", "Supra"))
        assert bandcamp_only(track, manual=True)[0].status == "certain"


def test_tracks_without_a_link_to_themselves_are_looked_up(db, track):
    def pairs(url=None, **options):
        return [store for _, store in service.eligible(db, [replace(track, purchase_url=url)], **options)]

    both = ["beatport", "bandcamp"]
    for url in (None, "https://supra.bandcamp.com/", "https://supra.bandcamp.com/music",
                "https://www.beatport.com/label/night/1", "https://supra.lnk.to/orbit", "https://example.com/x"):
        assert pairs(url) == both, url
    for url in (BC, BP, "http://supra.bandcamp.com/album/orbit", "https://www.beatport.com/de/release/orbit/9",
                "https://btprt.dj/abc"):
        assert pairs(url) == pairs(url, gates=True) == [], url
    assert pairs("https://hypeddit.com/orbit") == [] and pairs("https://hypeddit.com/orbit", gates=True) == both
    free = replace(track, downloadable=True, has_downloads_left=True)
    assert not service.eligible(db, [free]) and len(service.eligible(db, [free], gates=True)) == 2


def test_a_certain_result_beats_a_store_page_but_not_the_artists_own_release(track):
    item = service.Candidate("bandcamp", BC, "Orbit (Original Mix)", "Supra", "original", 300000)
    found = {(track.key, "bandcamp"): service.Result(track.key, "bandcamp", "certain", (item,))}
    service.apply_decisions([track], found)
    for own, expected in (("https://night.bandcamp.com/", BC), ("https://night.bandcamp.com/album/orbit", None),
                          ("https://night.bandcamp.com/track/orbit", None)):
        track.purchase_url = own
        assert [r.link_url for r in categorise(track)] == [expected or own]
    # The release in the description is the artist's word too.
    track.purchase_url, track.description = "https://night.bandcamp.com/", "Out: https://night.bandcamp.com/track/o"
    assert [r.link_url for r in categorise(track)] == ["https://night.bandcamp.com/track/o"]


def test_only_old_automatic_results_are_looked_up_again(db, track):
    def save(status, candidate, updated):
        db.save_store_decision(track.key, "bandcamp", status, [asdict(candidate)] if candidate else [], updated)
        return len(service.eligible(db, [track])) == 2

    good = service.Candidate("bandcamp", BC, "Orbit (Original Mix)", "Supra", "original", 300000)
    old, now = service.RULES_SINCE - 1, service.time.time()
    assert save("none", None, old) and save("choose", good, old) and save("certain", replace(good, duration=0), old)
    assert not save("certain", good, old) and not save("manual", replace(good, title="Another"), old)
    assert not save("none", None, now) and not save("choose", good, now)
    db.save_store_decision(track.key, "bandcamp", "rejected", [], now)
    assert len(service.eligible(db, [track])) == 1


def test_a_small_search_takes_turns_inside_a_running_one(db, browser, track, monkeypatch):
    reading, small_done = Event(), Event()
    others = [replace(track, id=n, title=f"Long {n} (Original Mix)") for n in range(20, 24)]
    done = []

    def tick(result, count, total):
        done.append(result.key)
        if len(done) == 1:
            reading.set()
            assert small_done.wait(5)

    browser.pages = [(200, EMPTY)] * 60
    monkeypatch.setattr(service.page, "session", lambda **_: contextmanager(lambda: iter([browser]))())
    long = Thread(target=service.search, args=(db, others, Event()), kwargs={"progress": tick})
    long.start()
    assert reading.wait(5)
    assert len(service.search(db, [track], Event())) == 2
    assert len(done) == 1
    small_done.set()
    long.join(5)
    assert len(done) == 8


def test_what_only_the_label_query_finds_is_judged_like_the_rest(db, browser, track):
    track.label_name = "Night Label"
    browser.pages = [(200, EMPTY), (200, EMPTY), (200, BEATPORT), (200, BANDCAMP)]
    hits = service.search(db, [track], Event())
    assert [r.status for r in hits] == ["certain", "certain"]


@pytest.mark.parametrize("how", ["lost", "missing"])
def test_a_closed_browser_stops_the_search_at_once(db, browser, track, monkeypatch, how):
    error = AutomationError("restarted") if how == "lost" else ExtensionMissing("gone")
    others = [replace(track, id=n, title=f"Long {n} (Original Mix)") for n in range(20, 24)]
    browser.pages = [(200, EMPTY), (200, EMPTY), (200, EMPTY), (200, error)]
    read = Tab.goto

    def goto(tab, url, timeout):
        if len(browser.pages) == 1:
            browser.lost = error if how == "lost" else None
        return read(tab, url, timeout)

    monkeypatch.setattr(Tab, "goto", goto)
    with pytest.raises(ExtensionMissing):
        service.search(db, others, Event())
    assert browser.pages == [] and len(browser.visits) == 4


def test_two_searches_at_once_ask_for_each_track_once(db, browser, track, monkeypatch):
    others = [replace(track, id=n, title=f"Long {n} (Original Mix)") for n in range(20, 26)]
    asked = []

    def read_page(tab, store, query, cancel):
        asked.append((store, query))
        cancel.wait(0.01)
        return [], True

    monkeypatch.setattr(service, "read_page", read_page)
    monkeypatch.setattr(service.page, "session", lambda **_: contextmanager(lambda: iter([browser]))())
    answers = []
    searches = [Thread(target=lambda: answers.append(service.search(db, others, Event()))) for _ in range(2)]
    for search in searches:
        search.start()
    for search in searches:
        search.join(10)
    assert len(asked) == len(set(asked))
    assert [[r.status for r in results] for results in answers] == [["none"] * 12] * 2
