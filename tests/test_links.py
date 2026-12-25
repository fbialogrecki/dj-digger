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


def test_real_payloads_covering_every_branch(tracks_by_id):
    def found(track_id):
        return [(record.category, record.link_url, record.link_text) for record in links.categorise(tracks_by_id[track_id])]

    [(category, url, _text)] = found(BANDCAMP_PURCHASE)
    assert category == "bandcamp" and url.startswith("https://sinxergy.bandcamp.com/")
    # Artists hang interviews and press pieces off purchase_url too.
    [(category, url, text)] = found(UNKNOWN_PURCHASE)
    assert (category, text) == ("others", "Info & Buy") and "nofu.de" in url
    assert any(category == "bandcamp" and "bandcamp.com" in url for category, url, _text in found(DESCRIPTION_ONLY))
    # A track with no actionable link is visible but not labelled as a download.
    assert found(NO_LINK) == [("no-link", tracks_by_id[NO_LINK].permalink_url, links.NO_STORE_LINK)]


PAGE = "https://soundcloud.com/a/b"
BUY = "https://label.bandcamp.com/album/x"


@pytest.mark.parametrize("fields, expected", [
    # Every description carries the label's linktree and Spotify - that is not a find.
    pytest.param({"description": "https://instagram.com/x https://example.com/x https://open.spotify.com/track/x "
                                 "https://linktr.ee/label https://dawningrecords.link/abc"},
                 [("no-link", PAGE)], id="description noise"),
    pytest.param({"purchase_url": "https://dawningrecords.link/abc"},
                 [("smartlink", "https://dawningrecords.link/abc")], id="purchase smart link"),
    pytest.param({"description": f"out now ({BUY}). Follow https://linktr.ee/y"}, [("bandcamp", BUY)],
                 id="description punctuation"),
    pytest.param({"extra_links": [("https://www.beatport.com/track/x/1", "Buy on Beatport")]},
                 [("beatport", "https://www.beatport.com/track/x/1")], id="scraped link"),
    # purchase_url beats the label's homepage that the description name-drops.
    pytest.param({"purchase_url": BUY, "description": f"more at https://label.bandcamp.com and {BUY}"},
                 [("bandcamp", BUY)], id="best per store"),
    pytest.param({"purchase_url": BUY, "description": "https://www.beatport.com/track/x/1 https://hypeddit.com/x/y"},
                 [("bandcamp", BUY), ("beatport", "https://www.beatport.com/track/x/1"),
                  ("gate", "https://hypeddit.com/x/y")], id="different stores"),
    pytest.param({"downloadable": True, "has_downloads_left": True, "purchase_url": BUY,
                  "download_url": "https://api-v2.soundcloud.com/tracks/1/download"},
                 [("soundcloud", "https://api-v2.soundcloud.com/tracks/1/download"), ("bandcamp", BUY)],
                 id="free download first"),
    pytest.param({"downloadable": True, "has_downloads_left": True}, [("soundcloud", PAGE)], id="download without url"),
    # downloadable stays true after the artist's quota runs out, so it lies alone.
    pytest.param({"downloadable": True, "has_downloads_left": False, "purchase_url": BUY}, [("bandcamp", BUY)],
                 id="used-up download"),
    # A purchase_url is whatever the artist typed into SoundCloud; it is not trusted to be a web address.
    pytest.param({"purchase_url": "javascript:alert`1`"}, [("no-link", PAGE)], id="script url"),
    pytest.param({"purchase_url": "file://bandcamp.com/etc/passwd"}, [("no-link", PAGE)], id="file url on a store host"),
    pytest.param({"purchase_url": r"\\attacker\share\payload"}, [("no-link", PAGE)], id="unc path"),
])
def test_categorise(fields, expected):
    records = links.categorise(Track("T", PAGE, **fields))
    assert [(record.category, record.link_url) for record in records] == expected


