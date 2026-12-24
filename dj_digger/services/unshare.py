"""Undo the selected SoundCloud reposts of the signed-in account. Nothing is persisted."""

import json
import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from hashlib import sha256
from threading import Event
from urllib.parse import parse_qsl, urlencode

import requests

from .. import auth
from ..models import Track
from ..soundcloud_errors import SoundCloudLoginRequired
from .opening import soundcloud_track_url
from .soundcloud_playlists import account_profile

_API = "https://api.soundcloud.com"
_LIST = _API + "/me/reposts/tracks"
_FIRST = _LIST + "?linked_partitioning=true&limit=200"
LOGGER = logging.getLogger(__name__)


class UnshareError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Repost:
    id: int
    title: str
    artist: str
    url: str


@dataclass(frozen=True)
class Result:
    """``removed`` is absent from the final read; ``unknown`` was sent without that proof; ``remaining`` never went out."""

    removed: tuple[Repost, ...]
    unknown: tuple[Repost, ...]
    remaining: tuple[Repost, ...]
    reason: str = ""
    confirmed: bool = True  # False when the final read failed


def _identifier(row, kind):
    if not isinstance(row, dict) or "error" in row or "errors" in row:
        raise UnshareError("incomplete")
    urn = row.get("urn")
    if not isinstance(urn, str) or not re.fullmatch(rf"soundcloud:{kind}:[1-9][0-9]{{0,18}}", urn):
        raise UnshareError("incomplete")
    value = int(urn.rsplit(":", 1)[1])
    if "id" in row and (type(row["id"]) is not int or row["id"] != value):
        raise UnshareError("incomplete")
    return value


def repost_label(value):
    if not isinstance(value, str):
        return ""
    return "".join(c if c.isprintable() else " " for c in value[:256]).strip()


def _next(href, count):
    if href is None:
        return None
    if not isinstance(href, str) or not href.startswith(_LIST + "?") or len(href) > 4096:
        raise UnshareError("incomplete")
    try:
        pairs = parse_qsl(
            href[len(_LIST) + 1 :],
            keep_blank_values=True,
            strict_parsing=True,
            errors="strict",
            max_num_fields=5,
        )
    except ValueError:
        raise UnshareError("incomplete") from None
    params = dict(pairs)
    if (
        len(params) != len(pairs)
        or params.keys() - {"limit", "page_size", "linked_partitioning", "cursor", "offset"}
        or params.get("linked_partitioning", "true") != "true"
        or params.get("limit", "200") != "200"
        or params.get("page_size", "200") != "200"
        or ("cursor" in params) == ("offset" in params)
        or params.get("offset", str(count)) != str(count)
        or not re.fullmatch(r"[a-zA-Z0-9._~:/+=-]+", params.get("cursor", "0"))
    ):
        raise UnshareError("incomplete")
    # The server controls only the pagination value, never the request destination.
    key = "cursor" if "cursor" in params else "offset"
    return _FIRST + "&" + urlencode({key: params[key]})


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise UnshareError("incomplete")
    return fields


def _request(method, url, token):
    # No inherited GET retries, .netrc, redirects or cross-request cookies.
    try:
        with requests.Session() as session:
            session.trust_env = False
            headers = {"Authorization": f"OAuth {token}", "Accept": "application/json"}
            with session.request(
                method, url, headers=headers, allow_redirects=False, timeout=10, stream=True
            ) as response:
                if response.status_code != 200:
                    raise UnshareError(
                        {401: "session", 429: "rate_limit"}.get(response.status_code, "unavailable")
                    )
                if method == "GET":
                    data = bytearray()
                    for chunk in response.iter_content(65536):
                        data.extend(chunk)
                        if len(data) > 8_000_000:
                            raise UnshareError("incomplete")
                    return json.loads(data, object_pairs_hook=_unique_fields)
    except requests.RequestException:
        raise UnshareError("unavailable") from None
    except (ValueError, RecursionError):
        raise UnshareError("incomplete") from None


