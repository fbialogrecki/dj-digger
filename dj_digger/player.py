"""Previewing a track before you buy it.

SoundCloud MP3 previews use progressive URLs or ordered HLS segments.
Nothing is downloaded to disk: the MP3 is decoded
straight off the socket through miniaudio's ``stream_any``, so audio starts after
about 0.5 s instead of waiting out a 6.6 MB download.

A copy is kept in memory as it goes, though. Without one, seeking ten seconds
back into audio that just played meant a fresh connection and half a second of
silence, and nothing about the next track was known until the current one ended.
The copy fixes both: the decoder reads from a bytearray, and a seek is a move of
an index.

``just-playback`` was the first choice but has no wheel for Python 3.14 and fails
to build without system headers, so this drives miniaudio directly.

Everything degrades: a machine with no audio sink refuses to open a device, and
that must never take the app down.
"""

import array
import logging
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from queue import Empty, SimpleQueue
from typing import Literal

import numpy as np

from .beats import CHANNELS, SAMPLE_RATE, SEEK_CONTEXT_FRAMES, KickEnergy
from .models import Track, is_cancelled
from .services.playback import Stream

LOGGER = logging.getLogger(__name__)

# miniaudio's default 200 ms period queues up to 600 ms ahead of the speaker,
# which is how far the level meter and the playhead ran ahead of the music.
DEVICE_PERIOD_MS = 50
# Audio starting mid-waveform clicks; the first 10 ms after every start fade in.
FADE_SAMPLES = 441 * CHANNELS
# Kick levels kept behind the position handed to the device: it is heard later.
LEVELS_BEHIND = 0.3
# Seconds decoded ahead of the device, so kicks are known before they are heard.
LOOKAHEAD = 0.4
LOOKAHEAD_FRAMES = int(LOOKAHEAD * SAMPLE_RATE)
# miniaudio's stream decoder refuses a larger read.
MAX_READ_FRAMES = 16384
# From leaving the backend's buffer to the speaker: a PipeWire quantum and the
# sound card's own buffer. The part queued before it is measured while playing.
OUTPUT_LATENCY = 0.02
# Until enough device callbacks have been timed: 50-100 ms is typical.
QUEUED_GUESS = 0.07
DOWNLOAD_CHUNK = 64 * 1024
# A two hour set is not a track, and a response that will not declare its size
# could be anything. Both stream off the socket the way everything used to.
MAX_BUFFER_BYTES = 50 * 1024 * 1024
SOURCE_TIMEOUT = 30.0
def scale_volume(chunk, volume: float) -> array.array:
    """``int(sample * volume)`` for every sample, without a Python loop on the audio thread."""

    scaled = array.array("h")
    scaled.frombytes((np.frombuffer(chunk, dtype=np.int16) * volume).astype(np.int16).tobytes())
    return scaled


class PlaybackUnavailable(RuntimeError):
    """No audio output, or miniaudio is missing."""


def _import_miniaudio():
    try:
        import miniaudio
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise PlaybackUnavailable(
            "Audio playback component could not be loaded; reinstall dj-digger"
        ) from exc
    return miniaudio


