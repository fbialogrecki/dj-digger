import array
import threading
from types import SimpleNamespace

import pytest
from helpers import drums

from dj_digger import player, waveform
from dj_digger.models import Track
from dj_digger.services import playback
from dj_digger.soundcloud import SoundCloudError

PROGRESSIVE = {"format": {"protocol": "progressive", "mime_type": "audio/mpeg"}, "url": "https://api/media/prog"}
HLS = {"format": {"protocol": "hls", "mime_type": "audio/mpeg"}, "url": "https://api/media/hls"}


class FakeClient:
    """Stands in for SoundCloudClient without touching the network."""

    def __init__(self, payload=None, authorized=None):
        self.payload = payload if payload is not None else playable_payload()
        self.authorized = authorized if authorized is not None else {"url": "https://cdn/a.mp3"}
        self.authorize_calls = []

    def fetch_track(self, track_id):
        return self.payload

    def authorize(self, url, **params):
        self.authorize_calls.append((url, params))
        return self.authorized


def playable_payload(**overrides):
    payload = {
        "id": 1,
        "policy": "ALLOW",
        "streamable": True,
        "track_authorization": "token-123",
        "artwork_url": "https://i1.sndcdn.com/artworks-x-large.jpg",
        "media": {"transcodings": [HLS, PROGRESSIVE]},
    }
    payload.update(overrides)
    return payload


# Which tracks we can preview


@pytest.mark.parametrize("overrides,reason", [
    ({"policy": "SNIP"}, "snippet"),
    ({"policy": "BLOCK"}, "blocks playback"),
    ({"streamable": False}, "not streamable"),
    ({"media": {"transcodings": []}}, "did not provide any audio streams"),
])
def test_a_track_that_cannot_be_previewed_says_why(overrides, reason):
    assert playback.unplayable_reason(playable_payload()) is None
    client = FakeClient(playable_payload(**overrides))
    with pytest.raises(SoundCloudError, match=reason):
        playback.resolve_stream(client, 1)
    assert client.authorize_calls == []


def test_a_blocked_track_from_user_logs_reports_access_restriction(caplog):
    track_id = 408281022  # Returned BLOCK + streamable=True + no transcodings on 2026-09-08.
    client = FakeClient(playable_payload(id=track_id, policy="BLOCK", media={"transcodings": []}))
    with pytest.raises(SoundCloudError, match="account or region") as exc:
        playback.resolve_stream(client, track_id)
    assert "MP3" not in str(exc.value)
    assert client.authorize_calls == []
    assert f"track {track_id} (policy=BLOCK, streams=0)" in caplog.text
    assert "token-123" not in caplog.text


def test_unsupported_codec_is_reported_with_track_id_without_authorization(caplog):
    payload = playable_payload(media={"transcodings": [
        {"format": {"protocol": "hls", "mime_type": "audio/ogg"}}
    ]})
    with pytest.raises(SoundCloudError, match="can play"):
        playback.resolve_stream(FakeClient(payload), 123)
    assert "track 123" in caplog.text
    assert "token-123" not in caplog.text


def test_aac_hls_from_october_2026_is_chosen_and_drm_only_goes_to_the_browser():
    # Every track tried on 2026-10-18 offered only these three, no MP3 at all.
    def aac(preset, quality):
        return {"preset": preset, "quality": quality, "url": f"https://api/media/{preset}",
                "format": {"protocol": "hls", "mime_type": 'audio/mp4; codecs="mp4a.40.2"'}}

    abr = {"preset": "abr_sq", "quality": "sq", "url": "https://api/media/abr",
           "format": {"protocol": "hls", "mime_type": "audio/mpegurl"}}
    client = FakeClient(playable_payload(media={"transcodings": [aac("aac_96k", "lq"), abr, aac("aac_160k", "sq")]}))
    assert playback.resolve_stream(client, 1).protocol == "hls"
    assert client.authorize_calls[0][0] == "https://api/media/aac_160k"
    drm = {"format": {"protocol": "ctr-encrypted-hls", "mime_type": 'audio/mp4; codecs="mp4a.40.2"'}}
    client = FakeClient(playable_payload(full_duration=304025, media={"transcodings": [drm]}))
    stream = playback.resolve_stream(client, 1)
    assert (stream.protocol, stream.url, stream.duration) == ("browser", "", 304.025)
    assert client.authorize_calls == []  # nothing of the protected stream is asked for


# Resolving the stream


