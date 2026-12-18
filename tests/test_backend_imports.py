"""Offline desktop import contracts with real service orchestration and fake Google responses."""

import asyncio
import threading
from dataclasses import replace

import pytest

pytest.importorskip("PySide6")

from dj_digger.gui.provider_imports import csv_path, provider_url, summary_csv
from dj_digger.services import youtube_auth
from dj_digger.services.playlist_csv import PlaylistCsvError
from tests.test_gui import backend, wait_event  # noqa: F401
from tests.test_youtube import API, MUSIC, URL, VIDEO

ID = "0123456789abcdefghijAB"


def dispatch(worker, action, **values):
    asyncio.run_coroutine_threadsafe(worker.dispatch(action, values), worker.loop).result(timeout=5)


@pytest.mark.parametrize("path", [
    None, "relative.csv", "https://evil/file.csv", "//evil/share/foo.csv", r"\\evil\share\foo.csv",
    "file://evil/share/file.csv", "file:////evil/share/foo.csv", "file://///evil/share/foo.csv",
    "file://////evil/share/foo.csv", "file://localhost//evil/share/foo.csv",
    "file:///%2Fevil/share/foo.csv", "file:///%5cevil/share/foo.csv", r"file:///\evil/share/foo.csv",
    "file:///a%00.csv", "file:///a%ff.csv", "file:///a%2.csv", "file://[bad/foo.csv",
    "file://local\nhost/foo.csv", "file:///a\tb.csv", "file:///a.csv ", "file:relative.csv",
    "file:///a.csv?redirect=https://evil/", "file:///a.csv#x", "file:///a.csv?", "file:///a.csv#",
])
def test_local_files_only(path):
    with pytest.raises(PlaylistCsvError) as error:
        csv_path(path)
    assert error.value.args == ("file", 0)


@pytest.mark.parametrize(("header", "expected"), [
    ('"category";artist;title;track_url;shop_link', True),
    ("Track Name,Track URI", False),
    ('category,artist,title,track_url,"shop_link', False),
    ("x" * 131073, False),
], ids=["summary", "playlist", "missing-quote", "oversized"])
def test_summary_csv_checks_only_the_first_physical_line(tmp_path, header, expected):
    path = tmp_path / "drop.csv"
    path.write_bytes((header + "\rA,B\r").encode("utf-8-sig"))
    assert summary_csv(path) is expected


def test_local_csv_filename_decodes_once(tmp_path):
    path = tmp_path / "ż & #%20.csv"
    assert csv_path(str(path)) == path
    assert csv_path(path.as_uri()) == path
    assert csv_path(path.as_uri().replace("file:///", "file://localhost/")) == path


def test_csv_routes_progress_and_explicit_replacement(backend, tmp_path, monkeypatch):  # noqa: F811
    worker, events = backend
    monkeypatch.setattr(worker.services.collection, "collect", lambda *a: pytest.fail("SoundCloud read"))
    dispatch(worker, "dig", target="https://open.spotify.com/playlist/a", add=True)
    assert wait_event(events, "providerImport")["code"] == "csv"
    path = tmp_path / "set ż.csv"
    path.write_text(f"ID,Title\n{ID},Track\n")
    dispatch(worker, "import_csv", provider="spotify", path=path.as_uri())
    assert wait_event(events, "operationProgress")["cancellable"]
    assert wait_event(events, "importProgress")["total"] == 1
    item = wait_event(events, "sidebar")["items"][0]
    view = wait_event(events, "view")
    assert item["csv"] and view["csv"] and not item["youtubeApi"]
    assert item["provider"] == view["provider"] == "spotify"
    assert not view["rows"][0]["playable"] and view["rows"][0]["openable"]
    source = wait_event(events, "playlistImported")["source"]
    assert source == item["source"]
    dispatch(worker, "refresh", source=source)
    assert wait_event(events, "providerImport")["code"] == "csv"
    path.write_text("ID,Title\nwrong,Item\n")
    dispatch(worker, "import_csv", provider="spotify", path=str(path), target=source)
    error = wait_event(events, "providerImport")
    assert error["code"] == "identity" and error["line"] == 2
    assert worker.rows[0].track.title == "Track"
    path.write_text(f"ID,Title\n{ID},Revised\n")
    dispatch(worker, "import_csv", provider="spotify", path=str(path), target=source)
    assert wait_event(events, "view")["rows"][0]["title"] == "Revised"
    dispatch(worker, "import_csv", provider="spotify", path=str(path))
    assert wait_event(events, "sidebar")["items"][0]["source"].startswith("csv:spotify:")
    assert len(worker.saved_playlists) == 2


