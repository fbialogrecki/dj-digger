import csv
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from dj_digger.cart_models import ProductUnavailable, StoreProduct, UnsafeMatch
from dj_digger.models import Track
from dj_digger.store_match import (
    Candidate,
    clean_title,
    match_release_product,
    match_search,
    split_version,
)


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
    assert counts == {"certain": 33, "choose": 42, "none": 33}


def test_duplicates_conflicting_versions_and_preference():
    track = Track("Orbit", "", artist="Supra", duration=300000)
    a, b = [Candidate("beatport", f"https://www.beatport.com/track/orbit/{i}", "Orbit",
                      "Supra", version, 300000) for i, version in enumerate(["Original Mix", "Extended Mix"], 1)]
    assert match_search(track, [a, b]) == ("choose", (b, a))
    # The title does not say which version it is, so the preferred one next to it leaves the choice to a person.
    assert match_search(track, [b, a], "original") == ("certain", (a,))
    assert match_search(track, [a]) == ("certain", (a,))
    track.version = "Original"
    assert match_search(track, [a, b]) == ("certain", (a,))
    assert match_search(track, [a, replace(a, url=f"{a.url}9")]) == ("certain", (a,))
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
    track = Track("Orbit [Free DL]", "", artist="Mira & Alba", version="Original Mix [Out Now]", duration=300000)
    item = Candidate("beatport", "https://www.beatport.com/track/orbit/1", "Orbit", "Mira, Alba", "Original", 300000)
    assert match_search(track, [item])[0] == "certain"
    track.title = "Orbit (R+X Remix)"
    track.version = ""
    item = Candidate("beatport", item.url, "Orbit [R.X Remix]", item.artist)
    assert match_search(track, [item])[0] == "choose"


def test_structured_artist_and_title_prefix_must_agree_even_with_matching_isrc():
    item = Candidate("beatport", "https://www.beatport.com/track/orbit/1", "Orbit", "Supra",
                     "Original Mix", 300000, "GBABC1234567")
    for dash, artist in (("-", "Another DJ"), ("–", "Supra & Guest"), ("—", "S.u.p.r.a.")):
        track = Track(f"Supra {dash} Orbit (Original Mix)", "", artist=artist, isrc=item.isrc, duration=300000,
                      provider="spotify", provider_track_id="0123456789abcdefghijAB")
        assert match_search(track, [item]) == ("choose", (item,))
    track.artist = ""
    assert match_search(track, [item])[0] == "certain"
    uploader = Track(track.title, "", artist="Another DJ", duration=300000)
    assert match_search(uploader, [item])[0] == "certain"


def test_structured_artist_preserves_a_dash_in_the_title_and_equivalent_credits():
    item = Candidate("beatport", "https://www.beatport.com/track/orbit/1", "Earth - Orbit",
                     "Mira, Supra", "Original Mix", 300000)
    track = Track("Earth - Orbit (Original Mix)", "", artist="Mira & Supra", duration=300000,
                  provider="tidal", provider_track_id="123")
    assert match_search(track, [item])[0] == "certain"
    track.title = "PREMIERE: Mira, Supra – Earth - Orbit (Original Mix) [Free DL]"
    assert match_search(track, [item])[0] == "certain"


