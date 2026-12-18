import csv
import json
from collections import Counter

import pytest

from dj_digger import links
from dj_digger.models import Track, parse_tags

BANDCAMP_PURCHASE = 1011828484
UNKNOWN_PURCHASE = 846243631
DESCRIPTION_ONLY = 914785309
NO_LINK = 1187243407


def categories_for(track: Track) -> list:
    return [record.category for record in links.categorise(track)]


def test_purchase_url_on_a_known_store_wins(tracks_by_id):
    records = links.categorise(tracks_by_id[BANDCAMP_PURCHASE])
    assert [record.category for record in records] == ["bandcamp"]
    assert records[0].link_url.startswith("https://sinxergy.bandcamp.com/")


def test_purchase_url_on_an_unknown_domain_lands_in_others(tracks_by_id):
    """Artists hang interviews and press pieces off purchase_url too."""

    records = links.categorise(tracks_by_id[UNKNOWN_PURCHASE])
    assert [record.category for record in records] == ["others"]
    assert "nofu.de" in records[0].link_url
    assert records[0].link_text == "Info & Buy"


def test_store_link_is_found_in_the_description(tracks_by_id):
    records = links.categorise(tracks_by_id[DESCRIPTION_ONLY])
    assert "bandcamp" in [record.category for record in records]
    assert any("bandcamp.com" in record.link_url for record in records)


def test_track_without_any_link_still_produces_a_row(tracks_by_id):
    """A track with no actionable link is visible but not labelled as a download."""

    records = links.categorise(tracks_by_id[NO_LINK])
    assert len(records) == 1
    assert records[0].category == "no-link"
    assert records[0].link_text == links.NO_STORE_LINK
    assert records[0].link_url == records[0].track.permalink_url


def test_unknown_domains_in_the_description_are_ignored():
    """Only purchase_url earns an others row - descriptions are full of noise."""

    track = Track(
        title="Noise",
        permalink_url="https://soundcloud.com/a/b",
        description="follow me https://instagram.com/someone and https://example.com/x",
    )
    records = links.categorise(track)
    assert [record.category for record in records] == ["no-link"]
    assert records[0].link_text == links.NO_STORE_LINK


@pytest.mark.parametrize(
    "url",
    [
        "https://open.spotify.com/track/x",
        "https://youtube.com/watch?v=x",
        "https://linktr.ee/label",
        "https://dawningrecords.link/abc",
    ],
)
def test_streaming_and_smart_links_in_a_description_are_dropped(url):
    """Every description carries the label's linktree and Spotify - that is not a find."""

    track = Track(
        title="Promo boilerplate",
        permalink_url="https://soundcloud.com/a/b",
        description=f"follow us, stream here {url}",
    )
    assert [record.category for record in links.categorise(track)] == ["no-link"]


def test_the_same_links_do_count_when_they_are_the_purchase_field():
    track = Track(
        title="Explicit",
        permalink_url="https://soundcloud.com/a/b",
        purchase_url="https://dawningrecords.link/abc",
    )
    assert [record.category for record in links.categorise(track)] == ["smartlink"]


def test_a_buyable_link_is_still_harvested_from_a_description():
    track = Track(
        title="Buried treasure",
        permalink_url="https://soundcloud.com/a/b",
        description="grab it at https://label.bandcamp.com/album/x and follow https://linktr.ee/y",
    )
    assert [record.category for record in links.categorise(track)] == ["bandcamp"]


def test_present_categories_skips_the_empty_ones(tracks):
    records = links.categorise_all(tracks)
    counts = Counter(record.category for record in records)
    assert links.present_categories(records) == [name for name in links.CATEGORY_NAMES if counts[name]]
    assert links.count_by_category(records) == {name: counts[name] for name in links.CATEGORY_NAMES}


def test_trailing_punctuation_is_stripped_from_description_links():
    track = Track(
        title="Punctuated",
        permalink_url="https://soundcloud.com/a/b",
        description="out now (https://label.bandcamp.com/album/thing).",
    )
    records = links.categorise(track)
    assert records[0].link_url == "https://label.bandcamp.com/album/thing"


