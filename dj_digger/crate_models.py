"""Persisted crate values and serialization, independent of SQLite and UI."""

from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from typing import Any, NamedTuple, Self

from .models import REMOTE_PROVIDERS, Crate, Playlist, Track

VERSION = 1
_TRACK_FIELDS = frozenset(f.name for f in fields(Track))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def track_from_json(data: dict[str, Any]) -> Track:
    # Filtered by field name so a crate written by another version still loads.
    values = {key: value for key, value in data.items() if key in _TRACK_FIELDS}
    values["extra_links"] = [tuple(pair) for pair in values.get("extra_links") or []]
    return Track(**values)


@dataclass
class CrateRecord(Playlist):
    source: str
    title: str
    tracks: list[Track] = field(default_factory=list)
    removed_track_keys: list[str] = field(default_factory=list)
    # What the last refresh brought in that the crate did not already have.
    new_track_keys: list[str] = field(default_factory=list)
    imported_at: str = ""
    refreshed_at: str | None = None
    partial: bool = False
    preserve_order: bool = False
    provider_id: int | str | None = None
    # The user renamed it: a refresh keeps this title instead of the provider's.
    renamed: bool = False
    owner_id: int | None = None
    provider: str = "soundcloud"

    @property
    def active_tracks(self) -> list[Track]:
        removed = set(self.removed_track_keys)
        kept = [track for track in self.tracks if track.key not in removed] if removed else list(self.tracks)
        # What the last refresh added goes to the top; sorted is stable, so the
        # playlist's own order survives inside each half.
        if not self.new_track_keys or self.preserve_order or self.source.startswith("local-playlist:"):
            return kept
        arrived = set(self.new_track_keys)
        return sorted(kept, key=lambda track: track.key not in arrived)

    def remove(self, track_key: str) -> None:
        if track_key not in self.removed_track_keys:
            self.removed_track_keys.append(track_key)

    @classmethod
    def from_crate(cls, crate: Crate, *, partial: bool = False) -> Self:
        return cls(
            source=crate.source,
            title=crate.title or crate.source,
            tracks=list(crate.tracks),
            imported_at=_now(),
            partial=partial or crate.partial,
            provider=crate.provider,
            preserve_order=crate.provider in REMOTE_PROVIDERS,
            provider_id=crate.provider_id,
            owner_id=crate.owner_id,
        )

    def to_json(self) -> dict[str, Any]:
        # Never turn a display overlay (including a mixed playlist) into a snapshot.
        if any(track.youtube_api for track in self.tracks):
            raise ValueError("youtube_api")
        if self.youtube_api and not self.renamed and self.title != self.source:
            raise ValueError("youtube_api")
        # asdict recurses into the Track dataclasses too.
        return {"version": VERSION, **asdict(self)}

    @classmethod
    def from_json(cls, data: dict[str, Any], *, tracks: list[Track] | None = None) -> Self:
        return cls(
            source=data.get("source") or "",
            title=data.get("title") or data.get("source") or "crate",
            tracks=tracks if tracks is not None else [track_from_json(item) for item in data.get("tracks") or []],
            removed_track_keys=list(data.get("removed_track_keys") or []),
            new_track_keys=list(data.get("new_track_keys") or []),
            imported_at=data.get("imported_at") or "",
            refreshed_at=data.get("refreshed_at"),
            partial=bool(data.get("partial")),
            preserve_order=bool(data.get("preserve_order")),
            provider_id=data.get("provider_id"),
            provider=data.get("provider", "soundcloud"),
            renamed=bool(data.get("renamed")),
            owner_id=data.get("owner_id"),
        )


class CrateHeader(NamedTuple):
    """What the sidebar needs to list a crate: no tracks attached."""

    source: str
    title: str
    updated: str
    partial: bool = False
    # Active tracks, counted by SQLite without loading the record.
    count: int = 0
    owner_id: int | None = None
    provider_id: int | str | None = None
    media_count: int = 0
    provider: str = "soundcloud"

    scope = Playlist.scope
    youtube_api = Playlist.youtube_api


