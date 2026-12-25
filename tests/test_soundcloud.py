import threading

import pytest
from conftest import FakeResponse

from dj_digger import files, gate_models, soundcloud
from dj_digger.models import Cancelled, Track
from dj_digger.paths import WINDOWS_RESERVED
from dj_digger.soundcloud import (
    SoundCloudClient,
    SoundCloudError,
    SoundCloudLoginRequired,
    SoundCloudTokenRejected,
)

DUMMY_CLIENT_ID = "0" * 32


class FakeSession:
    """Answers queued responses in order, recording (url, params, kwargs)."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, timeout=None, **kwargs):
        self.calls.append((url, dict(params or {}), kwargs))
        return self.responses.pop(0)

    def close(self):
        pass


class DownloadResponse:
    status_code = 200

    def __init__(self, chunks, headers=None):
        self.chunks = chunks
        self.headers = headers or {}

    def iter_content(self, chunk_size):
        return iter(self.chunks)

    def close(self):
        pass


class DownloadSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, params=None, timeout=None, stream=False, **kwargs):
        self.calls.append((url, dict(params or {}), timeout, stream))
        return self.response

    def close(self):
        pass


def make_client(session=None, **kwargs):
    session = session or FakeSession([])
    return SoundCloudClient(session=session, public_session=session, client_id=DUMMY_CLIENT_ID, **kwargs)


def account_client(monkeypatch, token, responses):
    """A client signed in with ``token``, its session, and what it reported about the token."""
    session, rejected = FakeSession(responses), []
    client = SoundCloudClient(session=session, client_id=DUMMY_CLIENT_ID, oauth_token=token,
                              on_token_rejected=lambda: rejected.append(1))
    monkeypatch.setattr(client, "_discover_client_id", lambda force=False: "1" * 32)
    return client, session, rejected


SOMEONE = {"kind": "user", "id": 7, "username": "Someone"}


def direct_track(url, title="T"):
    return Track(title=title, artist="Artist", permalink_url="https://soundcloud.com/a/t",
                 downloadable=True, has_downloads_left=True, download_url=url)


def medusa_track():
    return Track(
        id=343075936,
        title="DLR & Safire - Medusa [FREE DOWNLOAD]",
        artist="Ant TC1",
        permalink_url="https://soundcloud.com/anttc1/dlr-safire-medusa-free-download",
        downloadable=True,
        has_downloads_left=True,
    )


@pytest.mark.parametrize("status, wanted", [(404, gate_models.GateUnavailable), (200, SoundCloudError)])
def test_a_gate_nobody_resolves_is_reported_gone_only_when_its_page_is(tmp_path, status, wanted):
    gate = "https://theartistunion.com/tracks/5832b2"
    session = FakeSession([FakeResponse(status_code=status)])
    track = Track(id=1, title="t", permalink_url="https://soundcloud.com/a/t")

    with pytest.raises(wanted) as caught:
        make_client(session).download_track(track, tmp_path, gate_url=gate, session=session)

    assert ("no longer exists" in str(caught.value)) is (status == 404)
    assert [url for url, _params, _kwargs in session.calls] == [gate]


def test_a_free_download_without_a_url_explains_that_login_is_required(tmp_path):
    with pytest.raises(SoundCloudLoginRequired, match="SoundCloud login is required"):
        make_client(oauth_token="").download_track(medusa_track(), tmp_path)


@pytest.mark.parametrize("token, replies, gate_used", [
    ("mine", [FakeResponse(payload={"redirectUri": "https://cdn.example/medusa.wav"})], False),
    ("mine", [FakeResponse(status_code=404)], True),
    ("", [], True),
], ids=["artist file", "artist file gone", "signed out"])
def test_the_artists_own_file_goes_before_the_gate(monkeypatch, token, replies, gate_used):
    asked = []
    monkeypatch.setattr("dj_digger.gates.providers.resolve_gate_download_url",
                        lambda url, *_args, **_kwargs: asked.append(url) or "https://cdn.example/gate.wav")
    client = make_client(FakeSession(replies), oauth_token=token)
    url, from_gate = client._resolve_download_url(medusa_track(), "https://hypeddit.com/track/x", client._session)
    assert from_gate is gate_used and bool(asked) is gate_used
    assert url == f"https://cdn.example/{'gate' if gate_used else 'medusa'}.wav"


def test_a_rejected_download_endpoint_explains_that_login_expired(tmp_path):
    client = make_client(FakeSession([FakeResponse(status_code=401)]), oauth_token="expired")

    with pytest.raises(SoundCloudTokenRejected, match="expired or was rejected"):
        client.download_track(medusa_track(), tmp_path)


def test_a_free_download_without_a_url_uses_the_authenticated_endpoint(tmp_path):
    endpoint = FakeResponse(payload={"redirectUri": "https://cdn.example/medusa.wav"})
    audio = DownloadResponse([b"RIFF"], headers={"Content-Type": "audio/wav"})
    session = FakeSession([endpoint, audio])

    path = make_client(session, oauth_token="valid").download_track(medusa_track(), tmp_path)

    assert path.suffix == ".wav"
    assert path.read_bytes() == b"RIFF"
    assert session.calls[0][0].endswith("/tracks/343075936/download")


def test_download_uses_only_the_artist_provided_download_url(tmp_path):
    session = DownloadSession(DownloadResponse([b"first", b"", b"second"]))
    client = make_client(session)
    track = direct_track("https://api-v2.soundcloud.com/tracks/1/download", title="A track / live")

    path = client.download_track(track, tmp_path)

    assert path.name == "Artist - A track live.mp3"
    assert path.read_bytes() == b"firstsecond"
    assert session.calls == [
        (
            track.download_url,
            {"client_id": DUMMY_CLIENT_ID},
            (20.0, 20.0),
            True,
        )
    ]


def test_a_lookalike_host_is_not_handed_our_client_id(tmp_path):
    """'soundcloud.com' in host is also true of soundcloud.com.attacker.net."""

    session = DownloadSession(DownloadResponse([b"x"]))
    client = make_client(session)
    track = direct_track("https://evil-soundcloud.com.attacker.example/file.mp3")

    client.download_track(track, tmp_path)

    _url, params, _timeout, _stream = session.calls[0]
    assert params == {}


def test_a_track_named_after_a_windows_device_still_gets_a_filename():
    """CON.mp3 is as reserved as CON, and the OSError lands after the download."""

    cleaned = files._download_stem(Track(title="aux", permalink_url="https://soundcloud.com/a/t"))
    assert cleaned.upper() not in WINDOWS_RESERVED
    assert "aux" in cleaned.lower()


@pytest.mark.parametrize("body,declared", [
    (b"complete the steps", "text/html"),
    (b"  <!doctype html><html>not unlocked</html>", "audio/mpeg"),
], ids=["declared", "disguised"])
def test_a_gate_answering_with_a_web_page_is_not_saved_as_a_track(tmp_path, body, declared):
    """A 200 full of HTML used to become a .mp3 that no player could open."""

    session = DownloadSession(DownloadResponse([body], headers={"Content-Type": declared}))
    destination = tmp_path / "downloads"

    with pytest.raises(soundcloud.SoundCloudError, match="web page"):
        make_client(session).download_track(direct_track("https://gate.example/file"), destination)

    assert list(destination.iterdir()) == []


def test_gate_derived_html_keeps_a_typed_protocol_failure(tmp_path, monkeypatch):
    session = DownloadSession(
        DownloadResponse(
            [b"<html>foreign recommendation</html>"],
            headers={"Content-Type": "text/html"},
        )
    )
    client = make_client(session)
    track = Track(title="T", artist="A", permalink_url="https://soundcloud.com/a/t")
    monkeypatch.setattr(
        "dj_digger.gates.providers.resolve_gate_download_url",
        lambda *_args, **_kwargs: "https://www.dropbox.com/foreign.wav?dl=0",
    )

    with pytest.raises(gate_models.GateProtocolChanged, match="web page"):
        client.download_track(
            track,
            tmp_path / "downloads",
            gate_url="https://hypeddit.com/track/current",
        )

    assert list((tmp_path / "downloads").iterdir()) == []


def test_a_public_download_cannot_redirect_to_localhost(tmp_path):
    redirect = DownloadResponse([], headers={"Location": "http://127.0.0.1/private"})
    redirect.status_code = 302
    session = DownloadSession(redirect)
    client = make_client(session)
    track = direct_track("https://cdn.example/file.mp3")

    with pytest.raises(soundcloud.SoundCloudError, match="unsafe address"):
        client.download_track(track, tmp_path / "downloads")

    assert len(session.calls) == 1


def test_a_download_runs_on_the_session_it_was_given(tmp_path, monkeypatch):
    """A batch download hands each of its four threads one of these.

    A gate is a multi-step flow held together by its own cookies, so sharing the
    client's single session between them lets four flows overwrite each other.
    """

    seen = []

    def fake_resolve(url, session, **kwargs):
        seen.append(session)
        return "https://cdn.example/file.mp3"

    monkeypatch.setattr("dj_digger.gates.providers.resolve_gate_download_url", fake_resolve)

    # The client's own session raises if anything reaches for it: it has no
    # queued responses. That is the point of the test.
    client = make_client(FakeSession([]))
    mine = DownloadSession(DownloadResponse([b"x"]))
    track = Track(title="T", artist="A", permalink_url="https://soundcloud.com/a/t")

    client.download_track(
        track, tmp_path / "downloads", gate_url="https://hypeddit.com/track/x", session=mine
    )

    assert seen == [mine], "the gate flow has to run on the caller's session"
    assert mine.calls, "and so does the fetch that follows it"


@pytest.mark.parametrize("chunks,headers,message", [
    ([b"a" * 512] * 10, {}, "exceeded"),
    ([b"a"], {"Content-Length": str(50 * 1024 * 1024)}, "Refusing"),
], ids=["never-ends", "declared"])
def test_a_download_over_the_limit_leaves_nothing_behind(tmp_path, monkeypatch, chunks, headers, message):
    """Content-Length is a claim; without a ceiling the loop ends when the server says so."""

    monkeypatch.setattr(files, "MAX_DOWNLOAD_BYTES", 1024)
    client = make_client(DownloadSession(DownloadResponse(chunks, headers)))
    # Its own directory: tmp_path also holds the isolated config from conftest.
    destination = tmp_path / "downloads"

    with pytest.raises(soundcloud.SoundCloudError, match=message):
        client.download_track(direct_track("https://cdn.example/file.mp3"), destination)

    assert list(destination.iterdir()) == []


def track_payload(track_id):
    return {
        "kind": "track",
        "id": track_id,
        "title": f"Track {track_id}",
        "permalink_url": f"https://soundcloud.com/artist/{track_id}",
        "user": {"username": "Artist"},
    }


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://soundcloud.com/a/sets/b", True),
        ("https://www.soundcloud.com/a", True),
        ("http://soundcloud.com/a", True),
        ("https://example.com/a", False),
        ("soundcloud.com/a", False),
        ("playlist.html", False),
        ("https://notsoundcloud.com/a", False),
    ],
)
def test_is_soundcloud_url(url, expected):
    assert soundcloud.is_soundcloud_url(url) is expected


@pytest.mark.parametrize(
    "url,collection,base",
    [
        ("https://soundcloud.com/someone/likes", "likes", "https://soundcloud.com/someone"),
        ("https://soundcloud.com/someone/tracks", "tracks", "https://soundcloud.com/someone"),
        ("https://soundcloud.com/someone/reposts", "reposts", "https://soundcloud.com/someone"),
        # A playlist has three segments and must be left alone.
        (
            "https://soundcloud.com/someone/sets/a-set",
            None,
            "https://soundcloud.com/someone/sets/a-set",
        ),
        ("https://soundcloud.com/someone", None, "https://soundcloud.com/someone"),
    ],
)
def test_split_user_collection(url, collection, base):
    assert soundcloud.split_user_collection(url) == (collection, base)


def test_hydrate_batches_at_fifty_and_reports_progress(monkeypatch):
    """The /tracks endpoint answers 400 above 50 ids, so chunking is load-bearing."""

    client = make_client()
    chunks, seen = [], []

    def fake_get(path, **params):
        assert path == "/tracks"
        ids = [int(value) for value in params["ids"].split(",")]
        chunks.append(ids)
        return [track_payload(track_id) for track_id in ids]

    monkeypatch.setattr(client, "_get", fake_get)
    assert client.hydrate_tracks([]) == [] and chunks == []
    client.hydrate_tracks(list(range(1, 121)), on_progress=lambda done, total: seen.append((done, total)))

    assert [len(chunk) for chunk in chunks] == [50, 50, 20]
    assert seen == [(50, 120), (100, 120), (120, 120)]


def test_hydrate_restores_playlist_order_without_tracks_the_api_drops(monkeypatch):
    """Deleted or geo-blocked tracks simply do not come back, the rest in the API's own order."""

    client = make_client()

    def fake_get(path, **params):
        ids = [int(value) for value in params["ids"].split(",")]
        return [track_payload(track_id) for track_id in reversed(ids) if track_id != 2]

    monkeypatch.setattr(client, "_get", fake_get)

    assert [track.id for track in client.hydrate_tracks([9, 4, 2, 7, 4, 1])] == [9, 4, 7, 4, 1]


