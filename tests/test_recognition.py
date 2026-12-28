"""Recording identity using synthetic local files and offline provider responses."""
import json
import random
import shutil
import threading
import wave
from dataclasses import replace
from unittest.mock import Mock

import pytest

from dj_digger import media, recognition, recordings
from dj_digger.db import Database
from dj_digger.models import Cancelled, Track
from dj_digger.recognition import Recording, RecordingIndex, build_index

SONG = Track("Premiere: DJ - Orbit [LAB001]", "", id=10, artist="Label", duration=210000)
CODE = "DEABC2400001"
MBID = "7fbd812b-47d1-4ad7-9372-58f92c4bb4ae"


def add(index, path, seconds=210, **tags):
    path.touch()
    item = Recording.read(str(path), media.signature(path), {"duration": seconds, "tags": tags})
    index.add(item)
    return item


@pytest.mark.parametrize("filename,seconds,expected", [
    ("DJ - Orbit (Original Mix)", 210.24, True),
    ("DJ - Orbit (Original Mix)", 210.26, False),
    ("DJ - Orbit", 288, False),
    ("DJ - Orbit (Alex Remix)", 210, False),
    ("DJ - Orbit (Extended Mix)", 210, False),
    ("Different DJ - Orbit", 210, False),
    ("Orbit", 210, False),
    ("DJ - Orbit (VIP)", 210, False),
])
def test_version_and_length_veto_even_a_unique_filename(tmp_path, filename, seconds, expected):
    index = RecordingIndex()
    add(index, tmp_path / (filename + ".wav"), seconds)
    assert bool(index.match(SONG)) is expected


def test_tag_identity_contradiction_ambiguity_and_late_replacement(tmp_path):
    index = RecordingIndex()
    path = tmp_path / "01.flac"
    add(index, path, title="Orbit", artist="DJ", isrc=CODE)
    assert index.match(SONG) == (str(path), True)
    assert not index.match(replace(SONG, isrc="USABC2300001"))
    add(index, tmp_path / "DJ - Orbit.wav")
    assert not index.match(SONG)
    assert index.match(replace(SONG, title="Other upload", isrc="DE-ABC-24-00001")).path == str(path)
    path.write_bytes(b"replacement")
    assert not index.match(replace(SONG, title="Other upload", isrc=CODE))


def test_preview_needs_the_explicit_mix_and_credit(tmp_path):
    index = RecordingIndex()
    add(index, tmp_path / "DJ - Signal (Original Mix).wav", 342)
    track = replace(SONG, title="DJ - Signal (Original Mix)_Low Quality Preview")
    assert index.match(track)
    assert not index.match(replace(track, title="DJ - Signal (Original Mix)"))
    assert not index.match(replace(track, title="DJ - Signal (Extended Mix) Preview"))
    assert not index.match(replace(track, title="Other - Signal (Original Mix) Preview"))


def test_only_track_links_can_identify_a_local_product(tmp_path):
    index = RecordingIndex()
    add(index, tmp_path / "12345678_unknown.wav")
    for url, expected in [("https://www.beatport.com/track/orbit/12345678", True),
                          ("https://www.beatport.com/release/orbit/12345678", False),
                          ("https://beatport.com.invalid/track/orbit/12345678", False)]:
        assert bool(index.match(replace(SONG, purchase_url=url))) is expected
    assert not index.match(SONG)


def test_scan_reuses_metadata_and_fingerprint_and_recovers_moved_file(tmp_path, monkeypatch):
    monkeypatch.delenv("DJ_DIGGER_ACOUSTID_KEY", raising=False)
    monkeypatch.setattr(recordings.requests.Session, "request", lambda *a, **k: pytest.fail("unexpected network"))
    db = Database(tmp_path / "index.db")
    path = tmp_path / "DJ - Orbit.wav"
    path.touch()
    probe = Mock(side_effect=lambda path, cancel: {"signature": media.signature(path), "duration": 210, "tags": {}})
    fp = Mock(return_value={"raw": "AQID" * 250})
    monkeypatch.setattr(media, "probe", probe)
    monkeypatch.setattr(recordings, "fingerprint", fp)
    def scan():
        return build_index(db, [str(path)], [SONG], {SONG.key: Mock(path=old)}, threading.Event())
    old = None
    assert scan().match(SONG)
    assert scan().match(SONG)
    assert probe.call_count == fp.call_count == 1
    old = str(path)
    path = path.rename(tmp_path / "Unknown.wav")
    assert scan().match(SONG) == (str(path), True)
    fp.return_value = {"raw": "////" * 250}
    path.write_bytes(b"different")
    assert not scan().match(SONG)
    assert fp.call_count == 3
    db.close()


