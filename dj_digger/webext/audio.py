"""SoundCloud's own player in the user's browser, for tracks SoundCloud only streams with DRM.

The extension frames the embeddable player (``w.soundcloud.com``) in its hidden page and the
browser decodes the track. Nothing of the audio reaches this program: it only steers.
"""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable
from contextlib import suppress

from ..cart_models import AutomationError
from .link import ExtensionError, ExtensionMissing, Session

LOGGER = logging.getLogger(__name__)
LOAD_TIMEOUT = 25.0  # the extension gives up after 20 s
STEER_TIMEOUT = 5.0  # answered at once
NEEDS_EXTENSION = "SoundCloud protects this track, so your browser has to play it. Connect or update the browser extension to hear it here."
BUSY = "SoundCloud protects this track, so your browser has to play it. The browser is busy with a download gate now."
FAILED = "Your browser could not play this protected track here."


class BrowserPlaybackError(RuntimeError):
    """The track can still be played on SoundCloud's own page; the message is for the user."""


class BrowserAudio:
    """One track in the browser's player, a source ``player.Player`` steers instead of decoding.

    ``notify(kind, message)`` runs on the connection's reader thread with ``playing``, ``paused``,
    ``finished`` or ``error``. Only a track that does not start raises; one lost later is an ``error``
    too. Closed, it can be played again from the start.
    """

    in_browser = True

    def __init__(self, listener, track_id: int):
        self._listener, self._track_id = listener, track_id
        self._session: Session | None = None
        self._id = ""
        self._at, self._since = 0.0, None  # seconds reached, and when that was read while it plays
        self.notify: Callable[[str, str], None] = lambda kind, message: None
        try:
            if listener is None:
                raise ExtensionMissing("no extension channel")
            listener.connection()
        except AutomationError as exc:
            raise BrowserPlaybackError(NEEDS_EXTENSION) from exc

    @property
    def position(self) -> float:
        since = self._since
        return self._at + (time.monotonic() - since if since is not None else 0.0)

    def _read(self, seconds: float, playing: bool) -> None:
        self._at, self._since = seconds, time.monotonic() if playing else None

    def _ask(self, session: Session, command: str, timeout: float, **args) -> None:
        try:
            session.request(f"audio.{command}", {"player": self._id, **args}, timeout)
        except AutomationError as exc:
            self.close()
            code = exc.code if isinstance(exc, ExtensionError) else type(exc).__name__
            LOGGER.warning("Browser playback failed: command=%s code=%s", command, code)
            raise BrowserPlaybackError({"busy": BUSY, "unknown_cmd": NEEDS_EXTENSION}.get(code, FAILED)) from exc

    def _steer(self, command: str, **args) -> None:
        if (session := self._session) is not None:
            try:
                self._ask(session, command, STEER_TIMEOUT, **args)
            except BrowserPlaybackError as exc:
                self.notify("error", str(exc))

    def play(self, seconds: float, volume: float) -> None:
        loaded = self._session is not None
        if not loaded:
            try:
                session = self._listener.session()
            except AutomationError as exc:
                raise BrowserPlaybackError(NEEDS_EXTENSION) from exc
            self._id = secrets.token_hex(16)
            self._session = session
            session.on_event = lambda event: self._event(session, event)
            self._ask(session, "load", LOAD_TIMEOUT, trackId=self._track_id, volume=round(volume * 100))
        if abs(seconds - self.position) > 1:
            self.seek(seconds)
        if loaded:
            self._steer("play")
        self._read(self.position, self._session is not None)

    def pause(self) -> None:
        self._read(self.position, False)
        self._steer("pause")

    def seek(self, seconds: float) -> None:
        self._steer("seek", position=round(seconds * 1000))
        self._read(seconds, self._since is not None)

    def set_volume(self, volume: float) -> None:
        self._steer("volume", volume=round(volume * 100))

    def close(self) -> None:
        session, self._session = self._session, None
        self._read(0.0, False)
        if session is not None:
            with suppress(AutomationError):  # the browser went away, and its player with it
                session.submit("audio.close", {"player": self._id})
            session.close()

    def _event(self, session: Session, event) -> None:
        if session is not self._session:
            return
        if isinstance(event, Exception):
            self._read(self.position, False)
            return self.notify("error", FAILED)
        if event.get("event") != "audio" or event.get("player") != self._id:
            return
        state, position = event.get("state"), event.get("position")
        if type(position) in (int, float) and position >= 0:
            self._read(position / 1000, state == "playing" or (state == "progress" and self._since is not None))
        if state in ("playing", "paused", "finished", "error"):
            if state != "playing":
                self._read(self.position, False)
            self.notify(state, FAILED if state == "error" else "")
