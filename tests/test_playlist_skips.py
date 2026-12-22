import json
import sqlite3
from contextlib import closing

import pytest

from dj_digger import schema
from dj_digger.models import GOT, NEW, OPENED, PLAYED, SKIP, Crate, Track
from dj_digger.services.collection import CollectionService
from dj_digger.services.library import LibraryService
from dj_digger.state import FileMatch, TrackState


def test_scoped_skip_path_undo_and_stale_scan(tmp_path):
    path = tmp_path / "db"
    state = TrackState(path)
    state.set_local_file("one", "old.wav")
    skip = state.set_many([("one", SKIP)] * 2, "A")
    assert len(skip) == 1
    assert state.get("one", "A") == SKIP and state.get("one", "B") == GOT
    observed = state.observe_file("one")
    assert observed.path == "old.wav"
    got = state.set_many([("one", GOT)], "A", files={"one": "mine.wav"}, revisions={"one": observed.revision})
    assert state.get("one", "A") == GOT and state.observe_file("one").manual
    assert not state.set_many([("one", GOT)], "A", files={"one": "late.wav"}, revisions={"one": observed.revision})
    state.db.close()
    state = TrackState(path)
    current = state.observe_file("one")
    assert current.manual and current.path == "mine.wav"
    state.apply_file_matches([FileMatch("one", None, False, True, current.revision)])
    assert state.local_file("one") == "mine.wav"
    assert LibraryService(state).match_tracks([Track("T", "", id="one")], None) == {"one": "mine.wav"}
    state.undo(got)
    assert state.get("one", "A") == SKIP and state.local_file("one") == "old.wav"
    state.undo(skip)
    assert state.get("one", "A") == GOT and not state.observe_file("one").manual
    state.set("one", SKIP, "B")
    state.set("one", NEW, "B")
    assert state.get("one", "B") == GOT and state.local_file("one") == "old.wav"
    reset = state.reset_global(["one"], "A")
    assert state.get("one", "B") == NEW and state.local_file("one") == "old.wav"
    state.undo(reset)
    detach = state.detach(["one"], "B")
    assert state.get("one", "A") == GOT and state.local_file("one") is None
    state.undo(detach)
    assert state.local_file("one") == "old.wav"


def test_undo_checks_both_renamed_files_and_preserves_a_later_assignment(tmp_path):
    from dj_digger.services.local_library import LocalLibrary

    state = TrackState(tmp_path / "db")
    library = LocalLibrary(state.db, state=state)
    first, second = tmp_path / "first.wav", tmp_path / "second.wav"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    a, b = library.register(first), library.register(second)
    initial = state.set_many([("1", GOT)], "A", files={"1": first})
    replaced = state.set_many([("1", GOT)], "A", files={"1": second})
    moved_a = first.rename(tmp_path / "moved.wav")
    assert library.register(moved_a).local_id == a.local_id
    moved_b = library.rename(b, "latest")
    second.write_bytes(b"foreign")
    assert library.register(second).local_id != b.local_id
    later = state.set_many([("1", GOT)], "A", files={"1": second})
    assert not state.undo(replaced)
    assert state.local_file("1") == str(second)
    assert state.undo(later) and state.local_file("1") == str(moved_b)
    assert state.undo(replaced) and state.local_file("1") == str(moved_a)
    assert state.undo(initial) and state.local_file("1") is None


def test_undo_never_falls_back_to_a_path_with_a_different_id(tmp_path):
    state = TrackState(tmp_path / "db")
    path = str(tmp_path / "old.wav")
    state.db.register_media(path, "[1,2,3,4,5]")
    state.set_many([("1", GOT)], "A", files={"1": path})
    detached = state.detach(["1"], "A")
    with closing(sqlite3.connect(state.db.path)) as conn, conn:
        conn.execute("UPDATE media_files SET id='other' WHERE path=?", (path,))
    assert not state.undo(detached)
    assert state.local_file("1") is None and not state.is_manual("1")


def test_skip_not_replaced_by_automatic_marks_or_late_undo(tmp_path):
    state = TrackState(tmp_path / "db")
    state.set("one", SKIP, "A")
    assert not state.mark_played("one", "A")
    state.mark_opened("one", "A")
    assert state.get("one", "B") == NEW
    assert state.mark_played("one", "B")
    assert state.get("one", "A") == SKIP and state.get("one", "B") == PLAYED
    state.mark_opened("one", "B")
    state.set("one", NEW, "A")
    assert state.get("one", "A") == OPENED
    change = state.set("one", GOT, "A")
    state.set_many([("one", GOT)], "B", files={"one": "later.wav"})
    assert not state.undo(change)
    assert state.local_file("one") == "later.wav"


