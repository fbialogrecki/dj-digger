"""Shared data structures.

Lives in its own module so ``soundcloud``, ``links`` and
``gui`` can all speak the same vocabulary without importing each other.
"""

import shlex
import threading
from dataclasses import dataclass, field
from typing import Any, Self

NEW = "new"
# Heard in the desktop player but not decided on yet; no longer new, never handled.
PLAYED = "played"
OPENED = "opened"
SKIP = "skip"
GOT = "got"
STATUSES = (NEW, PLAYED, OPENED, SKIP, GOT)

def parse_tags(tag_list: str) -> list[str]:
    """Split SoundCloud's tag_list, where multi-word tags are quoted."""

    if not tag_list:
        return []
    try:
        return shlex.split(tag_list)
    except ValueError:
        # An artist left a quote unclosed; we lose multi-word tags, not the lot.
        return tag_list.replace('"', " ").split()


class Cancelled(Exception):
    """Raised inside long-running work when its cancel event was set.

    Distinct from the network and provider errors so a caller can tell "the
    user stopped this" from "this failed" - a stopped dig must not be saved
    as a crate, and a stopped download is not a failure to report.
    """


def is_cancelled(cancel: threading.Event | None) -> bool:
    return cancel is not None and cancel.is_set()


def check_cancelled(cancel: threading.Event | None) -> None:
    if is_cancelled(cancel):
        raise Cancelled()

REMOTE_PROVIDERS = {"spotify", "youtube", "youtube_music", "tidal"}


@dataclass(frozen=True)
class Capabilities:
    playback: bool = False
    download: bool = False
    analysis: bool = False
    export: bool = False
    refresh: bool = False
    sync: bool = False


def provider_key(provider: str, identifier: str) -> str:
    if (not isinstance(provider, str) or provider not in REMOTE_PROVIDERS
            or not isinstance(identifier, str) or not identifier.strip()):
        raise ValueError("Missing or unsupported provider identity")
    namespace = "youtube" if provider == "youtube_music" else provider
    return f"{namespace}:{identifier}"


def playlist_scope(source, provider, provider_id):
    if not provider_id:
        return source
    if provider == "soundcloud":
        return f"soundcloud:{provider_id}"
    return provider_key(provider, provider_id)


class Playlist:
    """A stable playlist identity. Titles and track positions are display data."""

    def __post_init__(self):
        if self.source.startswith("local-playlist:"):
            self.provider = "local"

    @property
    def scope(self):
        return playlist_scope(self.source, self.provider, self.provider_id)

    @property
    def youtube_api(self):
        return (self.provider in {"youtube", "youtube_music"} and bool(self.provider_id)
                and self.source == f"https://www.youtube.com/playlist?list={self.provider_id}")

    def playlist_actions(self) -> tuple[bool, bool]:
        """Refresh and sync availability depend only on the playlist itself."""
        sc = self.provider == "soundcloud" and not self.source.startswith("sc-snapshot:")
        return sc or self.youtube_api, sc and bool(self.owner_id and self.provider_id)

    @property
    def capabilities(self):
        refresh, sync = self.playlist_actions()
        items = [track.capabilities for track in self.tracks]
        return Capabilities(
            playback=any(item.playback for item in items),
            download=any(item.download for item in items),
            analysis=any(item.analysis for item in items),
            export=any(item.export for item in items),
            refresh=refresh,
            sync=sync,
        )


def track_key(value) -> str:
    """One identity rule for live tracks and persisted snapshots."""
    get = value.get if isinstance(value, dict) else lambda name, default=None: getattr(value, name, default)
    return _identity(get("local_id"), get("provider", "soundcloud"), get("provider_track_id"),
                     get("id"), get("permalink_url"))


def _identity(local_id, provider, provider_track_id, soundcloud_id, permalink_url) -> str:
    if local_id:
        return f"local:{local_id}"
    if provider != "soundcloud":
        return provider_key(provider, provider_track_id)
    return str(soundcloud_id) if soundcloud_id else (permalink_url or "")


