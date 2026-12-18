"""Recognize the shipped schema and register it without rewriting user data."""

import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from .models import playlist_scope, track_key

DDL = (
    'CREATE TABLE track_states (key TEXT PRIMARY KEY, status TEXT NOT NULL, updated TEXT NOT NULL)',
    'CREATE TABLE local_files (path TEXT PRIMARY KEY, mtime REAL NOT NULL, normalized_stem TEXT NOT NULL)',
    'CREATE TABLE track_local_files (key TEXT PRIMARY KEY, path TEXT NOT NULL)',
    'CREATE INDEX idx_local_normalized ON local_files(normalized_stem)',
    'CREATE TABLE crates (source TEXT PRIMARY KEY, title TEXT NOT NULL, updated TEXT NOT NULL, record_json TEXT NOT NULL)',
)
LEGACY_LOCAL_FILES_DDL = (
    'CREATE TABLE local_files (path TEXT PRIMARY KEY, mtime REAL NOT NULL, '
    'size INTEGER NOT NULL, artist TEXT NOT NULL, title TEXT NOT NULL, normalized_stem TEXT NOT NULL)'
)
MEDIA_DDL = (
    "CREATE TABLE media_roots (path TEXT PRIMARY KEY, device INTEGER NOT NULL, inode INTEGER NOT NULL)",
    "CREATE TABLE media_files (id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, signature TEXT NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}', parent_id TEXT, available INTEGER NOT NULL DEFAULT 1)",
    "CREATE INDEX media_identity ON media_files(json_extract(signature, '$[0]'), json_extract(signature, '$[1]'))",
    "CREATE TABLE media_analysis (media_id TEXT PRIMARY KEY REFERENCES media_files(id), signature TEXT NOT NULL DEFAULT '', algorithm TEXT NOT NULL DEFAULT '', result_json TEXT NOT NULL DEFAULT '{}', manual_json TEXT NOT NULL DEFAULT '{}')",
    "CREATE TABLE local_playlist_items (source TEXT NOT NULL REFERENCES crates(source) ON DELETE CASCADE, position INTEGER NOT NULL, media_id TEXT NOT NULL REFERENCES media_files(id), PRIMARY KEY (source, position))",
    "CREATE TABLE playlist_aliases (provider_id TEXT PRIMARY KEY, source TEXT NOT NULL REFERENCES crates(source) ON DELETE CASCADE)",
    "CREATE TABLE media_operations (id TEXT PRIMARY KEY, record_json TEXT NOT NULL)",
)
# Played tracks' envelopes; signature is the local file's, '' for a stream.
WAVEFORM_DDL = (
    "CREATE TABLE waveforms (key TEXT PRIMARY KEY, signature TEXT NOT NULL, samples_json TEXT NOT NULL)",
)
PLAYLIST_DDL = (
    "CREATE TABLE local_playlist_soundcloud_items (source TEXT NOT NULL REFERENCES crates(source) ON DELETE CASCADE, position INTEGER NOT NULL, track_key TEXT NOT NULL, track_json TEXT NOT NULL, PRIMARY KEY (source, position))",
)
COPY_DDL = (
    "CREATE TABLE copy_results (operation TEXT NOT NULL REFERENCES media_operations(id), source TEXT NOT NULL, result_json TEXT NOT NULL, PRIMARY KEY(operation, source))",
)
DECISION_DDL = (
    # No reference to crates: deleting then reimporting a playlist retains its decisions.
    "CREATE TABLE playlist_skips (scope TEXT NOT NULL, key TEXT NOT NULL, PRIMARY KEY(scope, key))",
    "CREATE TABLE manual_files (key TEXT PRIMARY KEY REFERENCES track_local_files(key) ON DELETE CASCADE)",
)
STORE_DDL = (
    "CREATE TABLE store_decisions (key TEXT NOT NULL, store TEXT NOT NULL, "
    "status TEXT NOT NULL, candidates TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(key,store))",
)
RECOVERY_DDL = (
    "CREATE TABLE csv_skip_recovery (source TEXT PRIMARY KEY, digest BLOB NOT NULL)",
)
BACKUP_TIMEOUT = 30.0


class UnsupportedSchema(RuntimeError):
    """Storage cannot be opened safely by this version of the application."""


def signature(conn: sqlite3.Connection) -> tuple:
    # Compare the actual SQL too: extra CHECKs, triggers or collations are not
    # the schema we know even when table_info reports the same column names.
    return tuple(
        (kind, name, ''.join(sql.lower().split()).replace('ifnotexists', ''))
        for kind, name, sql in conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type, name"
        )
    )


def expected_signature(version=1, *, legacy_local_files=False) -> tuple:
    with closing(sqlite3.connect(':memory:')) as conn:
        for statement in (DDL + (MEDIA_DDL if version >= 2 else ()) + (WAVEFORM_DDL if version >= 3 else ())
                          + (PLAYLIST_DDL if version >= 4 else ()) + (COPY_DDL if version >= 5 else ())
                          + (DECISION_DDL if version >= 6 else ()) + (STORE_DDL if version >= 7 else ())
                          + (RECOVERY_DDL if version >= 8 else ())):
            if legacy_local_files and statement == DDL[1]:
                statement = LEGACY_LOCAL_FILES_DDL
            conn.execute(statement)
        return signature(conn)