def test_an_import_is_shown_batch_by_batch_in_playlist_order(monkeypatch, playlist_payload):
    client = make_client()
    monkeypatch.setattr(client, "resolve", lambda url: dict(playlist_payload, tracks=[{"id": i} for i in range(60, 0, -1)]))

    def fake_get(path, **params):
        return [track_payload(int(value)) for value in reversed(params["ids"].split(","))]

    monkeypatch.setattr(client, "_get", fake_get)
    shown = []
    crate = client.collect("https://soundcloud.com/a/sets/b", on_tracks=shown.append)
    assert [len(part.tracks) for part in shown] == [50, 60]
    assert [track.id for track in shown[0].tracks] == list(range(60, 10, -1))
    assert shown[-1].tracks == crate.tracks and {part.title for part in shown} == {crate.title}


def test_collect_playlist_hydrates_every_stub(monkeypatch, playlist_payload):
    client = make_client()
    monkeypatch.setattr(client, "resolve", lambda url: playlist_payload)

    requested = []

    def fake_hydrate(ids, on_progress=None, cancel=None, on_batch=None):
        requested.extend(ids)
        return [Track.from_api(track_payload(track_id)) for track_id in ids]

    monkeypatch.setattr(client, "hydrate_tracks", fake_hydrate)
    crate = client.collect("https://soundcloud.com/a/sets/b")

    assert len(requested) == len(playlist_payload["tracks"])
    assert len(crate.tracks) == len(requested)
    assert crate.declared_count == playlist_payload["track_count"]
    assert crate.title == playlist_payload["title"]