def test_extra_links_from_page_scraping_are_categorised():
    track = Track(
        title="Scraped",
        permalink_url="https://soundcloud.com/a/b",
        extra_links=[("https://www.beatport.com/track/x/1", "Buy on Beatport")],
    )
    assert categories_for(track) == ["beatport"]


def test_duplicate_urls_are_collapsed():
    url = "https://label.bandcamp.com/track/x"
    track = Track(
        title="Dupe",
        permalink_url="https://soundcloud.com/a/b",
        purchase_url=url,
        description=f"buy it here {url}",
    )
    assert len(links.categorise(track)) == 1


def test_only_the_best_link_per_store_survives():
    """purchase_url beats the label's homepage that the description name-drops."""

    track = Track(
        title="Two bandcamp links",
        permalink_url="https://soundcloud.com/a/b",
        purchase_url="https://label.bandcamp.com/album/the-actual-record",
        description="more of our stuff at https://label.bandcamp.com",
    )
    records = links.categorise(track)
    assert len(records) == 1
    assert records[0].link_url.endswith("/album/the-actual-record")


def test_different_stores_all_survive():
    track = Track(
        title="Everywhere",
        permalink_url="https://soundcloud.com/a/b",
        purchase_url="https://label.bandcamp.com/album/x",
        description="also on https://www.beatport.com/track/x/1 and https://hypeddit.com/x/y",
    )
    assert sorted(record.category for record in links.categorise(track)) == [
        "bandcamp",
        "beatport",
        "gate",
    ]


def test_a_free_download_on_soundcloud_beats_the_shops():
    track = Track(
        title="Handed out",
        permalink_url="https://soundcloud.com/a/b",
        downloadable=True,
        has_downloads_left=True,
        download_url="https://api-v2.soundcloud.com/tracks/1/download",
        purchase_url="https://label.bandcamp.com/album/x",
    )
    records = links.categorise(track)
    assert [record.category for record in records] == ["soundcloud", "bandcamp"]
    assert records[0].link_text == links.FREE_DOWNLOAD
    assert records[0].link_url == track.download_url


def test_download_flags_without_a_url_are_presented_as_soundcloud_download():
    track = Track(
        title="No direct endpoint",
        permalink_url="https://soundcloud.com/a/b",
        downloadable=True,
        has_downloads_left=True,
    )
    assert categories_for(track) == ["soundcloud"]


def test_a_used_up_free_download_is_not_offered():
    """downloadable stays true after the artist's quota runs out, so it lies alone."""

    track = Track(
        title="All gone",
        permalink_url="https://soundcloud.com/a/b",
        downloadable=True,
        has_downloads_left=False,
        purchase_url="https://label.bandcamp.com/album/x",
    )
    assert categories_for(track) == ["bandcamp"]


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://foo.bandcamp.com/track/x", "bandcamp"),
        ("https://www.beatport.com/track/x/1", "beatport"),
        ("https://pro.beatport.com/track/x/1", "beatport"),
        ("https://btprt.dj/abc", "beatport"),
        ("https://www.traxsource.com/title/x", "traxsource"),
        ("https://www.junodownload.com/products/x", "junodownload"),
        ("https://juno.co.uk/products/x", "junodownload"),
        ("https://itunes.apple.com/album/x", "apple"),
        ("https://music.apple.com/album/x", "apple"),
        ("https://boomkat.com/products/x", "shop"),
        ("https://www.redeyerecords.co.uk/x", "shop"),
        ("https://someone.gumroad.com/l/x", "shop"),
        # Every follow-to-download gate is the same chore, so they share a name.
        ("https://hypeddit.com/x/y", "gate"),
        ("https://hypd.it/abc", "gate"),
        ("https://wump.io/x", "gate"),
        ("https://theartistunion.com/tracks/x", "gate"),
        ("https://gaterush.me/abc", "gate"),
        ("https://droploud.com/gate/x", "gate"),
        ("https://distrokid.com/hyperfollow/x", "smartlink"),
        ("https://lnk.to/abc", "smartlink"),
        ("https://mezzanotte.lnk.to/abc", "smartlink"),
        ("https://ffm.to/abc", "smartlink"),
        ("https://fanlink.to/abc", "smartlink"),
        ("https://orcd.co/abc", "smartlink"),
        ("https://open.spotify.com/track/x", "streaming"),
        ("https://youtu.be/abc", "streaming"),
        ("https://example.com/x", None),
    ],
)
def test_store_for_url(url, expected):
    assert links.store_for_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        # Labels buy their own domain on the .link TLD for exactly this purpose.
        "https://dawningrecords.link/abc",
        "https://music.lovestyle.link/abc",
    ],
)
def test_the_link_tld_is_treated_as_a_smart_link(url):
    assert links.store_for_url(url) == "smartlink"


