"""Recovery across an offline directory, an older media row and a live copy."""

import json
import os
import shutil
import threading
from dataclasses import replace
from unittest.mock import Mock

import pytest

from dj_digger import local_audio, media, recognition, recordings
from dj_digger.models import GOT, NEW, Cancelled, Track
from dj_digger.services.library import LibraryService
from dj_digger.state import TrackState

TRACK = Track("Artist - Night (Sky Remix)", "", id=10, artist="Label", duration=123000)
NAME = "Sky - Artist - Night Sky Remix FREE DL.wav"
PEAKS = list(range(1024))


@pytest.fixture
def library(tmp_path, monkeypatch):
    state = TrackState(tmp_path / "test.db")
    monkeypatch.setattr(media, "probe", lambda path, cancel: {
        "signature": media.signature(path), "duration": 210, "tags": {}})
    monkeypatch.setattr(recordings, "fingerprint", Mock(return_value={"raw": "AQID" * 250}))
    library = LibraryService(state)
    yield library
    library.state.db.close()


def historical(library, root, *, name=NAME):
    linked = root / "incoming" / name
    library.state.set_local_file(TRACK.key, linked)
    path = root / "old" / name
    path.parent.mkdir()
    path.write_bytes(b"audio")
    db = library.state.db
    row = db.register_media(str(path), media.signature(path))
    db.update_media_metadata(row["id"], row["signature"], {"duration": 210})
    return path, row


def inspect(library, paths, tracks=(TRACK,), cancel=None):
    seen = {t.key: library.state.observe_file(t.key) for t in tracks}
    scanner = library.scanner([])
    scanner.recordings = recognition.build_index(library.state.db, list(map(str, paths)), tracks, seen, cancel)
    return scanner, seen


def scan(library, paths, track=TRACK):
    scanner, seen = inspect(library, paths, [track])
    library.match_tracks([track], scanner, observations=seen)
    return library.state.local_file(track.key)


def exported(db, old, target, row, action="copy", status="complete"):
    item = dict(source=str(old), destination=str(target), action=action, signature=row["signature"],
                sha256=media.digest(old))
    db.record_media_operation("job", dict(stage="done", kind="copy", plan=dict(mode="copy", items=[item])))
    db.record_copy_result("job", dict(source=str(old), status=status, sha256=media.digest(target)))
    db.register_media(str(target), media.signature(target), parent_id=row["id"])


def test_confirmed_export_after_two_moves_and_rename(library, tmp_path, monkeypatch):
    old, row = historical(library, tmp_path)
    target = tmp_path / "output.wav"
    shutil.copyfile(old, target)
    exported(library.state.db, old, target, row)
    old.unlink()
    new = target.rename(tmp_path / "unknown.wav")
    digest = Mock(wraps=media.digest)
    monkeypatch.setattr(media, "digest", digest)
    unrelated = tmp_path / "other.wav"
    unrelated.write_bytes(b"not the size")
    for _ in range(2):
        scanner, _ = inspect(library, [new, unrelated])
        assert scanner.match_track(TRACK).path == str(new)
        assert not scanner.match_track(replace(TRACK, id=22))
    assert digest.call_count == 1
    assert scan(library, [new]) == str(new)
    assert library.state.get(TRACK.key) == GOT
    assert library.state.db.media(row["id"])["path"] == str(old)
    assert not library.state.db.download_history()


@pytest.mark.parametrize("action,status", [("copy", "complete"), ("convert", "complete"), ("copy", "prepared")])
def test_no_false_export_proof(library, tmp_path, action, status):
    old, row = historical(library, tmp_path)
    target = tmp_path / NAME
    shutil.copyfile(old, target)
    # Avoid an independent match by size and mtime on fast filesystems.
    os.utime(target, (old.stat().st_atime, old.stat().st_mtime + 10))
    exported(library.state.db, old, target, row, action, status)
    if action == "copy" and status == "complete":
        target.write_bytes(b"other")
        shutil.copystat(old, target)
    old.unlink()
    assert scan(library, [target]) == str(tmp_path / "incoming" / NAME)


@pytest.mark.parametrize("contents,expected", [(b"audio", True), (b"other", False)])
def test_analysis_hash_checks_only_otherwise_matching_copies(library, tmp_path, contents, expected):
    old, row = historical(library, tmp_path)
    analysis = {"signature": row["signature"], "sha256": media.digest(old)}
    library.state.db.save_analysis(row["id"], row["signature"], "test", analysis)
    target = tmp_path / NAME
    target.write_bytes(contents)
    shutil.copystat(old, target)
    old.unlink()
    assert (scan(library, [target]) == str(target)) is expected


def test_stale_analysis_cannot_veto_a_copy(library, tmp_path):
    old, row = historical(library, tmp_path)
    analysis = {"signature": "older", "sha256": "0" * 64}
    library.state.db.save_analysis(row["id"], row["signature"], "test", analysis)
    target = tmp_path / NAME
    shutil.copy2(old, target)
    old.unlink()
    assert scan(library, [target]) == str(target)


