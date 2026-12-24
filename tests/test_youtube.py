import threading

import pytest

from dj_digger import links
from dj_digger.models import Cancelled
from dj_digger.services import youtube, youtube_auth
from dj_digger.services.youtube import YouTubeError, YouTubeSession, playlist_reference
from dj_digger.state import TrackState

URL = "https://www.youtube.com/playlist?list=PLabc-01"
MUSIC = "https://music.youtube.com/watch?v=Ignored&list=PLabc-01"
VIDEO = "Ab_cd-12345"
SHORT = f"https://youtu.be/{VIDEO}?list=PLabc-01"
PRIVATE = "Ab_cd-12346"
MISSING = "Ab_cd-12347"


class API:
    def __init__(self):
        self.ids = [VIDEO, PRIVATE, VIDEO, MISSING]
        self.calls = []
        self.failure = None
        self.upload_status = "processed"

    def __call__(self, route, params, token=None):
        self.calls.append((route, params))
        if self.failure:
            raise YouTubeError(self.failure)
        if route == "revoke":
            assert params == {"token": "fake"}
            return {}
        assert token == "fake"
        count = len(self.ids)
        if route == "playlists":
            return {"items": [{"id": "PLabc-01", "snippet": {"title": "Secret Mix"},
                               "status": {"privacyStatus": "unlisted"}, "contentDetails": {"itemCount": count}}]}
        if route == "playlistItems":
            start = int(params.get("pageToken", 0))
            data = {"items": [{"id": f"entry-{i}", "snippet": {"position": i},
                               "contentDetails": {"videoId": key}}
                              for i, key in enumerate(self.ids[start:start + 50], start)],
                    "pageInfo": {"totalResults": count}}
            if start + 50 < count:
                data["nextPageToken"] = str(start + 50)
            return data
        assert route == "videos"
        items = [{"id": key, "snippet": {
            "title": "Artist - Secret Song", "channelTitle": "Artist – Topic",
            "description": ("https://bandcamp.com/a https://user@beatport.com/a https://127.0.0.1/ "
                            "https://beatport.com.evil/a https://[oops https://beatport.com:bad/a"),
        }, "contentDetails": {"duration": "PT1H2M3S"},
            "status": {"privacyStatus": "private" if key == PRIVATE else "public", "uploadStatus": self.upload_status}}
            for key in reversed(params["id"].split(",")) if key != MISSING]
        return {"items": items, "pageInfo": {"totalResults": len(items)}}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    api = API()
    db = TrackState(tmp_path / "test.db").db
    monkeypatch.setattr(youtube_auth, "authorize", lambda *a, **k: ("fake", 3600))
    monkeypatch.setattr(youtube_auth, "request", api)
    session = YouTubeSession()
    session.authorize(None)
    yield session, db, api
    api.failure = None
    session.logout()


@pytest.mark.parametrize("url", [
    "csv:youtube_music:123", URL.replace("https:", "http:"), URL.replace("www.", "evil@www."),
    URL.replace(".com", ".com.attacker"), URL.replace(".com", ".com:443"), URL + "&list=x",
    URL + "%2f", URL + "%00", URL.replace("/playlist", "/embed"), "https://[bad", None,
    URL.removeprefix("https://"), SHORT.replace("https:", "http:"), SHORT.replace("youtu.be", "evil@youtu.be"),
    SHORT.replace("youtu.be", "youtu.be:443"), SHORT.replace("youtu.be", "youtu.be.attacker"), SHORT.partition("?")[0],
    SHORT + "&list=x", SHORT.replace(VIDEO, ""), SHORT.replace(VIDEO, VIDEO + "/x"), SHORT.replace(VIDEO, "playlist"),
])
def test_url_boundary(url):
    with pytest.raises(YouTubeError, match="invalid"):
        playlist_reference(url)


def test_a_share_link_names_the_same_playlist():
    assert playlist_reference(SHORT + "&si=abc") == playlist_reference(URL)