@pytest.mark.parametrize("offered,chosen", [([HLS, PROGRESSIVE], PROGRESSIVE), ([HLS], HLS)], ids=["both", "hls-only"])
def test_resolve_prefers_progressive_then_hls_mp3_and_passes_the_authorisation(offered, chosen):
    client = FakeClient(playable_payload(media={"transcodings": offered}))
    stream = playback.resolve_stream(client, 1)

    assert (stream.url, stream.protocol) == ("https://cdn/a.mp3", chosen["format"]["protocol"])
    assert stream.artwork_url == "https://i1.sndcdn.com/artworks-x-t500x500.jpg"
    assert client.authorize_calls == [(chosen["url"], {"track_authorization": "token-123"})]


@pytest.mark.parametrize("first", [SoundCloudError("HTTP 404", status_code=404), {}])
def test_the_next_format_is_tried_when_the_best_one_fails(first):
    class Client(FakeClient):
        def authorize(self, url, **params):
            answer = first if not self.authorize_calls else self.authorized
            super().authorize(url, **params)
            if isinstance(answer, Exception):
                raise answer
            return answer

    client = Client()
    assert playback.resolve_stream(client, 1).protocol == "hls"
    assert [url for url, _params in client.authorize_calls] == [PROGRESSIVE["url"], HLS["url"]]


@pytest.mark.parametrize(("status", "asked"), [(404, 2), (429, 1)])
def test_a_stream_that_fails_in_every_format_says_why_and_a_rate_limit_ends_it(status, asked):
    class Client(FakeClient):
        def authorize(self, url, **params):
            super().authorize(url, **params)
            raise SoundCloudError("refused", status_code=status)

    client = Client()
    with pytest.raises(SoundCloudError, match="refused"):
        playback.resolve_stream(client, 1)
    assert len(client.authorize_calls) == asked


def test_resolve_reads_the_duration_off_the_payload():
    """Nothing is written to disk, so duration cannot be measured from a file."""

    for overrides, seconds in (({"full_duration": 273000, "duration": 270000}, 273), ({"duration": 200500}, 200.5)):
        assert playback.resolve_stream(FakeClient(playable_payload(**overrides)), 1).duration == pytest.approx(seconds)


def test_resolve_complains_when_no_url_comes_back():
    with pytest.raises(SoundCloudError, match="stream URL"):
        playback.resolve_stream(FakeClient(authorized={}), 1)


# Waveform


def test_columns_average_and_are_measured_against_the_peak():
    """At ~16 samples per column, taking the peak pins everything to the ceiling."""

    assert waveform.column_levels([140, 140], 2) == [1.0, 1.0]
    assert waveform.column_levels([0, 140], 2) == [0.0, 1.0]
    assert waveform.column_levels([0, 100, 0, 100], 2) == [0.5**waveform.WAVEFORM_GAMMA] * 2
    assert waveform.column_levels([0, 0], 2) == [0.0, 0.0]
    assert waveform.column_levels([], 5) == waveform.column_levels([1, 2], 0) == []


def test_a_loud_master_shows_shape_and_a_flat_track_is_not_given_any():
    """Real samples for a loud track sit at 120-140 out of 140."""

    loud = waveform.column_levels([138, 140, 122, 139, 128, 140, 131, 137], 8)
    assert max(loud) - min(loud) > 0.2
    # Stretching min to max made the flattest track look the most dynamic.
    flat = waveform.column_levels([130, 131, 130, 132, 131, 130], 6)
    assert max(flat) - min(flat) < 0.1
    assert all(level > 0.8 for level in flat), "a loud flat track must still read loud"


def test_artwork_comes_only_from_soundclouds_cdn_and_is_bounded(monkeypatch):
    playback.remote_artwork.cache_clear()
    requested = []
    def get(url, **kwargs):
        requested.append(url)
        return SimpleNamespace(status_code=200, headers={}, close=lambda: None,
                               iter_content=lambda size: iter([b"x" * 1024] * 5))
    session = type("Session", (), {"get": staticmethod(get)})()
    with pytest.raises(SoundCloudError, match="untrusted"):
        playback.remote_artwork(session, "https://evil.example/a.jpg")
    assert requested == []
    assert playback.remote_artwork(session, "https://i1.sndcdn.com/a.jpg") == b"x" * 5120
    monkeypatch.setattr(playback, "MAX_ARTWORK_BYTES", 2048)
    with pytest.raises(SoundCloudError, match="too large"):
        playback.remote_artwork(session, "https://i1.sndcdn.com/b.jpg")


# Player state without an audio device


def test_an_empty_player_reports_nothing_and_ignores_controls():
    subject = player.Player()
    subject.play()
    subject.seek(30)
    subject.nudge(10)
    subject.pause()
    assert subject.loaded is None and not subject.playing
    assert subject.position == subject.duration == 0


