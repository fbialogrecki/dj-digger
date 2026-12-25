"""Stream resolution and prepared media independent of table presentation."""

import logging
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from ..models import Track, check_cancelled
from ..soundcloud_errors import SoundCloudError

LOGGER = logging.getLogger(__name__)
MAX_ARTWORK_BYTES = 4 * 1024 * 1024

@dataclass(frozen=True, slots=True)
class PlaybackQueue:
    """View-independent occurrence order. Copy a track only when preparing it."""

    source: str
    scope: str
    crate_generation: str
    generation: int
    entries: tuple[tuple[int, Track], ...]
    index: int

    @property
    def current(self):
        return self.entries[self.index]

    def step(self, direction):
        index = self.index + direction
        if direction in (-1, 1) and 0 <= index < len(self.entries):
            return replace(self, index=index)


def unplayable_reason(payload: dict) -> str | None:
    """Why this track cannot be previewed in full, if so."""

    if payload.get("policy") == "BLOCK":
        return "SoundCloud blocks playback of this track for your account or region"
    if payload.get("policy") == "SNIP":
        return "SoundCloud only offers a 30 second snippet of this one"
    if payload.get("streamable") is False:
        return "This track is not streamable"
    transcodings = (payload.get("media") or {}).get("transcodings") or []
    if not transcodings:
        return "SoundCloud did not provide any audio streams for this track"
    if not any(_rank(item) is not None for item in transcodings) and not only_protected(transcodings):
        return "SoundCloud did not offer a stream dj-digger can play (MP3 or AAC)"
    return None


def only_protected(transcodings: list[dict]) -> bool:
    """Whether SoundCloud streams the track with DRM alone: then its own player in the browser plays it."""

    return not any(_rank(item) is not None for item in transcodings) and any(
        "encrypted" in str((item.get("format") or {}).get("protocol")) for item in transcodings)


QUALITY = {"hq": 0, "sq": 1, "lq": 2}


def _rank(item: dict) -> tuple | None:
    """Sort key among the streams we can decode, None for the rest.

    MP3 first, as miniaudio plays it without FFmpeg; then AAC in fragmented-MP4
    HLS, which is all SoundCloud served for most tracks in October 2026.
    ``encrypted-hls`` protocols and the ``abr`` master playlist never match.
    """

    fmt = item.get("format") or {}
    protocol, mime = fmt.get("protocol"), str(fmt.get("mime_type") or "")
    if protocol == "progressive" and mime == "audio/mpeg":
        codec = 0
    elif protocol == "hls" and mime == "audio/mpeg":
        codec = 1
    elif protocol == "hls" and mime.startswith("audio/mp4") and "mp4a" in mime:
        codec = 2
    else:
        return None
    return codec, QUALITY.get(item.get("quality"), 1)


@dataclass
class Stream:
    url: str
    # SoundCloud's artwork at 500 px; empty when the upload has none.
    artwork_url: str = ""
    duration: float = 0.0
    protocol: str = "progressive"  # or "hls", or "browser" without a URL (webext.audio)


def resolve_stream(client, track_id: int) -> Stream:
    """Signed MP3 or AAC URL and protocol, artwork URL and duration, from one refetch.

    The payload is fetched fresh every time because ``track_authorization`` and
    the signature on the returned URL both expire. Duration comes from here too,
    since nothing is written to disk to measure.
    """

    payload = client.fetch_track(track_id)
    reason = unplayable_reason(payload)
    if reason:
        LOGGER.warning(
            "Preview unavailable for SoundCloud track %d (policy=%s, streams=%d): %s",
            track_id,
            payload.get("policy") if payload.get("policy") in {"ALLOW", "BLOCK", "SNIP"} else "unknown",
            len((payload.get("media") or {}).get("transcodings") or []),
            reason,
        )
        raise SoundCloudError(reason)

    milliseconds = payload.get("full_duration") or payload.get("duration") or 0
    stream = Stream(
        url="",
        artwork_url=str(payload.get("artwork_url") or "").replace("-large.", "-t500x500."),
        duration=float(milliseconds) / 1000.0,
        protocol="browser",
    )
    if only_protected(payload["media"]["transcodings"]):
        return stream
    failure = SoundCloudError("SoundCloud did not hand back a stream URL")
    for chosen in sorted((item for item in payload["media"]["transcodings"] if _rank(item) is not None), key=_rank):
        try:
            url = client.authorize(
                chosen["url"], track_authorization=payload.get("track_authorization")
            ).get("url")
        except SoundCloudError as exc:
            if exc.status_code == 429:
                raise
            url, failure = None, exc
        if url:
            break
        LOGGER.info("SoundCloud track %d: no %s stream", track_id, chosen["format"]["protocol"])
    else:
        raise failure
    return replace(stream, url=url, protocol=chosen["format"]["protocol"])


# ponytail: artwork is SoundCloud user content, so it stays in this session's memory only (API terms §5).
@lru_cache(maxsize=64)
def remote_artwork(session, url: str) -> bytes:
    """Artwork bytes from SoundCloud's CDN; the same host and redirect limits as the audio."""

    from ..hls_audio import _get
    response, _ = _get(session, url)
    data = bytearray()
    try:
        for chunk in response.iter_content(64 * 1024):
            data.extend(chunk)
            if len(data) > MAX_ARTWORK_BYTES:
                raise SoundCloudError("SoundCloud artwork is too large")
    finally:
        response.close()
    return bytes(data)


def track_waveform(db, track: Track, source, cancel=None) -> list[int]:
    """The track's envelope, at most 1024 peaks, computed here from its audio:
    the local file, or the stream once ``source`` holds all of it. Kept in the
    library after the first computation."""

    from .. import local_audio
    from ..media import signature
    mark = signature(Path(track.local_path)) if track.local_path else ""
    cached = db.waveform(track.key, mark)
    if isinstance(cached, dict):  # a row kept by 1.4.0-1.5.0, with colour bands beside the peaks
        cached = cached.get("peaks") or []
    if cached:
        return cached
    if track.local_path:
        samples = local_audio.waveform(Path(track.local_path), cancel, metadata=getattr(source, "metadata", None))
    else:
        data = source.whole(cancel) if hasattr(source, "whole") else None
        check_cancelled(cancel)
        samples = local_audio.encoded_waveform(data, cancel) if data else []
    if samples:
        check_cancelled(cancel)
        db.save_waveform(track.key, mark, samples)
    return samples


@dataclass
class Prepared:
    """A track made ready to play before anything asked for it."""

    track: Track
    stream: Stream
    # An HTTP source already filling with audio, or None if miniaudio is absent.
    source: object = None

    @property
    def key(self) -> str:
        return self.track.key

    def close(self) -> None:
        if self.source is not None:
            self.source.close()
            self.source = None
