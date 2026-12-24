import sqlite3
import threading
from contextlib import closing

import pytest

from dj_digger.models import Cancelled, Track
from dj_digger.services import playlist_csv
from dj_digger.services.playlist_csv import CsvBadRows, PlaylistCsvError, import_playlist_csv
from dj_digger.state import TrackState

SPOTIFY = "0123456789abcdefghijAB"
VIDEO = "Ab_cd-12345"


@pytest.fixture
def db(tmp_path):
    return TrackState(tmp_path / "test.db").db


def write(path, text, encoding="utf-8"):
    path.write_text(text, encoding=encoding, newline="")


def test_exportify_order_quoted_fields_ignored_sensitive_columns_and_stable_keys(db, tmp_path):
    path = tmp_path / "Mix.CSV"
    write(
        path,
        "Album Name,Track Name,Track URI,Artist URI(s),Artist Name(s),Album Artist Name(s),"
        "Track Duration (ms),Track Preview URL,ISRC,Added By\r\n"
        f'"Good, Bad","Say ""Hi""\r\nNow",spotify:track:{SPOTIFY},unused,"A\\, B, C",D,123456,unused,USABC2300001,unused\r\n'
        f"Next,Song,spotify:track:{SPOTIFY},,A,,,,,\r\n",
        encoding="utf-8-sig",
    )
    first = import_playlist_csv(db, path, "spotify")
    second = import_playlist_csv(db, path, "spotify")
    assert first.source != second.source and first.title == second.title == "Mix"
    assert first.preserve_order and first.provider == "spotify"
    one, two = first.active_tracks
    assert one.key == two.key == f"spotify:{SPOTIFY}"
    assert (one.album, one.title, one.artist) == ("Good, Bad", 'Say "Hi"\r\nNow', "A, B, C")
    assert one.duration == 123456 and one.isrc == "USABC2300001"
    assert one.permalink_url == f"https://open.spotify.com/track/{SPOTIFY}"
    assert "unused" not in repr(db.load_crate(first.source))
    assert str(tmp_path) not in repr(first)


def test_refresh_preserves_manual_changes_and_additions(db, tmp_path):
    path = tmp_path / "list.csv"
    write(path, "Title;ID\na;1\nb;2\n")
    first = import_playlist_csv(db, path, "tidal")
    source = first.source
    state = TrackState(tmp_path / "test.db")
    state.set("tidal:1", "got")
    state.set_local_file("tidal:1", tmp_path / "music.mp3")
    assert db.rename_crate(source, "My music")
    db.set_removed_tracks(source, db.crate_generation(source), ["tidal:2"], True)
    addition = Track("SC", "https://soundcloud.com/a/b", id=77)
    assert db.save_local_playlist(source, None, [addition]) == (1, 0)
    path = tmp_path / "different.csv"
    write(path, "Title;ID;Version;Duration;ISRC\na;1;Edit;3:20;us-abc-23-00001\nc;3;;;\nb;2;;;\na;1;;;\n")
    saved = import_playlist_csv(db, path, "tidal", target=source)
    assert saved.source == source and saved.title == "My music"
    assert [t.key for t in saved.active_tracks] == ["tidal:1", "tidal:3", "tidal:1", "77"]
    track = saved.tracks[0]
    assert (track.version, track.duration, track.isrc) == ("Edit", 200000, "USABC2300001")
    assert track.permalink_url == "https://tidal.com/browse/track/1"
    state = TrackState(tmp_path / "test.db")
    assert state.get(track.key) == "got" and state.local_file(track.key) == str(tmp_path / "music.mp3")


