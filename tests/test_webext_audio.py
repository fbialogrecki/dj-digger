"""Protected SoundCloud tracks: the player steers SoundCloud's own player in the browser."""

import asyncio
from types import SimpleNamespace

import pytest
from test_backend_decisions import run, worker  # noqa: F401
from test_backend_remote import remote  # noqa: F401

from dj_digger import player
from dj_digger.models import Track
from dj_digger.services.playback import Prepared, Stream
from dj_digger.webext import audio
from dj_digger.webext.link import AutomationError, ExtensionError, ExtensionMissing


class Browser:
    """A listener with one connection whose extension answers at once, or with ``fail``."""

    def __init__(self):
        self.asked, self.fail, self.sessions, self.on_event = [], {}, 0, None

    def connection(self):
        return self

    def session(self):
        self.sessions += 1
        self.on_event = None
        return self

    def request(self, cmd, args, timeout):
        self.asked.append((cmd, {k: v for k, v in args.items() if k != "player"}))
        self.token = args["player"]
        if cmd in self.fail:
            raise self.fail[cmd]
        if cmd == "audio.load":
            self.tell("playing", 0)
            self.tell("progress", 250)

    def submit(self, cmd, args):
        self.asked.append((cmd, {}))

    def close(self):
        pass

    def tell(self, state, position=None, **extra):
        self.on_event({"event": "audio", "player": self.token, "state": state, "position": position, **extra})


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=100.0)
    monkeypatch.setattr(audio, "time", SimpleNamespace(monotonic=lambda: now.t))
    return now


@pytest.fixture
def loaded(clock, monkeypatch):
    monkeypatch.setattr(player, "_import_miniaudio", lambda: None)
    browser, p = Browser(), player.Player()
    p.set_volume(0.5)
    p.load(Track("Turnmills", "", id=438233802), Stream("", duration=304, protocol="browser"), None,
           audio.BrowserAudio(browser, 438233802))
    return browser, p


def test_the_same_controls_steer_the_browser(loaded, clock):
    browser, p = loaded
    assert (p.playing, p.position, browser.asked) == (False, 0, [])  # loading asks for nothing yet

    p.play()
    clock.t += 10
    assert (p.playing, p.position, p.heard()) == (True, 10.25, 10.25)
    assert p.kicks()[2] == []
    browser.tell("progress", 9000)  # the browser's own time wins
    assert p.position == 9
    p.pause()
    clock.t += 60
    assert (p.playing, p.position) == (False, 9)
    p.seek(200)
    p.nudge(-20)
    assert (p.playing, p.position) == (False, 180)
    p.play()
    p.set_volume(0.25)
    p.toggle_mute()
    clock.t += 1000
    assert p.position == 304  # never past the end
    assert browser.asked == [
        ("audio.load", {"trackId": 438233802, "volume": 50}), ("audio.pause", {}),
        ("audio.seek", {"position": 200000}), ("audio.seek", {"position": 180000}), ("audio.play", {}),
        ("audio.volume", {"volume": 25}), ("audio.volume", {"volume": 0}),
    ]
    p.unload()
    assert browser.asked[-1] == ("audio.close", {})
    assert (p.loaded, p.playing, p.position) == (None, False, 0)


def test_the_end_moves_on_and_play_starts_over(loaded):
    browser, p = loaded
    p.play()
    browser.tell("paused", 5000)  # the browser's media controls
    assert (p.playing, p.take_event()) == (False, None)
    browser.tell("playing", 5000)
    assert p.playing
    browser.tell("finished", 304000)
    assert (p.playing, p.ended, p.take_event().kind) == (False, True, "finished")
    assert p.play() is True
    assert browser.asked[-2:] == [("audio.seek", {"position": 0}), ("audio.play", {})]
    browser.tell("finished", 304000, player="b" * 32)  # another track's
    browser.tell("progress", "soon")
    assert p.take_event() is None


