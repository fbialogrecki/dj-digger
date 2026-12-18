"""Explicit worker-side YouTube Data API playlist reads. No stream access."""

import hashlib
import re
import threading
import time
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

from ..crate_models import CrateRecord
from ..http import is_fetchable
from ..links import SHOP_CATEGORIES, store_for_url, urls_in_text
from ..models import Crate, Track, check_cancelled, is_cancelled
from . import youtube_auth
from .youtube_auth import YouTubeError

_PREFIX = "https://www.youtube.com/playlist?list="
_MUSIC = "music.youtube.com"
_HOSTS = {_MUSIC, "youtube.com", "www.youtube.com", "m.youtube.com"}
_MAX_ITEMS = 5000


def playlist_reference(url):
    try:
        parts = urlsplit(url)
        identifier, = parse_qs(parts.query, keep_blank_values=True, max_num_fields=40)["list"]
        if (len(url) <= 4096 and url.isascii() and url.isprintable()
                and parts.scheme == "https" and parts.netloc.lower() in _HOSTS
                and parts.path in {"/playlist", "/watch"}
                and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", identifier)):
            provider = "youtube_music" if parts.hostname == _MUSIC else "youtube"
            return _PREFIX + identifier, provider, identifier
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    raise YouTubeError("invalid")


def video_identity(identifier):
    return "api:" + hashlib.sha256(identifier.encode()).hexdigest()


def _duration(value):
    match = re.fullmatch(r"P(?:(\d{1,5})D)?T(?:(\d{1,6})H)?(?:(\d{1,6})M)?(?:(\d{1,6})S)?", value)
    if not match or not any(match.groups()):
        raise YouTubeError("incomplete")
    days, hours, minutes, seconds = map(int, match.groups("0"))
    return (((days * 24 + hours) * 60 + minutes) * 60 + seconds) * 1000


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 1024:
        raise YouTubeError("incomplete")
    value.encode("utf-8")
    return value


def _store_links(description):
    if not isinstance(description, str) or len(description) > 10000:
        raise YouTubeError("incomplete")
    for url in urls_in_text(description):
        if len(url) > 2048 or not url.isprintable() or "\\" in url:
            continue
        try:
            parts = urlsplit(url)
            if (parts.hostname and parts.hostname.isascii() and parts.port is None
                    and is_fetchable(url) and store_for_url(url) in SHOP_CATEGORIES):
                yield url, ""
        except ValueError:
            continue


def _videos(get, provider, ids):
    music = provider == "youtube_music"
    snippet = "title,channelTitle" + ("" if music else ",description")
    page = get("videos", id=",".join(ids), part="snippet,status,contentDetails",
               fields=f"pageInfo(totalResults),items(id,snippet({snippet}),status(privacyStatus,uploadStatus),contentDetails(duration))")
    items = page["items"]
    if (not isinstance(items, list) or type(page["pageInfo"]["totalResults"]) is not int
            or page["pageInfo"]["totalResults"] != len(items)):
        raise YouTubeError("incomplete")
    found = {}
    seen = set()
    for video in items:
        key = video["id"]
        if key not in ids or key in seen:
            raise YouTubeError("incomplete")
        seen.add(key)
        status = video["status"]
        privacy, upload = status["privacyStatus"], status["uploadStatus"]
        if (privacy not in ("public", "unlisted", "private")
                or upload not in ("uploaded", "processed", "deleted", "failed", "rejected")):
            raise YouTubeError("incomplete")
        if privacy == "private" or upload in ("deleted", "failed", "rejected"):
            continue
        fields = video["snippet"]
        host = _MUSIC if music else "www.youtube.com"
        # Only a stable local decision key may outlive this session.
        identity = video_identity(key)
        found[key] = Track(
            _text(fields["title"]), f"https://{host}/watch?v={key}",
            artist=_text(fields["channelTitle"]), provider=provider, provider_track_id=identity,
            duration=_duration(video["contentDetails"]["duration"]),
            extra_links=[] if music else list(_store_links(fields.get("description", ""))),
        )
    return found


def _collect(get, provider, identifier, progress):
    header = get("playlists", id=identifier, part="snippet,status,contentDetails",
                 fields="items(id,status(privacyStatus),snippet(title),contentDetails(itemCount))")
    if header["items"] == []:
        raise YouTubeError("unavailable")
    playlist, = header["items"]
    if playlist["id"] != identifier or playlist["status"]["privacyStatus"] not in {"public", "unlisted"}:
        raise YouTubeError("unavailable")
    title = _text(playlist["snippet"]["title"])
    count = playlist["contentDetails"]["itemCount"]
    if type(count) is not int or count < 0:
        raise YouTubeError("incomplete")
    if count > _MAX_ITEMS:
        raise YouTubeError("limit")
    positions, tokens, members = [], set(), set()
    params = {}
    for _ in range(100):
        page = get("playlistItems", part="snippet,contentDetails", playlistId=identifier, maxResults=50,
                   fields="nextPageToken,pageInfo(totalResults),items(id,snippet(position),contentDetails(videoId))",
                   **params)
        items = page["items"]
        if (type(page["pageInfo"]["totalResults"]) is not int
                or page["pageInfo"]["totalResults"] != count or not isinstance(items, list)
                or len(items) > 50 or len(positions) + len(items) > count):
            raise YouTubeError("incomplete")
        for item in items:
            member = _text(item["id"])
            key = item["contentDetails"]["videoId"]
            position = item["snippet"]["position"]
            if (member in members or type(position) is not int or position != len(positions)
                    or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", key)):
                raise YouTubeError("incomplete")
            members.add(member)
            positions.append(key)
        if progress:
            progress(len(positions), count)
        if "nextPageToken" not in page:
            break
        token = _text(page["nextPageToken"])
        if not items or token in tokens or len(positions) == count:
            raise YouTubeError("incomplete")
        tokens.add(token)
        params["pageToken"] = token
    if len(positions) != count:
        raise YouTubeError("incomplete")
    videos = {}
    unique = list(dict.fromkeys(positions))
    for start in range(0, len(unique), 50):
        videos.update(_videos(get, provider, unique[start:start + 50]))
    tracks = [videos[key] for key in positions if key in videos]
    return title, tracks, count - len(tracks)


class YouTubeSession:
    """Serialize actions on one worker. UI consumers discard their copies on disconnect."""

    def __init__(self, on_disconnect=None):
        self._on_disconnect = on_disconnect
        self._lock = threading.RLock()
        self._token = None
        self._timer = None
        self._lists = {}

    def _clear(self):
        if self._timer:
            self._timer.cancel()
            self._timer = None
        self._lists.clear()
        connected = bool(self._token)
        self._token = None
        if connected and self._on_disconnect:
            self._on_disconnect()

    def close(self):
        with self._lock:
            self._clear()

    @property
    def connected(self):
        with self._lock:
            if self._token and time.monotonic() >= self._deadline:
                self._clear()
            return bool(self._token)

    def authorize(self, open_browser, *, cancel=None, callback_text="", error_text=""):
        token, lifetime = youtube_auth.authorize(open_browser, cancel=cancel, callback_text=callback_text,
                                                error_text=error_text)
        with self._lock:
            self._clear()
            self._token = token
            self._deadline = time.monotonic() + lifetime
            self._timer = threading.Timer(lifetime, self._expire)
            self._timer.daemon = True
            self._timer.start()
        if is_cancelled(cancel):
            self.logout()
            check_cancelled(cancel)

    def _expire(self):
        with self._lock:
            if self._timer is threading.current_thread():
                self._clear()

    def logout(self):
        with self._lock:
            token = self._token
            self._clear()
        if token:
            try:
                youtube_auth.request("revoke", {"token": token})
            except YouTubeError:
                raise YouTubeError("revoke") from None

    def forget(self, source):
        with self._lock:
            self._lists.pop(source, None)

    def overlay(self, record, files):
        """Apply transient membership and resolve user-added items on a fresh repository read."""
        with self._lock:
            snapshot = self._lists.get(record.source) if self.connected and record.youtube_api else None
            title, items = snapshot if snapshot else (record.title, [])
            tracks = [replace(track, local_path=files.get(track.key)) for track in items]
            known = {track.key for track in tracks}
            additions = [t for t in record.tracks if t.key not in known]
            if any(t.youtube_api for t in additions):
                lookup = {(t.key, t.provider): t for _, group in self._lists.values() for t in group}
                for index, track in enumerate(additions):
                    if not track.youtube_api:
                        continue
                    video = lookup.get((track.key, track.provider))
                    if not video:
                        # The same video may now be loaded only in the other mode.
                        music = track.provider == "youtube_music"
                        other = "youtube" if music else "youtube_music"
                        video = lookup.get((track.key, other))
                        if not video:
                            continue
                        host = _MUSIC if music else "www.youtube.com"
                        url = urlsplit(video.permalink_url)._replace(netloc=host).geturl()
                        video = replace(video, provider=track.provider, permalink_url=url, extra_links=[])
                    additions[index] = replace(video, local_path=files.get(track.key))
            return replace(record, title=record.title if record.renamed else title, tracks=tracks + additions)

    def refresh(self, db, source, *, cancel=None, progress=None):
        previous = db.load_crate(source)
        if not previous or previous.get("provider") not in {"youtube", "youtube_music"}:
            raise YouTubeError("invalid")
        url = source.replace("www.youtube.com", _MUSIC, 1) if previous["provider"] == "youtube_music" else source
        return self.import_playlist(db, url, target=source, cancel=cancel, progress=progress)

    def import_playlist(self, db, url, *, target=None, cancel=None, progress=None):
        source, provider, identifier = playlist_reference(url)
        check_cancelled(cancel)
        generation = db.crate_generation(source)
        previous = db.load_crate(source)
        if target is None and previous:
            raise YouTubeError("exists")
        if target is not None and (target != source or not previous
                                   or previous.get("provider") not in {"youtube", "youtube_music"}
                                   or previous.get("provider_id") != identifier):
            raise YouTubeError("conflict")
        with self._lock:
            session = self._timer

        def get(route, **params):
            check_cancelled(cancel)
            with self._lock:
                if not self.connected or self._timer is not session:
                    raise YouTubeError("expired")
                token = self._token
            try:
                return youtube_auth.request(route, params, token)
            except YouTubeError as error:
                with self._lock:
                    if error.code == "expired" and self._timer is session:
                        self._clear()
                raise

        try:
            title, tracks, omitted = _collect(get, provider, identifier, progress)
        except (KeyError, ValueError, TypeError, AttributeError):
            raise YouTubeError("incomplete") from None
        check_cancelled(cancel)
        reference = CrateRecord.from_crate(Crate(source, provider=provider, provider_id=identifier))
        files = db.all_track_local_files()
        with self._lock:
            check_cancelled(cancel)
            if not self.connected or self._timer is not session:
                raise YouTubeError("expired")
            saved = db.remember_collection(reference.to_json(), generation, unchanged=previous,
                                           expected_alias=source if previous else None)
            if not saved:
                raise YouTubeError("conflict")
            self._lists[source] = (title, tracks)
            return self.overlay(CrateRecord.from_json(saved), files), omitted