def test_collect_playlist_honours_limit(monkeypatch, playlist_payload):
    client = make_client()
    monkeypatch.setattr(client, "resolve", lambda url: playlist_payload)
    monkeypatch.setattr(client, "hydrate_tracks", lambda ids, on_progress=None, cancel=None, on_batch=None: list(ids))

    crate = client.collect("https://soundcloud.com/a/sets/b", limit=7)
    assert len(crate.tracks) == 7 and crate.partial


def test_collect_single_track(monkeypatch):
    client = make_client()
    monkeypatch.setattr(client, "resolve", lambda url: track_payload(42))

    crate = client.collect("https://soundcloud.com/artist/42")
    assert [track.id for track in crate.tracks] == [42]


def test_collect_user_likes_unwraps_and_paginates(monkeypatch):
    client = make_client()
    monkeypatch.setattr(client, "resolve", lambda url: SOMEONE)

    pages = {
        "/users/7/likes": {
            "collection": [{"kind": "like", "track": track_payload(1)}],
            "next_href": "https://api-v2.soundcloud.com/users/7/likes?offset=1",
        },
        "https://api-v2.soundcloud.com/users/7/likes?offset=1": {
            "collection": [{"kind": "like", "track": track_payload(2)}],
            "next_href": None,
        },
    }
    monkeypatch.setattr(client, "_get", lambda path, **params: pages[path])
    monkeypatch.setattr(client, "_request", lambda url, params=None: pages[url])

    crate = client.collect("https://soundcloud.com/someone/likes")

    assert [track.id for track in crate.tracks] == [1, 2]
    assert crate.title == "Someone - likes"


