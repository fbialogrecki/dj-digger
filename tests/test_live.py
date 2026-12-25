"""Opt-in checks against the real api-v2.

Deselected by default (see ``addopts`` in pyproject.toml). Run them with
``pytest -m live`` when you want to know whether SoundCloud changed something
under us - that is the failure mode this whole client is exposed to.

Point them at a different playlist with DJ_DIGGER_LIVE_URL if the default one
disappears.
"""

import os

import pytest
from stream_probe import check_audio

from dj_digger import links, soundcloud
from dj_digger.services import playback

LIVE_URL = os.environ.get("DJ_DIGGER_LIVE_URL") or "https://soundcloud.com/antarcticae/sets/techno-vinyl"

pytestmark = pytest.mark.live


def test_client_id_can_still_be_discovered():
    client = soundcloud.SoundCloudClient()
    try:
        assert len(client.client_id) == 32
    finally:
        client.close()


def test_a_long_playlist_arrives_complete_without_scrolling():
    """The reason the saved-HTML step is gone: /resolve holds every track id."""

    client = soundcloud.SoundCloudClient()
    try:
        payload = client.resolve(LIVE_URL)
        stubs = [item for item in payload["tracks"] if isinstance(item, dict)]
        assert len(stubs) == payload["track_count"]
        assert payload["track_count"] > 50, "pick a longer playlist to make this meaningful"
    finally:
        client.close()


def test_batch_hydration_still_caps_at_fifty():
    client = soundcloud.SoundCloudClient()
    try:
        ids = [item["id"] for item in client.resolve(LIVE_URL)["tracks"][:51]]
        assert len(client.hydrate_tracks(ids[:50])) > 0
        with pytest.raises(soundcloud.SoundCloudError):
            client._get("/tracks", ids=",".join(str(i) for i in ids))
    finally:
        client.close()


def test_audio_decodes_straight_off_the_socket():
    """The stream the app would pick, whatever format SoundCloud offers for it today."""

    client = soundcloud.SoundCloudClient()
    try:
        track_id = client.resolve(LIVE_URL)["tracks"][0]["id"]
        stream = playback.resolve_stream(client, track_id)
        assert stream.duration > 30

        check_audio(client.session, stream)
    finally:
        client.close()


@pytest.mark.parametrize("protocol", ["progressive", "hls"])
def test_mp3_still_plays_where_soundcloud_offers_it(monkeypatch, protocol):
    """Most tracks have come as AAC only since October 2026, so its absence is not an alarm."""

    with soundcloud.SoundCloudClient() as client:
        for stub in client.resolve(LIVE_URL)["tracks"][:20]:
            payload = client.fetch_track(stub["id"])
            media = payload.get("media") or {}
            media["transcodings"] = [
                item for item in media.get("transcodings") or []
                if item.get("format") == {"protocol": protocol, "mime_type": "audio/mpeg"}
            ]
            if playback.unplayable_reason(payload) is None and not playback.only_protected(media["transcodings"]):
                break
        else:
            pytest.skip(f"none of the first 20 tracks offers {protocol} MP3")
        monkeypatch.setattr(client, "fetch_track", lambda _id: payload)
        stream = playback.resolve_stream(client, stub["id"])
        assert stream.protocol == protocol
        check_audio(client.session, stream)


def test_a_full_dig_produces_store_links():
    crate = soundcloud.collect_tracks(LIVE_URL, limit=50)
    assert len(crate.tracks) == 50

    records = links.categorise_all(crate.tracks)
    counts = links.count_by_category(records)
    assert sum(counts.values()) >= len(crate.tracks)
    assert counts["bandcamp"] > 0, "expected at least one bandcamp link in a vinyl playlist"


def test_a_link_hub_still_gives_up_its_shops():
    """The whole feature rests on these pages staying readable without a browser.

    ampsuite wraps every shop in its own redirect, so this covers both halves:
    reading the anchors, and following the wrappers to where they land.
    """

    from dj_digger.models import Track
    from dj_digger.services import collection as dig

    track = Track(
        title="Know Your Place",
        permalink_url="https://soundcloud.com/sonaxx/know-your-place",
        purchase_url="https://sonaxx.ampsuite.com/releases/links?id=447",
    )

    assert dig.expand_link_hubs([track]) == 1
    assert track.purchase_url is None
    categories = {record.category for record in links.categorise(track)}
    assert {"bandcamp", "beatport"} <= categories
    assert "gate" not in categories and "others" not in categories


def test_public_reposts_import_uses_current_stream_contract():
    url = os.environ.get("DJ_DIGGER_REPOSTS_URL") or "https://soundcloud.com/peregrin_bonheur/reposts"
    with soundcloud.SoundCloudClient() as client:
        crate = client.collect(url, limit=3)
    assert len(crate.tracks) == 3
    assert all(track.id and track.permalink_url for track in crate.tracks)
