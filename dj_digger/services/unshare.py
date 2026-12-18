"""One worker-owned SoundCloud repost review. Nothing is persisted."""

import json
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
from .opening import soundcloud_track_url
from .soundcloud_playlists import account_profile

_API = "https://api.soundcloud.com"
_LIST = _API + "/me/reposts/tracks"
_FIRST = _LIST + "?linked_partitioning=true&limit=200"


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
    origin: str


@dataclass(frozen=True)
class Review:
    account_id: int
    username: str
    items: tuple[Repost, ...]
    existing_count: int = 0

    @property
    def automatic_ids(self) -> tuple[int, ...]:
        # No current gate returns authenticated account + track mutation receipts.
        # Neither an OAuth grant nor a new repost proves which actor created it.
        return ()


@dataclass(frozen=True)
class Result:
    removed: tuple[int, ...]
    unknown: tuple[int, ...]
    remaining: tuple[int, ...]
    reason: str = ""


def browser_url(track: Track) -> str:
    """Only for an explicit handoff. Never drive a control on the page."""
    if track.provider == "soundcloud" and not track.local_id:
        return soundcloud_track_url(track.permalink_url) or ""
    return ""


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
        self._baseline = None
        self._username = ""
        self._candidates = None

    def _check(self, cancel):
        if cancel.is_set():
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
                raise UnshareError("session")
        if cancel.is_set():
            raise UnshareError("cancelled")
        return token

    def _account(self, cancel):
        profile = _request("GET", _API + "/me", self._check(cancel))
        if _identifier(profile, "users") != self._owner:
            raise UnshareError("account")
        username = repost_label(profile.get("username"))
        if not username:
            raise UnshareError("incomplete")
        self._check(cancel)
        if self._username and username != self._username:
            raise UnshareError("account")
        self._username = username

    def _snapshot(self, cancel, origin="unknown"):
        rows, seen = {}, set()
        total = None
        url = _FIRST
        while url:
            if url in seen or len(seen) >= 500:
                raise UnshareError("incomplete")
            seen.add(url)
            self._account(cancel)
            page = _request("GET", url, self._check(cancel))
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
                    origin,
                )
            url = _next(page.get("next_href"), len(rows))
            if "has_more" in page and page["has_more"] is not bool(url):
                raise UnshareError("incomplete")
            if url and (not items or total is not None and len(rows) >= total):
                raise UnshareError("incomplete")
            if not url and total is not None and len(rows) != total:
                raise UnshareError("incomplete")
        self._account(cancel)
        return rows

    def _start(self, cancel, origin):
        if self._pinned is not None:
            raise UnshareError("session")
        self._check(cancel)
        try:
            self._owner, _ = account_profile(self._pinned[0])
        except Exception:
            raise UnshareError("account") from None
        return self._snapshot(cancel, origin)

    def manual(self, tracks: Iterable[Track], cancel: Event) -> Review:
        selected = {(t.id, browser_url(t)) for t in tracks if type(t.id) is int and t.id > 0}
        rows = self._start(cancel, "selected")
        self._candidates = {k: v for k, v in rows.items() if v.url and (k, v.url) in selected}
        return Review(self._owner, self._username, tuple(self._candidates.values()))

    def before(self, cancel: Event) -> None:
        self._baseline = set(self._start(cancel, "unknown"))

    def after(self, cancel: Event) -> Review:
        baseline, self._baseline = self._baseline, None
        if baseline is None:
            raise UnshareError("incomplete")
        rows = self._snapshot(cancel)
        self._candidates = {k: v for k, v in rows.items() if v.url and k not in baseline}
        return Review(
            self._owner,
            self._username,
            tuple(self._candidates.values()),
            len(baseline & rows.keys()),
        )

    def remove(
        self,
        ids: Iterable[int],
        cancel: Event,
        consent: Callable[[], bool],
        progress: Callable[[int, int], None] | None = None,
    ) -> Result:
        """Consume this review once. Remaining means no DELETE was dispatched."""
        candidates, self._candidates = self._candidates, None
        ids = tuple(ids)
        if (
            not candidates
            or not ids
            or any(type(i) is not int or i not in candidates for i in ids)
            or len(set(ids)) != len(ids)
        ):
            return Result((), (), ids, "selection")
        removed = []
        attempted = ()
        deadline = 0
        try:
            rows = self._snapshot(cancel)
            for i, key in enumerate(ids):
                if key not in rows or rows[key].url != candidates[key].url:
                    raise UnshareError("unconfirmed")
                while (delay := deadline - time.monotonic()) > 0:
                    self._check(cancel)
                    time.sleep(min(delay, 0.1))
                # Consent is a local predicate. Recheck it after the blocking account read.
                self._check(cancel)
                if consent() is not True:
                    raise UnshareError("consent")
                self._account(cancel)
                with auth.credential_guard():
                    token = self._check(cancel)
                    if consent() is not True:
                        raise UnshareError("consent")
                    self._check(cancel)
                    attempted = (key,)
                    try:
                        _request("DELETE", f"{_API}/reposts/tracks/soundcloud:tracks:{key}", token)
                        failure = ""
                    except UnshareError as exc:
                        failure = exc.code
                deadline = time.monotonic() + 1
                rows = self._snapshot(cancel)
                if key in rows:
                    raise UnshareError(failure or "unconfirmed")
                removed.append(key)
                attempted = ()
                if progress:
                    progress(i + 1, len(ids))
                if failure:
                    raise UnshareError(failure)
        except UnshareError as exc:
            return Result(tuple(removed), attempted, ids[len(removed) + len(attempted) :], exc.code)
        return Result(tuple(removed), (), ())
