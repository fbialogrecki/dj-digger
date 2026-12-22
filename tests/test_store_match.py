import csv
from collections import Counter
from pathlib import Path

from dj_digger.models import Track
from dj_digger.store_match import Candidate, match_search


def test_labelled_search_corpus():
    counts = Counter()
    with (Path(__file__).parent / "fixtures/store_match.csv").open(encoding="utf-8", newline="") as stream:
        for i, row in enumerate(csv.DictReader(stream)):
            item = Candidate("beatport", f"https://www.beatport.com/track/test/{i + 1}",
                             row["product"], row["credit"], row["mix"],
                             int(row["length"]), row["product_isrc"])
            track = Track(row["title"], "", artist=row["artist"], duration=int(row["duration"]),
                          isrc=row["isrc"])
            status, choices = match_search(track, [item])
            assert status == row["expected"], row
            assert choices == (() if status == "none" else (item,))
            counts[status] += 1
    assert counts == {"certain": 36, "choose": 42, "none": 30}


def test_duplicates_conflicting_versions_and_preference():
    track = Track("Orbit", "", artist="Supra")
    a, b = [Candidate("beatport", f"https://www.beatport.com/track/orbit/{i}", "Orbit",
                      "Supra", version) for i, version in enumerate(["Original Mix", "Extended Mix"], 1)]
    assert match_search(track, [a, b]) == ("choose", (b, a))
    assert match_search(track, [b, a], "original") == ("choose", (a, b))
    track.version = "Original"
    assert match_search(track, [a, b]) == ("certain", (a,))
    assert match_search(track, [a, a])[0] == "choose"
    track.title = "Orbit (Club Edit)"
    assert match_search(track, [a])[0] != "certain"


def test_promo_cannot_hide_a_version_or_supply_an_unknown_one():
    track = Track("Orbit [Free Download - Rilo Remix] (Original Mix)", "", artist="Supra")
    item = Candidate("beatport", "https://www.beatport.com/track/orbit/1", "Orbit", "Supra", "Original Mix")
    assert match_search(track, [item])[0] != "certain"
    track.title = "Orbit"
    track.version = "Unknown"
    assert match_search(track, [Candidate("beatport", item.url, "Orbit", "Supra", "Unknown")])[0] == "choose"


def test_ambiguous_credit_and_version_are_suggestions_only():
    for artist, other, version, mix in (
        ("Mira", "Mira", "TBD", "TBD"),
        ("Mira", "Mira", "null", "Null"),
        ("Mira", "Mira", "R+X Remix", "R.X Remix"),
        ("Mira + Alba", "Mira / Alba", "Dub", "Dub"),
    ):
        track = Track("Orbit", "", artist=artist, version=version)
        item = Candidate("beatport", "https://www.beatport.com/track/orbit/1", "Orbit", other, mix)
        assert match_search(track, [item])[0] == "choose"


def test_pure_promotional_tag_and_artist_list_separators_are_still_compatible():
    track = Track("Orbit [Free DL]", "", artist="Mira & Alba", version="Original Mix [Out Now]")
    item = Candidate("beatport", "https://www.beatport.com/track/orbit/1", "Orbit", "Mira, Alba", "Original")
    assert match_search(track, [item])[0] == "certain"
    track.title = "Orbit (R+X Remix)"
    track.version = ""
    item = Candidate("beatport", item.url, "Orbit [R.X Remix]", item.artist)
    assert match_search(track, [item])[0] == "choose"


def test_structured_artist_and_title_prefix_must_agree_even_with_matching_isrc():
    item = Candidate("beatport", "https://www.beatport.com/track/orbit/1", "Orbit", "Supra",
                     "Original Mix", isrc="GBABC1234567")
    for dash, artist in (("-", "Another DJ"), ("–", "Supra & Guest"), ("—", "S.u.p.r.a.")):
        track = Track(f"Supra {dash} Orbit (Original Mix)", "", artist=artist, isrc=item.isrc,
                      provider="spotify", provider_track_id="0123456789abcdefghijAB")
        assert match_search(track, [item]) == ("choose", (item,))
    track.artist = ""
    assert match_search(track, [item])[0] == "certain"
    uploader = Track(track.title, "", artist="Another DJ")
    assert match_search(uploader, [item])[0] == "certain"


def test_structured_artist_preserves_a_dash_in_the_title_and_equivalent_credits():
    item = Candidate("beatport", "https://www.beatport.com/track/orbit/1", "Earth - Orbit",
                     "Mira, Supra", "Original Mix")
    track = Track("Earth - Orbit (Original Mix)", "", artist="Mira & Supra",
                  provider="tidal", provider_track_id="123")
    assert match_search(track, [item])[0] == "certain"
    track.title = "PREMIERE: Mira, Supra – Earth - Orbit (Original Mix) [Free DL]"
    assert match_search(track, [item])[0] == "certain"