def test_present_categories_skips_the_empty_ones(tracks):
    records = links.categorise_all(tracks)
    counts = Counter(record.category for record in records)
    assert links.present_categories(records) == [name for name in links.CATEGORY_NAMES if counts[name]]
    assert links.count_by_category(records) == {name: counts[name] for name in links.CATEGORY_NAMES}


def test_store_for_url():
    expected = {
        "https://foo.bandcamp.com/track/x": "bandcamp",
        "https://www.beatport.com/track/x/1": "beatport",
        "https://btprt.dj/abc": "beatport",
        "https://www.traxsource.com/title/x": "traxsource",
        "https://www.junodownload.com/products/x": "junodownload",
        "https://juno.co.uk/products/x": "junodownload",
        "https://music.apple.com/album/x": "apple",
        "https://boomkat.com/products/x": "shop",
        "https://www.redeyerecords.co.uk/x": "shop",
        "https://someone.gumroad.com/l/x": "shop",
        # Every follow-to-download gate is the same chore, so they share a name.
        "https://hypeddit.com/x/y": "gate",
        "https://hypd.it/abc": "gate",
        "https://wump.io/x": "gate",
        "https://theartistunion.com/tracks/x": "gate",
        "https://gaterush.me/abc": "gate",
        "https://droploud.com/gate/x": "gate",
        "https://distrokid.com/hyperfollow/x": "smartlink",
        "https://mezzanotte.lnk.to/abc": "smartlink",
        "https://ffm.to/abc": "smartlink",
        "https://fanlink.to/abc": None,
        "https://lnk.fuga.com/abc": "smartlink",
        "https://orcd.co/abc": "smartlink",
        # Labels buy their own domain on the .link TLD for exactly this purpose.
        "https://music.lovestyle.link/abc": "smartlink",
        "https://open.spotify.com/track/x": "streaming",
        "https://youtu.be/abc": "streaming",
        "https://example.com/x": None,
        # Matching has to respect domain boundaries, not just contain the name.
        "https://evil-bandcamp.com/x": None,
        "https://bandcamp.com.attacker.net/x": None,
        "https://notbeatport.com/x": None,
        # A category is what makes a link openable, so a store host never earns one for a hostile scheme.
        "javascript:alert`1`": None,
        "data:text/html;base64,PHNjcmlwdD4=": None,
        "file://bandcamp.com/etc/passwd": None,
        r"\\attacker\share\payload": None,
    }
    assert {url: links.store_for_url(url) for url in expected} == expected


def test_parse_tags():
    assert parse_tags('EBM "Hard Techno" Techno') == ["EBM", "Hard Techno", "Techno"]
    assert parse_tags("") == []
    # Artists leave quotes unclosed; shlex raises on this one.
    assert parse_tags('EBM "Hard Techno') == ["EBM", "Hard", "Techno"]
    track = Track.from_api({"title": "t", "permalink_url": "u", "tag_list": 'Techno "Hard Techno"'})
    assert track.tags == ["Techno", "Hard Techno"]


def test_genre_falls_back_to_the_first_tag():
    assert Track(title="t", permalink_url="u", genre="Techno", tags=["Acid"]).genre_label == "Techno"
    assert Track(title="t", permalink_url="u", tags=["Acid", "EBM"]).genre_label == "Acid"
    assert Track(title="t", permalink_url="u").genre_label == ""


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


def test_a_yaml_summary_says_what_happened_rather_than_failing_to_parse(tmp_path):
    """0.5 and earlier could write these; the message has to be better than a
    complaint about a colon on line one."""

    path = tmp_path / "soundcloud_links.yaml"
    path.write_text("bandcamp:\n  - title: Trap\n", encoding="utf-8")

    with pytest.raises(ValueError, match="no longer reads"):
        links.load_summary(path)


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
    # 'others' is opened like anything else, so a file path is not a candidate.
    assert links.hub_links(Track("T", PAGE, purchase_url="file:///etc/passwd")) == []


