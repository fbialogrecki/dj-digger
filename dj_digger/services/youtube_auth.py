"""Desktop authorization and fixed-destination HTTPS transport. Worker thread only."""

import base64
import hashlib
import json
import os
import re
import secrets
import socket
import stat
import time
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from ..models import check_cancelled
from ..paths import config_dir

_BUNDLED_CLIENT = Path(__file__).with_name("youtube-desktop.json")
_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
_ROUTES = {
    "token": ("oauth2.googleapis.com", "/token"),
    "revoke": ("oauth2.googleapis.com", "/revoke"),
    **{name: ("www.googleapis.com", "/youtube/v3/" + name)
       for name in ("playlists", "playlistItems", "videos")},
}


class YouTubeError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def request(route, params, token=None):
    """No environment proxies, cookies, redirect handling, retries or request logging."""
    host, path = _ROUTES[route]
    connection = HTTPSConnection(host, timeout=12)
    limit = 2 ** 21 if token else 65536
    try:
        if token:
            connection.request("GET", path + "?" + urlencode(params),
                               headers={"Authorization": "Bearer " + token})
        else:
            connection.request("POST", path, urlencode(params),
                               {"Content-Type": "application/x-www-form-urlencoded"})
        response = connection.getresponse()
        raw = response.read(limit + 1)
        if response.status == 401:
            raise YouTubeError("expired")
        if response.status == 429:
            raise YouTubeError("quota")
        if response.status >= 500:
            raise YouTubeError("offline")
        if len(raw) > limit:
            raise YouTubeError("limit")
        if route == "revoke" and response.status == 200:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise YouTubeError("incomplete")
        if response.status != 200:
            if route == "token":
                raise YouTubeError("expired" if data.get("error") == "invalid_grant" else "client")
            if response.status == 403 and any(reason in raw for reason in (
                b'"quotaExceeded"', b'"dailyLimitExceeded"', b'"rateLimitExceeded"', b'"userRateLimitExceeded"'
            )):
                raise YouTubeError("quota")
            raise YouTubeError("unavailable")
        return data
    except (OSError, HTTPException):
        raise YouTubeError("offline") from None
    except (ValueError, RecursionError):
        raise YouTubeError("incomplete") from None
    finally:
        connection.close()


def _client():
    try:
        return read_client(config_dir() / "youtube-client.json")
    except FileNotFoundError:
        try:
            return read_client(_BUNDLED_CLIENT, bundled=True)
        except FileNotFoundError:
            raise YouTubeError("client") from None


def read_client(path, *, bundled=False, packaging=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise
    except OSError:
        raise YouTubeError("client") from None
    try:
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536 or (
            not bundled and os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077)
        ):
            raise YouTubeError("client")
        with path.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise YouTubeError("client")
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise YouTubeError("client")
        data = json.loads(raw)
        installed = data["installed"]
        if packaging and (set(data) != {"installed"} or set(installed) - {
            "client_id", "client_secret", "project_id", "auth_uri", "token_uri",
            "auth_provider_x509_cert_url", "redirect_uris",
        }):
            raise YouTubeError("client")
        client_id = installed["client_id"]
        secret = installed["client_secret"]
        if (re.fullmatch(r"[a-zA-Z0-9_-]{1,256}\.apps\.googleusercontent\.com", client_id)
                and re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", secret)):
            return {"client_id": client_id, "client_secret": secret}
    except (ValueError, KeyError, TypeError, RecursionError, OSError):
        pass
    raise YouTubeError("client")


def _callback(peer, address, state, deadline, cancel):
    raw = bytearray()
    while b"\r\n\r\n" not in raw:
        check_cancelled(cancel)
        if time.monotonic() >= deadline:
            return None
        try:
            part = peer.recv(16384 - len(raw))
        except TimeoutError:
            continue
        if not part:
            return None
        raw.extend(part)
    try:
        first, *headers = raw.decode("ascii").split("\r\n")
        method, target, version = first.split(" ")
        hosts = [h.partition(":")[2].strip() for h in headers if h.lower().startswith("host:")]
        if (hosts != [address] or method != "GET" or version != "HTTP/1.1"
                or not target.startswith("/?") or "#" in target):
            return None
        fields = parse_qs(urlsplit(target).query, keep_blank_values=True, max_num_fields=24)
        if fields.get("state") != [state]:
            return None
        if "error" in fields:
            return ""
        code, = fields["code"]
        return code if code.isascii() and code.isprintable() else ""
    except (KeyError, ValueError):
        return None


def _receive(listener, address, state, cancel, callback_text, error_text):
    deadline = time.monotonic() + 180
    listener.settimeout(0.25)
    while time.monotonic() < deadline:
        check_cancelled(cancel)
        try:
            peer, _ = listener.accept()
        except TimeoutError:
            continue
        with peer:
            peer.settimeout(0.25)
            try:
                code = _callback(peer, address, state, min(deadline, time.monotonic() + 2), cancel)
            except OSError:
                continue
            body = (callback_text if code else error_text).encode("utf-8")[:8192]
            status = b"200 OK" if code else b"400 Bad Request"
            try:
                peer.sendall(b"HTTP/1.1 " + status + b"\r\nContent-Type: text/plain; charset=utf-8\r\n"
                             b"Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
                             b"X-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n" + body)
            except OSError:
                pass
            if code:
                return code
            if code == "":
                raise YouTubeError("denied")
    raise YouTubeError("timeout")


def authorize(open_browser, *, cancel=None, callback_text="", error_text=""):
    check_cancelled(cancel)
    client = _client()
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(4)
            address = f"127.0.0.1:{listener.getsockname()[1]}"
            redirect = "http://" + address + "/"
            url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
                "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
                "scope": _SCOPE, "state": state, "code_challenge_method": "S256",
                "code_challenge": challenge, "access_type": "online",
            })
            try:
                opened = open_browser(url)
            except Exception:
                raise YouTubeError("browser") from None
            if opened is False:
                raise YouTubeError("browser")
            code = _receive(listener, address, state, cancel, callback_text, error_text)
    except OSError:
        raise YouTubeError("callback") from None
    check_cancelled(cancel)
    data = request("token", dict(client, redirect_uri=redirect, grant_type="authorization_code",
                                 code=code, code_verifier=verifier))
    token = data.get("access_token")
    lifetime = data.get("expires_in")
    if (data.get("token_type") != "Bearer" or data.get("scope") != _SCOPE
            or not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9._~+/=-]{1,8192}", token)
            or type(lifetime) is not int or lifetime <= 0):
        raise YouTubeError("denied")
    return token, min(3600, lifetime)