def test_alias_upgrade_reimport_and_same_title(tmp_path):
    path = tmp_path / "db"
    state = TrackState(path)
    db = state.db
    service = CollectionService(lambda: db)
    track = Track("One", "https://soundcloud.com/a/one", id=1)
    old = service.remember(Crate("legacy", [track], "DJ"))
    state.set(track.key, SKIP, old.scope)
    refreshed = service.remember(Crate("legacy", [track], "DJ", provider_id=42))
    assert state.get(track.key, refreshed.scope) == SKIP
    db.delete_crate(old.source)
    db.close()
    state = TrackState(path)
    db = state.db
    restored = service.remember(Crate("changed", [track], "DJ", provider_id=42))
    other = service.remember(Crate("different", [track], "DJ", provider_id=43))
    assert state.get(track.key, restored.scope) == SKIP and state.get(track.key, other.scope) == NEW


def test_atomic_rollback_does_not_publish_decisions(tmp_path, monkeypatch):
    state = TrackState(tmp_path / "db")
    state.set("one", SKIP, "A")
    original = state.db.set_track_state

    def fail(key, status, path):
        if key == "two":
            raise OSError("rollback")
        original(key, status, path)

    monkeypatch.setattr(state.db, "set_track_state", fail)
    with pytest.raises(OSError):
        state.set_many([("one", GOT), ("two", GOT)], "A", files={"one": "file.wav"})
    state.db.close()
    for current in (state, TrackState(tmp_path / "db")):
        assert current.get("one", "A") == SKIP and current.get("two", "A") == NEW
        assert current.local_file("one") is None


@pytest.mark.parametrize("version", range(6))
def test_direct_migration_with_wal_and_local_members(tmp_path, version):
    path = tmp_path / "db"
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        for statements in (schema.DDL, (), schema.MEDIA_DDL, schema.WAVEFORM_DDL,
                           schema.PLAYLIST_DDL, schema.COPY_DDL)[:version + 1]:
            for statement in statements:
                writer.execute(statement)
        writer.execute(f"PRAGMA user_version={version}")
        writer.executemany("INSERT INTO track_states VALUES(?, 'skip', 'now')",
                           [(key,) for key in ("1", "2", "local:x", "orphan")])
        for source in ("A", "B"):
            raw = json.dumps({"source": source, "tracks": [{"id": 1}, {"id": 1}]})
            writer.execute("INSERT INTO crates VALUES(?, 'T', 'now', ?)", (source, raw))
        if version >= 2:
            writer.execute("INSERT INTO playlist_aliases VALUES('42','A')")
            writer.execute("INSERT INTO media_files(id,path,signature) VALUES('x','file.wav','[1,2]')")
            writer.execute("INSERT INTO local_playlist_items VALUES('B',0,'x')")
        if version >= 4:
            writer.execute("INSERT INTO local_playlist_soundcloud_items VALUES('B',1,'2','{}')")
        before = list(writer.iterdump())
        state = TrackState(path)
        assert writer.execute("PRAGMA user_version").fetchone()[0] == 8
        assert state.get("1", "A") == state.get("1", "B") == SKIP
        assert state.get("1", "C") == NEW and state.get("orphan") == SKIP
        assert state.get("local:x") == SKIP and state.get("local:x", "A") == NEW
        if version >= 2:
            assert state.get("local:x", "B") == state.get("1", "soundcloud:42") == SKIP
        if version >= 4:
            assert state.get("2", "B") == SKIP and state.get("2", "A") == NEW
        with closing(sqlite3.connect(next((tmp_path / "backups").glob("*.db")))) as saved:
            assert list(saved.iterdump()) == before


def test_skip_undo_preserves_newer_global_result(tmp_path):
    state = TrackState(tmp_path / "db")
    decision = state.set("1", SKIP, "A")
    state.set_many([("1", GOT)], "B", files={"1": "new.wav"})
    state.undo(decision)
    assert state.get("1", "A") == GOT and state.local_file("1") == "new.wav"