class HttpSourceMixin:
    """Feeds miniaudio from an HTTP response, keeping a copy of it as it goes.

    A thread pulls the response into memory alongside playback, so the decoder
    reads out of a bytearray instead of a socket. Playback still starts on the
    first bytes to land - nothing waits for the download to finish - but by a few
    seconds in the whole track is here, and seeking into it costs nothing.

    A response too large to hold, or one that will not say how large it is, takes
    the unbuffered path instead: reads go straight to the socket and a seek
    reopens it with a Range header, which is what everything used to do.

    The logic lives in a mixin because miniaudio's ``StreamableSource`` base is
    only importable when miniaudio is, and the digger has to work without it.
    """

    def __init__(
        self,
        session,
        url: str,
        max_buffer: int = MAX_BUFFER_BYTES,
    ) -> None:
        self.session = session
        self.url = url
        self.timeout = SOURCE_TIMEOUT
        self.offset = 0
        self.length: int | None = None
        self._response = None
        self._buffer = bytearray()
        # Where the buffer starts in the file. It only moves when a seek lands
        # somewhere we neither hold nor are on our way to.
        self._base = 0
        self._buffering = False
        self._done = False
        self._failed = False
        self._closed = False
        # Bumped on every restart, so a thread left over from the previous one
        # knows the bytes it is holding are no longer wanted.
        self._generation = 0
        self._lock = threading.Lock()
        self._arrived = threading.Condition(self._lock)
        self._open(0)
        if self.length and self.length <= max_buffer:
            self._buffering = True
            self._spawn()

    # Connection

    def _open(self, offset: int) -> None:
        self._close_response()
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        self._response = self.session.get(
            self.url, headers=headers, stream=True, timeout=self.timeout
        )
        if self.length is None:
            declared = self._response.headers.get("Content-Length")
            self.length = int(declared) + offset if declared else None
        self.offset = offset

    def _close_response(self) -> None:
        if self._response is not None:
            self._response.close()
            self._response = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._generation += 1
            self._arrived.notify_all()
        self._close_response()

    # Buffering

    def _spawn(self) -> None:
        thread = threading.Thread(
            target=self._download,
            args=(self._response, self._generation),
            daemon=True,
        )
        thread.start()

    def _download(self, response, generation: int) -> None:
        """Pull the rest of the response into the buffer, off the audio thread."""

        while True:
            try:
                chunk = response.raw.read(DOWNLOAD_CHUNK)
            except Exception as exc:
                # Half a track in memory is still better than none: reads inside
                # it stay instant, and anything past it goes back to the socket.
                LOGGER.debug("Buffering %s stopped early: %s", self.url, exc)
                chunk = None
            with self._lock:
                if generation != self._generation or self._closed:
                    return
                if chunk:
                    self._buffer.extend(chunk)
                else:
                    self._done = True
                    self._failed = chunk is None
                self._arrived.notify_all()
                if not chunk:
                    return

    def _outside_buffer(self) -> bool:
        """Is the read head somewhere this buffer does not and will not hold?"""

        with self._lock:
            if self.offset < self._base:
                return True
            complete = self._done and not self._failed
            return self.offset > self._base + len(self._buffer) and not complete

    def _restart(self, target: int) -> None:
        """Point the buffer at a new part of the file, dropping what it held."""

        with self._lock:
            self._generation += 1
            self._buffer = bytearray()
            self._base = target
            self._done = False
            self._failed = False
        try:
            self._open(target)
        except Exception as exc:
            LOGGER.debug("Could not reopen %s at %d: %s", self.url, target, exc)
            with self._lock:
                self._done = True
                self._failed = True
                self._arrived.notify_all()
            return
        self._spawn()

    def whole(self, cancel=None) -> bytes | None:
        """The whole file once it has downloaded, for the waveform; None when this
        source does not end up holding all of it."""

        if not self._buffering:
            return None
        with self._arrived:
            while not (self._done or self._closed or is_cancelled(cancel)):
                self._arrived.wait(.2)
            if self._done and not self._failed and not self._closed and self._base == 0:
                return bytes(self._buffer)
        return None

    # Reading

    def read(self, num_bytes: int) -> bytes:
        if num_bytes <= 0:
            return b""
        if self._buffering:
            return self._read_buffered(num_bytes)
        return self._read_direct(num_bytes)

    def _read_buffered(self, num_bytes: int) -> bytes:
        if self._outside_buffer():
            self._restart(self.offset)
        data = self._take(num_bytes)
        if len(data) < num_bytes and self._died_early():
            # The download dropped with file still to come, so go back to the
            # socket for the rest rather than reporting the track as over.
            self._restart(self.offset)
            data += self._take(num_bytes - len(data))
        return data

    def _take(self, num_bytes: int) -> bytes:
        """Bytes from the buffer, waiting for the download only if it is behind."""

        deadline = time.monotonic() + self.timeout
        with self._lock:
            while True:
                start = self.offset - self._base
                end = start + num_bytes
                if end <= len(self._buffer) or self._done or self._closed:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._arrived.wait(remaining):
                    break
            data = bytes(self._buffer[start:end])
        self.offset += len(data)
        return data

    def _died_early(self) -> bool:
        with self._lock:
            if self._closed or not self._failed:
                return False
        return self.length is not None and self.offset < self.length

    def _read_direct(self, num_bytes: int) -> bytes:
        # raw.read can come up short on a socket; the decoder reads a short
        # answer as the end of the file, so keep pulling until it is satisfied.
        parts = []
        remaining = num_bytes
        while remaining > 0:
            try:
                chunk = self._response.raw.read(remaining)
            except Exception as exc:
                LOGGER.debug("Stream read failed: %s", exc)
                break
            if not chunk:
                break
            parts.append(chunk)
            remaining -= len(chunk)
        data = b"".join(parts)
        self.offset += len(data)
        return data

    # Seeking

    def seek(self, offset: int, origin) -> bool:
        target = max(0, self._target(offset, origin))
        if self._buffering:
            # Nothing else to do: the read that follows either finds the bytes
            # here, waits the moment out, or sends us back for them.
            self.offset = target
            return True
        try:
            self._open(target)
        except Exception as exc:
            LOGGER.debug("Range seek failed: %s", exc)
            return False
        return True

    def _target(self, offset: int, origin) -> int:
        if getattr(origin, "value", origin) == 1:  # SeekOrigin.CURRENT
            return self.offset + offset
        if getattr(origin, "value", origin) == 2 and self.length:  # END
            return self.length + offset
        return offset