@pytest.fixture
def auth(backend, monkeypatch):  # noqa: F811
    worker, events = backend
    api = API()
    monkeypatch.setattr(youtube_auth, "request", api)
    monkeypatch.setattr(worker.services.collection, "collect", lambda *a: pytest.fail("SoundCloud read"))

    def authorize(open_browser, **kwargs):
        assert threading.current_thread() is not worker.thread
        assert kwargs["callback_text"] == "received"
        return "fake", 3600

    monkeypatch.setattr(youtube_auth, "authorize", authorize)
    dispatch(worker, "import_youtube", url=URL)
    assert wait_event(events, "providerImport")["code"] == "expired"
    assert not api.calls
    dispatch(worker, "youtube_login", callbackText="received")
    assert wait_event(events, "youtubeState")["connected"]
    dispatch(worker, "dig", target=URL, add=True)
    header = wait_event(events, "sidebar")["items"][0]
    assert header["youtubeApi"] and header["count"] == 2 and header["title"] == "Secret Mix"
    assert wait_event(events, "view")["youtubeApi"]
    result = wait_event(events, "providerImport")
    assert result["omitted"] == 2 and result["code"] == "ok"
    return worker, events, api


def test_explicit_update_and_expiry(auth):
    worker, events, api = auth
    calls = len(api.calls)
    dispatch(worker, "import_youtube", url=MUSIC)
    result = wait_event(events, "providerImport")
    assert result["source"] == URL and result["code"] == "exists" and len(api.calls) == calls
    dispatch(worker, "import_youtube", url=MUSIC, target=URL)
    assert wait_event(events, "view")["provider"] == "youtube_music"
    api.failure = "expired"
    dispatch(worker, "refresh", source=URL)
    assert not wait_event(events, "youtubeState")["connected"]
    assert not wait_event(events, "sidebar")["items"][0]["count"]
    assert not worker.rows and not worker.record.tracks and worker.record.title == URL


def test_mixed_playlist_privacy_and_local_playback(auth, monkeypatch):
    worker, events, api = auth
    first = worker.rows[0].track
    db = worker.services.state.db
    local = "local-playlist:mixed"
    db.save_local_playlist(local, "User", [first])
    db.set_track_local_file(first.key, "fixture.wav")
    dispatch(worker, "load", source=local)
    row = wait_event(events, "view")["rows"][0]
    assert row["youtubeApi"] and row["playable"] and row["analyzable"] and row["exportable"]
    values = dict(generation=worker.generation, keys=[first.key])
    queue = worker.capture_queue(values)
    assert not queue.current[1].title and not queue.current[1].extra_links
    assert queue.current[1].local_path == "fixture.wav"
    opened = []
    monkeypatch.setattr(worker.services.opening, "open_one", lambda url, *_: opened.append(url) or True)
    for action in ("acquire", "cart", "summary", "track_link", "download", "open"):
        dispatch(worker, action, **values)
        assert wait_event(events, "providerImport")["code"] == "blocked"
    assert not opened
    dispatch(worker, "open_provider", **values)
    assert opened == ["https://www.youtube.com/watch?v=" + VIDEO]
    assert not provider_url(replace(first, permalink_url="https://www.youtube.com.evil/watch?v=" + VIDEO))
    dispatch(worker, "youtube_logout")
    assert not wait_event(events, "youtubeState")["connected"]
    wait_event(events, "sidebar")
    assert api.calls[-1][0] == "revoke"
    assert worker.record.source == local and not worker.rows[0].track.title
    assert worker.rows[0].track.local_path == "fixture.wav"
    assert "Secret Mix" not in repr(worker.sidebar_payload)