def test_order_batches_dedupe_and_domain_switch(setup):
    session, db, api = setup
    api.ids = [f"{i:011}" for i in range(51)] + ["00000000000"]
    progress = []
    record, omitted = session.import_playlist(db, URL, progress=lambda done, total: progress.append((done, total)))
    assert not omitted and progress == [(0, None), (0, None), (51, 52), (52, 52)]
    assert [t.permalink_url.split("=")[1] for t in record.active_tracks] == api.ids
    assert [len(p["id"].split(",")) for name, p in api.calls if name == "videos"] == [50, 1]
    assert record.capabilities.refresh and not record.capabilities.sync
    with pytest.raises(YouTubeError, match="exists"):
        session.import_playlist(db, MUSIC)
    assert db.rename_crate(URL, "Mine")
    db.set_removed_tracks(URL, db.crate_generation(URL), [record.tracks[0].key], True)
    api.calls.clear()
    updated, _ = session.import_playlist(db, MUSIC, target=URL)
    assert updated.title == "Mine" and updated.scope == record.scope and len(updated.active_tracks) == 50
    assert updated.provider == "youtube_music" and updated.tracks[0].key == record.tracks[0].key
    assert not updated.tracks[0].extra_links
    assert updated.tracks[0].permalink_url.startswith("https://music.youtube.com/")
    assert session.refresh(db, URL)[0].provider == "youtube_music"
    assert all("description" not in p["fields"] for _, p in api.calls)


def test_empty_playlist_progress(setup):
    session, db, api = setup
    api.ids = []
    events = []
    record, omitted = session.import_playlist(db, URL, progress=lambda *args: events.append(args))
    assert not record.tracks and not omitted
    assert events == [(0, 0)]
    assert [route for route, _ in api.calls] == ["playlists", "playlistItems"]


def test_music_progress_waits_for_each_metadata_batch(setup):
    session, db, api = setup
    api.ids = [f"{i:011}" for i in range(5000)]
    events = []

    def report(done, total):
        events.append((len(api.calls), done, total))

    record, omitted = session.import_playlist(db, MUSIC, progress=report)
    assert len(record.tracks) == 5000 and not omitted
    assert [route for route, _ in api.calls] == ["playlists"] + ["playlistItems"] * 100 + ["videos"] * 100
    assert all("description" not in p["fields"] for _, p in api.calls)
    assert [(call, done) for call, done, total in events if done == total] == [(201, 5000)]
    assert events[:100] == [(call, 0, None) for call in range(2, 102)]
    assert events[100:] == [(101 + i, 50 * i, 5000) for i in range(1, 101)]


@pytest.mark.parametrize("failure", ["cancel", "quota"])
def test_interrupted_metadata_keeps_saved_playlist(setup, failure):
    session, db, api = setup
    original, _ = session.import_playlist(db, URL)
    previous = db.load_crate(URL)
    api.calls.clear()
    api.ids = [MISSING, PRIVATE] + [f"{i:011}" for i in range(99)] + [MISSING]
    cancel = threading.Event()
    events = []

    def report(done, total):
        events.append((done, total))
        if done == 101:
            if failure == "cancel":
                cancel.set()
            else:
                api.failure = failure

    with pytest.raises(Cancelled if failure == "cancel" else YouTubeError) as error:
        session.refresh(db, URL, progress=report, cancel=cancel)
    if failure == "quota":
        assert error.value.code == failure
    assert events == [(0, None)] * 3 + [(51, 102), (101, 102)]
    assert [route for route, _ in api.calls].count("videos") == (2 if failure == "cancel" else 3)
    assert db.load_crate(URL) == previous
    assert session.overlay(db.load_local_playlist(URL, as_record=True), {}).tracks == original.tracks


def test_session_retention_and_user_decisions(setup, tmp_path):
    session, db, api = setup
    record, omitted = session.import_playlist(db, URL)
    first, second = record.tracks
    assert omitted == 2 and first.key == second.key and first.key.startswith("youtube:api:")
    assert first.artist == "Artist – Topic" and first.title == "Artist - Secret Song"
    assert first.duration == 3723000 and first.extra_links == [("https://bandcamp.com/a", "")]
    assert links.categorise(first)[0].category == "bandcamp"
    assert record.title == "Secret Mix" and db.load_crate(URL)["title"] == URL
    assert not db.load_crate(URL)["tracks"]
    with pytest.raises(ValueError, match="youtube_api"):
        record.to_json()
    for fmt in ("csv", "json"):
        with pytest.raises(ValueError, match="youtube_api"):
            links.export_records(links.categorise(first), fmt, tmp_path / "blocked")
    assert not (tmp_path / "blocked").exists()
    with pytest.raises(ValueError, match="youtube_api"):
        links.build_summary(links.categorise(first))
    local = "local-playlist:a"
    db.save_local_playlist(local, "A", [first])
    db.set_track_local_file(first.key, "song.wav")
    mixed = db.load_local_playlist(local, as_record=True)
    assert not mixed.tracks[0].title and not mixed.tracks[0].permalink_url
    assert session.overlay(mixed, db.all_track_local_files()).tracks[0].title == first.title
    assert session.refresh(db, URL)[0].tracks[0].local_path == "song.wav"
    session.logout()
    assert api.calls[-1][0] == "revoke" and not session.connected
    assert not session.overlay(mixed, {}).tracks[0].title
    session.authorize(None)
    assert session.refresh(db, URL)[0].tracks[0].local_path == "song.wav"
    session.forget(URL)
    assert not session.overlay(mixed, {}).tracks[0].title