def test_pagination_stops_when_cancelled(monkeypatch):
    client = make_client()
    monkeypatch.setattr(client, "resolve", lambda url: SOMEONE)
    cancel = threading.Event()
    requested = []

    def page(path, **params):
        requested.append(path)
        return {"collection": [track_payload(len(requested))], "next_href": f"next-{len(requested)}"}

    monkeypatch.setattr(client, "_get", page)
    monkeypatch.setattr(client, "_request", lambda url, params=None: page(url))

    def stop_after_first_page(done, total):
        cancel.set()

    with pytest.raises(Cancelled):
        client.collect(
            "https://soundcloud.com/someone/likes", on_progress=stop_after_first_page, cancel=cancel
        )
    assert requested == ["/users/7/likes"], "the next page is never asked for"


def test_a_cancelled_download_leaves_no_part_file(tmp_path):
    cancel = threading.Event()
    session = DownloadSession(
        DownloadResponse([b"\xff\xfb" + b"a" * 100, b"b" * 100], headers={"Content-Type": "audio/mpeg"})
    )
    client = make_client(session)
    track = direct_track("https://gate.example/file")
    destination = tmp_path / "downloads"

    def stop_after_first_chunk(downloaded, total):
        cancel.set()

    with pytest.raises(Cancelled):
        client.download_track(track, destination, on_progress=stop_after_first_chunk, cancel=cancel)

    assert list(destination.iterdir()) == []


