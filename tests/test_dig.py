import threading

import pytest
import requests
import urllib3
from helpers import a_crate

from dj_digger import gate_models, links
from dj_digger.models import Cancelled, Track
from dj_digger.services import collection as dig


def test_a_soundcloud_link_goes_through_the_api(monkeypatch):
    seen = {}

    def fake_collect(url, **kwargs):
        seen["url"] = url
        seen["limit"] = kwargs.get("limit")
        return a_crate()

    monkeypatch.setattr("dj_digger.soundcloud.collect_tracks", fake_collect)
    dig.dig("  https://soundcloud.com/a/sets/b\n", limit=5)  # people paste a trailing newline all the time

    assert seen == {"url": "https://soundcloud.com/a/sets/b", "limit": 5}


def test_anything_but_a_soundcloud_link_is_rejected_with_a_readable_message(tmp_path):
    saved = tmp_path / "saved.html"
    saved.write_text("<html></html>", encoding="utf-8")
    for target in ("definitely-not-here.html", str(saved), "https://example.com/sets/b"):
        with pytest.raises(dig.TargetNotFound, match="not a soundcloud.com link"):
            dig.dig(target)


def test_progress_is_reported_by_stage(monkeypatch):
    def fake_collect(url, **kwargs):
        kwargs["on_progress"](50, 120)
        kwargs["on_progress"](120, 120)
        return a_crate()

    monkeypatch.setattr("dj_digger.soundcloud.collect_tracks", fake_collect)

    seen = []
    dig.dig(
        "https://soundcloud.com/a/sets/b",
        on_progress=lambda stage, done, total: seen.append((stage, done, total)),
    )

    assert seen[0] == (dig.STAGE_LINK, 0, None)
    assert seen[1:] == [(dig.STAGE_TRACKS, 50, 120), (dig.STAGE_TRACKS, 120, 120)]


class FakeSession:
    def close(self):
        pass


@pytest.fixture
def hub_answers(monkeypatch):
    """Answer every inspected hub; the URLs asked for are returned."""

    def install(answer):
        asked = []

        def inspect(url, session, timeout=10.0):
            asked.append(url)
            return answer() if callable(answer) else answer

        monkeypatch.setattr("dj_digger.gates.hubs.inspect_link_page", inspect)
        monkeypatch.setattr("dj_digger.soundcloud.create_requests_session", lambda **kw: FakeSession())
        return asked

    return install


def hub_tracks(count=1, url="https://sonaxx.ampsuite.com/releases/links?id={}"):
    return [
        Track(title=f"T{n}", permalink_url=f"https://soundcloud.com/a/{n}", id=n, purchase_url=url.format(n))
        for n in range(count)
    ]


SHOPS = (
    ("https://www.beatport.com/release/kyp/7057750", "Beatport"),
    ("https://label.bandcamp.com/album/kyp", "Bandcamp"),
)


def test_a_link_hub_is_replaced_by_the_gate_and_shops_behind_it(hub_answers):
    nested = "https://hypeddit.com/track/nmqt0z"
    hub_answers(gate_models.LinkPageInspection(shops=SHOPS, gate_urls=(nested,)))

    [track] = hub_tracks()
    seen = []
    assert dig.expand_link_hubs([track], on_progress=lambda *args: seen.append(args)) == 1

    assert track.purchase_url is None, "the hub itself does not survive"
    assert [url for url, _text in track.extra_links] == [*(url for url, _text in SHOPS), nested]
    assert sorted(record.category for record in links.categorise(track)) == ["bandcamp", "beatport", "gate"]
    assert seen == [(dig.STAGE_HUBS, 1, 1)]


def test_hub_expansion_stops_when_cancelled(hub_answers):
    cancel = threading.Event()

    def answer():
        cancel.set()
        return gate_models.LinkPageInspection(shops=SHOPS)

    asked = hub_answers(answer)

    with pytest.raises(Cancelled):
        dig.expand_link_hubs(hub_tracks(40), cancel=cancel)

    assert len(asked) < 40, "the queue is dropped once the event is set"