def test_signature_duration_and_full_credit_recover_a_copy_not_a_namesake(library, tmp_path):
    old, _ = historical(library, tmp_path)
    path = tmp_path / NAME
    shutil.copy2(old, path)
    old.unlink()
    assert scan(library, [path], replace(TRACK, title="Another - Night (Sky Remix)")) != str(path)
    assert scan(library, [path]) == str(path)


@pytest.mark.parametrize("peaks,actual,legacy,local,expected", [
    (PEAKS, PEAKS, True, True, True),
    (PEAKS, PEAKS, False, True, True),
    (PEAKS, PEAKS[:-1] + [7], False, True, False),
    ([0] * 1024, [0] * 1024, False, True, False),
    ([1, 2] * 512, [1, 2] * 512, False, True, False),
    (PEAKS, PEAKS, False, False, False),
])
def test_exact_local_wave_with_changed_name_and_tags(library, tmp_path, monkeypatch, peaks, actual,
                                                      legacy, local, expected):
    old, row = historical(library, tmp_path)
    db = library.state.db
    db.save_analysis(row["id"], row["signature"], "test",
                     {"signature": row["signature"], "sha256": media.digest(old)})
    db.save_waveform("local:" + row["id"], row["signature"] if local else "",
                     {"peaks": peaks, "bands": []} if legacy else peaks)
    old.unlink()
    path = tmp_path / "new name.wav"
    path.write_bytes(b"longer tag")
    others = [tmp_path / f"other{i}.wav" for i in range(5)]
    for other in others:
        other.touch()
    monkeypatch.setattr(media, "probe", lambda p, cancel: {
        "signature": media.signature(p), "duration": 210,
        "tags": {"title": "Artist - Night Sky Remix Master"} if p == path else {}})
    wave = Mock(return_value=actual)
    monkeypatch.setattr(local_audio, "waveform", wave)
    for _ in range(2):
        scanner, _ = inspect(library, [path, *others])
        assert bool(scanner.match_track(TRACK)) is expected
    assert wave.call_count == int(local and peaks == PEAKS)
    assert recordings.fingerprint.call_count == 3 * (len(others) + 1)


def test_ambiguous_prior_names_and_conflicting_versions(library, tmp_path):
    old, row = historical(library, tmp_path)
    db = library.state.db
    other = tmp_path / "unmounted" / NAME
    db.register_media(str(other), json.dumps([1, 2, 3, 4, 5]))
    new = old.rename(tmp_path / NAME)
    assert scan(library, [new]) != str(new)
    library.state.set_local_file(TRACK.key, old)
    wrong = new.rename(tmp_path / "Artist - Night (Another Remix).wav")
    assert scan(library, [wrong]) != str(wrong)


def test_cancel_restart_and_manual_decisions(library, tmp_path):
    old, _ = historical(library, tmp_path)
    new = old.rename(tmp_path / NAME)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        inspect(library, [new], cancel=cancel)
    state = library.state
    state.db.close()
    library.state = state = TrackState(tmp_path / "test.db")
    scanner, seen = inspect(library, [new])
    assert scanner.match_track(TRACK)
    state.detach([TRACK.key])
    library.match_tracks([TRACK], scanner, observations=seen)
    assert state.local_file(TRACK.key) is None and state.get(TRACK.key) == GOT
    state.reset_global([TRACK.key])
    assert scan(library, [new], replace(TRACK, duration=210000)) is None
    assert state.get(TRACK.key) == NEW


def test_recheck_the_first_candidate_before_batch_commit(library, tmp_path):
    old, _ = historical(library, tmp_path)
    new = old.rename(tmp_path / NAME)
    tracks = [TRACK, replace(TRACK, id=12, title="Other")]
    scanner, seen = inspect(library, [new], tracks)

    def progress(n, total):
        if n == 1:
            new.write_bytes(b"replacement")

    library.match_tracks(tracks, scanner, observations=seen, progress=progress)
    assert library.state.local_file(TRACK.key) != str(new)


@pytest.mark.skipif(not all(map(shutil.which, ("ffmpeg", "ffprobe"))), reason="requires FFmpeg")
def test_real_copy_journal_recovers_a_renamed_export(tmp_path):
    import wave
    from pathlib import Path

    from dj_digger.export import execute, plan_export

    original = tmp_path / "source" / NAME
    original.parent.mkdir()
    with wave.open(str(original), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", ""))
        stream.writeframes(bytes(44100 * 4))
    state = TrackState(tmp_path / "export.db")
    try:
        state.set_local_file(TRACK.key, tmp_path / "offline" / NAME)
        plan = plan_export([original], tmp_path / "disk")
        assert plan.items[0].action == "copy"
        assert execute(plan, state.db)["status"] == "complete"
        current = Path(plan.items[0].destination).rename(tmp_path / "renamed.wav")
        original.unlink()
        assert scan(LibraryService(state), [current]) == str(current)
    finally:
        state.db.close()