@pytest.mark.parametrize(
    "url",
    [
        "https://evil-bandcamp.com/x",
        "https://bandcamp.com.attacker.net/x",
        "https://notbeatport.com/x",
    ],
)
def test_lookalike_domains_do_not_match_a_store(url):
    """Matching has to respect domain boundaries, not just contain the name."""

    assert links.store_for_url(url) is None


@pytest.mark.parametrize(
    "raw,expected",
    [
        ('EBM "Hard Techno" Techno', ["EBM", "Hard Techno", "Techno"]),
        ("premiere techno house", ["premiere", "techno", "house"]),
        ("", []),
        # Artists leave quotes unclosed; shlex raises on this one.
        ('EBM "Hard Techno', ["EBM", "Hard", "Techno"]),
    ],
)
def test_parse_tags(raw, expected):
    assert parse_tags(raw) == expected


def test_genre_falls_back_to_the_first_tag():
    assert Track(title="t", permalink_url="u", genre="Techno", tags=["Acid"]).genre_label == "Techno"
    assert Track(title="t", permalink_url="u", tags=["Acid", "EBM"]).genre_label == "Acid"
    assert Track(title="t", permalink_url="u").genre_label == ""


def test_tags_come_off_the_api_payload():
    track = Track.from_api(
        {"title": "t", "permalink_url": "u", "tag_list": 'Techno "Hard Techno"'}
    )
    assert track.tags == ["Techno", "Hard Techno"]


def test_export_json_roundtrips(tmp_path, tracks):
    records = links.categorise_all(tracks)
    path = links.export_records(records, "json", tmp_path / "out.json")
    assert path is not None

    written = json.loads(path.read_text(encoding="utf-8"))
    assert list(written) == links.CATEGORY_NAMES
    entries = [item for items in written.values() for item in items]
    assert len(entries) == len(records)
    assert all({"title", "track_url", "shop_link"} <= item.keys() for item in entries)
    track_url = next(track.permalink_url for track in tracks if track.bpm)
    entry = next(item for item in entries if item["track_url"] == track_url)
    metadata = (128.0, "F#m", 2024, "Fixture Records")
    assert (entry["bpm"], entry["key"], entry["release_year"], entry["label"]) == metadata

    reloaded = links.load_summary(path)
    assert len(reloaded) == len(records)
    track = next(r.track for r in reloaded if r.track.permalink_url == track_url)
    assert (track.bpm, track.key_signature, track.release_year, track.label_name) == metadata
    assert {record.link_url for record in reloaded} == {
        record.link_url for record in records
    }