def recognize(conn: sqlite3.Connection) -> tuple:
    version = conn.execute('PRAGMA user_version').fetchone()[0]
    shape = signature(conn)
    supported = version in (0, 1, 2, 3, 4, 5, 6, 7, 8) and shape == expected_signature(max(1, version))
    if not supported and version in (0, 1):
        supported = shape == expected_signature(legacy_local_files=True)
    if not supported:
        raise UnsupportedSchema(f'Unsupported library schema (version {version}); database left unchanged')
    return version, shape


def backup(conn: sqlite3.Connection, path: Path) -> Path:
    directory = path.parent / 'backups'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name+'-', suffix='.tmp', dir=directory)
    os.close(fd)  # mkstemp creates mode 0600 before SQLite writes any data.
    temporary = Path(name)
    deadline = time.monotonic() + BACKUP_TIMEOUT

    def progress(status, remaining, total):
        if time.monotonic() >= deadline:
            raise TimeoutError('Library backup timed out; schema version unchanged')

    try:
        with closing(sqlite3.connect(temporary, timeout=BACKUP_TIMEOUT)) as destination:
            conn.backup(destination, pages=128, progress=progress, sleep=0.05)
            if destination.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise UnsupportedSchema('Library backup failed integrity check')
        with temporary.open('r+b') as output:
            os.fsync(output.fileno())
        final = temporary.with_suffix('.db')
        os.replace(temporary, final)
        from .media import fsync_directory
        fsync_directory(directory)
        return final
    finally:
        temporary.unlink(missing_ok=True)


def migrate_skips(conn):
    skipped = {key for key, in conn.execute("SELECT key FROM track_states WHERE status='skip'")}
    if not skipped:
        return
    aliases = {source: alias for alias, source in conn.execute("SELECT provider_id, source FROM playlist_aliases")}
    for source, raw in conn.execute("SELECT source, record_json FROM crates"):
        record = json.loads(raw)
        scope = playlist_scope(source, "soundcloud", record.get("provider_id") or aliases.get(source))
        members = {track_key(track) for track in record.get("tracks") or ()}
        members.update(key for key, in conn.execute(
            """SELECT 'local:' || media_id FROM local_playlist_items WHERE source=?
               UNION ALL SELECT track_key FROM local_playlist_soundcloud_items WHERE source=?""",
            (source, source)))
        conn.executemany("INSERT OR IGNORE INTO playlist_skips VALUES(?, ?)",
                         ((scope, key) for key in skipped.intersection(members)))
    # Registered media also have a folder view, independent of all playlist overlays.
    conn.execute("""INSERT INTO playlist_skips SELECT '', key FROM track_states
                    WHERE status='skip' AND key LIKE 'local:%'""")
    conn.execute("""DELETE FROM track_states WHERE status='skip'
                    AND key IN (SELECT key FROM playlist_skips)""")


def open_database(path: Path) -> sqlite3.Connection:
    observed = None
    if path.exists():
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as reader:
            observed = recognize(reader)
    if observed is None:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        os.close(descriptor)
    conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    try:
        # Reserve the writer before backing up via a separate committed reader.
        # The backup API on the active writer itself can wait forever.
        conn.execute('BEGIN IMMEDIATE')
        if observed is None:
            if signature(conn) or conn.execute('PRAGMA user_version').fetchone()[0]:
                raise UnsupportedSchema('Library changed while opening it')
            for statement in DDL + MEDIA_DDL + WAVEFORM_DDL + PLAYLIST_DDL + COPY_DDL + DECISION_DDL + STORE_DDL + RECOVERY_DDL:
                conn.execute(statement)
        else:
            current = recognize(conn)
            if current != observed:
                raise UnsupportedSchema('Library schema changed while opening it')
            if current[0] < 8:
                with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as reader:
                    backup(reader, path)
            if current[0] < 2:
                if current[1] == expected_signature(legacy_local_files=True):
                    for column in ('size', 'artist', 'title'):
                        conn.execute(f'ALTER TABLE local_files DROP COLUMN {column}')
                for statement in MEDIA_DDL:
                    conn.execute(statement)
            if current[0] < 3:
                for statement in WAVEFORM_DDL:
                    conn.execute(statement)
            if current[0] < 4:
                for statement in PLAYLIST_DDL:
                    conn.execute(statement)
            if current[0] < 5:
                for statement in COPY_DDL:
                    conn.execute(statement)
            if current[0] < 6:
                for statement in DECISION_DDL:
                    conn.execute(statement)
                migrate_skips(conn)
            if current[0] < 7:
                for statement in STORE_DDL:
                    conn.execute(statement)
            if current[0] < 8:
                for statement in RECOVERY_DDL:
                    conn.execute(statement)
                if (conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'
                        or conn.execute('PRAGMA foreign_key_check').fetchone()):
                    raise UnsupportedSchema('Migrated library failed integrity check')
        conn.execute('PRAGMA user_version=8')
        conn.commit()
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA foreign_keys=ON')
        conn.row_factory = sqlite3.Row
        return conn
    except BaseException:
        conn.rollback()
        conn.close()
        raise