def test_a_description_names_shops_gates_and_files_without_a_scheme():
    def found(description):
        return [(r.category, r.link_url) for r in links.categorise(Track("T", PAGE, description=description))
                if r.category in links.DESCRIPTION_CATEGORIES | {"others"}]

    assert found("Out now: label.bandcamp.com/album/night-ep, www.beatport.com/release/night/1.") == [
        ("bandcamp", "https://label.bandcamp.com/album/night-ep"), ("beatport", "https://www.beatport.com/release/night/1")]
    assert found("Free DL: hypeddit.com/track/abc") == [("gate", "https://hypeddit.com/track/abc")]
    # Cut short by SoundCloud, a shop's front page, a mail address, another host and a link already whole.
    for text in ("label.bandcamp.com/album/night…st-one", "label.bandcamp.com", "me@bandcamp.com/x",
                 "evil-bandcamp.com/album/x", "bandcamp.com.evil.test/album/x"):
        assert found(text) == [], text
    assert links.urls_in_text("https://a.example/?u=label.bandcamp.com/album/x") == [
        "https://a.example/?u=label.bandcamp.com/album/x"]
    file = "https://www.dropbox.com/scl/fi/abc/track.wav?rlkey=1&dl=0"
    assert found(f"Free: {file}") == [("others", file)]
    assert found("Stems: https://www.dropbox.com/scl/fo/abc/x?dl=0") == []


def test_a_short_link_in_a_description_is_opened_only_without_another_way():
    text = "https://bit.ly/abc https://label.lnk.to/x https://linktr.ee/label https://example.com/x"
    assert links.described_hubs(Track("T", PAGE, description=text)) == ["https://bit.ly/abc", "https://label.lnk.to/x"]
    for other in (dict(purchase_url="https://label.bandcamp.com/track/a"), dict(extra_links=[(BUY, "Buy")]),
                  dict(downloadable=True, has_downloads_left=True), dict(description=f"{text} {BUY}")):
        assert links.described_hubs(Track("T", PAGE, **{"description": text, **other})) == []


def test_from_api_keeps_what_the_release_says_about_itself():
    payload = {"title": "t", "permalink_url": "u"}
    track = Track.from_api(dict(payload, publisher_metadata={
        "isrc": " GBWZD1204404 ", "album_title": None, "release_title": "Thrown", "artist": "Kiasmos"}))
    assert (track.isrc, track.album, track.release_artist) == ("GBWZD1204404", "Thrown", "Kiasmos")
    # Read and found empty is not the same as never read.
    assert Track.from_api(dict(payload, publisher_metadata=None)).release_artist == ""
    assert Track("t", "u").release_artist is None


DEAD = "https://www.toneden.io/some-artist/post/a-track?ref=sc"
BUY = "https://artist.bandcamp.com/track/a"


@pytest.mark.parametrize("fields", [
    dict(purchase_url=DEAD, purchase_title="Free download"),
    dict(purchase_url="http://toneden.io/some-artist"),
    dict(purchase_url="https://fanlink.to/abc"),
    dict(purchase_url="https://label.fanlink.tv/abc"),
    dict(extra_links=[("https://streamlink.to/abc", "Buy")]),
    dict(extra_links=[(DEAD, "Free download")]),
    dict(description=f"FREE DL: {DEAD}."),
])
def test_a_track_with_only_a_toneden_link_is_a_track_without_links(fields):
    from dj_digger.services.downloads import acquisition_download_link, find_gate_url

    def shown(**fields):
        track = Track(title="A", permalink_url="https://soundcloud.com/a/b", id=1, **fields)
        records = links.categorise(track)
        assert links.hub_links(track) == [] and find_gate_url(records) is None
        assert acquisition_download_link(track, records) is None
        return [(record.category, record.link_url, record.link_text) for record in records]

    assert shown(**fields) == shown()


