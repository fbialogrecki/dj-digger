"""Synthetic files only. No decoder or network required."""

import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from dj_digger import copies, media, recognition, recordings
from dj_digger.models import GOT, NEW, Track
from dj_digger.services.downloads import DownloadService
from dj_digger.services.library import LibraryService
from dj_digger.state import TrackState

TRACK = Track("Orbit", "", id=10, artist="DJ", duration=210000)


@pytest.fixture
def state(tmp_path, monkeypatch):
    state = TrackState(tmp_path / "test.db")
    monkeypatch.setattr(media, "probe", lambda path, cancel: {
        "signature": media.signature(path), "duration": 210, "tags": {}})

    def fragment(path, cancel, *, start=0, length=120):
        # A different version can sound identical until the final section.
        return {"raw": ("////" if start > 100 and path.read_bytes() == b"edit" else "AQID") * 250}
    monkeypatch.setattr(recordings, "fingerprint", fragment)
    yield state
    state.db.close()


def scan(state, paths, track=TRACK):
    library = LibraryService(state)
    scanner = library.scanner([])
    seen = {track.key: state.observe_file(track.key)}
    scanner.recordings = recognition.build_index(state.db, list(map(str, paths)), [track], seen, threading.Event())
    library.match_tracks([track], scanner, observations=seen)
    return state.local_file(track.key)


def test_disconnected_volume_searches_but_does_not_forget(state, tmp_path):
    missing = tmp_path / "unmounted" / "old.wav"
    state.set_local_file("10", missing)
    assert scan(state, []) == str(missing)
    replacement = tmp_path / "DJ - Orbit.wav"
    replacement.write_bytes(b"song")
    assert scan(state, [replacement]) == str(replacement)
    revision = state.observe_file("10")
    assert scan(state, [replacement]) == str(replacement)
    assert state.observe_file("10") == revision
    assert not state.db.download_history()


def test_confirmed_copies_survive_removal_and_never_erase_a_decision(state, tmp_path):
    original, other = tmp_path / "DJ - Orbit.wav", tmp_path / "other.flac"
    original.write_bytes(b"song")
    other.write_bytes(b"reencoded")
    assert scan(state, [original, other]) == str(original)
    assert copies.available_copies(state.db) == [sorted([str(original), str(other)])]
    seeds = state.db.recording_seeds()
    assert seeds[str(original)] == seeds[str(other)] == state.db.recording_links()["10"]
    original.unlink()
    assert scan(state, [other]) == str(other)
    assert not copies.available_copies(state.db)
    state.detach(["10"])
    assert not scan(state, [other])
    assert state.get("10") == GOT
    state.set_many([("10", GOT)], files={"10": str(original)})
    assert scan(state, [other]) == str(original)


def test_conflicting_versions_and_indistinguishable_intros_stay_separate(state, tmp_path):
    a, b, remix = [tmp_path / name for name in ("DJ - Orbit.wav", "DJ - Orbit.flac", "DJ - Orbit (X Remix).wav")]
    a.write_bytes(b"song")
    b.write_bytes(b"edit")
    remix.write_bytes(b"song")
    assert not scan(state, [a, b, remix])
    assert len(set(state.db.recording_seeds().values())) == 3
    assert not copies.available_copies(state.db)
    assert state.get("10") == NEW


def test_replacement_does_not_inherit_the_path_even_on_next_scan(state, tmp_path):
    path = tmp_path / "DJ - Orbit.wav"
    path.write_bytes(b"song 1")
    assert scan(state, [path])
    path.write_bytes(b"edit")
    assert not scan(state, [path])
    assert not scan(state, [path])
    assert state.get("10") == NEW


def test_file_changed_between_inspection_and_reconciliation_is_not_trusted(state, tmp_path):
    path = tmp_path / "DJ - Orbit.wav"
    path.write_bytes(b"song")
    assert scan(state, [path])
    library = LibraryService(state)
    scanner = library.scanner([])
    seen = {TRACK.key: state.observe_file(TRACK.key)}
    scanner.recordings = recognition.build_index(state.db, [str(path)], [TRACK], seen, threading.Event())
    path.write_bytes(b"a different song")
    library.match_tracks([TRACK], scanner, observations=seen)
    assert state.local_file(TRACK.key) is None


def test_late_manual_choice_survives_recovery(state, tmp_path):
    state.set_local_file(TRACK.key, tmp_path / "missing" / "old.wav")
    path = tmp_path / "DJ - Orbit.wav"
    path.write_bytes(b"song")
    library = LibraryService(state)
    scanner = library.scanner([])
    seen = {TRACK.key: state.observe_file(TRACK.key)}
    scanner.recordings = recognition.build_index(state.db, [str(path)], [TRACK], seen, threading.Event())
    manual = str(tmp_path / "manual.wav")
    state.set_many([(TRACK.key, GOT)], files={TRACK.key: manual})
    library.match_tracks([TRACK], scanner, observations=seen)
    assert state.local_file(TRACK.key) == manual and state.is_manual(TRACK.key)