@pytest.mark.parametrize(("title", "uploader", "expected"), [
    ("Supra - Orbit (Kira Remix) [TWR11]", "Night Label", "Supra - Orbit (Kira Remix)"),
    ("Premiere: Supra - Orbit [NLVA007 | Premiere]", "Blog", "Supra - Orbit"),
    ("BLOG Premiere | Supra - Orbit (Original Mix)(Preview)(Night Records)", "Blog", "Supra - Orbit (Original Mix)"),
    ("𝐏𝐑𝐄𝐌𝐈𝐄𝐑𝐄 | Supra - Orbit [Night Label]", "Night Label", "Supra - Orbit"),
    ("✞ FREE DOWNLOAD ✞ Supra - Orbit *FREE DL*", "Night Label", "Supra - Orbit"),
    ("NL042 - Supra - Orbit // NL042 // OUT NOW!", "Night Label", "Supra - Orbit"),
    ("B2: Supra - Orbit (Kira RMX)FREE DL", "Night Label", "Supra - Orbit (Kira Remix)"),
    ('NL042 - Supra "Orbit" (Original Mix)', "Night Label", "Supra - Orbit (Original Mix)"),
    # A name, a version or a part is never noise.
    ("Supra - Orbit (Part 2)", "Supra", "Supra - Orbit (Part 2)"),
    ("Supra - Orbit [Vol. 10] (2019)", "Supra", "Supra - Orbit [Vol. 10] (2019)"),
    ("Supra - Orbit [Free DL - Kira Flip]", "Supra", "Supra - Orbit [Free DL - Kira Flip]"),
    ("Supra - Orbit (Safe Mix) [Hard]", "Supra", "Supra - Orbit (Safe Mix) [Hard]"),
    ("Supra - XR21", "Supra", "Supra - XR21"),
    ("Supra - Free", "Supra", "Supra - Free"),
    ("Supra - Broken Records", "Night Label", "Supra - Broken Records"),
    ("[Free DL]", "Supra", "[Free DL]"),
])
def test_one_clean_up_drops_noise_and_keeps_the_version(title, uploader, expected):
    assert clean_title(title, uploader) == expected
    assert clean_title(expected, uploader) == expected


def found(title, artist, version="", length=300000):
    return Candidate("bandcamp", "https://supra.bandcamp.com/track/orbit", title, artist, version, length)


@pytest.mark.parametrize(("title", "uploader", "item"), [
    ("Supra - Orbit (Kira Remix) [TWR11]", "Night Label", found("Orbit (Kira Remix)", "Supra")),
    ("Supra & Kira - Orbit (Original Mix)", "Supra", found("Orbit (Original Mix)", "Kira, Supra")),
    ("Supra x Kira - Orbit (Original Mix)", "Supra", found("Orbit", "Supra, Kira", "Original Mix")),
    ("Supra - Orbit ft. Mona (Original Mix)", "Supra", found("Orbit (Original Mix)", "Supra feat. Mona")),
    ("Premiere: Supra - Orbit (Kira Remix)", "Blog", found("Supra - Orbit (Kira Remix) [NL042]", "Night Label")),
    ("Orbit (Kira Remix)", "Kira", found("Orbit (Kira Remix)", "Supra")),
    ("Orbit (Original Mix) - Supra", "Supra", found("Orbit (Original Mix)", "Supra")),
])
def test_the_same_recording_is_certain_however_it_is_credited(title, uploader, item):
    track = Track(title, "", artist=uploader, duration=302000)
    assert match_search(track, [item]) == ("certain", (item,))
    # Without its length, or with another one, the same product is only a suggestion.
    for length in (0, 360000):
        other = replace(item, duration=length)
        assert match_search(track, [other]) == ("choose", (other,))


@pytest.mark.parametrize(("title", "item", "status"), [
    ("Supra - Orbit (Kira Bootleg)", found("Orbit", "Supra"), "none"),
    ("Supra - Orbit (Kira Bootleg)", found("Orbit (Original Mix)", "Supra"), "none"),
    ("Supra - Orbit [Kira Flip]", found("Orbit", "Supra"), "none"),
    ("Supra - Orbit (Kira Rework)", found("Orbit (Kira Remix)", "Supra"), "none"),
    ("Supra - Orbit (Kira Remix)", found("Orbit (Mona Remix)", "Supra"), "none"),
    ("Supra - Orbit (Kira Remix)", found("Orbit (Kira Extended Remix)", "Supra"), "none"),
    ("Supra - Orbit", found("Orbit (Kira Remix)", "Supra"), "none"),
    ("Supra - Orbit (Original Mix)", found("Orbit (Original Mix)", "Mona"), "none"),
    ("Supra - Orbit", found("Orbit (Club Mix)", "Supra"), "choose"),
    ("Supra - Orbit", found("Orbit", "Supra", length=296000), "choose"),
    ("Supra - Orbit (Original Mix)", found("Orbit", "Supra", length=296000), "choose"),
    ("Supra - Orbit (Part 1) (Original Mix)", found("Orbit (Part 2) (Original Mix)", "Supra"), "choose"),
    ("Supra - Orbit (Original Mix) [Unknown Words]", found("Orbit (Original Mix)", "Supra"), "choose"),
])
def test_another_version_is_never_certain(title, item, status):
    track = Track(title, "", artist="Night Label", duration=300000)
    assert match_search(track, [item])[0] == status