def test_a_toneden_link_leaves_the_tracks_other_link():
    track = Track(title="A", permalink_url="https://soundcloud.com/a/b", purchase_url=DEAD, extra_links=[(BUY, "Buy")])

    assert [(record.category, record.link_url) for record in links.categorise(track)] == [("bandcamp", BUY)]
    assert links.categorise(Track(title="A", permalink_url="https://soundcloud.com/a/b",
                                  purchase_url="https://toneden.io.example/a"))[0].category == "others"


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_an_old_summary_with_toneden_links_opens_without_them(tmp_path, fmt):
    one, two = (Track(title=str(i), permalink_url=f"https://soundcloud.com/a/{i}", id=i) for i in (1, 2))
    path = links.export_records([links.LinkRecord("gate", one, DEAD, "Free"), links.LinkRecord("gate", two, DEAD, "Free"),
                                 links.LinkRecord("bandcamp", two, BUY, "Buy")], fmt, tmp_path / f"old.{fmt}")

    records = links.load_summary(path)

    assert sorted((r.track.id, r.category, r.link_url) for r in records) == [
        (1, "no-link", one.permalink_url), (2, "bandcamp", BUY)]


def test_is_hypeddit_url_needs_a_web_scheme_and_an_exact_host():
    expected = {
        "https://www.hypd.it/t/abc": True,
        "http://HYPEDDIT.com/x": True,
        "https://hypeddit.com.attacker.example/track/abc": False,
        "ftp://hypeddit.com/track/abc": False,
        "hypeddit.com/track/abc": False,
    }
    assert {url: links.is_hypeddit_url(url) for url in expected} == expected


@pytest.mark.parametrize("delimiter, extended", [(",", True), (";", False), ("\t", False)])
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


def test_csv_quotes_formula_prefixes_and_restores_literal_text(tmp_path):
    texts = ["=1+1", "+X", "-X", "@X", "\tX", "\rX", "\nX", "  =X", "＝X", "＋X", "＠X", "－X", "'=X", "'X"]
    records = links.categorise_all(
        Track(text, "https://soundcloud.com/a/t", artist=text, key_signature=text, label_name=text,
              purchase_url="https://bandcamp.com/t", purchase_title=text) for text in texts)
    path = links.export_records(records, "csv", tmp_path / "links.csv")
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for name in ("artist", "title", "key", "label", "link_text"):
        assert [row[name] for row in rows] == ["'" + text for text in texts]
    assert [record.as_dict() for record in links.load_summary(path)] == [record.as_dict() for record in records]


def test_provider_csv_and_legacy_url_identity(tmp_path):
    tracks = [Track("T", url, provider=provider, provider_track_id=identifier) for provider, identifier, url in (
        ("spotify", "a" * 22, "https://open.spotify.com/track/" + "a" * 22),
        ("tidal", "123", "https://tidal.com/browse/track/123"),
        ("youtube", "-1234567890", "https://www.youtube.com/watch?v=-1234567890"),
        ("youtube_music", "12345678901", "https://music.youtube.com/watch?v=12345678901"),
    )]
    tracks.append(tracks[0])  # a repeated row stays repeated
    path = links.export_records(links.categorise_all(tracks), "csv", tmp_path / "links.csv")
    assert [record.track.key for record in links.load_summary(path)] == [track.key for track in tracks]
    path.write_text("category,artist,title,track_url,shop_link\n"
                    + "".join(f"no-link,A,T,{track.permalink_url},\n" for track in tracks), encoding="utf-8")
    assert [record.track.key for record in links.load_summary(path)] == [track.key for track in tracks]


LINK = "https://soundcloud.com/a/t"
TIDAL = "https://tidal.com/browse/track/123"