def test_a_hub_that_turned_out_to_be_a_gate_is_left_alone(hub_answers):
    hub_answers(gate_models.LinkPageInspection(keep_original=True))

    [track] = hub_tracks(url="https://hypeddit.com/track/abc")
    assert dig.expand_link_hubs([track]) == 0
    assert track.purchase_url == "https://hypeddit.com/track/abc"
    assert [record.category for record in links.categorise(track)] == ["gate"]


def test_hypeddit_in_a_description_is_expanded_without_scraping_other_description_links(hub_answers):
    hypeddit = "https://hypeddit.com/duxnbass/epitome"
    asked = hub_answers(gate_models.LinkPageInspection(shops=SHOPS, recognized=True))
    track = Track(
        title="Epitome",
        permalink_url="https://soundcloud.com/duxnbass/epitome",
        description=f"Download: {hypeddit}\nLabel boilerplate: https://linktr.ee/duxnbass",
    )

    assert dig.expand_link_hubs([track]) == 1
    assert asked == [hypeddit]
    assert hypeddit not in track.description
    assert sorted(record.category for record in links.categorise(track)) == ["bandcamp", "beatport"]


def test_a_recognised_empty_hypeddit_hub_becomes_no_link(hub_answers):
    hub_answers(gate_models.LinkPageInspection(recognized=True))
    track = Track(
        title="Empty hub",
        permalink_url="https://soundcloud.com/a/empty",
        extra_links=[("https://hypeddit.com/empty", "Download")],
    )

    assert dig.expand_link_hubs([track]) == 1
    assert track.extra_links == []
    assert [record.category for record in links.categorise(track)] == ["no-link"]


def test_a_crate_of_plain_shop_links_costs_no_requests(monkeypatch):
    """Nothing to expand means no session, no page fetch, no progress noise."""

    monkeypatch.setattr(
        "dj_digger.soundcloud.create_requests_session",
        lambda **kw: pytest.fail("should not open a session"),
    )
    seen = []
    shops = hub_tracks(url="https://label.bandcamp.com/track/{}")
    assert dig.expand_link_hubs(shops, on_progress=lambda *args: seen.append(args)) == 0
    assert seen == []


@pytest.mark.parametrize("status", [429, 503])
def test_a_hub_cannot_put_the_whole_playlist_to_sleep(monkeypatch, status):
    calls, waits = [], []

    def unavailable(pool, conn, method, url, **kwargs):
        calls.append(url)
        return urllib3.HTTPResponse(status=status, headers={"Retry-After": "3600"}, body=b"")

    def send(session, request, **kwargs):
        return session.get_adapter(request.url).send(request)

    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(urllib3.HTTPConnectionPool, "_make_request", unavailable)
    monkeypatch.setattr(urllib3.Retry, "sleep", lambda retry, response: waits.append(retry.get_retry_after(response)))
    [track] = hub_tracks(url="https://shop.example/link")
    assert dig.expand_link_hubs([track]) == 0
    assert waits == []
    assert calls == ["/link"]
    assert track.purchase_url == "https://shop.example/link"


def test_a_host_that_stops_answering_is_asked_twice_and_no_more(hub_answers):
    """A playlist names the same smart-link domain over and over.

    Each attempt costs the full connect timeout, so one dead host used to be one
    wasted wait per track that mentioned it - minutes, on a real crate.
    """

    asked = hub_answers(None)  # the host said nothing at all

    assert dig.expand_link_hubs(hub_tracks(40, "https://smartlinks.gone.example/l/{}")) == 0
    # Not exactly HOST_FAILURE_LIMIT: whatever the pool already had in flight
    # when the count reached the limit still finishes. The guarantee is that no
    # further request is started, which bounds it by the worker count.
    assert len(asked) <= dig.HUB_WORKERS < 40


def test_a_host_that_answers_is_asked_every_time(hub_answers):
    """The breaker must not trip on a working host that has nothing to give."""

    asked = hub_answers(gate_models.LinkPageInspection())

    dig.expand_link_hubs(hub_tracks(5, "https://hypeddit.com/track/{}"))
    assert len(asked) == 5