def test_export_csv_is_flat_and_preserves_links_and_identity(tmp_path, tracks):
    records = links.categorise_all(tracks)
    path = links.export_records(records, "csv", tmp_path / "out.csv")
    with path.open(encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
    assert len(rows) == len(records)
    assert rows[0]["category"] in links.CATEGORY_NAMES
    assert reader.fieldnames[:5] == ["category", "artist", "title", "track_url", "shop_link"]
    assert reader.fieldnames[5:9] == ["bpm", "key", "release_year", "label"]
    assert [r.as_dict() for r in links.load_summary(path)] == [r.as_dict() for r in records]


def test_export_none_writes_nothing(tmp_path, tracks):
    assert links.export_records(links.categorise_all(tracks), "none", tmp_path / "x") is None
    assert not (tmp_path / "x").exists()


def test_load_summary_rejects_entries_without_a_track_url(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"bandcamp": [{"title": "no url"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="track_url"):
        links.load_summary(path)


def test_load_summary_rejects_a_non_mapping(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        links.load_summary(path)


# A purchase_url is whatever the artist typed into SoundCloud, and a summary
# file is whatever was on disk. Neither is trusted to be a web address.

HOSTILE_URLS = [
    "javascript:alert`1`",
    "data:text/html;base64,PHNjcmlwdD4=",
    "file:///etc/passwd",
    # The domain tables match on the host alone, so a known store name in front
    # of a hostile scheme used to earn a real category - and a category is what
    # makes a link openable.
    "file://bandcamp.com/etc/passwd",
    r"\\attacker\share\payload",
]


@pytest.mark.parametrize("url", HOSTILE_URLS)
def test_a_hostile_scheme_never_earns_a_store_category(url):
    assert links.store_for_url(url) is None


@pytest.mark.parametrize("url", HOSTILE_URLS)
def test_a_hostile_purchase_url_never_becomes_an_openable_link(url):
    track = Track(
        title="Trap",
        permalink_url="https://soundcloud.com/artist/track",
        purchase_url=url,
        purchase_title="Buy",
    )
    records = links.categorise(track)

    assert [record.link_url for record in records] == [
        "https://soundcloud.com/artist/track"
    ]
    assert [record.category for record in records] == ["no-link"]


@pytest.mark.parametrize("field", ["track_url", "shop_link"])
def test_load_summary_rejects_a_link_that_is_not_http(tmp_path, field):
    item = {
        "title": "Trap",
        "track_url": "https://soundcloud.com/artist/track",
        "shop_link": "https://bandcamp.com/album/x",
        "link_text": "Buy",
    }
    item[field] = "file:///etc/passwd"
    path = tmp_path / "summary.json"
    path.write_text(json.dumps({"bandcamp": [item]}), encoding="utf-8")

    with pytest.raises(ValueError, match=field):
        links.load_summary(path)


def test_a_yaml_summary_says_what_happened_rather_than_failing_to_parse(tmp_path):
    """0.5 and earlier could write these; the message has to be better than a
    complaint about a colon on line one."""

    path = tmp_path / "soundcloud_links.yaml"
    path.write_text("bandcamp:\n  - title: Trap\n", encoding="utf-8")

    with pytest.raises(ValueError, match="no longer reads"):
        links.load_summary(path)


def test_yaml_is_not_offered_as_an_export_format():
    assert links.EXPORT_FORMATS == ["json", "csv", "none"]


def test_hub_links_are_the_purchase_links_worth_opening():
    """A gate, a smart link and an unknown host: any of the three may be a shop list."""

    track = Track(
        title="T",
        permalink_url="https://soundcloud.com/a/t",
        purchase_url="https://sonaxx.ampsuite.com/releases/links?id=447",
        extra_links=[
            ("https://hypeddit.com/track/abc", "Free download"),
            ("https://ffm.to/abc", "Listen"),
            ("https://label.bandcamp.com/track/a", "Buy"),
        ],
        description="Label linktree: https://linktr.ee/label",
    )

    assert links.hub_links(track) == [
        "https://sonaxx.ampsuite.com/releases/links?id=447",
        "https://hypeddit.com/track/abc",
        "https://ffm.to/abc",
    ]


def test_a_hub_link_has_to_be_a_web_address():
    """'others' is opened like anything else, so a file path is not a candidate."""

    track = Track(title="T", permalink_url="https://soundcloud.com/a/t", purchase_url="file:///etc/passwd")
    assert links.hub_links(track) == []


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://hypeddit.com/track/abc", True),
        ("https://www.hypd.it/t/abc", True),
        ("http://HYPEDDIT.com/x", True),
        ("https://hypeddit.com.attacker.example/track/abc", False),
        ("ftp://hypeddit.com/track/abc", False),
        ("hypeddit.com/track/abc", False),
    ],
)
def test_is_hypeddit_url_needs_a_web_scheme_and_an_exact_host(url, expected):
    assert links.is_hypeddit_url(url) is expected


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
@pytest.mark.parametrize("extended", [False, True])
def test_legacy_flat_summary(tmp_path, delimiter, extended):
    path = tmp_path / "old.CSV"
    url = "https://soundcloud.com/a/t"
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=delimiter)
        writer.writerow(["category", "artist", "title", "track_url", "shop_link"] +
                        (["bpm", "key", "release_year", "label"] if extended else []))
        writer.writerow(["old", "'Artist", 'A, "title";\nnext', url, ""] +
                        (["124.5", "F#m", "2024", "Label"] if extended else []))
    record, = links.load_summary(path)
    assert record.category == "others" and record.link_url == record.track.key == url
    assert record.track.artist == "'Artist" and record.track.title == 'A, "title";\nnext'
    assert record.track.bpm == (124.5 if extended else None)
    assert record.track.release_year == (2024 if extended else None)


@pytest.mark.parametrize("text", ["=1+1", "+X", "-X", "@X", "\tX", "\rX", "\nX", "  =X", "＝X", "'=X", "'X"])
def test_csv_quotes_formula_prefixes_and_restores_literal_text(tmp_path, text):
    track = Track(text, "https://soundcloud.com/a/t", artist=text, key_signature=text,
                  label_name=text, purchase_url="https://bandcamp.com/t", purchase_title=text)
    path = links.export_records(links.categorise(track), "csv", tmp_path / "links.csv")
    with path.open(newline="") as stream:
        row = next(csv.DictReader(stream))
    for name in ("artist", "title", "key", "label", "link_text"):
        assert row[name] == "'" + text
    assert links.load_summary(path)[0].as_dict() == links.categorise(track)[0].as_dict()


@pytest.mark.parametrize("provider,identifier,url", [
    ("spotify", "a" * 22, "https://open.spotify.com/track/" + "a" * 22),
    ("tidal", "123", "https://tidal.com/browse/track/123"),
    ("youtube", "-1234567890", "https://www.youtube.com/watch?v=-1234567890"),
    ("youtube_music", "12345678901", "https://music.youtube.com/watch?v=12345678901"),
])
def test_provider_csv_and_legacy_url_identity(tmp_path, provider, identifier, url):
    track = Track("T", url, provider=provider, provider_track_id=identifier)
    path = links.export_records(links.categorise_all([track, track]), "csv", tmp_path / "links.csv")
    assert [record.track.key for record in links.load_summary(path)] == [track.key, track.key]
    path.write_text(f"category,artist,title,track_url,shop_link\nno-link,A,T,{url},\n")
    assert links.load_summary(path)[0].track.key == track.key


@pytest.mark.parametrize("data", [
    "title,track_url,artist\nT,https://soundcloud.com/a/t,A",
    "category,artist,title,track_url,track_url\nx,A,T,https://example.org,https://example.org",
    "category,artist,title,track_url,shop_link\nx,A,T,https://example.org",
    "category,artist,title,track_url,shop_link\nx,A,T,https://example.org,,extra",
    'category,artist,title,track_url,shop_link\nx,A,"unterminated,https://example.org,',
    "category,artist,title,track_url,shop_link\nx,A,T,https://example.org,https://user:pass@bad.example",
    "category,artist,title,track_url,shop_link\nx,A,T,https://example.org,https://:80/",
    "category,artist,title,track_url,shop_link\nx,A,T,file:///bad,https://example.org",
    "category,artist,title,track_url,shop_link\nx,A,T,https://example.org,https://a.example:99999/",
    "category,artist,title,track_url,shop_link\nx,A,T,https://example.org,https://a.example/\x00",
    "category,artist,title,track_url,shop_link\nx,A,T,https://example.org,https://a.example/" + "x" * 4097,
    "category,artist,title,track_url,shop_link,bpm,key,release_year,label\nx,A,T,https://example.org,,NaN,,,",
    "category,artist,title,track_url,shop_link,bpm,key,release_year,label\nx,A,T,https://example.org,,,,202X,",
])
def test_invalid_csv_summary(tmp_path, data):
    path = tmp_path / "bad.csv"
    path.write_text(data)
    with pytest.raises(ValueError, match="CSV"):
        links.load_summary(path)


@pytest.mark.parametrize("identity", [
    ",tidal,124", ",spotify,123", ",soundcloud,123", ",soundcloud,", "1,tidal,123",
    ",tidal,", ",local,123", ",youtube,api:12345678901",
])
def test_conflicting_csv_identity(tmp_path, identity):
    path = tmp_path / "bad.csv"
    path.write_text("category,artist,title,track_url,shop_link,bpm,key,release_year,label,"
                    "track_id,provider,provider_track_id,link_text\n"
                    f"no-link,A,T,https://tidal.com/browse/track/123,,,,,,{identity},\n")
    with pytest.raises(ValueError, match="CSV"):
        links.load_summary(path)


def test_legacy_json_without_identity_or_shop(tmp_path):
    path = tmp_path / "old.json"
    url = "https://soundcloud.com/a/t"
    path.write_text(json.dumps({"other": [{"track_url": url, "title": "Title"}]}))
    record, = links.load_summary(path)
    assert record.track.key == record.link_url == url
    assert record.category == "others" and record.track.provider == "soundcloud"


@pytest.mark.parametrize("url,provider,identifier", [
    ("https://example.org/1", "spotify", "1"),
    ("https://tidal.com/browse/track/1", "tidal", "2"),
    ("https://open.spotify.com/track/" + "a" * 22, "soundcloud", ""),
    ("https://www.youtube.com/watch?v=12345678901", "youtube", "api:12345678901"),
    ("https://www.youtube.com/watch?v=12345678901", [], "12345678901"),
])
def test_bad_json_identity(tmp_path, url, provider, identifier):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"no-link": [{"track_url": url, "provider": provider,
                                             "provider_track_id": identifier}]}))
    with pytest.raises(ValueError):
        links.load_summary(path)