@pytest.mark.parametrize("provider,host", [("youtube", "www"), ("youtube_music", "music")])
def test_video_references_artist_and_canonical_domain(provider, host, db, tmp_path):
    path = tmp_path / "video.csv"
    write(path, "Video ID\tVideo Title\tChannel\tVideo URL\tDescription\n"
                    f"{VIDEO}\tSong\tDuo – Topic\thttps://youtu.be/{VIDEO}?si=test\tignored\n"
                    f"\tDJ - Remix\tChannel\thttps://music.youtube.com/watch?list=X&v={VIDEO}\tignored\n")
    first, second = import_playlist_csv(db, path, provider).tracks
    assert first.key == second.key == f"youtube:{VIDEO}"
    assert first.permalink_url == f"https://{host}.youtube.com/watch?v={VIDEO}"
    assert first.artist == "Duo" and (second.artist, second.title) == ("DJ", "Remix")
    assert not first.description and not first.capabilities.download and not first.capabilities.playback


@pytest.mark.parametrize("provider,reference", [
    ("spotify", f"https://open.spotify.com.evil.test/track/{SPOTIFY}"),
    ("spotify", f"https://foo@open.spotify.com/track/{SPOTIFY}"),
    ("spotify", f"https://open.spotify.com/album/{SPOTIFY}"),
    ("spotify", "spotify:local:artist:album:title:123"),
    ("spotify", "spotify:track:short"),
    ("youtube", f"https://youtube.com/watch?v={VIDEO}&v={VIDEO}"),
    ("youtube", f"https://youtu.be/{VIDEO}/more"),
    ("youtube", f"http://youtu.be/{VIDEO}"),
    ("youtube", "https://[::1"),
    ("tidal", "file:///track/123"),
    ("tidal", "https://tidal.com:88/track/12"),
    ("tidal", "https://eviltidal.com/track/12"),
    ("tidal", "001"),
    ("tidal", "١٢٣"),
])
def test_rejects_bad_identity_without_echoing_input(provider, reference, db, tmp_path):
    path = tmp_path / "list.csv"
    write(path, f"Title,URL\nx,{reference}")
    with pytest.raises(PlaylistCsvError) as err:
        import_playlist_csv(db, path, provider)
    assert err.value.args == ("identity", 2)
    assert not db.list_crate_headers()


@pytest.mark.parametrize("data,issue", [
    (b"Title,ID,Track ID\nx,1,1", ("header", 1)),
    (b"Title,Video ID\nx,12345678901", ("header", 1)),
    (b"Title,Artist\nx,DJ", ("header", 1)),
    (b"Title,ID\n", ("empty", 0)),
    (b"Title,ID\na,1\nb,\xff", ("encoding", 3)),
    # A stray quote that runs over the following rows still stops the import: what it swallowed cannot be named.
    (b'Title,ID\na,1\n"oops,2\nb,3\nc,4', ("syntax", 3)),
    (b'Title,ID\na,1\n"oops,2\nb",3,4\nc,5', ("columns", 3)),
    pytest.param(b'Title,ID\na,1\n"oops' + b",2\n" * 2000 + b'",3', ("field", 3), id="swallowed rows"),
    (b'Title,ID,Genres\na,1,House\nb,2,"Best of\nc,3,House\nd,4,Vinyl 12"\ne,5,', ("syntax", 3)),  # in a column nobody reads
    # Not one readable row: the first problem, as the file is probably another service's.
    (b"Title,ID\na,1,2", ("columns", 2)),
    (b"Title,ID,URL\na,1,https://tidal.com/track/2", ("identity", 2)),
    (b"Title,ID,Duration\na,1,4:90", ("duration", 2)),
    (b"Title,ID,ISRC\na,1,invalid", ("isrc", 2)),
    (b"Title,ID\nb\x00,2\n,1", ("field", 2)),
])
def test_bad_files_never_replace_complete_list(data, issue, db, tmp_path):
    path = tmp_path / "list.csv"
    write(path, "Title,ID\na,1\nb,2")
    source = import_playlist_csv(db, path, "tidal").source
    before = db.load_crate(source)
    path.write_bytes(data)
    with pytest.raises(PlaylistCsvError) as err:
        import_playlist_csv(db, path, "tidal", target=source)
    assert err.value.args == issue
    assert db.load_crate(source) == before