def test_volume_is_clamped_and_mute_is_reversible():
    subject = player.Player()
    subject.set_volume(2.0)
    assert subject.volume == 1.0
    subject.set_volume(-1.0)
    assert subject.volume == 0.0

    subject.set_volume(0.5)
    subject.toggle_mute()
    assert subject.volume == 0.0
    subject.toggle_mute()
    assert subject.volume == 0.5

    subject.toggle_mute()
    subject.set_volume(0.4)  # Changing the volume unmutes.
    assert subject.volume == 0.4


def test_a_missing_miniaudio_is_reported_not_raised_raw(monkeypatch):
    def no_miniaudio():
        raise player.PlaybackUnavailable("Audio preview needs miniaudio")

    monkeypatch.setattr(player, "_import_miniaudio", no_miniaudio)
    with pytest.raises(player.PlaybackUnavailable, match="miniaudio"):
        player.Player().load(
            Track(title="t", permalink_url="u"), playback.Stream(url="https://cdn/x.mp3"), None
        )


# Feeding the device


class FakeDevice:
    def __init__(self):
        self.started_with = None
        self.stops = 0

    def start(self, generator):
        self.started_with = generator

    def stop(self):
        self.stops += 1

    def close(self):
        pass


def test_a_device_that_will_not_start_degrades_instead_of_crashing(monkeypatch):
    """Pressing play twice in quick succession was enough, and it took the app down.

    miniaudio raises its own numbered error out of ``device.start``, which the
    interface catches nowhere.
    """

    subject, device = loaded_player(monkeypatch)
    closed = []

    def refuse(generator):
        raise RuntimeError("failed to start audio device")

    monkeypatch.setattr(device, "start", refuse)
    monkeypatch.setattr(device, "close", lambda: closed.append(True))

    with pytest.raises(player.PlaybackUnavailable, match="would not start"):
        subject.play()

    assert subject.playing is False
    # Dropped rather than kept: the next attempt builds a fresh device instead
    # of asking the broken one again, and nothing is disabled for good.
    assert subject._device is None
    assert subject.unavailable_reason is None
    assert closed == [True]


def loaded_player(monkeypatch, chunks=None):
    """A Player wired to a fake device and a fake decoder."""

    subject = player.Player()
    device = FakeDevice()
    subject._device = device
    monkeypatch.setattr(subject, "_device_for", lambda rate, channels: device)

    def fake_inner():
        # Like miniaudio's stream_any, the first next() already yields audio.
        requested = yield array.array("h", [100] * 2048)
        while True:
            assert requested, "asked the decoder for zero frames"
            requested = yield array.array("h", [100] * 2048)

    monkeypatch.setattr(subject, "_open_stream", lambda seek_frame: fake_inner())
    subject.loaded = player.Loaded(
        track=Track(title="t", permalink_url="u"),
        stream=playback.Stream(url="https://cdn/x.mp3", duration=300.0),
    )
    subject._miniaudio = object()
    return subject, device


