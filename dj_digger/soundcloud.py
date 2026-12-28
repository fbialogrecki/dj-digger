"""Client for SoundCloud's public (but undocumented) api-v2.

Why this exists: a playlist page only renders the first handful of tracks in the
DOM, so the old workflow needed you to scroll to the bottom and save the HTML by
hand. The API does not have that problem - ``/resolve`` returns every track id in
one response, however long the playlist is. Tracks are then hydrated in batches
of 50, which is the server-side cap.

The API needs no account and no key, but it does need a ``client_id`` lifted from
SoundCloud's own JS bundles. That id rotates, so it is cached and re-discovered
whenever a request comes back unauthorised.
"""

import logging
import os
import re
import threading
from collections.abc import Callable, Sequence
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from itertools import batched
from math import isfinite
from pathlib import Path
from typing import Any, Self
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from dj_digger import gate_models

from . import auth, files
from .diagnostics import log_safe_text
from .files import _extension_for, _save_stream, _WebPageNotFile
from .gates import providers as gates
from .http import USER_AGENT, UnsafeRedirect, follow_redirects, is_openable
from .links import host_matches, host_of
from .models import Cancelled, Crate, Track, check_cancelled
from .soundcloud_errors import SoundCloudError, SoundCloudLoginRequired, SoundCloudTokenRejected
from .store_urls import is_free_page

API_ROOT = "https://api-v2.soundcloud.com"
DISCOVER_URL = "https://soundcloud.com/discover"

# The /tracks endpoint answers 400 for more than 50 ids.
HYDRATE_BATCH = 50
PAGE_SIZE = 200

CLIENT_ID_RE = re.compile(r'client_id[=:]"?([A-Za-z0-9]{32})')
ASSET_RE = re.compile(r"https://a-v2\.sndcdn\.com/assets/[^\"']+\.js")

# Two-segment SoundCloud paths that mean "a collection belonging to this user"
# rather than "a track by this user", mapped to their API endpoint.
USER_COLLECTIONS = {"likes": "likes", "tracks": "tracks", "reposts": "reposts"}

LOGGER = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int | None], None]
# The tracks gathered so far, in their final order, so a caller can show an import as it grows.
TracksCallback = Callable[["Crate"], None]




def create_requests_session(max_retries: int = 5, backoff_factor: float = 0.5) -> requests.Session:
    """Return a session that backs off on rate limits and transient failures."""

    retry_strategy = Retry(
        total=max_retries,
        allowed_methods=["HEAD", "GET", "OPTIONS"],
        status_forcelist=[429, 500, 502, 503, 504],
        backoff_factor=backoff_factor,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry_strategy)

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def is_soundcloud_url(value: str) -> bool:
    value = value.strip()
    return is_openable(value) and host_matches(host_of(value), "soundcloud.com")


def _client_id_cache() -> Path:
    cache_dir = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "dj-digger"
    return cache_dir / "client_id.txt"


def split_user_collection(url: str) -> tuple[str | None, str]:
    """Split ``/someone/likes`` into ``("likes", "https://soundcloud.com/someone")``.

    ``/resolve`` does not understand the collection suffixes, so they have to be
    peeled off and turned into a dedicated endpoint call.
    """

    parsed = urlparse(url)
    segments = [segment for segment in parsed.path.split("/") if segment]
    if len(segments) == 2 and segments[1].lower() in USER_COLLECTIONS:
        base = f"{parsed.scheme}://{parsed.netloc}/{segments[0]}"
        return USER_COLLECTIONS[segments[1].lower()], base
    return None, url


def _retry_after(value: str) -> float | None:
    try:
        if value.isascii() and value.isdecimal():
            seconds = float(value)
        else:
            when = parsedate_to_datetime(value)
            seconds = (when.replace(tzinfo=when.tzinfo or UTC) - datetime.now(UTC)).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return None
    return max(0., seconds) if isfinite(seconds) else None


class ResolveNotFound(SoundCloudError):
    """The source URL itself could not be resolved."""


