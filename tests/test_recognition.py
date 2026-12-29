"""Recording identity using synthetic local files."""
import random
import shutil
import threading
import wave
from dataclasses import replace
from unittest.mock import Mock

import pytest

from dj_digger import media, recordings
from dj_digger.db import Database
from dj_digger.models import Cancelled, Track
from dj_digger.recognition import Recording, RecordingIndex, build_index

SONG = Track("Premiere: DJ - Orbit [LAB001]", "", id=10, artist="Label", duration=210000)
CODE = "DEABC2400001"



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


def test_missing_product_tags_skip_url_parsing(tmp_path, monkeypatch):
    parser = Mock(side_effect=AssertionError("unexpected URL parsing"))
    monkeypatch.setattr("dj_digger.recognition._direct_beatport_track_url", parser)
    monkeypatch.setattr("dj_digger.recognition.canonical_store_url", parser)
    assert not add(RecordingIndex(), tmp_path / "Orbit.wav", url="").products


def test_only_track_links_can_identify_a_local_product(tmp_path):
    index = RecordingIndex()
    add(index, tmp_path / "12345678_unknown.wav")
    for url, expected in [("https://www.beatport.com/track/orbit/12345678", True),
                          ("https://www.beatport.com/release/orbit/12345678", False),
                          ("https://beatport.com.invalid/track/orbit/12345678", False)]:
        assert bool(index.match(replace(SONG, purchase_url=url))) is expected
    assert not index.match(SONG)


def test_scan_reuses_metadata_and_fingerprint_and_recovers_moved_file(tmp_path, monkeypatch):
    monkeypatch.setattr("requests.Session.request", lambda *a, **k: pytest.fail("unexpected network"))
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
    assert probe.call_count == 1
    assert [call.kwargs.get("start", 0) for call in fp.call_args_list] == [0, 91, 180]
    old = str(path)
    path = path.rename(tmp_path / "Unknown.wav")
    assert scan().match(SONG) == (str(path), True)
    fp.return_value = {"raw": "////" * 250}
    path.write_bytes(b"different")
    assert not scan().match(SONG)
    assert fp.call_count == 9
    db.close()


def test_old_lookup_data_cannot_supply_a_credit_or_identifier(tmp_path):
    path = tmp_path / "unknown.wav"
    path.touch()
    legacy = {"title": "Orbit", "artist": "DJ", "isrcs": [CODE]}
    metadata = {"duration": 210, "chromaprint": {"raw": "AQID" * 250, "query": "unused", "recording": legacy}}
    item = Recording.read(str(path), media.signature(path), metadata)
    index = RecordingIndex()
    index.add(item)
    assert item.raw == metadata["chromaprint"]["raw"]
    assert not item.codes
    assert not index.match(SONG)
    assert not index.match(replace(SONG, title="Unrelated", isrc=CODE))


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
    result = recordings.fingerprint(path)
    assert set(result) == {"raw"}
    assert recordings.same_audio(result["raw"], result["raw"])
    assert not recordings.same_audio(result["raw"], "AAAA" * 250)
    copy = tmp_path / "renamed.flac"
    media.run([media.binary("ffmpeg"), "-nostdin", "-v", "error", *media.input_args(path), str(copy)])
    assert recordings.same_audio(result["raw"], recordings.fingerprint(copy)["raw"])


@pytest.mark.parametrize("title,stem", [
    ("Premiere: DJ - Lunar, Wind & Rain (Blue Remix)", "DJ - DJ - Lunar Wind Rain Blue Remix"),
    ("DJ - Pulse (Blue x Sky Edit)", "Blue — DJ - Pulse Blue x Sky Edit FREE DL"),
    ("DJ - Static (Blue Unofficial Remix)", "Blue - DJ - Static Blue Unofficial Remix FREE DOWNLOAD"),
    ("DJ - Static (Blue Remix)", "DJ - Static - Blue Remix"),
    ("DJ - Distant Light", "Label | DJ — Distant Light Master"),
    ("DJ - ᴅɪꜱᴛᴀɴᴛ ʟɪɢʜᴛ", "DJ -- Distant Light"),
    ("DJ - Beat (Edit)", "DJ - DJ - Beat EDIT"),
    ("DJ - Beat (Radio Edit)", "DJ - Beat Radio Edit"),
    ("DJ - Beat (Extended Mix)", "DJ - Beat Extended Mix"),
    ("DJ - Beat (Original Mix)", "DJ - Beat Original Mix"),
    ("DJ - Beat (Blue Bootleg)", "DJ - Beat Blue Bootleg"),
    ("DJ - Beat (Blue Flip)", "DJ - Beat Blue Flip"),
    ("DJ - Beat (Blue Mashup)", "DJ - Beat Blue Mashup"),
    ("DJ - Beat Remix [Blue Rework]", "DJ - Beat Remix Blue Rework"),
])
def test_local_flattened_titles(tmp_path, title, stem):
    index = RecordingIndex()
    # Windows forbids | in filenames. NFKC folds its fullwidth form to the same separator.
    add(index, tmp_path / (stem.replace("|", "｜") + ".wav"), title=stem, artist="Label")
    assert index.match(replace(SONG, title=title))


@pytest.mark.parametrize("version,other", [
    ("Original Mix", "Extended Mix"), ("Radio Edit", "Original Mix"), ("Blue Remix", "Green Remix"),
    ("Blue Remix", "Remix"), ("Original Mix", "Blue Remix"), ("Blue Edit", "Blue Remix"),
])
def test_conflicting_flat_mix_in_tags_vetoes_even_exact_name(tmp_path, version, other):
    index = RecordingIndex()
    add(index, tmp_path / f"DJ - Orbit ({version}).wav", title="DJ - Orbit " + other)
    assert not index.match(replace(SONG, title=f"DJ - Orbit ({version})"))