@dataclass
class Track:
    """A track with a provider identity or registered local media ID."""

    title: str
    permalink_url: str
    id: int | None = None
    artist: str = ""
    purchase_url: str | None = None
    purchase_title: str | None = None
    download_url: str | None = None
    description: str = ""
    downloadable: bool = False
    # Artists cap how many free downloads they hand out, and the cap is reached
    # more often than not: `downloadable` alone promises a file that is gone.
    has_downloads_left: bool = False
    duration: int = 0
    genre: str = ""
    tags: list[str] = field(default_factory=list)
    # Links found outside the structured fields, e.g. scraped from a track page.
    extra_links: list[tuple[str, str]] = field(default_factory=list)
    local_path: str | None = None
    local_id: str | None = None
    # What a DJ sorts a crate by. SoundCloud fills these in for many uploads
    # and leaves them empty for the rest, so every one has an "unknown" value.
    bpm: float | None = None
    key_signature: str = ""
    release_year: int | None = None
    label_name: str = ""
    # Local files only: container and bitrate ("MP3 320 kbps") and the comment tag.
    audio_format: str = ""
    comment: str = ""
    provider: str = "soundcloud"
    provider_track_id: str = ""
    isrc: str = ""
    album: str = ""
    version: str = ""
    # Who the release credits, where a label uploaded the track. None: read before the app asked for it.
    release_artist: str | None = None

    # Non-field overlay. dataclasses.asdict must never copy decisions to a crate.
    store_links = ()
    automatic_products = ()
    store_saved = False

    def __post_init__(self):
        if self.local_id:
            self.provider = "local"
        elif self.provider != "soundcloud":
            provider_key(self.provider, self.provider_track_id)
            if self.id is not None:
                raise ValueError("Numeric track IDs are reserved for SoundCloud")

    @property
    def capabilities(self):
        file = bool(self.local_path)
        return Capabilities(
            playback=file or (self.provider == "soundcloud" and bool(self.id or self.permalink_url)),
            download=self.free_download,
            analysis=file,
            export=file,
        )

    @property
    def key(self) -> str:
        """Stable identity used for persisted status, across playlists."""

        return _identity(self.local_id, self.provider, self.provider_track_id, self.id, self.permalink_url)

    @property
    def youtube_api(self):
        return self.provider in {"youtube", "youtube_music"} and self.provider_track_id.startswith("api:")

    @property
    def free_download(self) -> bool:
        """SoundCloud itself will hand over the file, and has not run out."""

        return self.provider == "soundcloud" and self.downloadable and self.has_downloads_left

    @property
    def has_direct_download(self) -> bool:
        """The API says the artist currently offers a concrete download URL."""

        return self.free_download and bool(self.download_url)

    @property
    def label(self) -> str:
        if self.artist and self.artist.lower() not in self.title.lower():
            return f"{self.artist} - {self.title}"
        return self.title

    @property
    def genre_label(self) -> str:
        """Genre if the artist set one, otherwise their first tag."""

        return self.genre or (self.tags[0] if self.tags else "")

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> Self:
        user = payload.get("user") or {}
        release = payload.get("publisher_metadata")
        release = release if isinstance(release, dict) else {}

        def clean(value: Any) -> str:
            return (value or "").strip() if isinstance(value, str) else ""

        return cls(
            id=payload.get("id"),
            title=clean(payload.get("title")) or "Unknown title",
            artist=clean(user.get("username")),
            permalink_url=clean(payload.get("permalink_url")),
            purchase_url=clean(payload.get("purchase_url")) or None,
            purchase_title=clean(payload.get("purchase_title")) or None,
            download_url=clean(payload.get("download_url")) or None,
            description=payload.get("description") or "",
            downloadable=bool(payload.get("downloadable")),
            has_downloads_left=bool(payload.get("has_downloads_left")),
            duration=int(payload.get("full_duration") or payload.get("duration") or 0),
            genre=clean(payload.get("genre")),
            tags=parse_tags(payload.get("tag_list") or ""),
            bpm=_number(payload.get("bpm")),
            key_signature=clean(payload.get("key_signature")),
            release_year=_year(payload.get("release_date")) or _year(payload.get("created_at")),
            label_name=clean(payload.get("label_name")),
            isrc=clean(release.get("isrc")),
            album=clean(release.get("album_title")) or clean(release.get("release_title")),
            release_artist=clean(release.get("artist")),
        )

    @property
    def bpm_label(self) -> str:
        if not self.bpm:
            return ""
        return f"{self.bpm:g}"


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _year(value: Any) -> int | None:
    """The year off an ISO-ish date; SoundCloud sends '2024/03/01 00:00:00 +0000' too."""

    if not isinstance(value, str) or len(value) < 4 or not value[:4].isdigit():
        return None
    year = int(value[:4])
    return year if 1900 <= year <= 2100 else None


@dataclass
class Crate(Playlist):
    """A batch of tracks pulled from one source."""

    source: str
    tracks: list[Track] = field(default_factory=list)
    title: str = ""
    declared_count: int | None = None
    provider_id: int | str | None = None
    owner_id: int | None = None
    partial: bool = False
    provider: str = "soundcloud"


@dataclass
class LinkRecord:
    """One categorised link belonging to one track."""

    category: str
    track: Track
    link_url: str
    link_text: str

    def as_dict(self) -> dict[str, Any]:
        """Export shape. Keeps the v0.1 keys so old summaries stay readable."""
        if self.track.youtube_api:
            raise ValueError("youtube_api")

        return {
            "title": self.track.title,
            "track_url": self.track.permalink_url,
            "shop_link": self.link_url,
            "artist": self.track.artist,
            "track_id": self.track.id,
            **({"provider": self.track.provider, "provider_track_id": self.track.provider_track_id}
               if self.track.provider in REMOTE_PROVIDERS else {}),
            "link_text": self.link_text,
            "bpm": self.track.bpm,
            "key": self.track.key_signature,
            "release_year": self.track.release_year,
            "label": self.track.label_name,
        }