@pytest.mark.parametrize("fields", [
    pytest.param({"shop_link": "https://user:pass@bad.example"}, id="credentials"),
    pytest.param({"shop_link": "https://:80/"}, id="no host"),
    pytest.param({"shop_link": "https://a.example:99999/"}, id="bad port"),
    pytest.param({"shop_link": "https://a.example/\x00"}, id="control character"),
    pytest.param({"shop_link": "https://a.example/" + "x" * 4097}, id="cell too long"),
    pytest.param({"track_url": "file:///bad", "shop_link": "https://example.org"}, id="file url"),
    pytest.param({"bpm": "NaN"}, id="bpm text"),
    pytest.param({"bpm": "1e400"}, id="bpm overflow"),
    pytest.param({"release_year": "202X"}, id="year text"),
    pytest.param({"release_year": "0000"}, id="year range"),
    pytest.param({"track_id": str(2**63)}, id="track id range"),
    pytest.param({"track_url": TIDAL, "provider": "tidal", "provider_track_id": "124"}, id="other provider id"),
    pytest.param({"track_url": TIDAL, "provider": "soundcloud"}, id="remote url as soundcloud"),
    pytest.param({"track_url": TIDAL, "provider": "tidal", "provider_track_id": "123", "track_id": "1"}, id="two ids"),
    pytest.param({"track_url": TIDAL, "provider": "local", "provider_track_id": "123"}, id="local provider"),
    pytest.param({"track_url": "https://www.youtube.com/watch?v=12345678901", "provider": "youtube",
                  "provider_track_id": "api:12345678901"}, id="youtube api row"),
])
def test_invalid_csv_record(tmp_path, fields):
    path = tmp_path / "bad.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=links._CSV_FIELDS)
        writer.writeheader()
        writer.writerow({"category": "no-link", "track_url": LINK, "provider": "soundcloud", **fields})
    with pytest.raises(ValueError, match="CSV record"):
        links.load_summary(path)


@pytest.mark.parametrize("data, reason", [
    ("title,track_url,artist\nT,https://soundcloud.com/a/t,A", "header"),
    ("category,artist,title,track_url,shop_link\nx,A,T,https://example.org", "record"),
    ("category,artist,title,track_url,shop_link\nx,A,T,https://example.org,,extra", "record"),
    ('category,artist,title,track_url,shop_link\nx,A,"unterminated,https://example.org,', "record"),
], ids=["header", "short row", "long row", "open quote"])
def test_malformed_csv_summary(tmp_path, data, reason):
    path = tmp_path / "bad.csv"
    path.write_text(data, encoding="utf-8")
    with pytest.raises(ValueError, match=f"CSV {reason}"):
        links.load_summary(path)


def test_legacy_json_without_identity_or_shop(tmp_path):
    path = tmp_path / "old.json"
    url = "https://soundcloud.com/a/t"
    path.write_text(json.dumps({"other": [{"track_url": url, "title": "Title"}]}), encoding="utf-8")
    record, = links.load_summary(path)
    assert record.track.key == record.link_url == url
    assert record.category == "others" and record.track.provider == "soundcloud"


def test_csv_summary_bounds(tmp_path, monkeypatch):
    from dj_digger.services import playlist_csv

    path = tmp_path / "summary.csv"
    header = "category,artist,title,track_url,shop_link\n"
    row = "no-link,A,T,https://soundcloud.com/a/t,\n"
    path.write_text(header + row * 2, encoding="utf-8")
    monkeypatch.setattr(links, "MAX_TRACKS", 1)
    with pytest.raises(ValueError, match="CSV"):
        links.load_summary(path)
    path.write_text(header + row, encoding="utf-8")
    monkeypatch.setattr(playlist_csv, "MAX_BYTES", path.stat().st_size)
    assert len(links.load_summary(path)) == 1
    with path.open("a", encoding="utf-8") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="size"):
        links.load_summary(path)