def test_v6_failure_rolls_back_skip_migration(tmp_path, monkeypatch):
    path = tmp_path / "db"
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        for sql in schema.DDL + schema.MEDIA_DDL + schema.WAVEFORM_DDL + schema.PLAYLIST_DDL + schema.COPY_DDL:
            writer.execute(sql)
        writer.execute("PRAGMA user_version=5")
        writer.execute("INSERT INTO track_states VALUES('local:1','skip','now')")
        before = list(writer.iterdump())
        migrate = schema.migrate_skips

        def fail(conn):
            migrate(conn)
            raise OSError("migration interrupted")

        monkeypatch.setattr(schema, "migrate_skips", fail)
        with pytest.raises(OSError):
            schema.open_database(path)
        assert writer.execute("PRAGMA user_version").fetchone()[0] == 5
        assert list(writer.iterdump()) == before


def test_missing_index_entry_only_clears_the_track_linked_to_it(tmp_path):
    state = TrackState(tmp_path / "db")
    library = LibraryService(state)
    linked, unlinked = [Track("Song Title", "", artist="Artist", id=i) for i in (1, 2)]
    path = tmp_path / "Artist - Song Title.wav"
    path.touch()
    scanner = library.scanner([tmp_path])
    scanner.scan()
    library.match_tracks([linked], scanner)
    assert state.local_file(linked.key) == str(path)
    state.set_many([(unlinked.key, GOT)], "A", files={})
    state.set(unlinked.key, SKIP, "B")

    path.unlink()
    scanner = library.scanner([tmp_path])
    scanner.scan()
    library.match_tracks([linked, unlinked], scanner)
    assert state.get(linked.key) == NEW and state.local_file(linked.key) is None
    assert state.get(unlinked.key, "B") == SKIP
    assert state.get(unlinked.key, "A") == GOT and state.local_file(unlinked.key) is None


@pytest.mark.parametrize("promote", [True, False])
def test_undo_never_follows_a_reused_url(tmp_path, promote):
    state = TrackState(tmp_path / "db")
    service = CollectionService(lambda: state.db)
    source = "https://soundcloud.com/artist/sets/mix"
    track = Track("One", "https://soundcloud.com/artist/one", id=1)
    old = service.remember(Crate(source, [track]))
    state.set(track.key, SKIP, old.scope)
    change = state.set(track.key, NEW, old.scope)
    if promote:
        service.remember(Crate(source, [track], provider_id=42))
    state.db.delete_crate(source)
    other = service.remember(Crate(source, [track], provider_id=43))
    state.undo(change)
    assert state.get(track.key, other.scope) == NEW
    assert state.get(track.key, "soundcloud:42") == (SKIP if promote else NEW)


def test_undo_pins_promoted_scope_even_during_commit(tmp_path, monkeypatch):
    state = TrackState(tmp_path / "db")
    service = CollectionService(lambda: state.db)
    source = "https://soundcloud.com/artist/sets/mix"
    track = Track("One", "https://soundcloud.com/artist/one", id=1)
    old = service.remember(Crate(source, [track]))
    state.set_many([(track.key, GOT)], old.scope, files={track.key: "earlier.wav"})
    state.set(track.key, SKIP, old.scope)
    change = state.set_many([(track.key, GOT)], old.scope, files={track.key: "later.wav"})
    commit = state.db.apply_decisions

    def reuse(*args, **kwargs):
        service.remember(Crate(source, [track], provider_id=42))
        state.db.delete_crate(source)
        service.remember(Crate(source, [track], provider_id=43))
        return commit(*args, **kwargs)

    monkeypatch.setattr(state.db, "apply_decisions", reuse)
    assert state.undo(change)
    assert state.get(track.key, "soundcloud:43") == GOT
    assert state.get(track.key, "soundcloud:42") == SKIP
    assert state.local_file(track.key) == "earlier.wav" and state.is_manual(track.key)


def test_undo_local_skip_and_reset_leave_global_tables_untouched(tmp_path):
    state = TrackState(tmp_path / "db")
    skip = state.set("one", SKIP, "A")
    reset = state.set("one", NEW, "A")
    state.set_many([("one", GOT)], "B", files={"one": "later.wav"})
    db = state.db
    statements = []
    db._executor.submit(db._conn.set_trace_callback, statements.append).result()
    try:
        assert state.undo(reset) and state.get("one", "A") == SKIP
        assert state.undo(skip) and state.get("one", "A") == GOT
    finally:
        db._executor.submit(db._conn.set_trace_callback, None).result()
    assert state.local_file("one") == "later.wav" and state.is_manual("one")
    writes = [sql for sql in statements if sql.startswith(("INSERT", "DELETE", "UPDATE", "REPLACE"))]
    assert len(writes) == 2 and all("playlist_skips" in sql for sql in writes)