@pytest.mark.parametrize("bad", ["short", "token", "limit", "malformed", "position", "identity", "video",
                                 "missing_upload", "invalid_privacy"])
def test_failed_refresh_leaves_complete_session(setup, monkeypatch, bad):
    session, db, api = setup
    original, _ = session.import_playlist(db, URL)
    previous = db.load_crate(URL)

    def malformed(route, params, token=None):
        data = api(route, params, token)
        if route == "playlists" and bad == "limit":
            data["items"][0]["contentDetails"]["itemCount"] = 5001
        if route == "playlistItems":
            if bad == "short":
                data["items"].pop()
            if bad == "token":
                data["nextPageToken"] = "again"
            if bad == "position":
                data["items"][1]["snippet"]["position"] = 0
            if bad == "identity":
                data["items"][1]["id"] = data["items"][0]["id"]
        if route == "videos":
            if bad == "malformed":
                data["items"][-1]["snippet"] = None
            if bad == "missing_upload":
                del data["items"][-1]["status"]["uploadStatus"]
            if bad == "invalid_privacy":
                data["items"][-1]["status"] = {"privacyStatus": None, "uploadStatus": "deleted"}
            if bad == "video":
                data["items"].pop()
        return data

    monkeypatch.setattr(youtube_auth, "request", malformed)
    with pytest.raises(YouTubeError, match="limit|incomplete"):
        session.refresh(db, URL)
    assert previous == db.load_crate(URL)
    assert session.overlay(db.load_local_playlist(URL, as_record=True), {}).tracks == original.tracks


@pytest.mark.parametrize("status", [None, "unexpected", []])
def test_invalid_upload_status_preserves_previous_mode_and_tracks(setup, status):
    session, db, api = setup
    original, _ = session.import_playlist(db, URL)
    previous = db.load_crate(URL)
    api.upload_status = status
    with pytest.raises(YouTubeError, match="incomplete"):
        session.import_playlist(db, MUSIC, target=URL)
    assert db.load_crate(URL) == previous
    assert session.overlay(db.load_local_playlist(URL, as_record=True), {}).tracks == original.tracks


@pytest.mark.parametrize("status", ["uploaded", "processed", "deleted", "failed", "rejected"])
def test_valid_upload_status_counts_omitted_occurrences(setup, status):
    session, db, api = setup
    api.upload_status = status
    record, omitted = session.import_playlist(db, URL)
    expected = 2 if status in {"uploaded", "processed"} else 0
    assert len(record.tracks) == expected
    assert omitted == len(api.ids) - expected


def test_cancel_expiry_and_failed_revocation(setup):
    session, db, api = setup
    cancel = threading.Event()
    with pytest.raises(Cancelled):
        session.import_playlist(db, URL, progress=lambda *_: cancel.set(), cancel=cancel)
    assert db.load_crate(URL) is None
    session.import_playlist(db, URL)
    api.failure = "expired"
    with pytest.raises(YouTubeError, match="expired"):
        session.refresh(db, URL)
    assert not session.connected and not session._lists
    session.authorize(None)
    api.failure = "offline"
    with pytest.raises(YouTubeError, match="revoke"):
        session.logout()
    assert not session.connected
    session.authorize(None)
    session._deadline = youtube.time.monotonic() - 1
    assert not session.connected


def test_conflict_during_request(setup):
    session, db, api = setup
    session.import_playlist(db, URL)
    with pytest.raises(YouTubeError, match="conflict"):
        session.refresh(db, URL, progress=lambda *_: db.delete_crate(URL))
    assert not db.load_crate(URL)