def test_collect_user_profile_defaults_to_their_tracks(monkeypatch):
    client = make_client()
    monkeypatch.setattr(client, "resolve", lambda url: SOMEONE)
    requested = []

    def fake_get(path, **params):
        requested.append(path)
        return {"collection": [track_payload(1)], "next_href": None}

    monkeypatch.setattr(client, "_get", fake_get)
    crate = client.collect("https://soundcloud.com/someone")

    assert requested == ["/users/7/tracks"]
    assert [track.id for track in crate.tracks] == [1]


def test_collect_rejects_things_that_are_not_diggable(monkeypatch):
    client = make_client()
    monkeypatch.setattr(client, "resolve", lambda url: {"kind": "group"})

    with pytest.raises(SoundCloudError, match="group"):
        client.collect("https://soundcloud.com/groups/x")


def test_request_refreshes_a_rejected_client_id(monkeypatch):
    session = FakeSession(
        [FakeResponse(401), FakeResponse(200, payload={"kind": "playlist"})]
    )
    client = make_client(session)
    monkeypatch.setattr(client, "_discover_client_id", lambda force=False: "1" * 32)

    assert client.resolve("https://soundcloud.com/a/sets/b") == {"kind": "playlist"}
    assert session.calls[0][1]["client_id"] == DUMMY_CLIENT_ID
    assert session.calls[1][1]["client_id"] == "1" * 32


def test_public_playback_fallback_preserves_the_working_account(monkeypatch):
    """A refused login costs one more request, once: no new client ID, and the next reads go without it."""
    client, session, rejected = account_client(monkeypatch, "good", [
        FakeResponse(401), FakeResponse(200, payload=[{"id": 1}]), FakeResponse(200, payload={"url": "x"}),
        FakeResponse(200, payload={"id": 7}), FakeResponse(200, payload=[]), FakeResponse(200, payload=[{"id": 2}])])
    doubts = []
    client._on_token_refused = lambda: doubts.append(1)

    assert client.fetch_track(1) == {"id": 1}
    assert client.authorize(f"{soundcloud.API_ROOT}/media/1") == {"url": "x"}
    assert client._get("/me") == {"id": 7}
    assert client.fetch_track(2) == {"id": 2}, "a private track is asked for with the login"
    auth = {"Authorization": "OAuth good"}
    assert [call[2].get("headers") for call in session.calls] == [auth, None, None, auth, None, auth]
    assert {call[1]["client_id"] for call in session.calls} == {DUMMY_CLIENT_ID}
    assert rejected == [] and doubts == [1] and client.oauth_token == "good"