def test_the_device_gets_a_primed_generator_that_moves_the_position_and_takes_the_volume(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    subject.set_volume(0.25)
    subject.play()

    # miniaudio sends into the callback without starting it, and may ask for nothing.
    # On an unprimed generator: can't send non-None value to a just-started generator.
    assert len(device.started_with.send(0)) > 0
    chunk = device.started_with.send(1024)
    assert max(chunk) == 25  # the fake decoder yields 100
    assert subject.position > 0


def test_a_decoder_failure_becomes_an_event_without_crossing_the_callback(monkeypatch):
    subject, device = loaded_player(monkeypatch)

    def broken_inner():
        yield array.array("h", [100] * 2048)
        raise RuntimeError("bad media")

    monkeypatch.setattr(subject, "_open_stream", lambda _seek_frame: broken_inner())
    subject.play()
    device.started_with.send(1024)
    with pytest.raises(StopIteration):
        device.started_with.send(1024)

    event = subject.take_event()
    assert event is not None and event.kind == "error"
    assert event.message == "bad media"


def test_an_old_eof_after_seek_cannot_finish_the_new_generation(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    subject.play()
    old_generation = subject._generation

    subject.seek(20.0)
    subject._events.put(player.PlaybackEvent("finished", old_generation))

    assert subject.take_event() is None


def test_play_after_a_finished_last_track_restarts_from_zero(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    subject.ended = True
    subject._offset = subject.duration
    seeks = []
    original_open = subject._open_stream

    def record_open(seek_frame):
        seeks.append(seek_frame)
        return original_open(seek_frame)

    monkeypatch.setattr(subject, "_open_stream", record_open)
    subject.play()

    assert seeks == [0]


def test_pausing_holds_the_position_and_resuming_reuses_the_open_socket(monkeypatch):
    """Reopening costs a network round trip, so only a seek should do it."""

    subject, device = loaded_player(monkeypatch)
    subject._source = source = object()
    subject.play()
    first = device.started_with
    first.send(1024)
    held = subject.position

    subject.pause()
    assert subject.playing is False
    assert subject.position == held and device.stops == 1
    subject.play()
    assert device.started_with is first

    subject.seek(120.0)
    assert subject.position == pytest.approx(120.0)
    assert device.started_with is not first
    # Replacing the source would throw the buffer away, which is the cost we removed.
    assert subject._source is source


def test_seeking_is_clamped_inside_the_track(monkeypatch):
    subject, _device = loaded_player(monkeypatch)
    subject.seek(9999.0)
    assert subject.position <= subject.duration
    subject.seek(-50.0)
    assert subject.position == 0.0


# Streaming source


class FakeRaw:
    def __init__(self, data, chunk_size=None):
        self.data = data
        self.position = 0
        self.chunk_size = chunk_size

    def read(self, num_bytes):
        if self.chunk_size is not None:
            num_bytes = min(num_bytes, self.chunk_size)
        chunk = self.data[self.position : self.position + num_bytes]
        self.position += len(chunk)
        return chunk


class FakeResponse:
    def __init__(self, raw, declare_length=True):
        self.raw = raw
        self.headers = {"Content-Length": str(len(raw.data))} if declare_length else {}
        self.closed = False

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, data, chunk_size=None):
        self.data = data
        self.chunk_size = chunk_size
        self.declare_length = True
        self.requests = []

    def get(self, url, headers=None, stream=False, timeout=None):
        self.requests.append((url, dict(headers or {})))
        return FakeResponse(self._raw(self._from(headers)), self.declare_length)

    def _from(self, headers):
        if headers and "Range" in headers:
            return int(headers["Range"].split("=")[1].rstrip("-"))
        return 0

    def _raw(self, start):
        return FakeRaw(self.data[start:], self.chunk_size)


class SlowRaw(FakeRaw):
    """Hands over the first few bytes, then waits to be let go."""

    def __init__(self, data, hands_over, gate):
        super().__init__(data, chunk_size=hands_over)
        self.hands_over = hands_over
        self.gate = gate

    def read(self, num_bytes):
        if self.position >= self.hands_over:
            self.gate.wait(5.0)
        return super().read(num_bytes)


class SlowSession(FakeSession):
    def __init__(self, data, hands_over):
        super().__init__(data)
        self.hands_over = hands_over
        self.gate = threading.Event()

    def _raw(self, start):
        return SlowRaw(self.data[start:], self.hands_over, self.gate)


class HalfDeadRaw(FakeRaw):
    """Hands over a few bytes, then the connection drops under it."""

    def __init__(self, data, dies_after):
        super().__init__(data, chunk_size=dies_after)
        self.dies_after = dies_after

    def read(self, num_bytes):
        if self.position >= self.dies_after:
            raise OSError("connection reset")
        return super().read(num_bytes)


class HalfDeadSession(FakeSession):
    def __init__(self, data, dies_after):
        super().__init__(data)
        self.dies_after = dies_after

    def _raw(self, start):
        return HalfDeadRaw(self.data[start:], self.dies_after)


URL = "https://cdn/x.mp3"


def unbuffered(session):
    """A source for a response too big to hold, which reads over the socket."""

    return player.HttpSourceMixin(session, URL, max_buffer=0)


def test_progressive_audio_probe_rewinds_and_seeks_over_the_socket(monkeypatch):
    import miniaudio
    from stream_probe import check_audio

    session = FakeSession(b"ab")
    session.declare_length = False
    frames = []

    def decode(source, *, source_format, frames_to_read, seek_frame):
        assert source_format == miniaudio.FileFormat.MP3
        frames.append(seek_frame)
        if seek_frame:
            assert source.offset == 0
            assert source.seek(1, 0)
        yield source.read(1)

    monkeypatch.setattr(miniaudio, "stream_any", decode)
    check_audio(session, playback.Stream(URL, duration=40))
    assert frames == [0, 30 * player.SAMPLE_RATE]
    assert session.requests == [(URL, {}), (URL, {}), (URL, {"Range": "bytes=1-"})]


def test_the_source_reads_and_seeks_like_a_file_on_one_connection():
    """The whole point: `[` should not mean half a second of silence."""

    session = FakeSession(b"0123456789")
    source = player.HttpSourceMixin(session, URL)

    assert source.length == 10
    assert source.read(4) == b"0123"
    assert source.read(4) == b"4567"
    assert source.offset == 8
    assert source.seek(2, 0) and source.read(3) == b"234"  # SeekOrigin.START
    assert source.seek(2, 1) and source.read(1) == b"7"  # SeekOrigin.CURRENT
    assert source.seek(-2, 2) and source.read(2) == b"89"  # SeekOrigin.END
    assert len(session.requests) == 1

    response = source._response
    source.close()
    assert response.closed is True
    assert source._response is None


def test_the_whole_download_is_handed_over_only_when_it_is_complete():
    """The waveform of a stream is computed from these bytes, never from part of them."""

    assert player.HttpSourceMixin(FakeSession(b"0123456789", chunk_size=3), URL).whole() == b"0123456789"
    assert unbuffered(FakeSession(b"0123456789")).whole() is None
    assert player.HttpSourceMixin(HalfDeadSession(b"0123456789", 4), URL).whole() is None


def test_the_source_keeps_pulling_on_a_short_read():
    """A socket answers short; the decoder reads a short answer as end of file."""

    session = FakeSession(b"0123456789", chunk_size=3)

    for source in (player.HttpSourceMixin(session, URL), unbuffered(session)):
        assert source.read(8) == b"01234567"


# Buffering the track as it plays


def test_a_read_waits_for_the_download_rather_than_reporting_the_end(monkeypatch):
    session = SlowSession(b"0123456789", hands_over=4)
    source = player.HttpSourceMixin(session, URL)
    wait = source._arrived.wait

    def release_when_reader_waits(timeout):
        session.gate.set()
        return wait(timeout)

    monkeypatch.setattr(source._arrived, "wait", release_when_reader_waits)
    try:
        assert source.read(10) == b"0123456789"
        assert session.gate.is_set()
    finally:
        session.gate.set()


def test_seeking_past_what_has_arrived_goes_and_gets_it():
    session = SlowSession(b"0123456789", hands_over=4)
    source = player.HttpSourceMixin(session, URL)
    try:
        assert source.read(4) == b"0123"

        source.seek(8, 0)
        assert source.read(2) == b"89"
        assert session.requests[-1][1] == {"Range": "bytes=8-"}
    finally:
        session.gate.set()


def test_a_download_that_dies_goes_back_to_the_socket():
    session = HalfDeadSession(b"0123456789", dies_after=4)
    source = player.HttpSourceMixin(session, URL)

    assert source.read(4) == b"0123"
    # The buffering thread is gone, so this can only come off a new connection.
    assert source.read(4) == b"4567"
    assert session.requests[-1][1] == {"Range": "bytes=4-"}


@pytest.mark.parametrize("declared", [True, False], ids=["too-big", "no-length"])
def test_a_response_that_cannot_be_held_seeks_over_the_socket(declared):
    session = FakeSession(b"0123456789")
    session.declare_length = declared
    source = player.HttpSourceMixin(session, URL, **({"max_buffer": 4} if declared else {}))
    source.read(2)

    assert source.seek(6, 0) is True
    assert source.read(2) == b"67"
    assert session.requests[-1][1] == {"Range": "bytes=6-"}


def test_a_failed_seek_is_reported_not_raised():
    class Broken(FakeSession):
        def get(self, url, headers=None, stream=False, timeout=None):
            if headers:
                raise OSError("connection reset")
            return super().get(url)

    assert unbuffered(Broken(b"0123456789")).seek(5, 0) is False


def test_a_read_error_ends_the_stream_quietly():
    class Exploding(FakeRaw):
        def read(self, num_bytes):
            raise OSError("connection reset")

    source = unbuffered(FakeSession(b"0123456789"))
    source._response.raw = Exploding(b"")

    assert source.read(4) == b""


# Seeking without stale audio or a long gap, and detected hits


def test_seeking_and_stopping_start_a_fresh_output(monkeypatch):
    """A stopped device only pauses: what it had queued played again after the seek."""

    subject, device = loaded_player(monkeypatch)
    closes = []
    monkeypatch.setattr(device, "close", lambda: closes.append(True))
    # Like the real one: the device made for a play is the one later dropped.
    monkeypatch.setattr(subject, "_device_for", lambda rate, channels: setattr(subject, "_device", device) or device)
    subject.play()
    subject.pause()
    assert closes == []  # Pause keeps the queue, so resuming continues seamlessly.
    subject.play()
    subject.seek(120.0)
    assert closes == [True] and subject.playing
    subject.stop()
    assert closes == [True, True]


def test_audio_fades_in_after_every_start(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    subject.set_volume(1.0)
    subject.play()
    chunk = device.started_with.send(1024)
    assert chunk[0] == 0 and 0 < chunk[player.FADE_SAMPLES // 2] < 100 and chunk[-1] == 100
    assert device.started_with.send(1024)[0] == 100
    subject.seek(30.0)
    assert device.started_with.send(1024)[0] == 0


def test_the_player_reads_kick_levels_around_its_position(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    subject.set_volume(1.0)
    beat = 60 / 128
    kicks = [.25 + i * beat for i in range(12)]
    audio = drums(kicks, 12 * beat)

    def decoder(frame):
        for offset in range(0, len(audio), 4410):
            yield audio[offset:offset + 4410]

    monkeypatch.setattr(subject, "_open_stream", decoder)
    subject.play()
    for _ in range(len(audio) // 4410 - 10):
        device.started_with.send(2205)
    first, step, levels = subject.kicks()
    # From a little behind the device position, which is heard later, to the
    # decoded audio waiting ahead of it.
    assert subject.position - player.LEVELS_BEHIND - step < first
    assert first + len(levels) * step <= subject.position + player.LOOKAHEAD
    assert first + len(levels) * step > subject.position + .1
    times = [first + i * step for i, level in enumerate(levels) if level >= .9]
    assert times and all(min(abs(t - k) for k in kicks) < .03 for t in times)


def test_a_kick_is_known_before_the_device_takes_it(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    audio = drums([.2], 1)

    def decoder(frame):
        for offset in range(0, len(audio), 4410):
            yield audio[offset:offset + 4410]

    monkeypatch.setattr(subject, "_open_stream", decoder)
    subject.play()
    device.started_with.send(2205)

    # Ready about 0.2 s after it hits, within the 0.4 s decoded ahead of the device.
    assert subject.position == pytest.approx(.05)
    first, step, levels = subject.kicks()
    peak = first + step * max(range(len(levels)), key=levels.__getitem__)
    assert max(levels) >= .9 and peak == pytest.approx(.2, abs=.015)


@pytest.mark.parametrize("start", ["play", "resume", "seek", "stop"])
def test_first_buffer_is_not_published_mid_callback(monkeypatch, start):
    subject, device = loaded_player(monkeypatch)
    monkeypatch.setattr(player.time, "perf_counter", lambda: 100.)
    subject.play()
    if start != "play":
        first = device.started_with
        first.send(2205)
        if start == "resume":
            subject.pause()
            subject.play()
            assert device.started_with is first
        elif start == "seek":
            subject.seek(12.)
        else:
            subject.stop()
            assert subject.position == subject.heard() == 0
            subject.play()
    origin = {"resume": .05, "seek": 12.}.get(start, 0.)
    observed = []
    scale = player.scale_volume

    def observe(chunk, volume):
        observed.append((subject.position, subject.heard()))
        return scale(chunk, volume)

    monkeypatch.setattr(player, "scale_volume", observe)
    assert len(device.started_with.send(2205)) == 4410
    assert observed == [(origin, origin)]
    assert subject.position == pytest.approx(origin + .05)
    assert subject.heard() == origin


def test_heard_keeps_the_sample_it_read_across_first_publication(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    subject.play()

    class InterruptedRead(tuple):
        def __iter__(self):
            # The callback publishes between fetching the tuple and unpacking it.
            device.started_with.send(2205)
            return super().__iter__()

    subject._handed = InterruptedRead(subject._handed)
    assert subject.heard() == 0
    assert subject.position == .05


def test_the_heard_time_lags_the_device_by_what_it_has_queued(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    clock = [100.0]
    monkeypatch.setattr(player.time, "perf_counter", lambda: clock[0])
    subject.play()
    assert subject.heard() == 0
    # The device takes 50 ms periods but plays them 60 ms later than they are handed.
    for _ in range(10):
        device.started_with.send(2205)
        clock[0] += .05
    clock[0] -= .05
    handed = subject.position
    queued = handed - (clock[0] - 100.0)
    assert queued == pytest.approx(.05)
    assert subject.heard() == pytest.approx(handed - queued - player.OUTPUT_LATENCY)
    # It runs on in real time between callbacks, never past what was handed.
    clock[0] += .02
    assert subject.heard() == pytest.approx(handed - queued - player.OUTPUT_LATENCY + .02)
    clock[0] += 5
    assert subject.heard() == subject.position
    # Paused, it is the position.
    subject.pause()
    assert subject.heard() == subject.position


def test_a_device_slow_to_start_does_not_bring_the_heard_time_up_to_the_position(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    clock = [100.0]
    monkeypatch.setattr(player.time, "perf_counter", lambda: clock[0])
    subject.play()
    # A sleeping sink takes its first period at once and the next 0.2 s later,
    # so "handed less elapsed" reads -0.15 s; what was just handed is still queued.
    device.started_with.send(2205)
    clock[0] += .2
    for _ in range(10):
        device.started_with.send(2205)
        clock[0] += .05
    clock[0] -= .05
    assert subject.heard() == pytest.approx(subject.position - .05 - player.OUTPUT_LATENCY)


def test_decoding_runs_ahead_while_the_position_follows_the_device(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    requests = []

    def recording():
        requested = yield array.array("h", [100] * 2048)
        while True:
            requests.append(requested)
            requested = yield array.array("h", [100] * 2 * requested)

    monkeypatch.setattr(subject, "_open_stream", lambda _seek_frame: recording())
    subject.play()

    assert len(device.started_with.send(2205)) == 2205 * 2
    assert 1024 + sum(requests) >= 2205 + player.LOOKAHEAD_FRAMES
    assert max(requests) <= player.MAX_READ_FRAMES  # miniaudio refuses a larger read
    assert subject.position == pytest.approx(2205 / 44100)


def test_the_queued_tail_plays_out_before_the_track_finishes(monkeypatch):
    subject, device = loaded_player(monkeypatch)

    def finite():
        yield array.array("h", [100] * 60000)

    monkeypatch.setattr(subject, "_open_stream", lambda _seek_frame: finite())
    subject.play()
    played = 0
    while True:
        try:
            played += len(device.started_with.send(2205))
        except StopIteration:
            break
        assert subject.take_event() is None

    assert played == 60000
    assert subject.take_event().kind == "finished"
    assert subject.playing is False


def test_an_underrun_is_silence_that_neither_plays_padding_nor_moves_the_position(monkeypatch):
    subject, device = loaded_player(monkeypatch)
    subject.set_volume(1.0)
    subject._source = source = SimpleNamespace(last_frames=0)
    ready = []

    def local():
        # Like LocalSource.take: an underrun is padded with zeros and
        # last_frames says how many frames are real.
        requested = 1024
        while True:
            source.last_frames = real = min(requested, ready.pop(0) if ready else 0)
            requested = (yield array.array("h", [100] * 2 * real + [0] * 2 * (requested - real))) or 1024

    monkeypatch.setattr(subject, "_open_stream", lambda _seek_frame: local())
    subject.play()

    assert len(device.started_with.send(1024)) == 0 and subject.position == 0
    ready.append(1024)
    chunk = device.started_with.send(1024)
    assert len(chunk) == 2048 and chunk[0] == 0 and min(chunk[player.FADE_SAMPLES:]) == 100
    assert subject.position == pytest.approx(1024 / 44100)


def test_the_byte_of_a_position_skips_the_id3_tag():
    class Source:
        def __init__(self, data):
            self.data, self.offset = data, 0
        def seek(self, offset, origin):
            self.offset = offset
            return True
        def read(self, count):
            return self.data[self.offset:self.offset + count]

    tagged = b"ID3\x03\x00\x00\x00\x00\x01\x00" + bytes(1000)  # A 128-byte tag after the header.
    assert player.mp3_start(Source(tagged), 50.0, 100.0, 1138) == 138 + 500
    assert player.mp3_start(Source(bytes(1000)), 25.0, 100.0, 1000) == 250
    assert player.mp3_start(Source(bytes(1000)), 500.0, 100.0, 1000) == 1000


def test_a_seek_lands_on_time_at_any_position(monkeypatch, tmp_path):
    """It opens at the byte of the target; decoding up to it took longer the further it was."""

    import shutil
    import subprocess

    miniaudio = pytest.importorskip("miniaudio")
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    path = tmp_path / "marker.mp3"
    made = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=60",
                           "-f", "lavfi", "-i", "sine=f=1000:d=2:r=44100", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=18",
                           "-filter_complex", "[1]aformat=channel_layouts=stereo[t];[0][t][2]concat=n=3:v=0:a=1",
                           "-c:a", "libmp3lame", "-b:a", "128k", str(path)], capture_output=True)
    if made.returncode:
        pytest.skip("FFmpeg has no MP3 encoder")
    subject = player.Player()
    device = FakeDevice()
    monkeypatch.setattr(subject, "_device_for", lambda rate, channels: device)
    source = player.source_type(player.HttpSourceMixin, miniaudio)(FakeSession(path.read_bytes()), URL)
    subject.load(Track(title="t", permalink_url="u"), playback.Stream(url=URL, duration=80.0), None, source)
    subject.play()
    offsets, read = [], source.read
    monkeypatch.setattr(source, "read", lambda count: offsets.append(source.offset) or read(count))
    subject.seek(59.5)
    assert offsets[0] == 0 and min(offsets[1:]) > source.length * .7  # The ID3 header, then the target.
    heard = 0
    while heard < 44100:
        chunk = device.started_with.send(441)
        if max(chunk, default=0) > 2000:
            break
        heard += len(chunk) // 2
    assert abs(59.5 + heard / 44100 - 60.0) < 0.1


def test_volume_scaling_matches_the_per_sample_rescale():
    chunk = array.array("h", [-32768, 32767, 0, -1, 1, 12345, -12345] * 50)
    for volume in (0.0, 0.1, 0.33, 0.8, 0.998):
        assert player.scale_volume(chunk, volume) == array.array("h", [int(s * volume) for s in chunk])


def _local_seek_levels(monkeypatch, tmp_path, target, kick, offset, callbacks):
    from helpers import KICKS, RATE
    from test_beats import sixteenths

    from dj_digger import local_audio

    audio, hits = sixteenths(KICKS[kick], offset=offset)
    path = tmp_path / 'bass.wav'
    path.touch()
    monkeypatch.setattr(local_audio, 'pcm_blocks', lambda *args, **kw: [audio[:6 * RATE].tobytes()])
    source = local_audio.LocalSource(path)
    try:
        with source._lock:
            assert source._lock.wait_for(lambda: source._eof, timeout=3)
        subject, device = loaded_player(monkeypatch)
        subject._source = source
        monkeypatch.setattr(subject, '_open_stream', player.Player._open_stream.__get__(subject))
        subject.set_volume(1.)
        subject.play()
        for _ in range(5):
            device.started_with.send(2205)
        subject.seek(target)
        chunk = device.started_with.send(2205)
        assert subject.position == pytest.approx(target + .05)
        start = int(target * RATE) * 2
        expected = audio[start:start + 4410].tolist()
        for i in range(player.FADE_SAMPLES):
            expected[i] = int(expected[i] * i / player.FADE_SAMPLES)
        assert list(chunk) == expected
        for _ in range(callbacks - 1):
            device.started_with.send(2205)
        assert source.decodes == 1
        first, step, levels = subject.kicks()
        assert first >= target
        return [(first + i * step, v) for i, v in enumerate(levels)], hits
    finally:
        source.join()


@pytest.mark.parametrize('target', [2., 2.17])
def test_local_seek_uses_retained_bass_context_without_playing_it(monkeypatch, tmp_path, target):
    series, hits = _local_seek_levels(monkeypatch, tmp_path, target, 'driven', .12, 1)
    assert max((v for t, v in series if t < hits[5] - .05), default=0.) < .15
    assert max(v for t, v in series if abs(t - hits[5]) < .03) > .75


def test_early_seek_uses_the_first_kick_to_discount_falling_bass(monkeypatch, tmp_path):
    series, hits = _local_seek_levels(monkeypatch, tmp_path, .27, 'plain', .25, 5)
    assert max(v for t, v in series if t < hits[1] - .05) < .3
    assert max(v for t, v in series if abs(t - hits[1]) < .03) > .5


@pytest.mark.parametrize("action", ["paused", "nudge", "replay"])
def test_local_return_to_zero_replays_the_first_samples(monkeypatch, tmp_path, action):
    from dj_digger import local_audio

    path = tmp_path / "marked.wav"
    path.touch()
    pcm = b"".join(bytes([n, 0]) * (44100 * 2) for n in (1, 2, 3))
    monkeypatch.setattr(local_audio, "pcm_blocks", lambda *args, **kw: [pcm])
    source = local_audio.LocalSource(path)
    try:
        with source._lock:
            assert source._lock.wait_for(lambda: source._eof, timeout=3)
        subject = player.Player()
        device = FakeDevice()
        monkeypatch.setattr(subject, "_device_for", lambda rate, channels: device)
        subject.load(Track(title="t", permalink_url="u"), playback.Stream(url=URL, duration=3.), None, source)
        subject.set_volume(1.)
        subject.play()
        first = device.started_with.send(2205)
        assert first[-1] == 1
        subject.seek(2.)
        assert device.started_with.send(2205)[-1] == 3
        if action == "replay":
            for _ in range(19):
                device.started_with.send(2205)
            with pytest.raises(StopIteration):
                device.started_with.send(2205)
            assert subject.play()
        elif action == "nudge":
            subject.nudge(-10.)
        elif action == "paused":
            subject.pause()
            subject.seek(0.)
            assert not subject.playing
            subject.play()
        assert device.started_with.send(2205) == first
        assert subject.position == pytest.approx(.05)
        assert source.decodes == 1
    finally:
        source.join()