BAD_ROWS = (b'Title,ID,ISRC,Duration\n"a\nb",1,,\n"oops"x,2,,\n,3,,\nc\n\nd,x,,\ne,5,bad,\nf,6,,4:90\ng\x00,7,,\nh,8,,\n"end,9')
BAD_LINES = ((4, "syntax"), (5, "title"), (6, "columns"), (8, "identity"), (9, "isrc"), (10, "duration"),
             (11, "field"), (13, "syntax"))


@pytest.mark.parametrize("update", [False, True])
def test_bad_rows_are_named_and_left_out_only_when_told(update, db, tmp_path):
    path = tmp_path / "list.csv"
    write(path, "Title,ID\na,1\nd,4\nh,8")
    target = import_playlist_csv(db, path, "tidal").source if update else None
    before = {h["source"]: db.load_crate(h["source"]) for h in db.list_crate_headers()}
    path.write_bytes(BAD_ROWS)
    found = import_playlist_csv(db, path, "tidal", target=target)
    assert isinstance(found, CsvBadRows) and found.rows == BAD_LINES
    assert {h["source"]: db.load_crate(h["source"]) for h in db.list_crate_headers()} == before, "nothing is saved yet"
    # Another file in the meantime was never agreed to.
    path.write_bytes(BAD_ROWS.replace(b"h,8", b"i,9"))
    with pytest.raises(PlaylistCsvError, match="conflict"):
        import_playlist_csv(db, path, "tidal", target=target, without=found)
    assert {h["source"]: db.load_crate(h["source"]) for h in db.list_crate_headers()} == before
    path.write_bytes(BAD_ROWS)
    record = import_playlist_csv(db, path, "tidal", target=target, without=found)
    assert [t.provider_track_id for t in record.active_tracks] == ["1", "8"]
    assert not update or record.source == target


def test_bad_rows_count_towards_the_track_limit(db, tmp_path, monkeypatch):
    monkeypatch.setattr("dj_digger.services.playlist_csv.MAX_TRACKS", 3)
    path = tmp_path / "list.csv"
    write(path, "Title,ID\na,1\n,2\n,3\nb,4")
    with pytest.raises(PlaylistCsvError) as err:
        import_playlist_csv(db, path, "tidal")
    assert err.value.args == ("count", 5)


def test_limits_cancellation_wrong_target_and_concurrent_edit(db, tmp_path, monkeypatch):
    path = tmp_path / "list.csv"
    write(path, "Title,ID\na,1\nb,2")
    with monkeypatch.context() as limits:
        limits.setattr(playlist_csv, "MAX_BYTES", path.stat().st_size - 1)
        with pytest.raises(PlaylistCsvError, match="size"):
            import_playlist_csv(db, path, "tidal")
        limits.setattr(playlist_csv, "MAX_BYTES", path.stat().st_size)
        limits.setattr(playlist_csv, "MAX_TRACKS", 1)
        with pytest.raises(PlaylistCsvError, match="count"):
            import_playlist_csv(db, path, "tidal")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        import_playlist_csv(db, path, "tidal", cancel=cancel)
    assert not db.list_crate_headers()
    source = import_playlist_csv(db, path, "tidal").source
    with pytest.raises(PlaylistCsvError, match="target"):
        import_playlist_csv(db, path, "spotify", target=source)
    with pytest.raises(PlaylistCsvError, match="target"):
        import_playlist_csv(db, path, "tidal", target="csv:tidal:missing")
    write(path, "Title,ID\nc,3")
    original = db.remember_collection

    def concurrent(*args, **kwargs):
        db.rename_crate(source, "Edited")
        return original(*args, **kwargs)

    monkeypatch.setattr(db, "remember_collection", concurrent)
    with pytest.raises(PlaylistCsvError, match="conflict"):
        import_playlist_csv(db, path, "tidal", target=source)
    assert db.load_crate(source)["title"] == "Edited"
    assert len(db.load_crate(source)["tracks"]) == 2