def test_a_stale_client_id_is_still_found_out_when_the_login_is_refused(monkeypatch):
    client, session, _rejected = account_client(monkeypatch, "good", [
        FakeResponse(401), FakeResponse(401), FakeResponse(200, payload=[{"id": 1}])])

    assert client.fetch_track(1) == {"id": 1}
    assert [(call[1]["client_id"], bool(call[2].get("headers"))) for call in session.calls] == [
        (DUMMY_CLIENT_ID, True), (DUMMY_CLIENT_ID, False), ("1" * 32, True)]
    assert not client._reads_without_login


@pytest.mark.parametrize("status", [200, 401, 503])
def test_the_account_itself_says_whether_a_refused_login_expired(monkeypatch, status):
    from dj_digger import auth
    from dj_digger.services.runtime import ApplicationServices

    monkeypatch.setattr(auth, "get_stored_token", lambda: "saved")
    monkeypatch.setattr(SoundCloudClient, "_discover_client_id", lambda self, force=False: DUMMY_CLIENT_ID)
    session = FakeSession([FakeResponse(401), FakeResponse(200, payload=[{"id": 1}])]
                          + [FakeResponse(status, payload={"id": 7})] * (2 if status == 401 else 1))
    monkeypatch.setattr(soundcloud, "create_requests_session", lambda **_options: session)
    said = []
    with ApplicationServices() as services:
        services.on_token_refused, services.on_token_rejected = lambda: said.append("doubt"), lambda: said.append("expired")
        services.client.fetch_track(1)
        assert said == ["doubt"]
        assert services.check_login() is (status != 401)
        assert said == ["doubt"] + ["expired"] * (status == 401)
        if status == 401:
            assert services.check_login() is False and not session.responses, "nothing left to ask about"


@pytest.mark.parametrize("status", [401, 403, 503])
def test_only_an_unauthorized_account_check_reports_session_expiry(monkeypatch, status):
    client, _session, rejected = account_client(monkeypatch, "saved", [
        FakeResponse(401), FakeResponse(status), FakeResponse(200, payload=[{"id": 2}])])

    with pytest.raises(SoundCloudError, match=str(status)):
        client._get("/me")
    assert client.fetch_track(2) == {"id": 2}
    assert rejected == ([1] if status == 401 else [])
    assert client.oauth_token == (None if status == 401 else "saved")


def test_a_login_is_kept_when_soundcloud_refuses_the_request_without_it_too(monkeypatch):
    client, _session, rejected = account_client(monkeypatch, "good", [FakeResponse(401)] * 4)

    with pytest.raises(SoundCloudError, match="401"):
        client.fetch_track(1)
    assert rejected == [] and client.oauth_token == "good"


@pytest.mark.parametrize("status,message", [(302, "redirected"), (404, "private"), (500, "500")])
def test_request_explains_http_errors(status, message):
    client = make_client(FakeSession([FakeResponse(status)]))
    with pytest.raises(SoundCloudError, match=message):
        client.resolve("https://soundcloud.com/a/sets/b")


def test_client_id_regex_matches_both_bundle_styles():
    assert soundcloud.CLIENT_ID_RE.search('client_id:"' + "a" * 32 + '"').group(1) == "a" * 32
    assert soundcloud.CLIENT_ID_RE.search("client_id=" + "b" * 32).group(1) == "b" * 32


