"""Tests for SQLite database engine."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from dj_digger.db import Database
from dj_digger.schema import UnsupportedSchema


def test_a_crate_keeps_its_fields_and_its_header_leaves_the_tracks_out(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    crate = {
        "source": "https://soundcloud.com/a/sets/one",
        "title": "One",
        "imported_at": "2026-01-01T00:00:00+00:00",
        "refreshed_at": None,
        "partial": True,
        "new_track_keys": ["k1"],
        "removed_track_keys": [],
        "tracks": [{"title": "x"}, {"title": "y"}, {"title": "z"}],
    }
    db.save_crate(crate)
    assert db.load_crate(crate["source"]) == crate
    assert db.list_crate_headers() == [
        {
            "source": crate["source"],
            "title": "One",
            "updated": "2026-01-01T00:00:00+00:00",
            "partial": True,
            "count": 3,
            "media_count": 0,
            "owner_id": None,
            "provider_id": None,
            "provider": "soundcloud",
        }
    ]
    db.delete_crate(crate["source"])
    assert db.load_crate(crate["source"]) is None


@pytest.mark.parametrize("table", [
    # Written by <=0.8: five chosen columns, no record_json.
    "crates (source TEXT PRIMARY KEY, title TEXT, declared_count INTEGER, updated TEXT, tracks_json TEXT)",
    # Until 1.0 the cache also stored size, artist and title. Alone it is not a library we know.
    """local_files (path TEXT PRIMARY KEY, mtime REAL NOT NULL, size INTEGER NOT NULL,
                    artist TEXT NOT NULL, title TEXT NOT NULL, normalized_stem TEXT NOT NULL)""",
], ids=["crates", "local_files"])
def test_an_old_shaped_table_is_rejected_without_changes(tmp_path: Path, table) -> None:
    """CREATE TABLE IF NOT EXISTS would silently keep that shape, and every read
    would then fail on the missing column - invisibly, as an empty library."""

    db_path = tmp_path / "digger.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE " + table)

    before = db_path.read_bytes()
    with pytest.raises(UnsupportedSchema):
        Database(db_path)
    assert db_path.read_bytes() == before


@pytest.mark.parametrize('version', [0, 1])
def test_register_legacy_schema_backs_up_wal_once(tmp_path, version):
    from dj_digger.schema import DDL

    path = tmp_path / 'library.db'
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        for sql in DDL:
            writer.execute(sql)
        writer.execute(f'PRAGMA user_version={version}')
        writer.execute("INSERT INTO track_states VALUES ('wal-track', 'skip', 'now')")
        db = Database(path)
        assert db.all_track_statuses() == {'wal-track': 'skip'}
        copies = list((tmp_path / 'backups').glob('*.db'))
        assert len(copies) == 1
        with closing(sqlite3.connect(copies[0])) as saved:
            assert saved.execute('PRAGMA user_version').fetchone()[0] == version
            assert saved.execute('SELECT key FROM track_states').fetchone()[0] == 'wal-track'
        if os.name == 'posix':
            assert copies[0].stat().st_mode & 0o777 == 0o600
        db.close()
        Database(path).close()
        assert list((tmp_path / 'backups').glob('*.db')) == copies


@pytest.fixture
def legacy_cache_database(tmp_path):
    from dj_digger.schema import DDL

    path = tmp_path / 'legacy.db'
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        # The cache shape shipped before 1.0, independent of the recognizer.
        conn.execute('''CREATE TABLE local_files (
            path TEXT PRIMARY KEY, mtime REAL NOT NULL, size INTEGER NOT NULL,
            artist TEXT NOT NULL, title TEXT NOT NULL, normalized_stem TEXT NOT NULL
        )''')
        for sql in DDL:
            if not sql.startswith('CREATE TABLE local_files'):
                conn.execute(sql)
        conn.execute("INSERT INTO local_files VALUES ('C:/Music/one.mp3', 1.5, 42, 'Artist', 'One', 'one')")
        conn.execute("INSERT INTO track_states VALUES ('one', 'got', 'now')")
        conn.execute("INSERT INTO track_local_files VALUES ('one', 'C:/Music/one.mp3')")
        conn.execute('INSERT INTO crates VALUES (?, ?, ?, ?)',
                     ('playlist', 'Saved', 'now', '{"source":"playlist","title":"Saved","tracks":[]}'))
        yield path, conn


@pytest.mark.parametrize('version', [0, 1])
def test_legacy_cache_migration_preserves_library_and_backup(legacy_cache_database, version):
    from dj_digger.schema import expected_signature, signature

    path, writer = legacy_cache_database
    writer.execute(f'PRAGMA user_version={version}')
    before = list(writer.iterdump())
    db = Database(path)
    assert db.all_track_statuses() == {'one': 'got'}
    assert db.all_track_local_files() == {'one': 'C:/Music/one.mp3'}
    assert db.get_cached_files() == {'C:/Music/one.mp3': (1.5, 'one')}
    assert db.load_crate('playlist') == {'source': 'playlist', 'title': 'Saved', 'tracks': []}
    db.upsert_local_files([('C:/Music/two.mp3', 2.0, 'two')])
    db.close()
    assert writer.execute('PRAGMA user_version').fetchone()[0] == 9
    assert signature(writer) == expected_signature(9)
    copies = list((path.parent / 'backups').glob('*.db'))
    assert len(copies) == 1
    with closing(sqlite3.connect(copies[0])) as saved:
        assert saved.execute('PRAGMA user_version').fetchone()[0] == version
        assert list(saved.iterdump()) == before
    Database(path).close()
    assert list((path.parent / 'backups').glob('*.db')) == copies


@pytest.mark.parametrize('failure', ['backup', 'timeout', 'migration'])
def test_legacy_cache_failure_preserves_original(legacy_cache_database, monkeypatch, failure):
    from dj_digger import schema

    path, writer = legacy_cache_database
    writer.execute('PRAGMA user_version=1')
    before = list(writer.iterdump())
    if failure == 'backup':
        def fail(*args):
            raise OSError('backup denied')
        monkeypatch.setattr(schema, 'backup', fail)
    elif failure == 'timeout':
        monkeypatch.setattr(schema, 'BACKUP_TIMEOUT', 0)
    else:
        # Fail after the legacy columns have been dropped, exercising rollback.
        monkeypatch.setattr(schema, 'MEDIA_DDL', ('CREATE TABLE local_files (duplicate TEXT)',))
    with pytest.raises((OSError, sqlite3.OperationalError)):
        Database(path)
    assert writer.execute('PRAGMA user_version').fetchone()[0] == 1
    assert list(writer.iterdump()) == before
    # A backup that did not finish leaves nothing behind that could pass for one.
    assert len(list(path.parent.glob('backups/*'))) == (failure == 'migration')


def test_a_damaged_library_is_neither_backed_up_nor_migrated(tmp_path):
    from dj_digger.schema import DDL

    path = tmp_path / 'library.db'
    with closing(sqlite3.connect(path)) as conn:
        for sql in DDL:
            # A row its own table forbids, which SQLite reports as damage.
            conn.execute(sql.replace(' NOT NULL', '') if 'track_states' in sql else sql)
        conn.execute("INSERT INTO track_states VALUES ('one', NULL, 'now')")
        conn.execute('PRAGMA writable_schema=ON')
        conn.execute("UPDATE sqlite_master SET sql=? WHERE name='track_states'", (DDL[0],))
        conn.execute('PRAGMA user_version=1')
        conn.commit()
    before = path.read_bytes()
    with pytest.raises(UnsupportedSchema, match='backup failed'):
        Database(path)
    assert path.read_bytes() == before and not list((tmp_path / 'backups').iterdir())


def test_a_migration_that_breaks_a_reference_is_undone(tmp_path):
    path = tmp_path / 'library.db'
    Database(path).close()
    with closing(sqlite3.connect(path)) as conn:
        for table in ('download_history', 'recording_links', 'recording_copies', 'csv_skip_recovery', 'store_decisions'):
            conn.execute(f'DROP TABLE {table}')
        conn.execute("INSERT INTO manual_files VALUES ('no such track')")
        conn.execute('PRAGMA user_version=6')
        conn.commit()
        before = list(conn.iterdump())
        with pytest.raises(UnsupportedSchema, match='Migrated library'):
            Database(path)
        assert list(conn.iterdump()) == before and conn.execute('PRAGMA user_version').fetchone() == (6,)


def test_a_library_from_a_newer_version_is_left_alone(tmp_path):
    path = tmp_path / 'library.db'
    Database(path).close()
    with closing(sqlite3.connect(path)) as conn:
        conn.execute('PRAGMA user_version=10')  # the same tables, so only the number tells
        with pytest.raises(UnsupportedSchema, match='version 10'):
            Database(path)
        assert conn.execute('PRAGMA user_version').fetchone() == (10,)


def test_legacy_cache_with_unknown_constraint_is_rejected(legacy_cache_database):
    path, writer = legacy_cache_database
    writer.execute('PRAGMA user_version=1')
    writer.execute('CREATE UNIQUE INDEX unexpected ON local_files(size)')
    before = list(writer.iterdump())
    with pytest.raises(UnsupportedSchema):
        Database(path)
    assert list(writer.iterdump()) == before
    assert not (path.parent / 'backups').exists()


@pytest.mark.parametrize('version', [-1, 2, 8, 9])
def test_unknown_version_leaves_database_unchanged(tmp_path, version):
    from dj_digger.schema import DDL

    path = tmp_path / 'library.db'
    with closing(sqlite3.connect(path)) as conn:
        for sql in DDL:
            conn.execute(sql)
        conn.execute(f'PRAGMA user_version={version}')
    before = path.read_bytes()
    with pytest.raises(UnsupportedSchema):
        Database(path)
    assert path.read_bytes() == before
    assert not (tmp_path / 'backups').exists()


def test_connection_never_crosses_thread_boundary(tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    db = Database(tmp_path / 'library.db')
    assert db._owner != threading.get_ident()
    with pytest.raises(RuntimeError, match='belongs'):
        with db.connection():
            pass
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda key: db.set_track_state(str(key), 'got', str(key)), range(40)))
    assert len(db.all_track_statuses()) == 40
    assert len(db.all_track_local_files()) == 40
    db.close()
    db.close()


@pytest.mark.parametrize('device,inode', [
    ((1 << 63) - 1, (1 << 63) - 1),
    (1 << 63, 1 << 63), ((1 << 64) - 1, (1 << 128) - 1),
])
def test_filesystem_identity_round_trips_without_overflow(tmp_path, device, inode):
    path = tmp_path / 'library.db'
    db = Database(path)
    assert db.observe_root('root', device, inode)
    db.close()
    db = Database(path)
    assert db.media_roots() == [{'path': 'root', 'device': device, 'inode': inode}]
    assert db.observe_root('root', device, inode)
    assert not db.observe_root('root', device + 1, inode)
    assert not db.observe_root('root', device, inode + 1)


@pytest.mark.parametrize('device,inode', [(1, 2), ((1 << 64) - 1, (1 << 127) + 100)])
def test_media_identity_filters_rounded_collisions_before_limit(tmp_path, device, inode):
    db = Database(tmp_path / 'library.db')
    # Oversized adjacent IDs become the same REAL in SQLite's JSON index.
    for offset in range(1, 4):
        db.register_media(f'other-inode-{offset}', json.dumps([device, inode + offset, 1, 2, 3]))
        db.register_media(f'other-device-{offset}', json.dumps([device + offset, inode, 1, 2, 3]))
    signature = json.dumps([device, inode, 1, 2, 3])
    exact = [db.register_media(f'exact-{n}', signature)['id'] for n in range(3)]
    matches = db.media_at_identity(signature)
    assert len(matches) == 2
    assert {row['id'] for row in matches} <= set(exact)
    assert db.media_at_identity(json.dumps([device + 4, inode + 4, 1, 2, 3])) == []


def test_playlist_headers_reuse_only_unchanged_committed_reads(tmp_path):
    queries = 0

    def trace(sql):
        nonlocal queries
        if 'FROM crates ORDER BY updated' in sql:
            queries += 1

    def rollback_edit():
        with db.connection(write=True) as conn:
            assert db.list_crate_headers()[0]['title'] == 'External'
            conn.execute("UPDATE crates SET title='Transient'")
            assert db.list_crate_headers()[0]['title'] == 'Transient'
            raise RuntimeError('rollback')

    with closing(Database(tmp_path / 'library.db')) as db:
        db.save_crate({'source': 'first', 'title': 'First', 'tracks': []})
        db._executor.submit(db._conn.set_trace_callback, trace).result()
        db.list_crate_headers()[0]['title'] = 'Mutated'
        headers = db.list_crate_headers()
        assert headers[0]['title'] == 'First' and queries == 1
        headers[0].clear()
        assert db.list_crate_headers()[0]['title'] == 'First' and queries == 1
        db.rename_crate('first', 'Local')
        assert db.list_crate_headers()[0]['title'] == 'Local' and queries == 2
        with closing(sqlite3.connect(db.path)) as writer:
            writer.execute("UPDATE crates SET title='External'")
            writer.commit()
        assert db.list_crate_headers()[0]['title'] == 'External' and queries == 3
        with pytest.raises(RuntimeError, match='rollback'):
            db._executor.submit(rollback_edit).result()
        assert queries == 5
        assert db.list_crate_headers()[0]['title'] == 'External' and queries == 6
        db.delete_crate('first')
        assert db._crate_headers is None
        assert db.list_crate_headers() == []
    assert db._crate_headers is None


def test_wal_read_does_not_wait_for_external_writer(tmp_path):
    db = Database(tmp_path / 'library.db')
    db.set_track_status('one', 'skip')
    with closing(sqlite3.connect(db.path)) as writer:
        writer.execute('BEGIN IMMEDIATE')
        writer.execute("UPDATE track_states SET status='got'")
        assert db.all_track_statuses() == {'one': 'skip'}
        writer.rollback()


def test_batch_delete_refuses_a_playlist_recreated_during_confirmation(tmp_path):
    db = Database(tmp_path / 'library.db')
    for source in ['first', 'second']:
        db.save_crate({'source': source, 'title': source, 'tracks': []})
    generations = db.snapshot_generations()
    db.delete_crate('first')
    db.save_crate({'source': 'first', 'title': 'Recreated', 'tracks': []})
    assert not db.delete_crates(['first', 'second'], generations)
    assert {p['title'] for p in db.list_crate_headers()} == {'Recreated', 'second'}


def test_imported_playlist_retains_ordered_local_additions_across_refresh(tmp_path):
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import Crate, Track
    from dj_digger.services.collection import CollectionService
    from dj_digger.services.library import LibraryService
    from dj_digger.services.local_library import LocalLibrary
    from dj_digger.state import TrackState

    path = tmp_path / 'library.db'
    state = TrackState(path)
    db = state.db
    source = 'https://soundcloud.com/owner/sets/legacy'
    songs = [Track(str(n), f'https://soundcloud.com/owner/{n}', id=n) for n in range(1, 4)]
    db.save_crate(CrateRecord.from_crate(Crate(source, [songs[0], songs[0]], 'Legacy')).to_json())
    file = tmp_path / 'Local.wav'
    file.write_bytes(b'fixture')
    local = LocalLibrary(db).register(file)
    assert db.save_local_playlist(source, None, [songs[0], local, songs[1], songs[1]]) == (2, 2)
    db.set_removed_tracks(source, db.crate_generation(source), ['1', local.key], True)
    assert db.list_crate_headers()[0]['count'] == 1
    assert db.save_local_playlist(source, None, [local, songs[0]]) == (2, 0)
    renamed = file.rename(tmp_path / 'Renamed.wav')
    assert LocalLibrary(db).register(renamed).key == local.key
    state.set_local_file('2', renamed)
    db.close()

    state = TrackState(path)
    db = state.db
    library = LibraryService(state)
    tracks = library.load(source).active_tracks
    assert [t.key for t in tracks] == ['1', '1', local.key, '2']
    assert [t.local_path for t in tracks[-2:]] == [str(renamed)] * 2
    # A confirmed write or profile reimport supplies the server's exact order and duplicates.
    incoming = CrateRecord.from_crate(Crate(source, [songs[1], songs[1], songs[0]], 'Current')).to_json()
    db.remember_collection(dict(incoming, provider_id=123, preserve_order=True), db.snapshot_generations())
    merged = library.load(source).active_tracks
    assert [t.key for t in merged] == ['2', '2', '1', local.key]
    assert [t.local_path for t in merged[:2]] == [str(renamed)] * 2
    [header] = library.headers()
    assert (header.count, header.media_count) == (4, 1)
    record = CollectionService(lambda: db).remember(Crate(source, [songs[2]], 'Again'))
    # The server had confirmed the additions of 1 and 2, so dropping them on SoundCloud now shows here too.
    assert [t.key for t in record.active_tracks] == ['3', local.key]
    assert library.headers()[0].count == 2
    with pytest.raises(ValueError):
        db.save_local_playlist('sc-snapshot:weekly:2026-11-20', None, [songs[0]])
    db.close()


@pytest.mark.parametrize(("version", "failing"), [(5, "RECOVERY_DDL"), (6, "STORE_DDL"), (7, "RECOVERY_DDL"),
                                                  (8, "RECORDING_DDL")])
def test_migration_with_wal_and_rollback(tmp_path, monkeypatch, version, failing):
    from dj_digger import schema

    path = tmp_path / "db"
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        for sql in schema.DDL + schema.MEDIA_DDL + schema.WAVEFORM_DDL + schema.PLAYLIST_DDL + schema.COPY_DDL:
            writer.execute(sql)
        writer.execute("INSERT INTO track_states VALUES('1','got','now')")
        if version >= 6:
            for sql in schema.DECISION_DDL:
                writer.execute(sql)
            schema.migrate_skips(writer)
            writer.execute("INSERT INTO playlist_skips VALUES('csv:tidal:orphan','tidal:1')")
        if version >= 7:
            for sql in schema.STORE_DDL:
                writer.execute(sql)
            writer.execute("INSERT INTO store_decisions VALUES('1','a','none','[]',0)")
        if version >= 8:
            for sql in schema.RECOVERY_DDL:
                writer.execute(sql)
        writer.execute(f"PRAGMA user_version={version}")
        before = list(writer.iterdump())
        with monkeypatch.context() as patch:
            patch.setattr(schema, failing, getattr(schema, failing) + ("invalid SQL",))
            with pytest.raises(sqlite3.OperationalError):
                schema.open_database(path)
        assert list(writer.iterdump()) == before
        assert schema.recognize(writer)[0] == version
        with closing(schema.open_database(path)) as migrated:
            assert schema.recognize(migrated)[0] == 9
            assert not migrated.execute("SELECT * FROM csv_skip_recovery").fetchall()
            assert migrated.execute("SELECT status FROM track_states").fetchone()[0] == "got"
            assert migrated.execute("SELECT COUNT(*) FROM playlist_skips").fetchone()[0] == (version >= 6)
            assert migrated.execute("SELECT COUNT(*) FROM store_decisions").fetchone()[0] == (version >= 7)
            assert migrated.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not migrated.execute("PRAGMA foreign_key_check").fetchall()
        backups = list((tmp_path / "backups").glob("*.db"))
        assert backups
        for backup in backups:
            with closing(sqlite3.connect(backup)) as saved:
                assert list(saved.iterdump()) == before
