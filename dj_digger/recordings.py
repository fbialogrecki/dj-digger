"""Chromaprint fingerprints and recording identifiers for local files."""

import base64
import re
import struct

from . import media


def fingerprint(path, cancel=None, *, start=0, length=120):
    """Only decoded local PCM enters fpcalc. It never opens a URL or parses a playlist."""
    fpcalc = media.binary("fpcalc")
    seek = ["-ss", str(start)] if start else []
    pcm = media.run([media.binary("ffmpeg"), "-nostdin", "-v", "error", *seek, *media.input_args(path),
                     "-map", "0:a:0", "-threads", "1", "-t", str(length), "-ac", "1", "-ar", "11025",
                     "-f", "s16le", "pipe:1"], cancel=cancel, timeout=45, output_limit=3_000_000)
    output = media.run([fpcalc, "-format", "s16le", "-rate", "11025", "-channels", "1", "-plain", "-raw", "-"],
                       input_bytes=pcm, cancel=cancel, timeout=15, output_limit=64_000)
    words = [int(n) for n in output.strip().split(b",") if n]
    # Silence and short or repetitive intros are not evidence of identity.
    if len(words) < 120 or len(set(words)) < 60:
        return {}
    raw = struct.pack(f"<{len(words)}I", *words)
    return {"raw": base64.b64encode(raw).decode("ascii")}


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