def test_api_token_is_current_and_environment_has_priority(monkeypatch):
    saved = {"token": "first"}
    monkeypatch.delenv("SOUNDCLOUD_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(soundcloud.auth, "get_stored_token", lambda: saved["token"])
    session = FakeSession([FakeResponse(payload={}) for _ in range(3)])
    client = SoundCloudClient(session=session, client_id=DUMMY_CLIENT_ID)
    client._get("/tracks/1")
    saved["token"] = "second"
    client._get("/tracks/1")
    monkeypatch.setenv("SOUNDCLOUD_OAUTH_TOKEN", "environment")
    client._get("/tracks/1")
    assert [kwargs["headers"]["Authorization"] for _, _, kwargs in session.calls] == [
        "OAuth first", "OAuth second", "OAuth environment",
    ]
    assert all(kwargs["allow_redirects"] is False for _, _, kwargs in session.calls)


@pytest.mark.parametrize("url", ["https://api-v2.soundcloud.com.evil.test/tracks/1", "https://evil-soundcloud.com/tracks/1",
                                 "http://api-v2.soundcloud.com/tracks/1", "https://user@api-v2.soundcloud.com/tracks/1",
                                 "https://api-v2.soundcloud.com:8443/tracks/1"])
def test_api_rejects_foreign_target_before_reading_credentials(url, monkeypatch):
    def forbidden():
        raise AssertionError("credentials read before validating target")
    monkeypatch.setattr(soundcloud.auth, "get_stored_token", forbidden)
    session = FakeSession([])
    client = SoundCloudClient(session=session, client_id=DUMMY_CLIENT_ID)
    with pytest.raises(SoundCloudError, match="untrusted"):
        client._request(url)
    assert session.calls == []


def test_each_gate_transfer_gets_its_own_session_without_api_credentials(tmp_path, monkeypatch):
    api = FakeSession([])
    created = []

    def session_factory():
        session = DownloadSession(DownloadResponse([b"audio"]))
        created.append(session)
        return session

    monkeypatch.setattr(soundcloud, "create_requests_session", session_factory)
    client = SoundCloudClient(session=api, client_id=DUMMY_CLIENT_ID, oauth_token="private")
    track = Track(id=1, title="test", permalink_url="https://soundcloud.com/a/1", downloadable=True, has_downloads_left=True, download_url="https://cdn.example/file.wav")
    for _ in range(2):
        client.download_track(track, tmp_path)
    assert len(created) == 2
    assert api.calls == []
    assert all(session.calls[0][1] == {} for session in created)


def test_reposts_use_stream_and_preserve_wrapped_track_order(monkeypatch):
    client = make_client()
    monkeypatch.setattr(client, 'resolve', lambda url: {'kind': 'user', 'id': 7, 'username': 'Artist'})
    requested = []
    def first(path, **params):
        requested.append(path)
        return {'collection': [{'type': 'track-repost', 'track': track_payload(2)},
                               {'type': 'playlist-repost', 'playlist': {}}],
                'next_href': 'https://api-v2.soundcloud.com/stream/users/7/reposts?cursor=a'}
    monkeypatch.setattr(client, '_get', first)
    monkeypatch.setattr(client, '_request', lambda url: {'collection': [{'track': track_payload(1)}]})
    crate = client.collect('https://soundcloud.com/artist/reposts')
    assert requested == ['/stream/users/7/reposts']
    assert [track.id for track in crate.tracks] == [2, 1]


def test_repeated_collection_page_fails_instead_of_returning_a_complete_crate(monkeypatch):
    client = make_client()
    page = {'collection': [{'track': track_payload(1)}],
            'next_href': 'https://api-v2.soundcloud.com/users/7/likes?cursor=a'}
    monkeypatch.setattr(client, '_get', lambda *a, **k: page)
    monkeypatch.setattr(client, '_request', lambda *a, **k: page)
    with pytest.raises(SoundCloudError, match='pagination repeated'):
        client._paginate('/users/7/likes')
    assert len(client._paginate('/users/7/likes', limit=1)[0]) == 1


@pytest.mark.parametrize(('count', 'next_href', 'partial'), [(2, None, False), (2, 'next', True), (3, None, True)])
def test_limit_at_page_boundary(monkeypatch, count, next_href, partial):
    client = make_client()
    page = dict(collection=[track_payload(i) for i in range(1, count + 1)], next_href=next_href)
    monkeypatch.setattr(client, '_get', lambda *args, **kwargs: page)
    tracks, sliced = client._paginate('/users/1/tracks', limit=2)
    assert [t.id for t in tracks] == [1, 2] and sliced == partial
    del page['next_href']
    assert client._paginate('/users/1/tracks', limit=2)[1]


@pytest.mark.parametrize("outcome", [401, 403, 200, "timeout", "switch", "cancel", "refresh", "anonymous"])
def test_manual_playback_import_checks_only_the_original_session(monkeypatch, outcome):
    import requests

    from dj_digger import auth
    from dj_digger.services.collection import DigOptions
    from dj_digger.services.runtime import ApplicationServices

    token = None if outcome == "anonymous" else "saved"
    monkeypatch.setattr(auth, "get_stored_token", lambda: token)
    monkeypatch.setattr(SoundCloudClient, "_discover_client_id", lambda self, force=False: "fresh" if force else "old")
    resolve = FakeSession([FakeResponse(404)])
    cancel = threading.Event()
    rejected = []
    with ApplicationServices() as services:
        services.on_token_rejected = lambda: rejected.append(True)
        account = FakeSession([FakeResponse(401), FakeResponse(outcome if isinstance(outcome, int) else 401)])

        original_get = account.get

        def get(url, **kwargs):
            response = original_get(url, **kwargs)
            if outcome == "timeout":
                raise requests.Timeout()
            if not account.responses:
                if outcome == "switch":
                    services.adopt_login("other")
                if outcome == "cancel":
                    cancel.set()
            return response

        account.get = get
        monkeypatch.setattr(soundcloud, "create_requests_session", lambda: account)
        client = services.client
        monkeypatch.setattr(soundcloud, "create_requests_session", lambda: resolve)
        url = "https://soundcloud.com/discover/sets/your-playback::sample:2026-liked-by"
        error = Cancelled if outcome in ("cancel", "switch") else SoundCloudError
        with pytest.raises(error) as failure:
            services.collection.collect(url, DigOptions(manual_import=outcome != "refresh"),
                                        None, "none", None, cancel, None)
        if error is SoundCloudError:
            assert "404" in str(failure.value)
        assert [call[0] for call in resolve.calls] == [soundcloud.API_ROOT + "/resolve"]
        ids = [] if outcome in ("anonymous", "refresh") else ["old"] if outcome == "timeout" else ["old", "fresh"]
        assert [(url, params["client_id"], kwargs["headers"]) for url, params, kwargs in account.calls] == [
            (soundcloud.API_ROOT + "/me", cid, {"Authorization": "OAuth saved"}) for cid in ids
        ]
        assert rejected == ([True] if outcome == 401 else [])
        assert client.oauth_token == (None if outcome == 401 else token)


@pytest.mark.parametrize("personal", [True, False])
def test_track_and_ordinary_playlist_404_skip_account_check(monkeypatch, personal):
    from dj_digger import auth
    from dj_digger.services.collection import DigOptions
    from dj_digger.services.runtime import ApplicationServices

    monkeypatch.setattr(auth, "get_stored_token", lambda: "saved")
    monkeypatch.setattr(SoundCloudClient, "_discover_client_id", lambda self: DUMMY_CLIENT_ID)
    session = FakeSession([FakeResponse(404)])
    path = "artist/sets/missing"
    if personal:
        path = "discover/sets/your-playback::sample:2026-liked-by"
        session.responses.insert(0, FakeResponse(200, payload={"kind": "playlist", "tracks": [{"id": 1}]}))
    monkeypatch.setattr(soundcloud, "create_requests_session", lambda: session)
    with ApplicationServices() as services, pytest.raises(SoundCloudError, match="404"):
        services.collection.collect("https://soundcloud.com/" + path, DigOptions(manual_import=True),
                                    None, "none", None, threading.Event(), None)
    assert all(url != soundcloud.API_ROOT + "/me" for url, *_ in session.calls)