def open_source(session, url: str, protocol: str = "progressive"):
    """Start pulling a track into memory before anything has asked to hear it."""

    miniaudio = _import_miniaudio()
    if protocol == "hls":
        from .hls_audio import HlsSourceMixin
        return source_type(HlsSourceMixin, miniaudio)(session, url)
    return source_type(HttpSourceMixin, miniaudio)(session, url)


@lru_cache(maxsize=None)
def source_type(mixin, miniaudio):
    """The mixin welded onto miniaudio's StreamableSource, built once."""

    return type(mixin.__name__.removesuffix("Mixin"), (mixin, miniaudio.StreamableSource), {})


class StartsAtMixin:
    """A source seen from byte ``base`` on, so a decoder can open mid-file.

    miniaudio rewinds the source when it opens a decoder, and its own frame
    seek decodes every frame before the target: 170 ms of silence at 4:40 into
    a track, growing with the position. Opening at the right byte takes a
    millisecond anywhere; MP3 frames resynchronise on their own headers.
    """

    def __init__(self, source, base: int) -> None:
        self.source = source
        self.base = base

    def read(self, num_bytes: int) -> bytes:
        return self.source.read(num_bytes)

    def seek(self, offset: int, origin) -> bool:
        origin = getattr(origin, "value", origin)
        return self.source.seek(offset + self.base if origin == 0 else offset, origin)


def mp3_start(source, seconds: float, duration: float, length: int) -> int:
    """The byte where ``seconds`` begins in a constant-bitrate MP3 of ``length``
    bytes: the audio spreads evenly after any ID3v2 tag. SoundCloud serves
    constant-bitrate MP3; a variable-bitrate file lands close, not exact."""

    source.seek(0, 0)
    head = source.read(10)
    tag = 0
    if len(head) == 10 and head[:3] == b"ID3":
        tag = 10 + ((head[6] & 127) << 21 | (head[7] & 127) << 14 | (head[8] & 127) << 7 | (head[9] & 127))
    return tag + int(max(0, length - tag) * min(1.0, max(0.0, seconds / duration)))


@dataclass
class Loaded:
    track: Track
    stream: Stream

    @property
    def duration(self) -> float:
        return self.stream.duration


