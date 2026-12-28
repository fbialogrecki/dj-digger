"""Local Chromaprint fingerprints and optional, read-only recording identification."""

import base64
import json
import os
import re
import struct
import threading
import time
from uuid import UUID

import requests

from . import __version__, media
from .models import check_cancelled


def fingerprint(path, cancel=None, *, compressed=False):
    """Only decoded local PCM enters fpcalc. It never opens a URL or parses a playlist."""
    fpcalc = media.binary("fpcalc")
    pcm = media.run([media.binary("ffmpeg"), "-nostdin", "-v", "error", *media.input_args(path),
                     "-map", "0:a:0", "-threads", "1", "-t", "120", "-ac", "1", "-ar", "11025",
                     "-f", "s16le", "pipe:1"], cancel=cancel, timeout=45, output_limit=3_000_000)
    args = [fpcalc, "-format", "s16le", "-rate", "11025", "-channels", "1", "-plain"]

    def calculate(*options):
        return media.run([*args, *options, "-"], input_bytes=pcm, cancel=cancel, timeout=15,
                         output_limit=64_000).strip()

    words = [int(n) for n in calculate("-raw").split(b",") if n]
    # Silence and short or repetitive intros are not evidence of identity.
    if len(words) < 120 or len(set(words)) < 60:
        return {}
    raw = struct.pack(f"<{len(words)}I", *words)
    result = {"raw": base64.b64encode(raw).decode("ascii")}
    if compressed:
        result["query"] = calculate().decode("ascii")
    return result


def same_audio(left, right):
    """Allow a few analysis frames of codec delay. Call only for similar durations."""
    if not left or not right:
        return False
    try:
        a, b = base64.b64decode(left, validate=True), base64.b64decode(right, validate=True)
    except (ValueError, TypeError):
        return False
    size = min(len(a), len(b)) - 12
    if size < 468:
        return False
    for x, y in ((a, b), (b, a)):
        fixed = int.from_bytes(x[:size], "little")
        for offset in range(0, 13, 4):
            shifted = int.from_bytes(y[offset:offset + size], "little")
            if (fixed ^ shifted).bit_count() <= size * 8 * .08:
                return True
    return False


def isrc(value):
    code = str(value or "").replace("-", "").strip().upper()
    return code if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}", code) else ""


def _request(session, method, url, **kwargs):
    with session.request(method, url, stream=True, timeout=(3, 5), allow_redirects=False, **kwargs) as result:
        if result.status_code != 200:
            raise ValueError("Recording lookup unavailable")
        body = bytearray()
        for block in result.iter_content(16384):
            body.extend(block)
            if len(body) > 512_000:
                raise ValueError("Recording lookup too large")
        return json.loads(body)


def identify(session, key, query, duration, cancel):
    """Require one unambiguous recording and confirm its duration independently."""
    data = _request(session, "POST", "https://api.acoustid.org/v2/lookup",
                    headers={"Acoustid-App-Key": key},
                    data={"duration": round(duration), "fingerprint": query, "meta": "recordings"})
    if data["status"] != "ok":
        raise ValueError("Lookup failed")
    results = sorted(data["results"], key=lambda item: item["score"], reverse=True)
    if not results or not .95 <= results[0]["score"] <= 1 or (len(results) > 1 and results[1]["score"] >= .85):
        return {}
    recordings = results[0].get("recordings", [])
    if len(recordings) != 1:
        return {}
    identifier = UUID(recordings[0]["id"])
    check_cancelled(cancel)
    row = _request(session, "GET", f"https://musicbrainz.org/ws/2/recording/{identifier}",
                   params={"fmt": "json", "inc": "isrcs+artist-credits"})
    if row["id"] != str(identifier) or not row.get("length") or abs(row["length"] / 1000 - duration) > 2:
        return {}
    return {"title": str(row["title"])[:500],
            "artist": ", ".join(str(a["name"]) for a in row["artist-credit"])[:500],
            "isrcs": sorted({isrc(code) for code in row.get("isrcs", []) if isrc(code)})}


class Lookup:
    """Optional enrichment. A failed service stops this pass, never the local scan."""
    def __init__(self):
        self.key = os.environ.get("DJ_DIGGER_ACOUSTID_KEY", "").strip()
        self.next_request = 0

    def lookup(self, query, duration, cancel):
        if not self.key or not query:
            return None
        delay = self.next_request - time.monotonic()
        if delay > 0:
            (cancel or threading.Event()).wait(delay)
        check_cancelled(cancel)
        try:
            with requests.Session() as session:
                session.trust_env = False
                session.headers["User-Agent"] = f"dj-digger/{__version__} (https://djdigger.app)"
                return identify(session, self.key, query, duration, cancel)
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            self.key = ""
            return None
        finally:
            self.next_request = time.monotonic() + 1.1