def test_late_sidebar_cannot_restore_logged_out_title(auth, monkeypatch):
    worker, events, _ = auth
    started, release = threading.Event(), threading.Event()
    headers = worker.provider_headers

    def delayed():
        result = headers()
        if not started.is_set():
            started.set()
            assert release.wait(5)
        return result

    monkeypatch.setattr(worker, "provider_headers", delayed)
    pending = asyncio.run_coroutine_threadsafe(worker.sidebar(), worker.loop)
    try:
        assert started.wait(5)
        dispatch(worker, "youtube_logout")
        assert not wait_event(events, "youtubeState")["connected"]
    finally:
        release.set()
    pending.result(timeout=5)
    assert worker.saved_playlists[0]["title"] == URL


def test_cancel_before_csv_commit(backend, monkeypatch, tmp_path):  # noqa: F811
    from dj_digger.gui import provider_imports

    worker, events = backend
    started = threading.Event()
    original = provider_imports.import_playlist_csv

    def pause(*args, **kwargs):
        started.set()
        assert kwargs["cancel"].wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(provider_imports, "import_playlist_csv", pause)
    worker.submit("import_csv", dict(provider="spotify", path=str(tmp_path / "fake.csv")))
    assert started.wait(5)
    worker.submit("cancel")
    while (status := wait_event(events, "operationProgress"))["state"] != "finished":
        pass
    assert status["cancelled"] and not worker.saved_playlists


def test_browser_failure_does_not_log_oauth_request(monkeypatch, caplog):
    from dj_digger import browser

    class Controller:
        def open_new_tab(self, url):
            raise OSError(url)

    monkeypatch.setattr(browser, "resolve_controller", lambda *_: Controller())
    assert not browser.open_url("https://accounts.google.com/o/oauth2/v2/auth?state=sensitive")
    assert "sensitive" not in caplog.text


@pytest.mark.parametrize("choice", ["restore", "new", "dismiss", "cancel", "view", "changed", "undo", "unknown"])
def test_csv_recovery_waits_for_current_explicit_choice(backend, tmp_path, choice):  # noqa: F811
    from dj_digger.services.playlist_csv import import_playlist_csv

    worker, events = backend
    state = worker.services.state
    db = state.db
    path = tmp_path / "mix.csv"
    path.write_text(f"ID,Title\n{ID},Track\n")
    record = import_playlist_csv(db, path, "spotify")
    key = record.tracks[0].key
    decision = state.set(key, "skip", record.scope)
    db.delete_crate(record.source)
    task = asyncio.run_coroutine_threadsafe(
        worker.dispatch("import_csv", dict(provider="spotify", path=str(path))), worker.loop)
    question = wait_event(events, "csvRecovery")
    ident = question.pop("id")
    assert question == dict(provider="spotify", options=[
        dict(source=record.source, count=1, matches=1, positions=[1])])
    assert not task.done() and not db.list_crate_headers()
    if choice == "cancel":
        worker.submit("cancel")
    elif choice == "view":
        worker.loop.call_soon_threadsafe(worker.new_view)
    elif choice == "dismiss":
        worker.answer(ident, None)
    elif choice == "new":
        worker.answer(ident, {"new": True})
    else:
        if choice == "changed":
            path.write_text(f"ID,Title\n{ID},Changed\n")
        if choice == "undo":
            state.undo(decision)
        worker.answer(ident, {"restore": "unknown" if choice == "unknown" else record.source})
    assert wait_event(events, "dismiss") == {"id": ident}
    task.result(timeout=5)
    if choice in {"restore", "new"}:
        source = wait_event(events, "playlistImported")["source"]
        assert (source == record.source) == (choice == "restore")
        assert state.get(key, source) == ("skip" if choice == "restore" else "new")
    else:
        if choice in {"changed", "undo", "unknown"}:
            assert wait_event(events, "providerImport")["code"] == "conflict"
        assert not db.list_crate_headers()
    assert ident not in worker.questions and not worker.services.operations.active()