def test_a_lost_browser_ends_the_track_and_it_can_be_started_again(loaded):
    browser, p = loaded
    p.play()
    browser.on_event(AutomationError("browser extension restarted"))
    event = p.take_event()
    assert (event.kind, event.message, p.playing) == ("error", audio.FAILED, False)
    p.stop()
    p.play()
    assert (p.playing, browser.sessions) == (True, 2)
    assert browser.asked[-1][0] == "audio.load"


@pytest.mark.parametrize("command,act", [
    ("pause", lambda p: p.pause()), ("seek", lambda p: p.seek(60)), ("volume", lambda p: p.set_volume(.1)),
    ("play", lambda p: (p.pause(), p.play())),
])
def test_a_browser_that_stops_answering_does_not_leave_the_track_playing(loaded, command, act):
    browser, p = loaded
    p.play()
    browser.fail[f"audio.{command}"] = AutomationError("did not answer in time")
    act(p)
    event = p.take_event()
    assert (event.kind, event.message, p.playing, p.take_event()) == ("error", audio.FAILED, False, None)


@pytest.mark.parametrize("error,message", [
    (ExtensionError("busy", ""), audio.BUSY),
    (ExtensionError("unknown_cmd", ""), audio.NEEDS_EXTENSION),  # an older extension
    (ExtensionError("offscreen", ""), audio.FAILED),  # Firefox
    (ExtensionError("no_player", ""), audio.FAILED),
    (AutomationError("did not answer"), audio.FAILED),
])
def test_a_track_the_browser_does_not_start_says_why_once(loaded, error, message):
    browser, p = loaded
    browser.fail["audio.load"] = error
    with pytest.raises(audio.BrowserPlaybackError) as failed:
        p.play()
    assert (str(failed.value), p.playing, p.take_event()) == (message, False, None)


def test_without_an_extension_there_is_no_source_so_a_queue_skips_the_track():
    def connection():
        raise ExtensionMissing("not connected")

    for listener in (None, SimpleNamespace(connection=connection)):
        with pytest.raises(audio.BrowserPlaybackError, match="browser extension"):
            audio.BrowserAudio(listener, 1)


@pytest.mark.parametrize("starts", [False, True], ids=["no-extension", "refused-on-start"])
@pytest.mark.parametrize("direction", [0, 1])
def test_the_window_offers_soundcloud_when_the_track_was_asked_for(remote, direction, starts):  # noqa: F811
    async def exercise():
        offered, sent = [], []

        async def ask(title, body='', **options):
            offered.append((title, body, options['ok']))

        async def prepare(track):
            if starts:  # the browser is there and says no when the track should start, e.g. Firefox
                return Prepared(track, Stream("", duration=100, protocol="browser"))
            raise audio.BrowserPlaybackError(audio.NEEDS_EXTENSION)

        def play():
            raise audio.BrowserPlaybackError(audio.NEEDS_EXTENSION)

        remote.services.player.play = play
        remote.services.client = SimpleNamespace(session=None)
        remote.ask, remote.prepare_track = ask, prepare
        remote.emit = lambda kind, data: sent.append(kind)
        opened = []
        remote.services.opening = SimpleNamespace(open_one=lambda url, *_: opened.append(url) or True)
        for row in remote.rows:
            row.track.local_path, row.track.permalink_url = None, 'https://soundcloud.com/mariboustate/turnmills'
        queue = remote.capture_queue(dict(generation=0, keys=['1'], order=['1', '2', '3']))
        remote.play_queue = queue
        await remote.start_queue(queue, direction)
        await asyncio.sleep(.05)
        return offered, opened, sent

    offered, opened, sent = run(remote, exercise())
    if direction:  # playing on by itself, it moves to the next track instead of asking
        assert (offered, opened) == ([], [])
        assert sent.count('queueUnavailable') == 3
    else:
        assert offered == [('Play on SoundCloud', audio.NEEDS_EXTENSION, 'Open SoundCloud')]
        assert opened == ['https://soundcloud.com/mariboustate/turnmills']