def test_expiry_during_read_rejects_late_data(setup):
    session, db, api = setup
    with pytest.raises(YouTubeError, match="expired"):
        session.import_playlist(db, URL, progress=lambda *_: session.logout())
    assert not db.load_crate(URL)
    assert not session.connected and not session._lists
    assert [route for route, _ in api.calls] == ["playlists", "playlistItems", "revoke"]


def test_csv_is_never_an_api_refresh_target(setup):
    session, db, api = setup
    source = "csv:youtube_music:1"
    db.save_crate(dict(source=source, title="Manual", provider="youtube_music", tracks=[]))
    with pytest.raises(YouTubeError, match="invalid"):
        session.refresh(db, source)
    with pytest.raises(YouTubeError, match="conflict"):
        session.import_playlist(db, MUSIC, target=source)
    assert not api.calls


def test_mixed_csv_api_local_decisions_after_restart_and_mode_change(setup, tmp_path):
    from dj_digger.models import GOT, SKIP
    from dj_digger.services import store_search
    from dj_digger.services.library import LibraryService
    from dj_digger.services.playlist_csv import import_playlist_csv
    from dj_digger.store_match import Candidate

    session, db, _ = setup
    path = tmp_path / "source.csv"
    path.write_text(f"Video ID,Title\n{VIDEO},Own metadata\n{VIDEO},Own metadata\n", encoding="utf-8")
    csv = import_playlist_csv(db, path, "youtube")
    api, _ = session.import_playlist(db, MUSIC)
    own, music = csv.tracks[0], api.tracks[0]
    assert own.key != music.key
    local = "local-playlist:mixed"
    assert db.save_local_playlist(local, "Mixed", [own, music, own], preserve_duplicates=True) == (3, 0)
    state = TrackState(db.path)
    state.set_many([(own.key, GOT)], csv.scope, files={own.key: "selected.wav"})
    state.set(own.key, SKIP, local)
    state.set(music.key, SKIP, api.scope)
    candidate = Candidate("bandcamp", "https://dj.bandcamp.com/track/song", "Song")
    assert store_search.decide(db, own.key, "bandcamp", candidate)
    assert db.rename_crate(csv.source, "Renamed CSV")
    library = LibraryService(state)
    library.remove_tracks(csv.source, db.crate_generation(csv.source), [own.key], removed=True)
    path.write_text(f"Video ID,Title\n{VIDEO},Updated\n{VIDEO},Updated\n", encoding="utf-8")
    refreshed = import_playlist_csv(db, path, "youtube", target=csv.source)
    assert refreshed.title == "Renamed CSV" and not refreshed.active_tracks and len(refreshed.tracks) == 2
    session.logout()
    db.close()
    state = TrackState(db.path)
    db = state.db
    library = LibraryService(state)
    mixed = library.load(local)
    assert [t.title for t in mixed.active_tracks] == ["Own metadata", "", "Own metadata"]
    assert [t.local_path for t in mixed.active_tracks] == ["selected.wav", None, "selected.wav"]
    assert state.get(own.key, csv.scope) == GOT and state.get(own.key, local) == SKIP
    assert state.get(music.key, api.scope) == SKIP and state.get(music.key, local) != SKIP
    saved = store_search.decisions(db, mixed.tracks)
    assert list(saved) == [(own.key, "bandcamp")]
    assert "Secret" not in repr(db.load_local_playlist(local))
    session.authorize(None)
    session.import_playlist(db, URL, target=URL)
    resolved = session.overlay(library.load(local), db.all_track_local_files())
    first, added, last = resolved.active_tracks
    assert first.title == last.title == "Own metadata"
    assert added.provider == music.provider and added.permalink_url == music.permalink_url
    assert not added.extra_links
    db.close()


def test_manual_store_decision_cannot_persist_api_metadata(setup):
    from dj_digger.services import store_search
    from dj_digger.store_match import Candidate

    session, db, _ = setup
    api, _ = session.import_playlist(db, URL)
    track = api.tracks[0]
    candidate = Candidate("bandcamp", "https://dj.bandcamp.com/track/song", track.title)
    with pytest.raises(ValueError):
        store_search.decide(db, track.key, "bandcamp", candidate)
    assert not db.store_decisions([track.key])