def test_csv_summary_bounds(tmp_path, monkeypatch):
    from dj_digger.services import playlist_csv

    path = tmp_path / "summary.csv"
    header = "category,artist,title,track_url,shop_link\n"
    row = "no-link,A,T,https://soundcloud.com/a/t,\n"
    path.write_text(header + row * 2)
    monkeypatch.setattr(links, "MAX_TRACKS", 1)
    with pytest.raises(ValueError, match="CSV"):
        links.load_summary(path)
    path.write_text(header + row)
    monkeypatch.setattr(playlist_csv, "MAX_BYTES", path.stat().st_size)
    assert len(links.load_summary(path)) == 1
    with path.open("a") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="size"):
        links.load_summary(path)


@pytest.mark.parametrize("fields", [
    {"bpm": 10**400}, {"bpm": float("nan")}, {"bpm": float("inf")},
    {"bpm": True}, {"bpm": "120"}, {"bpm": 0}, {"bpm": -1},
    {"release_year": 10**400}, {"release_year": True}, {"release_year": 2024.5},
    {"release_year": "2024"}, {"track_id": 10**400}, {"track_id": 2**63}, {"track_id": True},
    {"title": "\ud800"}, {"track_url": "https://example.org/\udfff"},
    {"shop_link": "https://example.org/\ud800"},
])
def test_invalid_json_metadata(tmp_path, fields):
    path = tmp_path / "bad.json"
    item = {"track_url": "https://soundcloud.com/a/t", **fields}
    path.write_text(json.dumps({"no-link": [item]}))
    with pytest.raises(ValueError):
        links.load_summary(path)


