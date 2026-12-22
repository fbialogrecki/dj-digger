import base64
import hashlib
import json
import os
import socket
import threading
from http.client import HTTPConnection
from urllib.parse import parse_qs, urlsplit

import pytest

from dj_digger.models import Cancelled
from dj_digger.services import youtube_auth as auth


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "config_dir", lambda: tmp_path)
    path = tmp_path / "youtube-client.json"
    path.write_text(json.dumps({"installed": {"client_id": "test.apps.googleusercontent.com",
                                             "client_secret": "fixture",
                                             "token_uri": "https://invalid.invalid"}}), encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setattr(auth, "request", lambda *a: pytest.fail("unexpected request"))
    return path


@pytest.mark.parametrize("result", ["code=abc", "error=access_denied", "cancel"])
def test_loopback(client, monkeypatch, result):
    if result == "code=abc":
        client.unlink()
        bundled = client.with_name("youtube-desktop-id.json")
        bundled.write_text(json.dumps({"client_id": "test.apps.googleusercontent.com"}), encoding="utf-8")
        monkeypatch.setattr(auth, "_BUNDLED_CLIENT", bundled)
    cancel = threading.Event()
    calls = []
    replies = []

    def browser(url):
        params = parse_qs(urlsplit(url).query)
        assert params["scope"] == [auth._SCOPE] and params["code_challenge_method"] == ["S256"]
        assert "client_secret" not in params
        target = urlsplit(params["redirect_uri"][0])
        assert target.hostname == "127.0.0.1" and target.path == "/"

        def callback():
            answer = "state=" + params["state"][0] + "&"
            # A page that points its own name at this computer sends that name as the Host.
            for host, field in (("evil.example", answer + "code=x"), (None, "state=wrong&code=x"), (None, answer + result)):
                connection = HTTPConnection(target.hostname, target.port, timeout=3)
                if field == answer + "cancel":
                    cancel.set()
                    connection.close()
                    return
                connection.request("GET", "/?" + field, headers={"Host": host} if host else {})
                response = connection.getresponse()
                replies.append((response.status, response.read()))
                connection.close()

        def request(route, data):
            assert route == "token" and data["code"] == "abc"
            assert "client_secret" not in data
            assert params["client_id"] == [data["client_id"]]
            digest = hashlib.sha256(data["code_verifier"].encode()).digest()
            assert params["code_challenge"] == [base64.urlsafe_b64encode(digest).decode().rstrip("=")]
            with pytest.raises(OSError):
                socket.create_connection((target.hostname, target.port), timeout=1)
            calls.append(route)
            return dict(access_token="fake", token_type="Bearer", expires_in=4000, scope=auth._SCOPE)

        monkeypatch.setattr(auth, "request", request)
        thread = threading.Thread(target=callback)
        threads.append(thread)
        thread.start()

    threads = []
    try:
        if result == "code=abc":
            assert auth.authorize(browser, callback_text="ok") == ("fake", 3600)
            assert calls == ["token"]
        else:
            with pytest.raises(Cancelled if result == "cancel" else auth.YouTubeError, match=None if result == "cancel" else "denied"):
                auth.authorize(browser, cancel=cancel, error_text="bad")
            assert not calls
    finally:
        for thread in threads:
            thread.join()
    assert [status for status, _ in replies[:2]] == [400, 400]
    if result != "cancel":
        assert replies[2] == ((200, b"ok") if calls else (400, b"bad"))


def test_private_client_and_safe_browser_error(client):
    with pytest.raises(auth.YouTubeError, match="^browser$"):
        auth.authorize(lambda url: (_ for _ in ()).throw(ValueError(url)))
    client.write_text('{"web":{}}', encoding="utf-8")
    with pytest.raises(auth.YouTubeError, match="client"):
        auth.authorize(lambda _: pytest.fail("opened"))


@pytest.mark.parametrize("status,payload,code", [
    (302, b"{}", "unavailable"), (403, b'{"error":"quotaExceeded"}', "quota"),
    (401, b"secret", "expired"), (200, b"x" * 65537, "limit"), (500, b"", "offline"),
], ids=["redirect", "quota", "expired", "too-large", "offline"])
def test_transport(monkeypatch, status, payload, code):
    class Response:
        def __init__(self, host, timeout):
            assert host == "oauth2.googleapis.com" and timeout
            self.status = status

        def request(self, method, path, body, headers):
            assert (method, path, body) == ("POST", "/revoke", "token=fake")

        def getresponse(self):
            return self

        def read(self, size):
            return payload[:size]

        def close(self):
            pass

    monkeypatch.setattr(auth, "HTTPSConnection", Response)
    with pytest.raises(auth.YouTubeError, match=f"^{code}$"):
        auth.request("revoke", {"token": "fake"})


def test_packaged_client(client, monkeypatch):
    from scripts.prepare_youtube_client import prepare

    bundled = client.with_name("youtube-desktop-id.json")
    monkeypatch.setattr(auth, "_BUNDLED_CLIENT", bundled)
    installed = {"client_id": "test.apps.googleusercontent.com"}
    prepare(installed["client_id"], bundled)
    assert json.loads(bundled.read_bytes()) == installed
    bundled.chmod(0o644)
    client.write_text('{"installed":{"client_id":"override.apps.googleusercontent.com","client_secret":"fixture"}}', encoding="utf-8")
    assert auth._client() == {"client_id": "override.apps.googleusercontent.com", "client_secret": "fixture"}
    if os.name == "posix":
        client.chmod(0o644)
        with pytest.raises(auth.YouTubeError, match="^client$"):
            auth._client()
        client.chmod(0o600)
    client.write_text("{}", encoding="utf-8")
    with pytest.raises(auth.YouTubeError, match="^client$"):
        auth._client()
    client.unlink()
    assert auth._client() == installed
    bundled.unlink()
    with pytest.raises(auth.YouTubeError, match="^client$"):
        auth.authorize(lambda _: pytest.fail("opened"))


def test_build_id_optional_and_validated(tmp_path):
    from scripts.prepare_youtube_client import prepare

    bundled = tmp_path / "youtube-desktop-id.json"
    prepare("", bundled)
    assert not bundled.exists()
    for bad in ("web", "test.apps.googleusercontent.com\n", '{"client_secret":"fixture"}'):
        with pytest.raises(auth.YouTubeError, match="^client$"):
            prepare(bad, bundled)
        assert not bundled.exists()


def test_bundled_secret_rejected(client, monkeypatch):
    bundled = client.rename(client.with_name("youtube-desktop-id.json"))
    bundled.write_text(json.dumps({"client_id": "test.apps.googleusercontent.com", "client_secret": "fixture"}), encoding="utf-8")
    monkeypatch.setattr(auth, "_BUNDLED_CLIENT", bundled)
    with pytest.raises(auth.YouTubeError, match="^client$"):
        auth._client()
