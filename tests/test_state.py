import pytest

from dj_digger.models import GOT, NEW, SKIP
from dj_digger.state import FileMatch, TrackState


def test_preview_only_batch_skips_write_but_keeps_preview(tmp_path, monkeypatch):
    state = TrackState(tmp_path / "digger.db")
    monkeypatch.setattr(state.db, "set_track_states", lambda _: pytest.fail("empty write"))
    previews = {}
    state.apply_file_matches([FileMatch("1", "maybe.wav", False, False, 0)], previews=previews)
    assert previews == {"1": ("maybe.wav", 0)}


def test_file_backed_got_remembers_its_path_and_manual_status_forgets_it(tmp_path):
    path = tmp_path / "digger.db"
    audio = tmp_path / "track.wav"
    state = TrackState(path)

    state.set_local_file("1", audio)
    assert state.get("1") == GOT
    assert TrackState(path).local_file("1") == str(audio)

    state.set("1", GOT)
    assert state.get("1") == GOT
    assert state.local_file("1") is None


def test_marking_new_again_forgets_the_track(tmp_path):
    path = tmp_path / "digger.db"
    state = TrackState(path)
    state.set("1", SKIP)
    state.set("1", NEW)

    assert state.get("1") == NEW
    # Read back through a second instance: the row is gone, not merely masked.
    assert TrackState(path).get("1") == NEW


def test_rejects_a_status_it_does_not_know(tmp_path):
    with pytest.raises(ValueError, match="Unknown status"):
        TrackState(tmp_path / "digger.db").set("1", "purchased")


def test_reads_after_the_first_hit_no_sqlite(tmp_path, monkeypatch):
    """A repaint asks for every row's status; only the first ask may cost a query."""

    state = TrackState(tmp_path / "digger.db")
    state.set("1", GOT)

    def boom():
        raise AssertionError("status read went to SQLite")

    monkeypatch.setattr(state.db, "connection", boom)
    assert state.get("1") == GOT
    assert state.get("2") == NEW
    assert state.local_file("1") is None


def test_a_set_updates_the_cache_and_the_database(tmp_path):
    path = tmp_path / "digger.db"
    state = TrackState(path)
    assert state.get("1") == NEW, "the mirror is loaded before the first write"

    state.set("1", SKIP)
    state.set_local_file("2", tmp_path / "two.wav")

    assert state.get("1") == SKIP
    assert state.get("2") == GOT
    fresh = TrackState(path)
    assert fresh.get("1") == SKIP
    assert fresh.local_file("2") == str(tmp_path / "two.wav")


def test_status_and_provenance_rollback_together(tmp_path, monkeypatch):
    state = TrackState(db_path=tmp_path / 'state.db')
    state.set('one', 'skip')
    original = state.db.set_track_local_file
    def fail(key, path):
        original(key, path)
        raise OSError('commit failed')
    monkeypatch.setattr(state.db, 'set_track_local_file', fail)
    with pytest.raises(OSError, match='commit failed'):
        state.set_local_file('one', '/finished.wav')
    assert state.get('one') == 'skip'
    assert state.local_file('one') is None
    assert state.db.all_track_statuses() == {'one': 'skip'}
    assert state.db.all_track_local_files() == {}


def test_playing_takes_new_away_but_never_a_decision(tmp_path):
    from dj_digger.models import OPENED, PLAYED
    path = tmp_path / "digger.db"
    state = TrackState(path)
    assert state.mark_played("1") and state.get("1") == PLAYED
    assert not state.mark_played("1")
    assert TrackState(path).get("1") == PLAYED
    state.set("2", SKIP)
    assert not state.mark_played("2") and state.get("2") == SKIP
    # Opening a played track's links still records the handoff.
    state.mark_opened("1")
    assert state.get("1") == OPENED