@pytest.mark.parametrize("field,value", [
    ("bpm", "1e400"), ("release_year", "0000"), ("track_id", str(2**63)),
])
def test_invalid_csv_metadata(tmp_path, field, value):
    path = tmp_path / "bad.csv"
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=links._CSV_FIELDS)
        writer.writeheader()
        writer.writerow({"category": "no-link", "track_url": "https://soundcloud.com/a/t",
                         "provider": "soundcloud", field: value})
    with pytest.raises(ValueError, match="CSV"):
        links.load_summary(path)


def test_summary_rejects_excessive_json_nesting(tmp_path):
    path = tmp_path / "bad.json"
    depth = 10_000
    path.write_text("[" * depth + "]" * depth)
    with pytest.raises(ValueError):
        links.load_summary(path)


@pytest.mark.parametrize("suffix", ["json", "csv"])
def test_summary_requires_regular_file(tmp_path, suffix):
    path = tmp_path / f"bad.{suffix}"
    path.mkdir()
    with pytest.raises(ValueError):
        links.load_summary(path)


def test_legacy_json_nullable_metadata_and_unicode(tmp_path):
    path = tmp_path / "old.json"
    item = {"track_url": "https://soundcloud.com/a/t", "title": "🎵", "artist": None,
            "track_id": None, "release_year": None, "bpm": None, "shop_link": None}
    path.write_text(json.dumps({"no-link": [item]}))
    track = links.load_summary(path)[0].track
    assert (track.title, track.bpm, track.release_year, track.id) == ("🎵", None, None, None)


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_summary_preserves_finite_provider_bpm_above_editor_limit(tmp_path, fmt):
    track = Track("Song", "https://soundcloud.com/a/t", bpm=1200, id=2**63 - 1)
    path = links.export_records(links.categorise(track), fmt, tmp_path / f"summary.{fmt}")
    loaded = links.load_summary(path)[0].track
    assert (loaded.bpm, loaded.id) == (1200, track.id)