def shop(address, credit="Supra", title="Orbit", **fields):
    return Candidate("bandcamp", f"https://{address}.bandcamp.com/track/orbit", title, credit, duration=301000, **fields)


@pytest.mark.parametrize(("item", "status"), [
    (shop("supra"), "certain"), (shop("supra-official"), "certain"), (shop("supra303"), "certain"),
    (shop("nightlabel"), "certain"), (shop("nightrecordslabel"), "certain"),
    (shop("blog"), "certain"), (shop("sprx", seller="Supra"), "certain"), (shop("sprx", seller="Night Label"), "certain"),
    # Whoever sells it typed the credit, so it proves nothing by itself.
    (shop("sprx"), "choose"), (shop("supraedits"), "choose"), (shop("nightlife"), "choose"),
    (shop("sprx", seller="Best Of Techno"), "choose"),
    # The title names Supra, so the same title by somebody else can be another track.
    (shop("nightlabel", "Mona"), "choose"), (shop("supra", "Mona"), "none"),
])
def test_a_bandcamp_page_is_proven_by_its_address_or_name_never_by_the_credit(item, status):
    track = Track("Supra - Orbit", "", artist="Blog", label_name="Night Label", duration=300000)
    assert match_search(track, [item])[0] == status


def test_an_upload_or_a_release_can_name_the_artist_the_store_credits():
    upload = Track("Orbit", "", artist="Night Label", duration=300000)
    assert match_search(upload, [shop("nightlabel", "Mona")])[0] == "certain"
    row = Candidate("beatport", "https://www.beatport.com/track/orbit/1", "Orbit", "Mona, Kira", "Original Mix", 300000)
    assert match_search(upload, [row])[0] != "certain"
    assert match_search(replace(upload, release_artist="Kira & Mona"), [row])[0] == "certain"


def test_two_sellers_are_for_a_person_and_one_that_lists_the_track_twice_is_not():
    track = Track("Supra - Orbit", "", artist="Night Label", duration=300000)
    ours, theirs = shop("supra"), shop("nightlabel")
    assert match_search(track, [ours, theirs]) == ("choose", (ours, theirs))
    assert match_search(track, [ours, replace(ours, url=f"{ours.url}-2")]) == ("certain", (ours,))


def test_the_same_isrc_and_length_are_enough_and_another_isrc_says_nothing():
    code, other = "GBABC1234567", "USA1B2300060"
    track = Track("Orbit", "", artist="Supra", duration=300000, isrc=code)
    item = Candidate("beatport", "https://www.beatport.com/track/orbit/1", "Orbit", "Supra", "Original Mix", 301000, other)
    assert match_search(track, [item])[0] == "certain"
    renamed = replace(item, title="Orbit 2.0", artist="S.P.R.", isrc=code)
    assert match_search(track, [renamed])[0] == "certain"
    assert match_search(track, [replace(renamed, duration=0)])[0] == "choose"
    assert match_search(track, [replace(renamed, version="Kira Remix")])[0] == "none"


def test_brackets_name_the_version_before_a_dash_does():
    assert split_version("Culture - Orbit (Kira Bootleg)") == ("Culture - Orbit", "kira bootleg")
    assert split_version("Orbit - Kira Remix") == ("Orbit", "kira remix")
    assert split_version("Orbit - Kira Remix (Part 1)") == ("Orbit", "kira remix (part 1)")


def test_a_playlist_file_without_lengths_still_needs_the_length_of_the_product():
    track = Track("Orbit (Original Mix)", "", artist="Supra", provider="tidal", provider_track_id="1")
    assert match_search(track, [found("Orbit (Original Mix)", "Supra")])[0] == "certain"
    assert match_search(track, [found("Orbit (Original Mix)", "Supra", length=0)])[0] == "choose"