class Unshare:
    def __init__(self, client: Callable):
        self._client = client
        self._pinned = None
        self._route_ids = {}
        self._username = ""

    def _check(self):
        if self._stopped():
            raise UnshareError("cancelled")
        with auth.credential_guard():
            client = self._client()
            token = client.oauth_token
            if not isinstance(token, str) or not token:
                raise UnshareError("session")
            current = (client, auth.credential_revision(), sha256(token.encode()).digest())
            if self._pinned is None:
                self._pinned = current
            elif current != self._pinned:
                raise UnshareError("account")
        if self._stopped():
            raise UnshareError("cancelled")
        return token

    def _account(self):
        profile = _request("GET", _API + "/me", self._check())
        if _identifier(profile, "users") != self._owner:
            raise UnshareError("account")
        username = repost_label(profile.get("username"))
        if not username:
            raise UnshareError("incomplete")
        self._check()
        if self._username and username != self._username:
            raise UnshareError("account")
        self._username = username

    def _snapshot(self):
        rows, seen = {}, set()
        total = None
        url = _FIRST
        while url:
            if url in seen or len(seen) >= 500:
                raise UnshareError("incomplete")
            seen.add(url)
            self._account()
            page = _request("GET", url, self._check())
            items = page.get("collection") if isinstance(page, dict) else None
            if (
                not isinstance(items, list)
                or len(items) > 200
                or "error" in page
                or "errors" in page
            ):
                raise UnshareError("incomplete")
            if page.get("partial", False) is not False:
                raise UnshareError("incomplete")
            if "total" in page:
                if type(page["total"]) is not int or total not in (None, page["total"]):
                    raise UnshareError("incomplete")
                total = page["total"]
            for row in items:
                key = _identifier(row, "tracks")
                user = row.get("user")
                if key in rows or row.get("kind", "track") != "track":
                    raise UnshareError("incomplete")
                route = soundcloud_track_url(row.get("permalink_url"))
                if route and self._route_ids.setdefault(route, key) != key:
                    raise UnshareError("incomplete")
                rows[key] = Repost(
                    key,
                    repost_label(row.get("title")),
                    repost_label(user.get("username")) if isinstance(user, dict) else "",
                    route if route and row.get("sharing", "public") == "public" else "",
                )
            url = _next(page.get("next_href"), len(rows))
            if "has_more" in page and page["has_more"] is not bool(url):
                raise UnshareError("incomplete")
            if url and (not items or total is not None and len(rows) >= total):
                raise UnshareError("incomplete")
            if not url and total is not None and len(rows) != total:
                raise UnshareError("incomplete")
        self._account()
        return rows

    def undo(
        self,
        tracks: Iterable[Track],
        cancel: Event,
        current: Callable[[], bool],
        progress: Callable[..., None],
    ) -> Result:
        """Remove the selected reposts this account has, one attempt each, then read the list again."""
        self._stopped = lambda: cancel.is_set() or not current()
        selected = {
            (t.id, soundcloud_track_url(t.permalink_url))
            for t in tracks
            if t.provider == "soundcloud" and not t.local_id and type(t.id) is int
        }
        todo, sent, reason, deadline = (), [], "", 0
        progress("unshare_read")
        try:
            self._check()
            try:
                self._owner, _ = account_profile(self._pinned[0])
            except (SoundCloudLoginRequired, ValueError):
                raise UnshareError("session") from None
            rows = self._snapshot()
            todo = tuple(r for r in rows.values() if r.url and (r.id, r.url) in selected)
            if not todo and rows.keys() & {key for key, _ in selected}:
                raise UnshareError("skipped")  # reposted, but private or at another address than the selected track
            for repost in todo:
                progress("unshare_remove", len(sent), len(todo))
                while (delay := deadline - time.monotonic()) > 0:
                    self._check()
                    time.sleep(min(delay, 0.1))
                self._account()
                with auth.credential_guard():
                    token = self._check()
                    sent.append(repost)
                    _request("DELETE", f"{_API}/reposts/tracks/soundcloud:tracks:{repost.id}", token)
                deadline = time.monotonic() + 1
        except UnshareError as exc:
            reason = exc.code
        except Exception as exc:  # may follow a write, so the final read still runs
            LOGGER.error("Undoing reposts stopped: %s", type(exc).__name__)
            reason = "unavailable"
        remaining = todo[len(sent) :]
        if not sent:
            return Result((), (), remaining, reason)
        progress("unshare_read", len(sent), len(todo))
        # Cancel stops the removals, not the answer about those already sent.
        self._stopped = lambda: not current()
        try:
            left = self._snapshot()
        except Exception:
            return Result((), tuple(sent), remaining, reason, confirmed=False)
        return Result(
            tuple(r for r in sent if r.id not in left),
            tuple(r for r in sent if r.id in left),
            remaining,
            reason,
        )