def test_german_headers_and_spotify_link_without_tracking_parameters(db, tmp_path):
    path = tmp_path / "list.csv"
    write(path, "Track-Name;Track-URI;Künstlername(n);Track-Dauer (ms);Album-Name;URL\n"
                    f"Song;spotify:track:{SPOTIFY};DJ;100;A;https://open.spotify.com/intl-de/track/{SPOTIFY}?si=test")
    track, = import_playlist_csv(db, path, "spotify").tracks
    assert (track.artist, track.duration, track.album) == ("DJ", 100, "A")
    assert track.permalink_url == f"https://open.spotify.com/track/{SPOTIFY}"


def test_scan_owned_conflicting_csv_occurrences_are_one_ambiguous_decision(db, tmp_path):
    from dj_digger.services.library import LibraryService

    path = tmp_path / "playlist.csv"
    write(path, "Title,Artist,ID\nOne,DJ,1\nTwo,DJ,1\nThree,DJ,2\nThree,DJ,2\n")
    tracks = import_playlist_csv(db, path, "tidal").active_tracks
    for name in ("One", "Two", "Three"):
        (tmp_path / f"DJ - {name}.wav").write_bytes(b"fixture")
    service = LibraryService(TrackState(db.path))
    result = service.scan_owned(tracks, tmp_path, threading.Event())
    assert (result.matched, result.ambiguous, result.missing) == (1, 1, 0)
    assert set(result.files) == {"tidal:2"}


@pytest.mark.parametrize("second_id, ambiguous", [(1, 1), (2, 2)])
def test_scan_owned_conflicting_csv_versions_do_not_confirm_a_shared_title(db, tmp_path, second_id, ambiguous):
    from dj_digger.services.library import LibraryService

    path = tmp_path / "playlist.csv"
    write(path, f"Title,Artist,Version,ID\nOrbit,DJ,Radio Edit,1\nOrbit,DJ,Extended Mix,{second_id}\n")
    tracks = import_playlist_csv(db, path, "tidal").active_tracks
    (tmp_path / "DJ - Orbit.wav").write_bytes(b"fixture")
    result = LibraryService(TrackState(db.path)).scan_owned(tracks, tmp_path, threading.Event())
    assert (result.matched, result.ambiguous, result.missing) == (0, ambiguous, 0)
    assert not result.files


def test_recover_only_chosen_csv_skips_after_restart(tmp_path):
    path = tmp_path / "mix.csv"
    write(path, "ID,Title\n1,A\n2,B\n1,C")
    state = TrackState(tmp_path / "db")
    db = state.db
    first, second, empty = [import_playlist_csv(db, path, "tidal") for _ in range(3)]
    db.set_removed_tracks(first.source, db.crate_generation(first.source), ["tidal:1"], True)
    db.save_local_playlist(first.source, None, [Track("SC", "https://soundcloud.com/a/b", id=77)])
    state.set_local_file("tidal:1", "demo.wav")
    state.set("tidal:1", "skip", first.scope)
    state.set("77", "skip", first.scope)
    state.set("tidal:2", "skip", second.scope)
    db.delete_crates([first.source, second.source, empty.source])
    db.close()
    state = TrackState(tmp_path / "db")
    db = state.db
    for ids in ("112", "12", "113"):
        write(path, "ID,Title\n" + "".join(f"{i},A\n" for i in ids))
        independent = import_playlist_csv(db, path, "tidal", offer_recovery=True)
        assert state.get("tidal:1", independent.scope) == "got"
    path = tmp_path / "different.csv"
    write(path, "ID,Title\n1,D\n2,E\n1,F")
    def offer():
        return import_playlist_csv(db, path, "tidal", offer_recovery=True)
    pending = offer()
    assert sorted(pending.options, key=lambda x: -x["count"]) == [
        dict(source=first.source, count=2, matches=2, positions=[1, 3]),
        dict(source=second.source, count=1, matches=1, positions=[2]),
    ]
    assert state.get("tidal:1", pending.finish(db, {"new": True}).scope) == "got"
    independent = import_playlist_csv(db, path, "tidal")
    assert state.get("tidal:1", independent.scope) == "got"
    stale = offer()
    restored = offer().finish(db, {"restore": first.source})
    assert restored.scope == first.scope and restored.title == "different"
    assert len(restored.active_tracks) == 3 and state.get("tidal:1", restored.scope) == "skip"
    assert state.local_file("tidal:1") == "demo.wav"
    assert [o["source"] for o in offer().options] == [second.source]
    with pytest.raises(PlaylistCsvError, match="conflict"):
        stale.finish(db, {"restore": first.source})
    db.delete_crate(first.source)
    with pytest.raises(PlaylistCsvError, match="conflict"):
        stale.finish(db, {"restore": first.source})
    assert len(offer().options) == 2