def test_a_linked_release_proves_a_track_whose_upload_words_the_credit_differently():
    def product(title, artist, length=300000):
        return StoreProduct("bandcamp", "https://night.bandcamp.com/track/a", "1", title, artist,
                            release_member=True, duration=length)

    def match(title, item, linked=True):
        return match_release_product(Track(title, "", artist="Night Label", duration=300000), [item], linked=linked)

    catalogue = product("Orbit (Kira Remix)", "Supra")
    assert match("Supra - Orbit (Kira Remix) [TWR11]", catalogue) == catalogue
    shared = product("Orbit (Kira Remix)", "Supra, Kira")
    assert match("Supra - Orbit (Kira Remix)", shared) == shared
    unnamed = product("Orbit (Original Mix)", "Supra")
    assert match("Orbit (Original Mix)", unnamed) == unnamed
    for title, item, linked in (
        ("Orbit (Original Mix)", product("Orbit (Original Mix)", "Supra", 360000), True),
        ("Orbit (Original Mix)", product("Orbit (Original Mix)", "Supra", None), True),
        ("Orbit (Original Mix)", unnamed, False),
        ("Supra - Orbit (Kira Remix)", shared, False),
        ("Mona - Orbit (Kira Remix)", shared, True),
        ("Supra - Orbit (Kira Bootleg)", catalogue, True),
    ):
        with pytest.raises(UnsafeMatch):
            match(title, item, linked)


@pytest.mark.parametrize("bracket, original", [
    ("Kira Re-Work", False), ("Kira Mash-Up", False), ("Kira Re-Fix", False), ("Kira Remode", False), ("Live", False),
    ("TWR11", True), ("Free DL", True), ("Premiere", True), ("Night Records", True), ("Hardtekk", True),
])
@pytest.mark.parametrize("linked", [True, False])
def test_a_square_bracket_that_may_name_a_version_never_buys_the_original(bracket, original, linked):
    def product(title):
        return StoreProduct("bandcamp", "https://night.bandcamp.com/track/a", "1", title, "Supra", release_member=True)

    track = Track(f"Supra - Orbit [{bracket}]", "", artist="Night Label", duration=300000)
    if original:
        assert match_release_product(track, [product("Orbit")], linked=linked).title == "Orbit"
        return
    with pytest.raises((UnsafeMatch, ProductUnavailable)):
        match_release_product(track, [product("Orbit")], linked=linked)
    # Nor is the original upload that version.
    with pytest.raises((UnsafeMatch, ProductUnavailable)):
        match_release_product(replace(track, title="Supra - Orbit"), [product(f"Orbit [{bracket}]")], linked=linked)


@pytest.mark.parametrize("mix, bought", [
    ("", True), ("Original Mix", True), ("Extended Mix", True), ("Kira Remix", False), ("Dub Mix", False), ("Kira", False),
])
@pytest.mark.parametrize("linked", [True, False])
def test_a_bare_title_never_buys_a_remix_only_the_mix_field_names(mix, bought, linked):
    item = StoreProduct("beatport", "https://www.beatport.com/track/orbit/1", "1", "Orbit", "Supra", mix=mix,
                        release_member=True)
    track = Track("Orbit", "", artist="Supra")
    if bought:
        assert match_release_product(track, [item], linked=linked) == item
        return
    with pytest.raises(UnsafeMatch):
        match_release_product(track, [item], linked=linked)


def test_a_product_found_by_searching_needs_the_length_of_the_track():
    def match(length, linked):
        return match_release_product(Track("Supra - Orbit", "", artist="Night Label", duration=120000), [
            StoreProduct("bandcamp", "https://supra.bandcamp.com/track/orbit", "1", "Orbit", "Supra", duration=length)],
            linked=linked)

    assert match(420000, True) and match(121000, False) and match(None, False)
    with pytest.raises(ProductUnavailable):
        match(420000, False)