@pytest.mark.parametrize("fields, reason", [
    ({"track_url": None}, "track_url"),
    ({"track_url": "file:///etc/passwd"}, "track_url"),
    ({"track_url": "https://example.org/\udfff"}, "track_url"),
    ({"shop_link": "file:///etc/passwd"}, "shop_link"),
    ({"shop_link": "https://example.org/\ud800"}, "text"),
    ({"title": "\ud800"}, "text"),
    ({"bpm": 10**400}, "text"), ({"bpm": float("nan")}, "text"), ({"bpm": True}, "text"), ({"bpm": 0}, "text"),
    ({"release_year": 10_000}, "text"), ({"release_year": True}, "text"),
    ({"track_id": 2**63}, "identity"), ({"track_id": True}, "identity"),
    ({"provider_track_id": "1"}, "identity"),
    ({"track_url": "https://example.org/1", "provider": "spotify", "provider_track_id": "1"}, None),
    ({"provider": []}, "identity"),
], ids=lambda value: None if isinstance(value, str) else ascii(value)[:40])
def test_invalid_json_record(tmp_path, fields, reason):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"no-link": [{"track_url": LINK, **fields}]}), encoding="utf-8")
    with pytest.raises(ValueError, match=reason):
        links.load_summary(path)


def test_unreadable_summary_files(tmp_path):
    path = tmp_path / "bad.json"
    for text, reason in (("[]", "mapping"), ("[" * 10_000 + "]" * 10_000, "Invalid JSON|mapping")):  # Python 3.14 parses it
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=reason):
            links.load_summary(path)
    for suffix in ("json", "csv"):
        path = tmp_path / f"folder.{suffix}"
        path.mkdir()
        with pytest.raises(ValueError):
            links.load_summary(path)


def test_legacy_json_nullable_metadata_and_unicode(tmp_path):
    path = tmp_path / "old.json"
    item = {"track_url": "https://soundcloud.com/a/t", "title": "🎵", "artist": None,
            "track_id": None, "release_year": None, "bpm": None, "shop_link": None}
    path.write_text(json.dumps({"no-link": [item]}), encoding="utf-8")
    track = links.load_summary(path)[0].track
    assert (track.title, track.bpm, track.release_year, track.id) == ("🎵", None, None, None)


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_summary_preserves_finite_provider_bpm_above_editor_limit(tmp_path, fmt):
    track = Track("Song", "https://soundcloud.com/a/t", bpm=1200, id=2**63 - 1)
    path = links.export_records(links.categorise(track), fmt, tmp_path / f"summary.{fmt}")
    loaded = links.load_summary(path)[0].track
    assert (loaded.bpm, loaded.id) == (1200, track.id)


@pytest.mark.parametrize("limit", ["cell", "rows", "bytes"])
def test_summary_csv_limits_preserve_previous_export(tmp_path, monkeypatch, limit):
    from dj_digger.services import playlist_csv

    rows, size = 20, 64 * 1024
    if limit == "rows":
        monkeypatch.setattr(links, "MAX_TRACKS", rows)
    elif limit == "bytes":
        for module in (links, playlist_csv):
            monkeypatch.setattr(module, "MAX_BYTES", size)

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
        exact = records("Mix") * rows
        excess = exact + records("Extra")
    elif limit == "bytes":
        # Include quoting, escaped apostrophes, CRLF and multi-byte text in the byte budget.
        base = records("'雪\"") * 256
        links.export_records(base, "csv", path)
        padding, extra = divmod(size - path.stat().st_size, len(base))
        title = "'雪\"" + "x" * padding
        exact = records(title) * (len(base) - extra) + records(title + "x") * extra
        excess = records(title + "x") + exact[1:]

    links.export_records(exact, "csv", path)
    previous = path.read_bytes()
    if limit == "bytes":
        assert len(previous) == size
    assert path.stat().st_mode == mode
    with pytest.raises(ValueError, match="^summary_csv_limit$"):
        links.export_records(excess, "csv", path)
    assert list(output.iterdir()) == [path]
    assert path.read_bytes() == previous and path.stat().st_mode == mode
    restored = links.load_summary(path)
    assert len(restored) == len(exact) and restored[0].track.title == exact[0].track.title
    large = links.export_records(excess, "json", tmp_path / "large.json")
    assert len(links.load_summary(large)) == len(excess)