@pytest.mark.parametrize("limit", ["cell", "rows", "bytes"])
def test_summary_csv_limits_preserve_previous_export(tmp_path, limit):
    def records(title):
        return links.categorise(Track(title, "https://soundcloud.com/a/t"))

    output = tmp_path / "output"
    output.mkdir()
    path = output / "summary.csv"
    path.touch(mode=0o600)
    mode = path.stat().st_mode
    exact = records("=" + "ż" * 4095)
    excess = records("=" + "ż" * 4096)
    if limit == "rows":
        exact = records("Mix") * 20_000
        excess = exact + records("Extra")
    elif limit == "bytes":
        # Include quoting, escaped apostrophes, CRLF and multi-byte text in the byte budget.
        base = records("'雪\"") * 4096
        links.export_records(base, "csv", path)
        padding, extra = divmod(8 * 1024**2 - path.stat().st_size, len(base))
        title = "'雪\"" + "x" * padding
        exact = records(title) * (len(base) - extra) + records(title + "x") * extra
        excess = records(title + "x") + exact[1:]

    links.export_records(exact, "csv", path)
    previous = path.read_bytes()
    if limit == "bytes":
        assert len(previous) == 8 * 1024**2
    assert path.stat().st_mode == mode
    with pytest.raises(ValueError, match="^summary_csv_limit$"):
        links.export_records(excess, "csv", path)
    assert list(output.iterdir()) == [path]
    assert path.read_bytes() == previous and path.stat().st_mode == mode
    restored = links.load_summary(path)
    assert len(restored) == len(exact) and restored[0].track.title == exact[0].track.title
    large = links.export_records(excess, "json", tmp_path / "large.json")
    assert len(links.load_summary(large)) == len(excess)
