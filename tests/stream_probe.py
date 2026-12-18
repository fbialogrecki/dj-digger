"""Decode the resolved SoundCloud format without opening an audio device."""

from contextlib import closing

import miniaudio

from dj_digger import player


def check_audio(session, stream):
    source = player.open_source(session, stream.url, stream.protocol)
    hls = stream.protocol == "hls"
    try:
        for seconds in ((0, 30, 5) if hls else (0, 30)):
            frame = seconds * player.SAMPLE_RATE
            if hls:
                decoder = source.stream(frame)
            else:
                # Keep the progressive socket rewind and miniaudio frame seek.
                if seconds and not source.seek(0, 0):
                    raise AssertionError("progressive rewind failed")
                decoder = miniaudio.stream_any(
                    source, source_format=miniaudio.FileFormat.MP3,
                    frames_to_read=1024, seek_frame=frame,
                )
            with closing(decoder):
                chunk = next(decoder)
                assert len(chunk) > 0
                assert any(chunk), f"decoded silence at {seconds}s"
    finally:
        source.close()
        if hls:
            source._thread.join(35)
            assert not source._thread.is_alive()