class SoundCloudClient:
    _refresh_statuses = (401, 403)

    def __init__(
        self,
        session: requests.Session | None = None,
        *,
        timeout: float = 20.0,
        client_id: str | None = None,
        oauth_token: str | None = None,
        config=None,
        public_session: requests.Session | None = None,
        on_token_rejected=None,
        on_token_refused=None,
    ) -> None:
        self._session = session or create_requests_session()
        self._public_session = public_session
        self._injected_transfer_session = public_session
        self._timeout = timeout
        self._client_id = client_id
        self._oauth_token = oauth_token
        self._rejected_token: str | None = None
        self._on_token_rejected = on_token_rejected
        # A track or stream read refused the login but worked without it: later ones go without it at once.
        self._reads_without_login = False
        self._on_token_refused = on_token_refused

        self.config = gates.config_or_default(config)

    def close(self) -> None:
        self._session.close()
        if self._public_session is not None and self._public_session is not self._session:
            self._public_session.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    @property
    def client_id(self) -> str:
        if self._client_id is None:
            self._client_id = self._discover_client_id()
        return self._client_id

    def _discover_client_id(self, *, force: bool = False) -> str:
        cache = _client_id_cache()
        if not force:
            try:
                cached = cache.read_text(encoding="utf-8").strip()
            except OSError:
                cached = ""
            if len(cached) == 32:
                LOGGER.debug("Using cached client_id")
                return cached

        LOGGER.debug("Discovering client_id from SoundCloud JS bundles")
        try:
            with closing(self._get_response(DISCOVER_URL, timeout=self._timeout)) as response:
                page = response.text
        except requests.RequestException as exc:
            raise SoundCloudError(f"Could not reach soundcloud.com: {log_safe_text(exc)}") from exc

        # Later bundles carry the API config, so search from the back.
        for asset in sorted(set(ASSET_RE.findall(page)), reverse=True):
            try:
                with closing(self._get_response(asset, timeout=self._timeout)) as response:
                    bundle = response.text
            except requests.RequestException:
                continue
            match = CLIENT_ID_RE.search(bundle)
            if not match:
                continue
            client_id = match.group(1)
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(client_id, encoding="utf-8")
            except OSError as exc:
                LOGGER.debug("Could not cache client_id: %s", exc)
            return client_id

        raise SoundCloudError(
            "Could not find a client_id in SoundCloud's JS bundles. "
            "SoundCloud may have changed its site - try again later or update dj-digger."
        )

    @property
    def oauth_token(self):
        token = os.environ.get("SOUNDCLOUD_OAUTH_TOKEN", "").strip() or (
            self._oauth_token if self._oauth_token is not None else auth.get_stored_token()
        )
        # A token SoundCloud refused is not sent again; a new login replaces the client.
        return None if token and token == self._rejected_token else token

    def credential_dispatch_identity(self):
        """Memory-only parts of oauth_token, read under the credential guard."""
        return os.environ.get("SOUNDCLOUD_OAUTH_TOKEN", "").strip(), self._oauth_token, self._rejected_token

    def _reject_token(self, token: str) -> None:
        with auth.credential_guard():
            if token == self._rejected_token:
                return
            self._rejected_token = token
        LOGGER.warning("SoundCloud rejected the saved login; continuing without it. Sign in again to refresh it.")
        if self._on_token_rejected is not None:
            self._on_token_rejected()

    def _get_response(self, url, **kwargs):
        response = self._session.get(url, **kwargs)
        if response.status_code == 429:
            with closing(response):
                raise SoundCloudError("SoundCloud rate limited the request", status_code=429,
                                      retry_after=_retry_after(response.headers.get("Retry-After", "").strip()))
        return response

    def check_login(self, guard):
        # Check before client-ID discovery too, without locking across network I/O.
        with guard():
            pass
        self._request(f"{API_ROOT}/me", guard=guard)

    def _request(self, url: str, params: dict[str, Any] | None = None, *, guard=nullcontext, public=False) -> Any:
        """GET with one automatic retry against a freshly discovered client_id.

        ``public``: a track or its stream, which a refused login does not hold up; it is read without one first."""

        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != "api-v2.soundcloud.com" or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443):
            raise SoundCloudError("Refusing an untrusted SoundCloud API address")
        refreshed, anonymous = False, public and self._reads_without_login
        while True:
            merged = dict(params or {})
            merged["client_id"] = self.client_id
            kwargs: dict[str, Any] = {"params": merged, "timeout": self._timeout, "allow_redirects": False}
            with guard():
                token = None if anonymous else self.oauth_token
            if token:
                kwargs["headers"] = {"Authorization": f"OAuth {token}"}
            try:
                response = self._get_response(url, **kwargs)
            except requests.RequestException as exc:
                raise SoundCloudError(f"Request to {url} failed: {log_safe_text(exc)}") from exc

            try:
                with guard():
                    if response.status_code == 401 and token and refreshed and parsed.path == "/me":
                        self._reject_token(token)
                refused = response.status_code == 401 and token and parsed.path != "/me"
                if response.status_code in self._refresh_statuses and not refreshed and not (public and refused):
                    refreshed, anonymous = True, False
                    LOGGER.info("client_id rejected (%s), refreshing", response.status_code)
                    self._client_id = self._discover_client_id(force=True)
                    continue
                if refused:
                    # Public resources can reject a signed-in request even while /me accepts it.
                    anonymous = True
                    continue

                if 300 <= response.status_code < 400:
                    raise SoundCloudError("SoundCloud API redirected unexpectedly")
                if response.status_code == 404:
                    error = ResolveNotFound if parsed.path == "/resolve" else SoundCloudError
                    raise error(
                        "SoundCloud returned 404. Check the link; for your own private "
                        "playlists, sign in to SoundCloud first."
                    )
                if response.status_code >= 400:
                    raise SoundCloudError(
                        f"SoundCloud returned HTTP {response.status_code} for {url}", status_code=response.status_code
                    )

                try:
                    payload = response.json()
                except ValueError as exc:
                    raise SoundCloudError(f"SoundCloud sent a non-JSON reply for {url}") from exc
                if public and anonymous and not self._reads_without_login:
                    self._reads_without_login = True
                    if self._on_token_refused is not None:
                        self._on_token_refused()
                return payload
            finally:
                response.close()

    def _get(self, path: str, **params: Any) -> Any:
        return self._request(f"{API_ROOT}{path}", params)

    def put_playlist_tracks(self, playlist_id: int, track_ids: list[int]) -> int:
        """Replace a playlist's track list the way SoundCloud's web client saves it, and return the HTTP status.

        Sent once: no client-ID refresh, anonymous retry, redirect or status retry, so a write is never repeated.
        A transport error propagates; the caller treats it as an uncertain write."""
        if type(playlist_id) is not int or playlist_id <= 0 or not all(type(i) is int and i > 0 for i in track_ids):
            raise ValueError("Refusing an invalid SoundCloud playlist write")
        token = self.oauth_token
        if not token:
            raise SoundCloudLoginRequired("Sign in to SoundCloud first")
        # API_ROOT is the exact HTTPS API host; the path holds only the integer ID.
        response = self._session.put(
            f"{API_ROOT}/playlists/{playlist_id}", params={"client_id": self.client_id},
            json={"playlist": {"tracks": list(track_ids)}}, headers={"Authorization": f"OAuth {token}"},
            timeout=self._timeout, allow_redirects=False)
        with closing(response):
            return response.status_code

    @property
    def session(self) -> requests.Session:
        """For plain downloads, e.g. an audio stream, that are not API calls."""

        if self._public_session is None:
            self._public_session = create_requests_session()
        return self._public_session

    def fetch_track(self, track_id: int) -> dict[str, Any]:
        """The raw payload for one track.

        ``Track`` deliberately keeps only what the link digger needs, so playback
        has to come here for ``media`` and ``track_authorization``.
        """

        params = {"ids": str(int(track_id))}
        payload = self._request(f"{API_ROOT}/tracks", params, public=True)
        if not payload and self._reads_without_login and self.oauth_token:
            payload = self._get("/tracks", **params)  # a private track of this account
        if not isinstance(payload, list) or not payload:
            raise SoundCloudError(f"Track {track_id} is no longer available")
        return payload[0]

    def authorize(self, url: str, **params: Any) -> dict[str, Any]:
        """Call an absolute api-v2 URL, such as a media transcoding."""

        payload = self._request(url, params, public=True)
        if not isinstance(payload, dict):
            raise SoundCloudError(f"Unexpected reply from {url}")
        return payload

    def _artist_download_url(self, track: Track, session: requests.Session) -> str | None:
        """Where the artist's own file is, from the account-only /download endpoint."""

        token = self.oauth_token
        if not token:
            raise SoundCloudLoginRequired(
                "SoundCloud login is required for this artist-provided download; "
                "run 'dj-digger auth login'"
            )
        try:
            response = self._session.get(
                f"{API_ROOT}/tracks/{track.id}/download",
                params={"client_id": self.client_id},
                headers={"Authorization": f"OAuth {token}"},
                timeout=self._timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise SoundCloudError(
                f"SoundCloud download resolution failed: {log_safe_text(exc)}"
            ) from exc
        try:
            if response.status_code in (401, 403):
                raise SoundCloudTokenRejected(
                    "The saved SoundCloud login expired or was rejected; "
                    "run 'dj-digger auth login' again"
                )
            if response.status_code not in (200, 302):
                raise SoundCloudError(
                    f"SoundCloud returned HTTP {response.status_code} while resolving "
                    "the download"
                )
            if response.status_code == 302:
                return response.headers.get("Location")
            try:
                payload = response.json()
            except ValueError as exc:
                raise SoundCloudError(
                    "SoundCloud returned an unreadable download reply"
                ) from exc
            return payload.get("redirectUri") or payload.get("url")
        finally:
            response.close()

    def _resolve_download_url(
        self, track: Track, gate_url: str | None, session: requests.Session, cancel=None
    ) -> tuple[str, bool]:
        """The URL to fetch and whether a gate produced it (which recolours errors)."""

        download_url: str | None = None
        gate_derived = False

        if gate_url and track.free_download and track.id and self.oauth_token:
            # The artist's own file needs no email, follow or repost, so it goes before the gate.
            try:
                download_url = self._artist_download_url(track, session)
            except SoundCloudError as exc:
                LOGGER.info("The artist's file is not available, using the gate: %s", log_safe_text(exc))

        if gate_url and not download_url:
            download_url = gates.resolve_gate_download_url(
                gate_url, session, timeout=self._timeout, config=self.config, cancel=cancel
            )
            gate_derived = download_url is not None

        if not download_url and track.has_direct_download and track.download_url:
            download_url = track.download_url

        if not download_url and track.free_download and track.id:
            download_url = self._artist_download_url(track, session)

        if not download_url:
            if gate_url:
                if gates.gate_page_gone(gate_url, session, self._timeout):
                    raise gate_models.GateGone(gates.GATE_GONE)
                # Only Hypeddit, Droploud and GateRush gates go on to the browser extension (their resolvers
                # say so); say whose gate this was.
                host = (urlparse(gate_url).hostname or "this site").removeprefix("www.")
                raise SoundCloudError(
                    f"{host} gates cannot be finished automatically; open the link in the browser"
                )
            raise SoundCloudError("This track has no active direct download or resolved gate link")
        return download_url, gate_derived

    def _open_download(
        self, session: requests.Session, download_url: str
    ) -> tuple[Any, str, int | None]:
        """Start the transfer: the streaming response, its suffix and declared size."""

        host = (urlparse(download_url).hostname or "").lower()
        # Domain-boundary match: "soundcloud.com" in host is also true of
        # evil-soundcloud.com.attacker.net, which would then be handed our
        # client_id along with the request.
        ours = host_matches(host, "soundcloud.com")
        try:
            response, _landed = follow_redirects(
                session,
                download_url,
                params={"client_id": self.client_id} if ours else None,
                timeout=(self._timeout, self._timeout),
                stream=True,
            )
        except UnsafeRedirect as exc:
            raise SoundCloudError(str(exc)) from exc
        except requests.RequestException as exc:
            raise SoundCloudError("Download request failed") from exc
        try:
            if response.status_code >= 400:
                raise SoundCloudError(f"Server returned HTTP {response.status_code} for download")

            content_disp = response.headers.get("Content-Disposition", "")
            content_type = response.headers.get("Content-Type", "")
            try:
                total_size = int(response.headers.get("Content-Length", 0)) or None
            except ValueError:
                total_size = None

            if total_size and total_size > files.MAX_DOWNLOAD_BYTES:
                raise SoundCloudError(
                    f"Refusing a {total_size // (1024 * 1024)} MB download - "
                    f"the limit is {files.MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB"
                )
            # A gate that has not been satisfied answers 200 with its own page
            # rather than a file.
            if content_type.lower().startswith(("text/html", "application/xhtml")):
                raise _WebPageNotFile()
            return response, _extension_for(content_disp, content_type), total_size
        except BaseException:
            response.close()
            raise

    def download_track(
        self,
        track: Track,
        directory: Path,
        *,
        gate_url: str | None = None,
        on_resolved: Callable[[bool], None] | None = None,
        on_progress: Callable[[int, int | None], None] | None = None,
        session: requests.Session | None = None,
        cancel: threading.Event | None = None,
    ) -> Path:
        """Save artist-provided download file directly or via resolved gate URL.

        ``session`` exists for callers downloading several tracks at once. A gate
        is a multi-step flow held together by its own cookies, so two of them
        sharing one jar overwrite each other's state - the same reason
        ``dig._expand_one`` builds a session per track. Left out, this uses the
        client's own, which is right for a single download.
        """

        if track.provider != "soundcloud" and not is_free_page(gate_url or ""):
            raise SoundCloudError("This track has no active direct download or resolved gate link")
        if session is None:
            transfer = self._injected_transfer_session or create_requests_session()
            try:
                return self.download_track(track, directory, gate_url=gate_url,
                    on_progress=on_progress, session=transfer, cancel=cancel, on_resolved=on_resolved)
            finally:
                if transfer is not self._injected_transfer_session:
                    transfer.close()
        check_cancelled(cancel)
        download_url, gate_derived = self._resolve_download_url(track, gate_url, session, cancel)
        if on_resolved:
            on_resolved(gate_derived)
        check_cancelled(cancel)
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)

        try:
            response, suffix, total_size = self._open_download(session, download_url)
            try:
                return _save_stream(
                    response, track, directory, suffix, on_progress, total_size, cancel
                )
            finally:
                response.close()
        except (gate_models.GateError, Cancelled):
            raise
        except _WebPageNotFile as exc:
            if gate_derived:
                raise gate_models.GateProtocolChanged(str(exc)) from exc
            raise
        except SoundCloudError as exc:
            if gate_derived:
                raise gate_models.GateDownloadError(str(exc)) from exc
            raise
        except Exception as exc:
            raise SoundCloudError(f"Download failed: {log_safe_text(exc)}") from exc

    def resolve(self, url: str) -> dict[str, Any]:
        payload = self._get("/resolve", url=url)
        if not isinstance(payload, dict):
            raise SoundCloudError(f"Unexpected reply when resolving {url}")
        return payload

    def hydrate_tracks(
        self,
        track_ids: Sequence[int],
        *,
        on_progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None,
        on_batch: Callable[[list[Track]], None] | None = None,
    ) -> list[Track]:
        """Turn bare track ids into full track objects, 50 per request."""

        ids = [int(tid) for tid in track_ids]
        if not ids:
            return []

        tracks: list[Track] = []
        for chunk in batched(ids, HYDRATE_BATCH):
            check_cancelled(cancel)
            payload = self._get("/tracks", ids=",".join(str(i) for i in chunk))
            if isinstance(payload, list):
                by_id = {item.get("id"): item for item in payload if isinstance(item, dict)}
                tracks.extend(Track.from_api(by_id[track_id]) for track_id in chunk if track_id in by_id)
            if on_progress:
                on_progress(len(tracks), len(ids))
            if on_batch:
                on_batch(list(tracks))

        return tracks

    def _paginate(
        self,
        path: str,
        *,
        limit: int | None = None,
        on_progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None,
        on_batch: Callable[[list[Track]], None] | None = None,
    ) -> tuple[list[Track], bool]:
        partial = False
        tracks: list[Track] = []
        visited: set[str] = set()
        check_cancelled(cancel)
        payload = self._get(path, limit=PAGE_SIZE)
        while True:
            if not isinstance(payload, dict) or not isinstance(payload.get("collection"), list):
                raise SoundCloudError("Incomplete SoundCloud collection page")
            for item in payload.get("collection") or []:
                if not isinstance(item, dict):
                    continue
                # Likes and reposts wrap the track; /tracks returns it bare.
                data = item.get("track") if "track" in item else item
                if isinstance(data, dict) and data.get("kind") == "track":
                    tracks.append(Track.from_api(data))
            if on_progress:
                on_progress(len(tracks), limit)
            if on_batch:
                on_batch(tracks[:limit] if limit is not None else list(tracks))
            if limit is not None and len(tracks) >= limit:
                partial = len(tracks) > limit or "next_href" not in payload or bool(payload["next_href"])
                break
            next_href = payload.get("next_href")
            if not next_href:
                break
            check_cancelled(cancel)
            if next_href in visited:
                raise SoundCloudError("SoundCloud collection pagination repeated a page; import stopped")
            visited.add(next_href)
            payload = self._request(next_href)

        return (tracks[:limit] if limit is not None else tracks), partial

    def _collect_user(self, url, base_url, collection, payload, limit, on_progress, cancel, on_tracks) -> Crate:
        username = payload.get("username") or base_url
        user_id = payload.get("id")
        if not user_id:
            raise SoundCloudError(f"Resolved {base_url} to a user without an id")
        endpoint = collection or "tracks"
        title = f"{username} - {endpoint}"
        tracks, partial = self._paginate(
            (f"/stream/users/{user_id}/reposts" if endpoint == "reposts"
             else f"/users/{user_id}/{endpoint}"),
            limit=limit,
            on_progress=on_progress,
            cancel=cancel,
            on_batch=on_tracks and (lambda part: on_tracks(Crate(source=url, tracks=part, title=title))),
        )
        return Crate(
            source=url,
            tracks=tracks,
            title=title,
            declared_count=len(tracks), partial=partial,
        )

    def _collect_track(self, url, payload) -> Crate:
        return Crate(
            source=url,
            tracks=[Track.from_api(payload)],
            title=payload.get("title") or url,
            declared_count=1,
        )

    def _collect_playlist(self, url, payload, limit, on_progress, cancel, on_tracks) -> Crate:
        stubs = payload["tracks"]
        track_ids = [
            item["id"]
            for item in stubs
            if isinstance(item, dict) and type(item.get("id")) is int and item["id"] > 0
        ]
        declared = payload.get("track_count")
        if type(declared) is not int or declared < 0:
            declared = len(stubs)
        partial = (len(track_ids) != len(stubs) or len(track_ids) != declared or bool(payload.get("next_href"))
                   or (limit is not None and limit < len(track_ids)))
        if limit is not None:
            track_ids = track_ids[:limit]
        title = payload.get("title") or url
        tracks = self.hydrate_tracks(
            track_ids, on_progress=on_progress, cancel=cancel,
            on_batch=on_tracks and (lambda part: on_tracks(Crate(source=url, tracks=part, title=title, declared_count=declared))),
        )
        return Crate(
            source=url,
            tracks=tracks,
            title=title,
            declared_count=declared,
            partial=partial or len(tracks) < len(track_ids),
            provider_id=payload.get("id"),
            owner_id=(payload.get("user_id") or (payload.get("user") or {}).get("id"))
            if payload.get("kind") == "playlist" else None,
        )

    def collect(
        self,
        url: str,
        *,
        limit: int | None = None,
        on_progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None,
        on_tracks: TracksCallback | None = None,
    ) -> Crate:
        """Pull every track behind a SoundCloud link."""

        collection, base_url = split_user_collection(url)
        check_cancelled(cancel)
        payload = self.resolve(base_url)
        kind = payload.get("kind")

        if kind == "user":
            return self._collect_user(url, base_url, collection, payload, limit, on_progress, cancel, on_tracks)
        if kind == "track":
            return self._collect_track(url, payload)
        if isinstance(payload.get("tracks"), list):
            return self._collect_playlist(url, payload, limit, on_progress, cancel, on_tracks)

        raise SoundCloudError(
            f"Nothing diggable behind that link (SoundCloud calls it '{kind}'). "
            "Supported: a playlist, an artist profile, /likes or a single track."
        )


def collect_tracks(
    url: str,
    *,
    limit: int | None = None,
    timeout: float = 20.0,
    on_progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
    on_tracks: TracksCallback | None = None,
) -> Crate:
    """Convenience wrapper for one-shot use."""

    with SoundCloudClient(timeout=timeout) as client:
        return client.collect(url, limit=limit, on_progress=on_progress, cancel=cancel, on_tracks=on_tracks)