def test_recovery_rechecks_file_decisions_and_rolls_back(tmp_path, monkeypatch):
    state = TrackState(tmp_path / "db")
    db = state.db
    path = tmp_path / "mix.csv"
    write(path, "ID,Title\n1,A\n2,B")
    source = import_playlist_csv(db, path, "tidal").source
    state.set("tidal:1", "skip", source)
    state.set("tidal:2", "skip", source)
    db.delete_crate(source)
    def offer():
        return import_playlist_csv(db, path, "tidal", offer_recovery=True)
    answer = {"restore": source}
    stale = offer()
    write(path, "ID,Title\n1,X\n2,B")
    for choice in (answer, {"new": True}):
        with pytest.raises(PlaylistCsvError, match="conflict"):
            stale.finish(db, choice)
    stale = offer()
    state.set("tidal:1", "new", source)
    with pytest.raises(PlaylistCsvError, match="conflict"):
        stale.finish(db, answer)
    for choice in ({}, {"new": 1}, {"restore": "csv:tidal:missing"}, {"new": True, **answer}):
        with pytest.raises(PlaylistCsvError, match="conflict"):
            offer().finish(db, choice)
    original = db.save_crate
    def fail(record):
        original(record)
        raise OSError("rollback")
    with monkeypatch.context() as patch:
        patch.setattr(db, "save_crate", fail)
        with pytest.raises(OSError):
            offer().finish(db, answer)
    assert not db.list_crate_headers() and offer().options[0]["count"] == 1
    state.set("tidal:2", "new", source)
    state.set("tidal:1", "skip", source)
    assert offer().source != source


def test_recovery_uses_last_complete_input_in_exact_provider_namespace(tmp_path):
    state = TrackState(tmp_path / "db")
    db = state.db
    path = tmp_path / "mix.csv"
    first = f"ID,Title\n{VIDEO},A\n"
    write(path, first)
    record = import_playlist_csv(db, path, "youtube")
    state.set(record.tracks[0].key, "skip", record.scope)
    write(path, "ID,Title\n" + f"{VIDEO},A\n" * 25)
    updated = import_playlist_csv(db, path, "youtube", target=record.source, offer_recovery=True)
    assert updated.scope == record.scope
    db.delete_crate(record.source)
    assert import_playlist_csv(db, path, "youtube_music", offer_recovery=True).scope != record.scope
    pending = import_playlist_csv(db, path, "youtube", offer_recovery=True)
    assert pending.options == [dict(source=record.scope, count=1, matches=25, positions=list(range(1, 21)))]
    write(path, first)
    assert import_playlist_csv(db, path, "youtube", offer_recovery=True).scope != record.scope