@dataclass(frozen=True)
class PlaybackEvent:
    """One terminal event from the audio callback, tagged against stale playback."""

    kind: Literal["finished", "error"]
    generation: int
    message: str = ""


class PendingPlaybackError(RuntimeError):
    """A decoder failure rejected a replacement before it took ownership."""

    def __init__(self, event: PlaybackEvent) -> None:
        super().__init__(event.message)
        self.event = event


class Player:
    """Play, pause, seek and volume over an MP3 streamed straight from SoundCloud."""

    def __init__(self) -> None:
        self._miniaudio = None
        self._device = None
        self.loaded: Loaded | None = None
        self._session = None
        self._source = None
        self._generator = None
        self._handed = (0.0, 0, 0.0)  # Timestamp, frames since decoder start, last buffer duration.
        self._offset = 0.0
        self.playing = False
        self.ended = False
        self._generation = 0
        self._event_lock = threading.RLock()
        self._events: SimpleQueue[PlaybackEvent] = SimpleQueue()
        self._volume = 0.8
        self.muted = False
        self._kicks = KickEnergy()
        self._queued = deque(maxlen=32)  # Seconds handed but not yet played, per callback.
        self._clock = None  # Time and track position at device start.
        self.unavailable_reason: str | None = None

    def _device_for(self, sample_rate: int, channels: int):
        if self.unavailable_reason:
            # Already established there is no output; stop hammering the backend.
            raise PlaybackUnavailable(self.unavailable_reason)
        miniaudio = self._miniaudio or _import_miniaudio()
        self._miniaudio = miniaudio
        if self._device is not None:
            return self._device
        try:
            self._device = miniaudio.PlaybackDevice(
                sample_rate=sample_rate, nchannels=channels, buffersize_msec=DEVICE_PERIOD_MS
            )
        except Exception as exc:
            # The raw miniaudio error is a numbered tuple, no use to anyone here.
            LOGGER.debug("Could not open an audio device: %s", exc)
            self.unavailable_reason = "No audio output on this machine or session"
            raise PlaybackUnavailable(self.unavailable_reason) from exc
        return self._device

    # State

    def take_event(self) -> PlaybackEvent | None:
        """Return the next terminal event for the current playback generation."""

        with self._event_lock:
            while True:
                try:
                    event = self._events.get_nowait()
                except Empty:
                    return None
                if event.generation == self._generation:
                    return event

    @property
    def duration(self) -> float:
        return self.loaded.duration if self.loaded else 0.0

    @property
    def _browser(self):
        """The loaded source when the browser plays it (``webext.audio``) and this class only steers."""
        return self._source if getattr(self._source, "in_browser", False) else None

    @property
    def position(self) -> float:
        if browser := self._browser:
            return min(self.duration, browser.position)
        return self._position_at(self._handed[1])

    def _position_at(self, frames: int) -> float:
        return min(self.duration, self._offset + frames / SAMPLE_RATE)

    @property
    def volume(self) -> float:
        return 0.0 if self.muted else self._volume

    # Controls

    def load(
        self,
        track: Track,
        stream: Stream,
        session,
        source=None,
        reject_pending_error: bool = False,
    ) -> Loaded:
        """Adopt a prepared source. On PendingPlaybackError it stays with the caller."""

        self._miniaudio = self._miniaudio or _import_miniaudio()
        self.stop(reject_pending_error)
        self._session = session
        self._source = source
        self.loaded = Loaded(track=track, stream=stream)
        # One kick analysis per track; a new decoder restarts it after a seek.
        self._kicks = KickEnergy()
        return self.loaded

    def _open_stream(self, seek_frame: int):
        miniaudio = self._miniaudio
        self._drop_generator()
        # The source outlives a seek. Replacing it is what used to throw away
        # the buffered track and put a connection in front of every seek.
        if self._source is None:
            self._source = open_source(self._session, self.loaded.stream.url, self.loaded.stream.protocol)
        # An MP3 of known size opens at the byte of the target instead of
        # decoding its way there; local files seek in their own decoder.
        length = getattr(self._source, "length", None)
        start = mp3_start(self._source, seek_frame / SAMPLE_RATE, self.duration, length) \
            if seek_frame and length and self.duration else 0
        if hasattr(self._source, "stream"):
            return self._source.stream(seek_frame, start) if start else self._source.stream(seek_frame)
        return miniaudio.stream_any(
            source_type(StartsAtMixin, miniaudio)(self._source, start) if start else self._source,
            source_format=miniaudio.FileFormat.MP3,
            sample_rate=SAMPLE_RATE,
            nchannels=CHANNELS,
            seek_frame=0 if start else seek_frame,
        )

    def _drop_generator(self) -> None:
        if self._generator is not None:
            self._generator.close()
            self._generator = None

    def _close_source(self) -> None:
        self._drop_generator()
        if self._source is not None:
            self._source.close()
            if not self._browser:  # closed, the browser's can still play again
                self._source = None

    def _feed(self, stream, generation: int, kicks: KickEnergy):
        # miniaudio sends a frame count into the callback generator, so the first
        # yield must happen before any decoding. It also makes an empty stream end
        # on the callback thread rather than raising while ``play`` primes us.
        required = yield b""
        # Decoded audio waits LOOKAHEAD here before the device takes it, so the
        # kick detector has judged a hit well before it is heard.
        # ponytail: detection runs on the audio callback; when the network is
        # slower than playback, it can wait for audio it needs only 0.4 s later.
        # A decode thread, if underruns are ever measured.
        queued = array.array("h")
        decoded = self._offset  # Track time of the next decoded frame.
        first = True
        faded = 0
        ended = None  # StopIteration at EOF, else the decoder's failure.
        while True:
            if generation != self._generation:
                return
            # miniaudio can send 0; asking the decoder for nothing reads as EOF.
            frames = required or 1024
            try:
                while ended is None and len(queued) < (frames + LOOKAHEAD_FRAMES) * CHANNELS:
                    want = min(MAX_READ_FRAMES, frames + LOOKAHEAD_FRAMES - len(queued) // CHANNELS)
                    chunk = next(stream) if first else stream.send(want)
                    if first and decoded > 0 and hasattr(self._source, "kick_context"):
                        context = self._source.kick_context(SEEK_CONTEXT_FRAMES)
                        if context:
                            kicks.prime(context, decoded)
                    first = False
                    if not len(chunk):
                        raise StopIteration
                    # A local source pads an underrun with silence: only its real
                    # frames are music, and waiting for the rest is the device's job.
                    real = getattr(self._source, "last_frames", len(chunk) // CHANNELS)
                    if not real:
                        break
                    chunk = chunk[:real * CHANNELS]
                    kicks.feed(chunk, decoded)
                    decoded += real / SAMPLE_RATE
                    queued.extend(chunk)
                    if generation != self._generation:
                        return
            except Exception as exc:
                ended = exc
            count = min(frames * CHANNELS, len(queued))
            if not count and ended is not None:
                finished = isinstance(ended, StopIteration)
                event = PlaybackEvent("finished" if finished else "error", generation, "" if finished else str(ended))
                with self._event_lock:
                    if generation != self._generation:
                        return
                    self._generator = None
                    self.ended = finished
                    self._events.put(event)
                    # A restart of a stopped decoder must see its terminal event first.
                    self.playing = False
                return
            out = queued[:count]
            del queued[:count]
            volume = self.volume
            # >= 0.999 rather than == 1.0: a float comparison guard, and at
            # full volume the rescale is skipped entirely.
            if volume < 0.999:
                out = scale_volume(out, volume)
            if faded < FADE_SAMPLES:
                fade = min(len(out), FADE_SAMPLES - faded)
                for index in range(fade):
                    out[index] = int(out[index] * (faded + index) / FADE_SAMPLES)
                faded += fade
            frames = self._handed[1] + count // CHANNELS
            position = self._position_at(frames)
            now = time.perf_counter()
            if self._clock is None:
                self._clock = (now, self.position)
            # Handed since the device started, less the time it has been playing:
            # what still waits in the device's buffers.
            self._queued.append(position - self._clock[1] - (now - self._clock[0]))
            # Publish only once the buffer is ready. A reader must never see untimed frames.
            self._handed = (now, frames, count / CHANNELS / SAMPLE_RATE)
            # An empty answer plays as silence and leaves the position alone.
            required = yield out

    def _stop_device(self) -> None:
        """Stop the output, and let go of a device that will not stop."""

        if self._device is None:
            return
        try:
            self._device.stop()
        except Exception as exc:
            LOGGER.debug("Stopping the audio device complained: %s", exc)
            self._drop_device()

    def _drop_device(self) -> None:
        """Let go of a device that has misbehaved, so the next play rebuilds it.

        Not ``unavailable_reason``: that is for a machine with no output at all,
        and stands until the app is restarted. A device that fails once after
        working deserves another try.
        """

        if self._device is not None:
            try:
                self._device.close()
            except Exception as exc:
                LOGGER.debug("Closing a failed audio device complained: %s", exc)
        self._device = None
        self.playing = False

    def play(self) -> bool:
        """Start playback and report whether this restarted an ended track."""
        if self.loaded is None:
            return False
        if self._browser:
            return self._play_in_browser()
        device = self._device_for(SAMPLE_RATE, CHANNELS)
        replay = self.ended
        if replay:
            # At the end of the list, pressing play means replay this track rather
            # than asking an exhausted decoder to seek to its own end again.
            self._drop_generator()
            self._offset = 0.0
            self._handed = (0.0, 0, 0.0)
            self.ended = False
            if hasattr(self._source, "restart"):
                self._source.restart(0)
        if self._generator is None:
            # Reopening the socket costs about half a second, so a plain resume
            # keeps the existing generator and only a seek reopens it.
            self._offset = self.position
            self._handed = (0.0, 0, 0.0)
            with self._event_lock:
                self._generation += 1
            # A new decoder must not replay levels from before a seek.
            self._kicks.seeked()
            self._generator = self._feed(
                self._open_stream(int(self._offset * SAMPLE_RATE)), self._generation, self._kicks
            )
            # miniaudio sends into the generator without priming it first, and
            # its own docstring says the caller must start it.
            next(self._generator)
        # A started device fills its buffers anew: time them from its first callback.
        self._clock = None
        self._queued.clear()
        self._handed = (0.0, self._handed[1], 0.0)
        # A very short or broken stream can finish before ``start`` returns, so
        # publish the intended state first and let the callback have the last word.
        self.playing = True
        self.ended = False
        try:
            device.start(self._generator)
        except Exception as exc:
            # miniaudio answers with a numbered failure nobody can act on, and a
            # device that has just been stopped is enough to produce one -
            # pressing play twice in quick succession did it. Raised as the
            # degraded state the app already knows how to show, rather than out
            # through the message pump, where it took the whole app with it.
            LOGGER.debug("Could not start the audio device: %s", exc)
            self._drop_device()
            raise PlaybackUnavailable("The audio device would not start - try again") from exc
        return replay

    def _play_in_browser(self) -> bool:
        replay = self.ended
        with self._event_lock:
            self._generation += 1
            generation = self._generation
        browser = self._browser
        browser.notify = lambda kind, message: self._browser_event(generation, kind, message)
        start = 0.0 if replay else self.position
        # As with the device: the intended state first, so its own events have the last word.
        self.playing, self.ended = True, False
        try:
            browser.play(start, self.volume)
        except Exception:
            with self._event_lock:
                self._generation += 1  # raised here, so its error event says nothing new
                self.playing = False
            raise
        return replay

    def _browser_event(self, generation: int, kind: str, message: str) -> None:
        with self._event_lock:
            if generation != self._generation:
                return
            # The browser's own media controls can pause and resume it too.
            self.playing = kind == "playing"
            if kind in ("finished", "error"):
                self.ended = kind == "finished"
                self._events.put(PlaybackEvent(kind, generation, message))

    def pause(self) -> None:
        if self.playing:
            if self._browser:
                self._browser.pause()
            else:
                self._stop_device()
        self.playing = False

    def stop(self, reject_pending_error: bool = False) -> None:
        # Invalidate a callback before asking the device to stop. A late EOF from
        # the old generator must not advance whatever is loaded next.
        with self._event_lock:
            if reject_pending_error:
                event = self.take_event()
                if event and event.kind == "error":
                    raise PendingPlaybackError(event)
            self._generation += 1
        # Closing the device can wait for a callback that still needs the lock.
        self._drop_device()
        self._close_source()
        self.playing = False
        self.ended = False
        self._handed = (0.0, 0, 0.0)
        self._offset = 0.0

    def seek(self, seconds: float) -> None:
        if self.loaded is None:
            return
        # Half a second short of the end: seeking to the exact end delivers an
        # immediate end-of-stream and the track reads as finished.
        target = max(0.0, min(max(0.0, self.duration - 0.5), seconds))
        if self._browser:
            self._browser.seek(target)
            self.ended = False
            return
        with self._event_lock:
            was_playing = self.playing
            self._generation += 1
        # A fresh device, not a stopped one: stopping only pauses the output, and
        # the audio it had queued from the old position played before the new one.
        self._drop_device()
        # Only the decoder is rebuilt at the new frame. The source stays, and
        # with it the copy of the track, which is what makes this instant.
        self._drop_generator()
        self._offset = target
        self._handed = (0.0, 0, 0.0)
        self.playing = False
        self.ended = False
        if was_playing:
            self.play()

    def nudge(self, seconds: float) -> None:
        self.seek(self.position + seconds)

    def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(1.0, volume))
        self.muted = False
        self._tell_volume()

    def toggle_mute(self) -> None:
        self.muted = not self.muted
        self._tell_volume()

    def _tell_volume(self) -> None:
        if self._browser:
            self._browser.set_volume(self.volume)

    def kicks(self) -> tuple[float, float, list[float]]:
        """Kick levels around the device position: (time of the first, seconds apart, levels).

        They start behind ``position``, because handed audio is heard later, and
        reach as far ahead as decoded audio waits for the device.
        """

        position = self.position
        return self._kicks.levels(position - LEVELS_BEHIND, position + LOOKAHEAD)

    def heard(self) -> float:
        """The track time reaching the speaker now: the handed position less what is queued."""

        if self._browser:
            return self.position
        at, frames, handed = self._handed
        position = self._position_at(frames)
        clock = self._clock
        if not self.playing or not at or clock is None:
            return position
        # The device still holds at least what it was just handed. The measurement
        # reads lower, even negative, when the device waits before its second
        # callback (0.2 s on a sleeping PipeWire sink) and after every underrun.
        queued = max(handed, statistics.median(self._queued) if len(self._queued) >= 4 else QUEUED_GUESS)
        heard = position - queued - OUTPUT_LATENCY + (time.perf_counter() - at)
        # A resume keeps the decoder and its offset, but starts a fresh device clock.
        return max(clock[1], min(position, heard))

    @property
    def level(self) -> float:
        """The set volume regardless of mute, the value worth remembering."""
        return self._volume

    def unload(self) -> None:
        """Stop and forget the track, so the bar has nothing left to say.

        ``stop`` on its own rewinds and keeps the track loaded, which is what
        the end of a track wants; closing the player wants it gone.
        """

        self.stop()
        self.loaded = None

    def close(self) -> None:
        try:
            self.stop()
        except Exception as exc:
            LOGGER.debug("Closing the audio device complained: %s", exc)
        if self._session is not None:
            try:
                self._session.close()
            except Exception as exc:
                LOGGER.debug("Closing the playback session complained: %s", exc)