def test_new_copy_after_original_went_offline_uses_all_three_fragments(state, tmp_path):
    path = tmp_path / "DJ - Orbit.wav"
    path.write_bytes(b"song")
    assert scan(state, [path])
    path.unlink()
    assert not scan(state, [])
    copy = tmp_path / "unknown.flac"
    copy.write_bytes(b"reencoded")
    assert scan(state, [copy]) == str(copy)
    unrelated = replace(TRACK, id=22, title="Another")
    assert not scan(state, [copy], unrelated)


def test_history_only_records_publications_and_preserves_a_manual_link(state, tmp_path):
    service = DownloadService(state)
    client = Mock()
    first, second = tmp_path / "a.wav", tmp_path / "second.zip"
    first.write_bytes(b"audio")
    second.write_bytes(b"archive")
    client.download_track.side_effect = [OSError(), first, second]
    with pytest.raises(OSError):
        service.fetch(client, TRACK, tmp_path)
    assert not state.db.download_history()
    service.fetch(client, TRACK, tmp_path, gate_url="https://invalid.test/?token=private")
    assert scan(state, [first]) == str(first)
    event, = state.db.download_history()
    assert event["source"] == "SoundCloud" and event["product"] == "soundcloud:10"
    assert event["recording_id"] == state.db.recording_links()["10"] and event["media_id"]
    assert event["size"] == 5 and "private" not in repr(event)
    service.fetch(client, TRACK, tmp_path)
    assert state.local_file("10") == str(first)
    state.set_many([("10", GOT)], files={"10": first})
    service.record("10", tmp_path / "third.wav")
    service.record("https://example.test/?token=secret", second)
    events = state.db.download_history()
    assert len(events) == 4 and events[-2]["format"] == ".zip"
    assert events[0]["key"] is None and "secret" not in repr(events)
    assert Path(state.local_file("10")) == first and state.is_manual("10")
    assert events[1]["signature"] is None


def test_history_identifies_a_rename_before_first_scan_and_never_uses_a_gate_token(state, tmp_path):
    class Client:
        def download_track(self, track, directory, *, on_resolved, **options):
            on_resolved(True)
            path = directory / "001.wav"
            path.write_bytes(b"song")
            return path

    original = DownloadService(state).fetch(Client(), TRACK, tmp_path, gate_url="https://hypeddit.com/a?token=secret")
    moved = original.rename(tmp_path / "002.wav")
    assert scan(state, [moved]) == str(moved)
    event, = state.db.download_history()
    assert event["recording_id"] == state.db.recording_links()["10"]
    assert event["path"] == str(original) and event["source"] == "Hypeddit"
    assert "secret" not in repr(event)
    state.detach(["10"])
    assert not scan(state, [moved])


def test_no_fingerprint_uses_identical_bytes_only(state, tmp_path, monkeypatch):
    monkeypatch.setattr(recordings, "fingerprint", lambda *args, **kwargs: {})
    a, b = tmp_path / "DJ - Orbit.wav", tmp_path / "copy.wav"
    a.write_bytes(b"song")
    b.write_bytes(b"song")
    assert scan(state, [a, b]) == str(a)
    assert len(copies.available_copies(state.db)) == 1
    b.write_bytes(b"new")
    scan(state, [a, b])
    assert not copies.available_copies(state.db)


def test_flattened_remixers_never_merge_on_matching_fragments(state, tmp_path):
    one, two = [tmp_path / f"DJ - Orbit {artist} Remix.wav" for artist in ("Alpha", "Beta")]
    for path in (one, two):
        path.write_bytes(b"song")
    assert scan(state, [one, two], replace(TRACK, title="Orbit (Alpha Remix)")) == str(one)
    assert not copies.available_copies(state.db)
    one.unlink()
    assert not scan(state, [two], replace(TRACK, title="Orbit (Alpha Remix)"))


def test_confirmed_download_with_no_provider_mix_can_move(state, tmp_path):
    original = tmp_path / "DJ - Orbit (Sky Remix).wav"
    original.write_bytes(b"song")
    DownloadService(state).record(TRACK.key, original)
    moved = original.rename(tmp_path / "Orbit - New Folder (Sky Remix).wav")
    assert scan(state, [moved]) == str(moved)
    assert not scan(state, [moved], replace(TRACK, id=22))


@pytest.mark.parametrize("filename,accepted", [("unknown.wav", True), ("DJ - Orbit (Cloud Remix).wav", False)])
def test_download_digest_cannot_override_a_conflicting_mix(state, tmp_path, monkeypatch, filename, accepted):
    monkeypatch.setattr(recordings, "fingerprint", lambda *args, **kwargs: {})
    original = tmp_path / "DJ - Orbit (Sky Remix).wav"
    original.write_bytes(b"song")
    DownloadService(state).record(TRACK.key, original)
    assert scan(state, [original]) == str(original)
    original.unlink()
    moved = tmp_path / filename
    moved.write_bytes(b"song")
    assert scan(state, [moved]) == (str(moved) if accepted else None)
    if accepted:
        moved.unlink()
        conflicting = tmp_path / "DJ - Orbit (Cloud Remix).wav"
        conflicting.write_bytes(b"song")
        assert not scan(state, [conflicting])