@pytest.mark.parametrize("header", ["Description", "Video Description"])
def test_youtube_csv_store_links_after_reopen(header, db, tmp_path, monkeypatch):
    from dj_digger.crate_models import CrateRecord
    from dj_digger.links import categorise
    from dj_digger.services.store_search import eligible

    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: pytest.fail("unexpected DNS"))
    path = tmp_path / "list.csv"
    write(
        path,
        f"ID,Title,{header},Preview URL\n"
        f'{VIDEO},Song,"private text https://dj.bandcamp.com/track/song?ref=private\n'
        'https://www.beatport.com/track/song/12#private",https://private.bandcamp.com/track/sample\n'
        '01234567890,Other,"https://private@bandcamp.com/track/song https://beatport.com:80/track/b/1 '
        'https://[bad https://beatport.com.evil/track/a/2 https://private.test/ '
        'https://dj.bandcamp.com/preview/private.mp3 https://127.0.0.1/ https://hypeddit.com/private",\n'
    )
    source = import_playlist_csv(db, path, "youtube").source
    db.close()
    reopened = TrackState(tmp_path / "test.db").db
    saved = reopened.load_crate(source)
    assert "private" not in repr(saved)
    linked, missing = CrateRecord.from_json(saved).active_tracks
    assert linked.extra_links == [("https://dj.bandcamp.com/track/song", ""),
                                  ("https://www.beatport.com/track/song/12", "")]
    assert not linked.description and not linked.capabilities.playback and not linked.capabilities.download
    assert [r.category for r in categorise(linked)] == ["bandcamp", "beatport"]
    assert [r.category for r in categorise(missing)] == ["no-link"]
    assert not eligible(reopened, [linked, missing])
    assert {(t.key, s) for t, s in eligible(reopened, [linked, missing], user_supplied=True)} == {
        (missing.key, "bandcamp"), (missing.key, "beatport")
    }


@pytest.mark.parametrize("provider,identifier", [("youtube_music", VIDEO), ("tidal", "123")])
def test_other_csv_providers_ignore_descriptions(provider, identifier, db, tmp_path):
    path = tmp_path / "list.csv"
    write(path, f"ID,Title,Video Description,Description\n{identifier},Song,"
                    f"https://dj.bandcamp.com/track/song,{'x' * 4097}\n")
    track, = import_playlist_csv(db, path, provider).tracks
    assert not track.description and not track.extra_links


def test_youtube_csv_description_limits_and_refresh(db, tmp_path):
    path = tmp_path / "list.csv"
    header = f"ID,Title,Description\n{VIDEO},Song,"
    links = "https://dj.bandcamp.com/album/a http://dj.bandcamp.com/album/a/?ref=x https://dj.bandcamp.com/track/b"
    write(path, header + links + " " + "x" * 5000)
    saved = import_playlist_csv(db, path, "youtube")
    assert saved.tracks[0].extra_links == [
        ("https://dj.bandcamp.com/album/a", ""), ("https://dj.bandcamp.com/track/b", "")
    ]
    write(path, header + links + " " + "x" * 10000)
    assert not import_playlist_csv(db, path, "youtube", target=saved.source).tracks[0].extra_links


def test_undo_after_delete_recovers_only_the_last_csv_membership(tmp_path):
    state = TrackState(tmp_path / "db")
    db = state.db
    path = tmp_path / "list.csv"
    write(path, "ID,Title\n1,A")
    crate = import_playlist_csv(db, path, "tidal")
    state.set("tidal:1", "skip", crate.scope)
    change = state.set("tidal:1", "new", crate.scope)
    newer = "ID,Title\n2,B\n1,A"
    write(path, newer)
    import_playlist_csv(db, path, "tidal", target=crate.source)
    db.delete_crate(crate.source)
    with closing(sqlite3.connect(state.db.path)) as conn:
        assert not conn.execute("SELECT * FROM csv_skip_recovery").fetchall()
    assert state.undo(change)
    db.close()
    state = TrackState(tmp_path / "db")
    write(path, "ID,Title\n1,A")
    assert import_playlist_csv(state.db, path, "tidal", offer_recovery=True).scope != crate.scope
    write(path, newer)
    pending = import_playlist_csv(state.db, path, "tidal", offer_recovery=True)
    restored = pending.finish(state.db, {"restore": crate.source})
    assert state.get("tidal:1", restored.scope) == "skip"