def test_online_is_opt_in_bounded_and_scoped_to_the_recording(tmp_path, monkeypatch):
    db = Database(tmp_path / "index.db")
    path = tmp_path / "Unknown.wav"
    path.touch()
    monkeypatch.setenv("DJ_DIGGER_ACOUSTID_KEY", "fixture-client")
    monkeypatch.setattr(media, "probe", lambda path, cancel: {"duration": 210, "signature": media.signature(path)})
    monkeypatch.setattr(recordings, "fingerprint", lambda *a, **k: {"raw": "AQID" * 250, "query": "synthetic"})
    calls = []

    def request(session, method, url, **kwargs):
        assert not session.trust_env and not kwargs["allow_redirects"] and kwargs["stream"]
        calls.append(url)
        if method == "POST":
            assert url == "https://api.acoustid.org/v2/lookup"
            assert kwargs["headers"] == {"Acoustid-App-Key": "fixture-client"}
            assert kwargs["data"] == {"meta": "recordings", "duration": 210, "fingerprint": "synthetic"}
            data = {"status": "ok", "results": [{"score": .99, "recordings": [{"id": MBID}]}]}
        else:
            assert url == "https://musicbrainz.org/ws/2/recording/" + MBID and "headers" not in kwargs
            data = {"id": MBID, "artist-credit": [{"name": "DJ"}], "title": "Orbit", "length": 210010, "isrcs": [CODE]}
        from contextlib import nullcontext
        return nullcontext(Mock(status_code=200, iter_content=lambda size: [json.dumps(data).encode()]))

    monkeypatch.setattr(recordings.requests.Session, "request", request)
    args = db, [str(path)], [SONG], {}, threading.Event()
    index = build_index(*args)
    assert not calls and not index.match(SONG)
    assert recognition.enrich(db, index, args[-1])
    index = build_index(*args)
    assert index.match(SONG).path == str(path)
    assert not recognition.enrich(db, index, args[-1]) and len(calls) == 2
    db.close()


@pytest.mark.parametrize("result", [[], [{"score": .80}], [{"score": .98}, {"score": .96}],
                                    [{"score": 1, "recordings": [{"id": "bad/path"}]}]])
def test_lookup_does_not_follow_uncertain_or_untrusted_ids(monkeypatch, result):
    monkeypatch.setenv("DJ_DIGGER_ACOUSTID_KEY", "fixture")
    request = Mock(return_value={"status": "ok", "results": result})
    monkeypatch.setattr(recordings, "_request", request)
    assert not recordings.Lookup().lookup("test", 210, None)
    assert request.call_count == 1


def test_cancel_before_inspection(tmp_path):
    db = Database(tmp_path / "index.db")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        build_index(db, ["no.wav"], [], {}, cancel)
    db.close()


@pytest.mark.skipif(not all(map(shutil.which, ("fpcalc", "ffmpeg"))), reason="requires Chromaprint and FFmpeg")
def test_chromaprint_with_decoded_local_pcm(tmp_path):
    # Synthetic test signal with a different band of noise every half second.
    rng = random.Random(72)
    path = tmp_path / "test.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 11025, 0, "NONE", ""))
        for _ in range(90):
            step = rng.randrange(1, 60)
            stream.writeframes(b"".join(rng.randbytes(2) * step for _ in range(5512 // step)))
    result = recordings.fingerprint(path, compressed=True)
    assert result["query"] and recordings.same_audio(result["raw"], result["raw"])
    assert not recordings.same_audio(result["raw"], "AAAA" * 250)
    copy = tmp_path / "renamed.flac"
    media.run([media.binary("ffmpeg"), "-nostdin", "-v", "error", *media.input_args(path), str(copy)])
    assert recordings.same_audio(result["raw"], recordings.fingerprint(copy)["raw"])
