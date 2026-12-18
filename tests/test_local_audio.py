import array
import threading

from dj_digger.local_audio import BYTES_PER_FRAME, LEASES, LocalSource


def take_when_ready(source, frames):
    with source._lock:
        assert source._lock.wait_for(
            lambda: source._base + len(source._buffer) >= source._position + frames * BYTES_PER_FRAME,
            timeout=3,
        ), 'no audio arrived'
    chunk = source.take(frames)
    assert source.last_frames == frames
    return chunk


def test_underrun_is_silence_not_eof_and_seek_discards_buffer(tmp_path, monkeypatch):
    from dj_digger import local_audio
    path = tmp_path / 'test.wav'
    path.touch()
    release = threading.Event()

    def blocks(path, *, seek, cancel, **kwargs):
        assert release.wait(3)
        if not cancel.is_set():
            yield (array.array('h', [1000 if seek == 0 else 2000]) * 8192).tobytes()

    monkeypatch.setattr(local_audio, 'pcm_blocks', blocks)
    source = LocalSource(path)
    try:
        assert list(source.take(10)) == [0] * 20
        assert source.last_frames == 0
        for index in range(100):
            source.restart(index + 1)
        assert sum(thread.name == 'local-audio-decoder' for thread in threading.enumerate()) == 1
        release.set()
        assert max(take_when_ready(source, 10)) == 2000
        assert path in LEASES
    finally:
        release.set()
        source.join()
    assert path not in LEASES


def test_seeks_inside_retained_audio_need_no_decoder(tmp_path, monkeypatch):
    from dj_digger import local_audio
    path = tmp_path / 'test.wav'
    path.touch()
    seeks = []

    def blocks(path, *, seek, cancel, **kwargs):
        seeks.append(seek)
        for second in range(10):  # ten seconds of audio, each second stamped with its time
            if cancel.is_set():
                return
            yield (array.array('h', [int(seek) * 100 + second]) * (44100 * 2)).tobytes()

    def settled(source):
        with source._lock:
            assert source._lock.wait_for(lambda: source._eof, timeout=3)

    monkeypatch.setattr(local_audio, 'pcm_blocks', blocks)
    source = LocalSource(path)
    try:
        settled(source)
        assert source.take(10)[0] == 0
        source.restart(3.5)
        assert source.take(10)[0] == 3 and source.decodes == 1
        source.restart(1)
        assert source.take(10)[0] == 1 and seeks == [0.0]
        source.restart(30)  # beyond what is held: a decoder from there
        settled(source)
        assert source.take(10)[0] == 3000 and seeks == [0.0, 30]
        assert source.kick_context(1) is None  # No audio retained before the new decoder.
        source.restart(2)  # dropped when the head jumped forward
        settled(source)
        assert source.take(10)[0] == 200 and seeks == [0.0, 30, 2]
    finally:
        source.join()
    # A small cap trims the audio far behind the head instead of stalling the decoder.
    seeks.clear()
    source = LocalSource(path, retained=4 * 44100 * 4)
    try:
        for second in range(10):
            assert take_when_ready(source, 44100)[0] == second, second
        assert seeks == [0.0]
        source.restart(8.5)
        assert source.take(10)[0] == 8 and seeks == [0.0]
        assert source.kick_context(3 * 44100) is None  # The first half-second was evicted.
        source.restart(1)
        assert take_when_ready(source, 10)[0] == 100 and seeks == [0.0, 1]
        stream = source.stream(0)
        assert not any(next(stream))  # silence until frame zero arrives
        assert take_when_ready(source, 10)[0] == 0 and seeks == [0.0, 1, 0.0]
    finally:
        source.join()
