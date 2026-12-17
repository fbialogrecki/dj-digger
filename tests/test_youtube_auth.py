import base64
import hashlib
import json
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
                                             "token_uri": "https://invalid.invalid"}}))
    path.chmod(0o600)
    monkeypatch.setattr(auth, "request", lambda *a: pytest.fail("unexpected request"))
    return path


@pytest.mark.parametrize("result", ["code=abc", "error=access_denied", "cancel"])
def test_loopback(client, monkeypatch, result):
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
            for field in ("state=wrong&code=x", "state=" + params["state"][0] + "&" + result):
                connection = HTTPConnection(target.hostname, target.port, timeout=3)
                if result == "cancel" and field.startswith("state=" + params["state"][0]):
                    cancel.set()
                    connection.close()
                    return
                connection.request("GET", "/?" + field)
                response = connection.getresponse()
                replies.append((response.status, response.read()))
                connection.close()

        def request(route, data):
            assert route == "token" and data["code"] == "abc"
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
        threads[0].join()
    assert replies[0][0] == 400
    if result != "cancel":
        assert replies[1] == ((200, b"ok") if calls else (400, b"bad"))


def test_private_client_and_safe_browser_error(client):
    with pytest.raises(auth.YouTubeError, match="^browser$"):
        auth.authorize(lambda url: (_ for _ in ()).throw(ValueError(url)))
    client.write_text('{"web":{}}')
    with pytest.raises(auth.YouTubeError, match="client"):
        auth.authorize(lambda _: pytest.fail("opened"))


@pytest.mark.parametrize("status,payload,code", [
    (302, b"{}", "unavailable"), (403, b'{"error":"quotaExceeded"}', "quota"),
    (401, b"secret", "expired"), (200, b"x" * 65537, "limit"), (500, b"", "offline"),
])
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
