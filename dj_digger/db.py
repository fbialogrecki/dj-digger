"""SQLite repositories with a single connection owner and explicit transactions."""

import hashlib
import json
import os
import sqlite3
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from functools import wraps
from itertools import batched
from pathlib import Path
from typing import Any
from uuid import uuid4
from weakref import WeakSet, WeakValueDictionary

from .media import MediaError, signature
from .models import REMOTE_PROVIDERS, provider_key, track_key
from .paths import data_dir
from .schema import open_database


def _csv_digest(record):
    keys = [track_key(track) for track in record["tracks"]]
    return hashlib.sha256(json.dumps([record["provider"], keys]).encode()).digest()


def _select_in(conn, sql, keys):
    """Every row of ``sql`` whose last named column is one of ``keys``."""
    rows = []
    # SQLite caps bound parameters; 500 per query stays well under every build's limit.
    for chunk in batched(keys, 500):
        rows += conn.execute(f"{sql} IN ({','.join('?' * len(chunk))})", chunk).fetchall()
    return rows


@dataclass
class UndoScope:
    """Shared only by live undo records. Never retain deleted playlist contents."""
    scope: str | None
    csv_digest: bytes | None = None


_DATABASES = WeakSet()
# Rows of playlist_skips under this name, never a playlist's own, hold the tracks whose file the person refused.
REFUSED_FILE = "refused-file"
_ALIAS_UNCHECKED = object()

# One Database per file for the whole process. Before this, library._db() built a
# fresh one on every call, and each one opened its own connection, re-ran every
# CREATE TABLE, and closed nothing. The lock covers _INSTANCES, which is
# read-then-written from worker threads (the library scan, downloads).
_INSTANCES: dict[Path, "Database"] = {}
_LOCK = threading.Lock()


def default_db_path() -> Path:
    return data_dir() / "digger.db"


def database(db_path: Path | None = None) -> "Database":
    """The shared Database for this file, built on first use."""

    path = (Path(db_path) if db_path else default_db_path()).expanduser().resolve()
    with _LOCK:
        instance = _INSTANCES.get(path)
        if instance is None or instance._closed:
            instance = Database(path)
            _INSTANCES[path] = instance
        return instance

def owned(method):
    """Run one repository call on the connection's owning thread."""
    @wraps(method)
    def invoke(self, *args, **kwargs):
        if threading.get_ident() == self._owner:
            return method(self, *args, **kwargs)
        return self._executor.submit(method, self, *args, **kwargs).result()
    return invoke


class Database:
    """One connection, created, used and closed on a dedicated thread.

    Public calls are synchronous for CLI/worker use. UI callers must await
    asyncio.to_thread; no cursor or connection crosses this boundary.
    """

    def __init__(self, db_path: Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="digger-db")
        self._owner = None
        self._closed = False
        self._store_revisions = {}
        self._undo_scopes: WeakValueDictionary[str, UndoScope] = WeakValueDictionary()
        self._generations: dict[str, str] = {}
        self._last_stem_miss_version = None
        self._searchable_stems = None
        self._generation_lock = threading.Lock()
        try:
            self._executor.submit(self._open).result()
        except BaseException:
            self._executor.shutdown()
            raise
        _DATABASES.add(self)

    def _open(self) -> None:
        self._owner = threading.get_ident()
        self._conn = open_database(self.path)
        self._crate_headers = None
        self._links = None
        # Only IDs moved in this session need to invalidate existing row snapshots.
        self.moved_media = {}
        self.pending_renames = {}
        for operation, in self._conn.execute("SELECT id FROM media_operations WHERE id GLOB 'rename:*'").fetchall():
            self.recover_rename(operation.removeprefix('rename:'))
        # Shared with TrackState: legacy URL-only playlists can gain an ID on refresh.
        self._scopes = {source: self._alias_scope(key)
                        for key, source in self._conn.execute("SELECT provider_id, source FROM playlist_aliases")}
        self._skips = {(scope, key) for scope, key in self._conn.execute("SELECT scope, key FROM playlist_skips")}

    @staticmethod
    def _alias_scope(alias):
        return "soundcloud:" + alias if alias.isdecimal() else alias

    def scope_for(self, source):
        return self._scopes.get(source, source)

    def undo_scope(self, scope):
        with self._generation_lock:
            scope = self.scope_for(scope)
            return self._undo_scopes.setdefault(scope, UndoScope(scope))

    def is_skipped(self, scope, key):
        return (self.scope_for(scope), key) in self._skips

    def _promote_scope(self, conn, source, alias):
        scope = self._alias_scope(alias)
        if scope == source or self.scope_for(source) == scope:
            return []
        keys = [key for key, in conn.execute("SELECT key FROM playlist_skips WHERE scope=?", (source,))]
        if keys:
            conn.executemany("INSERT OR IGNORE INTO playlist_skips VALUES(?, ?)", ((scope, key) for key in keys))
            conn.execute("DELETE FROM playlist_skips WHERE scope=?", (source,))
        return keys

    def _publish_scope(self, source, alias, keys):
        scope = self._alias_scope(alias)
        for key in keys:
            self._skips.add((scope, key))
        with self._generation_lock:
            self._scopes[source] = scope
            if origin := self._undo_scopes.pop(source, None):
                # Pin legacy URL decisions to the first resolved ID, even after deletion.
                origin.scope = scope
        for key in keys:
            self._skips.discard((source, key))

    def close(self) -> None:
        if not self._closed:
            def close_connection():
                self._crate_headers = None
                self._conn.close()
            self._executor.submit(close_connection).result()
            self._closed = True
            self._executor.shutdown()

    @contextmanager
    def connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if threading.get_ident() != self._owner:
            raise RuntimeError("SQLite connection belongs to its database thread")
        conn = self._conn
        # Nested repository calls participate in the outer transaction.
        if conn.in_transaction:
            yield conn
            return
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    @owned
    def store_decisions(self, keys):
        rows = {}
        with self.connection() as conn:
            for key, store, status, candidates, updated in _select_in(
                conn, "SELECT * FROM store_decisions WHERE key", keys
            ):
                rows[key, store] = status, json.loads(candidates), updated
        return rows

    def store_revision(self, source):
        # A normal refresh keeps crate_generation (the deletion guard), but
        # invalidates pending store proposals drawn from earlier metadata.
        with self._generation_lock:
            return self._generations.get(source), self._store_revisions.get(source)

    @owned
    def save_store_decision(self, key, store, status, candidates, updated, *, expected=..., current=None):
        """A search finishing late must not undo a concurrent decision."""
        with self.connection(write=True) as conn:
            if current is not None and not current():
                return False
            if expected is not ...:
                row = conn.execute("SELECT updated FROM store_decisions WHERE key=? AND store=?",
                                   (key, store)).fetchone()
                if (row[0] if row else None) != expected:
                    return False
            if status is None:
                conn.execute("DELETE FROM store_decisions WHERE key=? AND store=?", (key, store))
            else:
                conn.execute("INSERT OR REPLACE INTO store_decisions VALUES(?,?,?,?,?)",
                             (key, store, status, json.dumps(candidates), updated))
        return True

    @owned
    def set_track_state(self, key: str, status: str, path: str | None) -> None:
        """Commit status and provenance together, including manual removal."""
        with self.connection(write=True):
            self.set_track_status(key, status)
            if path is None:
                self.delete_track_local_file(key)
            else:
                self.set_track_local_file(key, path)

    @owned
    def set_track_states(self, updates: list[tuple[str, str, str | None]]) -> None:
        with self.connection(write=True):
            for key, status, path in updates:
                self.set_track_state(key, status, path)

    @owned
    def manual_files(self):
        with self.connection() as conn:
            return {key for key, in conn.execute("SELECT key FROM manual_files")}

    @owned
    def apply_decisions(self, decisions, *, expected_crate: tuple[str, str] | None = None) -> bool:
        """One commit for status, link, provenance and the affected playlist only."""
        with self.connection(write=True) as conn:
            if expected_crate is not None:
                source, generation = expected_crate
                if self.crate_generation(source) != generation:
                    return False
            if any(item.resolved_scope is None for item in decisions):
                return False
            for item in decisions:
                scope = item.resolved_scope
                if not item.previous or (item.status, item.path, item.manual) != (
                        item.previous.status, item.previous.path, item.previous.manual):
                    self.set_track_state(item.key, item.status, item.path)
                    conn.execute("DELETE FROM recording_links WHERE key=?", (item.key,))
                    if item.manual:
                        conn.execute("INSERT OR IGNORE INTO manual_files VALUES(?)", (item.key,))
                        conn.execute("""INSERT INTO recording_links SELECT ?,c.recording_id,'manual'
                                        FROM media_files m JOIN recording_copies c ON m.id=c.media_id
                                        WHERE m.path=? AND m.signature=c.signature""", (item.key, item.path))
                if item.skipped:
                    conn.execute("INSERT OR IGNORE INTO playlist_skips VALUES(?, ?)", (scope, item.key))
                else:
                    conn.execute("DELETE FROM playlist_skips WHERE scope=? AND key=?", (scope, item.key))
                if not item.previous or item.refused != item.previous.refused:
                    conn.execute("INSERT OR IGNORE INTO playlist_skips VALUES(?, ?)" if item.refused else
                                 "DELETE FROM playlist_skips WHERE scope=? AND key=?", (REFUSED_FILE, item.key))

            for scope in {item.scope for item in decisions if item.scope.startswith("csv:")}:
                origin = self._undo_scopes.get(scope)
                if origin and origin.csv_digest:
                    # An undo can restore a skip after deletion, but never offer an active list.
                    conn.execute("""INSERT OR IGNORE INTO csv_skip_recovery
                                    SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM crates WHERE source=?)
                                    AND EXISTS (SELECT 1 FROM playlist_skips WHERE scope=?)""",
                                 (scope, origin.csv_digest, scope, scope))
                conn.execute("""DELETE FROM csv_skip_recovery WHERE source=?
                                AND NOT EXISTS (SELECT 1 FROM playlist_skips WHERE scope=?)""", (scope, scope))

        for item in decisions:
            for scope, held in ((item.resolved_scope, item.skipped), (REFUSED_FILE, item.refused)):
                if held:
                    self._skips.add((scope, item.key))
                else:
                    self._skips.discard((scope, item.key))
        return True

    @owned
    def accept_file(self, key: str) -> None:
        """A download gave the track a file: automatic matches may follow it again."""
        if self.is_skipped(REFUSED_FILE, key):
            with self.connection(write=True) as conn:
                conn.execute("DELETE FROM playlist_skips WHERE scope=? AND key=?", (REFUSED_FILE, key))
            self._skips.discard((REFUSED_FILE, key))

    # --- Track State API ---
    @owned
    def set_track_status(self, key: str, status: str) -> None:
        updated = datetime.now(UTC).isoformat(timespec="seconds")
        with self.connection(write=True) as conn:
            if status == "new":
                conn.execute("DELETE FROM track_states WHERE key = ?", (str(key),))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO track_states (key, status, updated) VALUES (?, ?, ?)",
                    (str(key), status, updated)
                )

    @owned
    def all_track_statuses(self) -> dict[str, str]:
        """Every non-new status at once; the table only holds the marked rows."""
        with self.connection() as conn:
            rows = conn.execute("SELECT key, status FROM track_states").fetchall()
            return {row["key"]: row["status"] for row in rows}

    def pending_sources(self):
        return {source for source, _ in self.pending_renames.copy().values()}

    @owned
    def all_track_local_files(self, *, include_pending=False) -> dict[str, str]:
        with self.connection() as conn:
            files = dict(conn.execute("SELECT key, path FROM track_local_files"))
            if self.pending_renames and not include_pending:
                blocked = self.pending_sources()
                return {key: path for key, path in files.items() if path not in blocked}
            return files

    @owned
    def set_track_local_file(self, key: str, path: str) -> None:
        with self.connection(write=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO track_local_files (key, path) VALUES (?, ?)",
                (str(key), path),
            )

    @owned
    def delete_track_local_file(self, key: str) -> None:
        with self.connection(write=True) as conn:
            conn.execute("DELETE FROM track_local_files WHERE key = ?", (str(key),))

    def crate_generation(self, source: str) -> str:
        with self._generation_lock:
            return self._generations.get(source, "initial")

    def snapshot_generations(self):
        with self._generation_lock:
            return dict(self._generations)

    @owned
    def remember_collection(self, incoming: dict, generation: str | None = None, *, unchanged=None,
                            session_guard=nullcontext, forget_keys=(), expected_alias=_ALIAS_UNCHECKED):
        """Refresh current collection fields, retaining unrelated local decisions."""
        if forget_keys and (unchanged is None or generation is None or incoming.get('partial')
                            or not incoming.get('provider_id') or expected_alias is _ALIAS_UNCHECKED):
            raise ValueError('Forgetting membership requires a guarded playlist compare-and-swap')
        source = incoming["source"]
        with session_guard() as check_session, self.connection(write=True) as conn:
            if forget_keys and not callable(check_session):
                raise ValueError('Forgetting membership requires a pinned account')
            provider = incoming.get('provider', 'soundcloud')
            provider_id = incoming.get('provider_id')
            if provider != 'soundcloud' and (provider not in REMOTE_PROVIDERS or forget_keys):
                raise ValueError('Unsupported collection provider')
            if provider_id:
                if provider == 'soundcloud' and (type(provider_id) is not int or provider_id <= 0):
                    raise ValueError('Invalid SoundCloud playlist identity')
                alias_key = str(provider_id) if provider == 'soundcloud' else provider_key(provider, provider_id)
                alias = conn.execute('SELECT source FROM playlist_aliases WHERE provider_id=?', (alias_key,)).fetchone()
                if expected_alias is not _ALIAS_UNCHECKED and (alias['source'] if alias else None) != expected_alias:
                    return None
                if alias is not None:
                    if unchanged is not None and alias['source'] != source:
                        return None
                    source = alias['source']
                    incoming = dict(incoming, source=source)
            if isinstance(generation, dict):
                if generation.get(source, "initial") != self.crate_generation(source):
                    return None
            elif generation is not None and self.crate_generation(source) != generation:
                return None
            current = self.load_crate(source)
            if current is not None:
                saved_provider = current.get('provider', 'soundcloud')
                if (saved_provider != provider and {saved_provider, provider} != {'youtube', 'youtube_music'}
                        or provider_id and current.get('provider_id') not in (None, provider_id)):
                    return None
            if unchanged is not None and current != unchanged:
                return None
            if current is not None and incoming.get("partial"):
                # Return the requested slice for export while retaining the saved collection.
                return dict(incoming, removed_track_keys=current.get("removed_track_keys", []))
            if current is None:
                current = incoming
            elif forget_keys:
                # One confirmed removal: the last server list less that track, not a fresh full read, so it neither
                # restamps the refresh nor settles other tracks' intent against that older list.
                current["tracks"] = incoming["tracks"]
            else:
                known = {track_key(track) for track in current.get("tracks", [])}
                added = {row[0] for row in conn.execute(
                    'SELECT track_key FROM local_playlist_soundcloud_items WHERE source=?', (source,))}
                server = [track_key(track) for track in incoming["tracks"]]
                if arrived := [key for key in server if key not in known and key not in added]:
                    current["new_track_keys"] = arrived
                current["tracks"] = incoming["tracks"]
                # A title the user gave the playlist survives a refresh.
                if not current.get("renamed"):
                    current["title"] = incoming.get("title") or current["title"]
                current["partial"] = incoming["partial"]
                if "preserve_order" in incoming:
                    current["preserve_order"] = incoming["preserve_order"]
                current["refreshed_at"] = datetime.now(UTC).isoformat(timespec="seconds")
                if provider in REMOTE_PROVIDERS:
                    current["provider"] = provider
                elif provider_id or current.get("provider_id"):
                    # Intent the server list already agrees with: an addition it now holds, or a removal of a track
                    # it no longer holds. Clearing it lets a later SoundCloud-side change show here.
                    conn.executemany('DELETE FROM local_playlist_soundcloud_items WHERE source=? AND track_key=?',
                                     [(source, key) for key in set(server)])
                    held = added.union(server)
                    current["removed_track_keys"] = [key for key in current.get("removed_track_keys", ())
                                                     if not key.isdecimal() or key in held]
            if provider_id:
                if incoming.get('owner_id') is not None or current.get('provider_id') != provider_id:
                    current['owner_id'] = incoming.get('owner_id')
                current['provider_id'] = provider_id
            if forget_keys:
                conn.executemany('DELETE FROM local_playlist_soundcloud_items WHERE source=? AND track_key=?',
                                 [(source, key) for key in forget_keys])
                for field in ('removed_track_keys', 'new_track_keys'):
                    current[field] = [key for key in current.get(field, ()) if key not in forget_keys]
            self.save_crate(current)
            if provider_id and not forget_keys:
                conn.execute('INSERT OR REPLACE INTO playlist_aliases VALUES(?,?)', (alias_key, source))
                promoted = self._promote_scope(conn, source, alias_key)
            result = self.load_local_playlist(source)
            if check_session is not None:
                check_session()
        if provider_id and not forget_keys:
            self._publish_scope(source, alias_key, promoted)
        return result

    @owned
    def remember_snapshot(self, record, generations):
        source = record['source']
        with self.connection(write=True):
            if generations.get(source, 'initial') != self.crate_generation(source):
                return None
            existing = self.load_crate(source)
            if existing is not None:
                return existing
            self.save_crate(record)
            return record

    def _current_crate(self, source, generation):
        return self.load_crate(source) if self.crate_generation(source) == generation else None

    @owned
    def set_removed_tracks(self, source: str, generation: str, keys: list[str], removed: bool):
        with self.connection(write=True):
            if (record := self._current_crate(source, generation)) is None:
                return None
            kept = record.get("removed_track_keys", [])
            record["removed_track_keys"] = (list(dict.fromkeys([*kept, *keys])) if removed
                                            else [key for key in kept if key not in keys])
            self.save_crate(record)
            return record

    @owned
    def remember_beatport(self, source, generation, outcome):
        from .crate_models import CrateRecord
        from .store_match import _remember_exact_beatport_links
        with self.connection(write=True):
            if (raw := self._current_crate(source, generation)) is None:
                return None
            record = CrateRecord.from_json(raw)
            # A transfer from discovery must never copy the overlay into artist metadata.
            protected = {key for (key, store), (status, _, _) in self.store_decisions(
                [r.track_key for r in outcome.results if r.store == "beatport"]
            ).items() if store == "beatport" and status in ("manual", "certain")}
            if _remember_exact_beatport_links(record, outcome, protected):
                raw = record.to_json()
                self.save_crate(raw, links_only=True)
            return raw

    @owned
    def merge_track_metadata(self, source: str, generation: str, updates: dict) -> bool:
        """Patch link/file fields of current tracks; never recreate a deleted crate."""
        allowed = {"purchase_url", "purchase_title", "extra_links", "download_url", "local_path", "description"}
        if any(set(fields) - allowed for fields in updates.values()):
            raise ValueError("Not a track metadata patch")
        with self.connection(write=True):
            if (record := self._current_crate(source, generation)) is None:
                return False
            removed = set(record.get("removed_track_keys", []))
            for track in record.get("tracks", []):
                key = track_key(track)
                if key in updates and key not in removed:
                    track.update(updates[key])
            self.save_crate(record, links_only=True)
            return True

    # --- Crates API ---
    @owned
    def save_crate(self, record: dict[str, Any], *, links_only: bool = False) -> None:
        """Store a whole ``CrateRecord.to_json()``. ``links_only``: nothing a store search matches by has
        changed, so a running search and its results stay valid (``store_revision``).

        source, title and updated are kept as columns as well, so a listing can
        be ordered without parsing every record.
        """

        updated = record.get("refreshed_at") or record.get("imported_at") or ""
        with self.connection(write=True) as conn:
            conn.execute(
                """INSERT INTO crates (source, title, updated, record_json)
                   VALUES (?, ?, ?, ?) ON CONFLICT(source) DO UPDATE SET
                   title=excluded.title, updated=excluded.updated, record_json=excluded.record_json""",
                (
                    record["source"],
                    record.get("title") or "",
                    updated,
                    json.dumps(record, ensure_ascii=False),
                ),
            )

            if not links_only:
                with self._generation_lock:
                    self._store_revisions[record["source"]] = uuid4().hex

    @owned
    def load_crate(self, source: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT record_json FROM crates WHERE source = ?", (source,)
            ).fetchone()
            return json.loads(row["record_json"]) if row else None

    @owned
    def list_crate_headers(self) -> list[dict[str, Any]]:
        """source, title, updated and the partial flag, without parsing a record.

        The sidebar only shows titles, but the listing used to deserialise
        every track of every crate to draw it - at startup and again after each
        dig. ``partial`` lives inside the JSON, so it comes out through SQLite's
        own parser (json_extract is built in since SQLite 3.38).
        """

        nested = self._conn.in_transaction
        with self.connection() as conn:
            if not nested:
                # Only reuse committed reads. An outer transaction may still roll back.
                version = (conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0])
                if self._crate_headers and self._crate_headers[0] == version:
                    return [header.copy() for header in self._crate_headers[1]]
            rows = conn.execute(
                """SELECT source, title, updated,
                          json_extract(record_json, '$.partial') AS partial,
                          json_extract(record_json, '$.owner_id') AS owner_id,
                          json_extract(record_json, '$.provider_id') AS provider_id,
                          COALESCE(json_extract(record_json, '$.provider'), CASE WHEN source LIKE 'local-playlist:%'
                                   THEN 'local' ELSE 'soundcloud' END) AS provider,
                          (SELECT COALESCE(SUM(n), 0) FROM (
                               SELECT COUNT(*) AS n FROM (
                                   SELECT 'local:' || media_id AS key, 0 AS removed
                                   FROM local_playlist_items WHERE source = crates.source
                                   UNION ALL SELECT value, 1 FROM json_each(crates.record_json, '$.removed_track_keys')
                               ) GROUP BY key HAVING MAX(removed) = 0
                          )) AS media_count,
                          CASE WHEN NOT EXISTS (SELECT 1 FROM local_playlist_soundcloud_items p
                                                WHERE p.source = crates.source)
                                    AND COALESCE(json_array_length(record_json, '$.removed_track_keys'), 0) = 0
                               THEN COALESCE(json_array_length(record_json, '$.tracks'), 0)
                               ELSE (
                                   WITH members(key, kind) AS (
                                       SELECT CASE WHEN t.value ->> '$.local_id' IS NOT NULL
                                                   THEN 'local:' || (t.value ->> '$.local_id')
                                                   WHEN t.value ->> '$.provider' != 'soundcloud'
                                                   THEN (CASE t.value ->> '$.provider' WHEN 'youtube_music'
                                                         THEN 'youtube' ELSE t.value ->> '$.provider' END)
                                                        || ':' || (t.value ->> '$.provider_track_id')
                                                   ELSE COALESCE(CAST(NULLIF(t.value ->> '$.id', 0) AS TEXT),
                                                       t.value ->> '$.permalink_url', '') END, 'provider'
                                       FROM json_each(crates.record_json, '$.tracks') t
                                       UNION ALL SELECT track_key, 'added' FROM local_playlist_soundcloud_items
                                                 WHERE source = crates.source
                                       UNION ALL SELECT value, 'removed' FROM json_each(crates.record_json, '$.removed_track_keys')
                                   )
                                   SELECT COALESCE(SUM(n), 0) FROM (
                                       SELECT COALESCE(NULLIF(SUM(kind='provider'), 0), SUM(kind='added')) AS n
                                       FROM members GROUP BY key HAVING MAX(kind='removed') = 0
                                   )
                               )
                          END AS count
                   FROM crates ORDER BY updated DESC"""
            ).fetchall()
        headers = [dict(row, partial=bool(row["partial"]), count=row["media_count"] + row["count"]) for row in rows]
        if not nested:
            self._crate_headers = version, [header.copy() for header in headers]
        return headers

    @owned
    def soundcloud_links(self) -> dict[str, str]:
        """Permalink -> track key of every saved SoundCloud track.

        ponytail: a large library takes most of a second, so any write makes the map stale but it is read again at most
        every 30 s; a playlist imported meanwhile waits that long. Index the links in a table if that gets too slow."""
        with self.connection() as conn:
            version = (conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0])
            if self._links and (self._links[0] == version or time.monotonic() < self._links[1]):
                return self._links[2]
            links = dict(conn.execute(
                """WITH saved(track) AS (
                       SELECT t.value FROM crates, json_each(crates.record_json, '$.tracks') t
                       UNION ALL SELECT track_json FROM local_playlist_soundcloud_items)
                   SELECT track ->> '$.permalink_url', COALESCE(CAST(NULLIF(track ->> '$.id', 0) AS TEXT), track ->> '$.permalink_url')
                   FROM saved WHERE track ->> '$.permalink_url' LIKE 'https://soundcloud.com/%'"""))
            self._links = version, time.monotonic() + 30, links
            return links

    @owned
    def rename_crate(self, source: str, title: str) -> bool:
        """Give a playlist the user's own title, kept over the provider's on refresh."""
        with self.connection(write=True):
            record = self.load_crate(source)
            if record is None:
                return False
            record["title"], record["renamed"] = title, True
            self.save_crate(record)
            return True

    @owned
    def csv_recoveries(self, record):
        """Only deleted scopes with a known full membership and surviving decisions."""
        with self.connection() as conn:
            matches = {}
            for source, key in conn.execute("""
                    SELECT r.source, s.key FROM csv_skip_recovery r
                    JOIN playlist_skips s ON s.scope=r.source
                    WHERE r.digest=? AND NOT EXISTS (SELECT 1 FROM crates WHERE source=r.source)
                    ORDER BY r.source""", (_csv_digest(record),)):
                if source.startswith(f"csv:{record['provider']}:"):
                    matches.setdefault(source, set()).add(key)
            return {source: (self.crate_generation(source), keys) for source, keys in matches.items()}

    @owned
    def save_csv_choice(self, record, recovery, check):
        source = record["source"]
        with self.connection(write=True) as conn:
            check()
            if conn.execute("SELECT 1 FROM crates WHERE source=?", (source,)).fetchone():
                return None
            if recovery is not None:
                if self.csv_recoveries(record).get(source) != recovery:
                    return None
                conn.execute("DELETE FROM csv_skip_recovery WHERE source=?", (source,))
            self.save_crate(record)
            check()
            return record

    @owned
    def delete_crate(self, source: str) -> None:
        self.delete_crates([source])

    @owned
    def delete_crates(self, sources: list[str], generations: dict[str, str] | None = None) -> bool:
        if generations is not None and any(
                self.crate_generation(s) != generations.get(s, "initial") for s in sources):
            return False
        pending = []
        with self.connection(write=True) as conn:
            for source in sources:
                if not source.startswith("csv:"):
                    continue
                origin = self._undo_scopes.get(source)
                skipped = conn.execute("SELECT 1 FROM playlist_skips WHERE scope=?", (source,)).fetchone()
                if not skipped and not origin:
                    continue
                record = self.load_crate(source)
                if record and record.get("provider") in REMOTE_PROVIDERS:
                    digest = _csv_digest(record)
                    if skipped:
                        conn.execute("INSERT OR REPLACE INTO csv_skip_recovery VALUES(?, ?)", (source, digest))
                    if origin:
                        pending.append((origin, digest))
            conn.executemany("DELETE FROM crates WHERE source = ?", ((source,) for source in sources))
        self._crate_headers = None
        for origin, digest in pending:
            origin.csv_digest = digest
        with self._generation_lock:
            for source in sources:
                self._scopes.pop(source, None)
                if not source.startswith(("csv:", "local-playlist:", "sc-snapshot:")):
                    if origin := self._undo_scopes.pop(source, None):
                        # No provider ID was established before deletion. A reused URL is ambiguous.
                        origin.scope = None
                self._generations[source] = uuid4().hex
        return True

    # --- Local File Cache API ---
    @owned
    def get_cached_files(self) -> dict[str, tuple[float, str]]:
        """Return dict of path -> (mtime, normalized_stem)."""
        with self.connection() as conn:
            cur = conn.execute("SELECT path, mtime, normalized_stem FROM local_files")
            return {row["path"]: (row["mtime"], row["normalized_stem"]) for row in cur.fetchall()}

    @owned
    def upsert_local_files(self, rows: list[tuple[str, float, str]]) -> None:
        """Write a batch of ``(path, mtime, normalized_stem)``.

        One transaction for the lot: the scan used to commit per file, which on
        a Windows drive mounted into WSL meant an fsync per track.
        """
        if not rows:
            return
        with self.connection(write=True) as conn:
            conn.executemany(
                """INSERT OR REPLACE INTO local_files (path, mtime, normalized_stem)
                   VALUES (?, ?, ?)""",
                rows,
            )

    @owned
    def delete_local_files(self, paths: list[str]) -> None:
        if not paths:
            return
        with self.connection(write=True) as conn:
            conn.executemany(
                "DELETE FROM local_files WHERE path = ?",
                ((path,) for path in paths),
            )

    @owned
    def find_unique_local_match(
        self, containing: str, also_containing: str = ""
    ) -> str | None:
        """Return a decorated filename match only when it is unambiguous."""
        condition = "instr(normalized_stem, ?) > 0"
        values = [containing]
        if also_containing:
            condition += " AND instr(normalized_stem, ?) > 0"
            values.append(also_containing)
        nested = self._conn.in_transaction
        with self.connection() as conn:
            if not nested:
                # Repeated misses can search the names contiguously. SQLite still decides
                # uniqueness for every possible hit. Only reuse a committed snapshot.
                version = (conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0])
                if version == self._last_stem_miss_version:
                    if self._searchable_stems is None:
                        self._searchable_stems = b"\n".join(
                            row[0].encode() for row in conn.execute("SELECT DISTINCT normalized_stem FROM local_files")
                        )
                    if containing.encode() not in self._searchable_stems:
                        return None
                else:
                    self._searchable_stems = None
            row = conn.execute(
                f"""SELECT MIN(path) AS path,
                           COUNT(DISTINCT normalized_stem) AS variants
                    FROM local_files WHERE {condition}""",
                values,
            ).fetchone()
            if not nested and row["variants"] == 0:
                self._last_stem_miss_version = version
            return row["path"] if row["variants"] == 1 else None

    @owned
    def record_download(self, key, path, download, *, link):
        safe_key, source, product, signature = download
        size = json.loads(signature)[2] if signature else None
        saved = datetime.now(UTC).isoformat(timespec="seconds")
        with self.connection(write=True) as conn:
            conn.execute("""INSERT INTO download_history
                (key,saved,source,product,path,signature,size,format,media_id,recording_id)
                SELECT ?,?,?,?,?,?,?,?,m.id,c.recording_id FROM (SELECT 1)
                LEFT JOIN media_files m ON m.path=? AND m.signature=?
                LEFT JOIN recording_copies c ON c.media_id=m.id AND c.signature=m.signature""",
                         (safe_key, saved, source, product, path, signature, size, Path(path).suffix.lower(),
                          path, signature))
            if link:
                self.set_track_state(key, "got", path)
                conn.execute("DELETE FROM recording_links WHERE key=?", (key,))
                self.accept_file(key)

    @owned
    def download_history(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM download_history ORDER BY id DESC")]

    @owned
    def audio_downloads(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute("""SELECT id,key,path,signature,recording_id FROM download_history
                WHERE signature IS NOT NULL AND format NOT IN ('.zip','.rar','.7z')
                ORDER BY id DESC""")]

    @owned
    def identify_downloads(self, matches):
        with self.connection(write=True) as conn:
            conn.executemany("""UPDATE download_history SET (media_id,recording_id)=(
                SELECT m.id,c.recording_id FROM media_files m JOIN recording_copies c
                ON m.id=c.media_id AND m.signature=c.signature WHERE m.path=? AND m.signature=?)
                WHERE id=? AND recording_id IS NULL""", matches)

    @owned
    def completed_exports(self):
        with self.connection() as conn:
            return conn.execute("""
                SELECT r.source, json_extract(i.value, '$.action') AS action, json_extract(i.value, '$.destination') AS target,
                       json_extract(i.value, '$.signature') AS source_signature, json_extract(i.value, '$.sha256') AS source_hash,
                       json_extract(r.result_json, '$.sha256') AS digest, p.id AS source_id, c.parent_id,
                       c.signature AS child_signature
                FROM media_operations o CROSS JOIN json_each(o.record_json, '$.plan.items') i
                CROSS JOIN copy_results r ON r.operation=o.id AND r.source=json_extract(i.value, '$.source')
                LEFT JOIN media_files p ON p.path=r.source
                LEFT JOIN media_files c ON c.path=json_extract(i.value, '$.destination')
                WHERE json_extract(o.record_json, '$.stage')='done' AND json_extract(o.record_json, '$.kind')='copy'
                  AND json_extract(o.record_json, '$.plan.mode')='copy' AND json_extract(r.result_json, '$.status')='complete'
                  AND json_extract(r.result_json, '$.source')=r.source""").fetchall()

    @owned
    def media_paths(self):
        with self.connection() as conn:
            return [path for path, in conn.execute("SELECT path FROM media_files")]

    @owned
    def local_waveforms(self, signatures):
        with self.connection() as conn:
            rows = _select_in(conn, "SELECT signature,samples_json FROM waveforms WHERE signature != '' AND signature",
                              set(signatures))
        return [(mark, json.loads(data)) for mark, data in rows]

    @owned
    def recording_copies(self):
        with self.connection() as conn:
            return {row['path']: dict(row) for row in conn.execute("""
                SELECT m.path,c.* FROM recording_copies c JOIN media_files m ON m.id=c.media_id
                WHERE m.signature=c.signature""")}

    @owned
    def recording_seeds(self):
        with self.connection() as conn:
            return dict(conn.execute("""SELECT m.path,c.recording_id FROM recording_copies c
                JOIN media_files m ON m.id=c.media_id WHERE m.signature=c.signature AND m.available=1"""))

    @owned
    def recording_links(self):
        with self.connection() as conn:
            return dict(conn.execute("SELECT key,recording_id FROM recording_links"))

    @owned
    def save_recording_copies(self, copies):
        with self.connection(write=True) as conn:
            for path, signature, recording, evidence in copies:
                row = conn.execute("SELECT id FROM media_files WHERE path=? AND signature=?",
                                   (path, signature)).fetchone()
                if row:
                    conn.execute("INSERT OR REPLACE INTO recording_copies VALUES(?,?,?,?)",
                                 (row[0], signature, recording, json.dumps(evidence)))

    @owned
    def bind_recordings(self):
        with self.connection(write=True) as conn:
            conn.execute("""INSERT OR IGNORE INTO recording_links
                SELECT f.key,c.recording_id,CASE WHEN u.key IS NOT NULL THEN 'manual'
                    WHEN EXISTS(SELECT 1 FROM download_history h WHERE h.recording_id=c.recording_id
                                AND h.key=f.key) THEN 'download'
                    ELSE 'scan' END
                FROM track_local_files f JOIN media_files m ON m.path=f.path
                JOIN recording_copies c ON c.media_id=m.id AND c.signature=m.signature
                LEFT JOIN manual_files u ON u.key=f.key""")

    @owned
    def register_media(self, path: str, signature: str, *, parent_id=None) -> dict:
        with self.connection(write=True) as conn:
            row = conn.execute('SELECT * FROM media_files WHERE path=?', (path,)).fetchone()
            if row is None:
                if self.pending_renames and any(r['id'] in self.pending_renames for r in self.media_at_identity(signature)):
                    raise MediaError('File changed since selection; select it again')
                media_id = uuid4().hex
                conn.execute('INSERT INTO media_files(id,path,signature,parent_id) VALUES(?,?,?,?)',
                             (media_id, path, signature, parent_id))
            else:
                media_id = row['id']
                if row['signature'] != signature:
                    if conn.execute("SELECT 1 FROM media_operations WHERE id=?", ('rename:' + media_id,)).fetchone():
                        raise MediaError('File changed since selection; select it again')
                    conn.execute("UPDATE media_files SET signature=?,metadata_json='{}',available=1 WHERE id=?",
                                 (signature, media_id))
                elif not row['available']:
                    conn.execute('UPDATE media_files SET available=1 WHERE id=?', (media_id,))
            return dict(conn.execute('SELECT * FROM media_files WHERE id=?', (media_id,)).fetchone())

    @owned
    def media(self, media_id: str) -> dict | None:
        with self.connection() as conn:
            row = conn.execute('SELECT * FROM media_files WHERE id=?', (media_id,)).fetchone()
            return dict(row) if row is not None else None

    @owned
    def media_many(self, keys, *, by_path=False, identity_only=False) -> dict[str, dict]:
        if identity_only:
            select = "SELECT m.id, m.path, m.signature FROM media_files m"
        else:
            select = """SELECT m.*, a.manual_json, a.result_json, a.signature AS analysis_signature
                        FROM media_files m LEFT JOIN media_analysis a ON a.media_id=m.id"""
        column = 'path' if by_path else 'id'
        with self.connection() as conn:
            rows = _select_in(conn, f"{select} WHERE m.{column}", dict.fromkeys(keys))
            return {row[column]: dict(row) for row in rows}

    @owned
    def update_media_metadata(self, media_id, signature, metadata) -> bool:
        with self.connection(write=True) as conn:
            # A fresh probe lacks Chromaprint. Keep even a cached empty result unless explicitly replaced.
            return bool(conn.execute("""
                UPDATE media_files SET metadata_json = CASE
                    WHEN json_type(metadata_json, '$.chromaprint') = 'object'
                    THEN json_insert(?1, '$.chromaprint', json_extract(metadata_json, '$.chromaprint'))
                    ELSE ?1 END
                WHERE id=? AND signature=?""", (json.dumps(metadata), media_id, signature)).rowcount)

    @owned
    def media_values(self, media_id) -> dict:
        with self.connection() as conn:
            row = conn.execute('SELECT * FROM media_analysis WHERE media_id=?', (media_id,)).fetchone()
            return dict(row) if row is not None else {}

    @owned
    def save_analysis(self, media_id, signature, algorithm, result) -> bool:
        with self.connection(write=True) as conn:
            row = conn.execute('SELECT signature FROM media_files WHERE id=?', (media_id,)).fetchone()
            if row is None or row['signature'] != signature:
                return False
            conn.execute('''INSERT INTO media_analysis(media_id,signature,algorithm,result_json)
                         VALUES(?,?,?,?) ON CONFLICT(media_id) DO UPDATE SET
                         signature=excluded.signature,algorithm=excluded.algorithm,result_json=excluded.result_json''',
                         (media_id, signature, algorithm, json.dumps(result)))
            return True

    @owned
    def set_media_manual(self, media_id, values):
        with self.connection(write=True) as conn:
            conn.execute('''INSERT INTO media_analysis(media_id,manual_json) VALUES(?,?)
                         ON CONFLICT(media_id) DO UPDATE SET manual_json=excluded.manual_json''',
                         (media_id, json.dumps(values)))

    # ponytail: one ~4 KB row per played track, never pruned; prune by age if the library grows past that.
    @owned
    def waveform(self, key: str, signature: str) -> list[int] | dict | None:
        with self.connection() as conn:
            row = conn.execute('SELECT samples_json FROM waveforms WHERE key=? AND signature=?', (key, signature)).fetchone()
        return json.loads(row['samples_json']) if row else None

    @owned
    def save_waveform(self, key: str, signature: str, samples: list[int]) -> None:
        with self.connection(write=True) as conn:
            conn.execute('''INSERT INTO waveforms(key,signature,samples_json) VALUES(?,?,?) ON CONFLICT(key)
                         DO UPDATE SET signature=excluded.signature,samples_json=excluded.samples_json''',
                         (key, signature, json.dumps(samples)))

    @owned
    def save_local_playlist(self, source, title, tracks, *, preserve_duplicates=False):
        """Create a local playlist, or append local members to an existing editable crate."""
        from .crate_models import CrateRecord

        if source.startswith('sc-snapshot:') or (title is not None and not source.startswith('local-playlist:')):
            raise ValueError('Choose an editable playlist')
        with self.connection(write=True) as conn:
            record = self.load_crate(source)
            if record is None:
                if title is None:
                    return False
                record = CrateRecord(source, title).to_json()
            positions = conn.execute('''SELECT position, 'local:' || media_id AS key FROM local_playlist_items WHERE source=?
                                        UNION ALL SELECT position, track_key FROM local_playlist_soundcloud_items WHERE source=?''',
                                     (source, source)).fetchall()
            seen = {row['key'] for row in positions}
            seen.update(track_key(track) for track in record.get('tracks', ()))
            position = max((row['position'] for row in positions), default=-1) + 1
            local, remote = [], []
            removed = set(record.get('removed_track_keys', ()))
            added = skipped = 0
            for track in tracks:
                # Older repository callers pass media IDs directly.
                media_id = track if isinstance(track, str) else track.local_id
                key = f'local:{media_id}' if media_id else getattr(track, 'key', '')
                if not key:
                    raise ValueError('Playlist tracks must have a stable identity')
                restored = key in removed
                removed.discard(key)
                if key in seen and not preserve_duplicates:
                    if restored:
                        added += 1
                    else:
                        skipped += 1
                    continue
                added += 1
                seen.add(key)
                if media_id:
                    local.append((source, position, media_id))
                else:
                    if track.youtube_api:
                        snapshot = dict(title="", permalink_url="", provider=track.provider,
                                        provider_track_id=track.provider_track_id)
                    else:
                        snapshot = dict(asdict(track), local_path=None)
                    remote.append((source, position, key, json.dumps(snapshot, ensure_ascii=False)))
                position += 1
            record['removed_track_keys'] = [key for key in record.get('removed_track_keys', ()) if key in removed]
            self.save_crate(record)
            conn.executemany('INSERT INTO local_playlist_items VALUES(?,?,?)', local)
            conn.executemany('INSERT INTO local_playlist_soundcloud_items VALUES(?,?,?,?)', remote)
            return added, skipped

    @owned
    def load_local_playlist(self, source, *, as_record=False):
        """Load the provider record plus ordered local additions, resolving current file identities."""
        from .crate_models import CrateRecord, track_from_json

        with self.connection() as conn:
            record = self.load_crate(source)
            if record is None:
                return None
            members = conn.execute('''SELECT position, media_id, NULL AS track_json, NULL AS path, NULL AS track_key
                                      FROM local_playlist_items WHERE source=?
                                      UNION ALL SELECT p.position, NULL, p.track_json, f.path, p.track_key
                                      FROM local_playlist_soundcloud_items p LEFT JOIN track_local_files f ON f.key=p.track_key
                                      WHERE p.source=?
                                      ORDER BY position''', (source, source)).fetchall()
            tracks = record.setdefault('tracks', [])
            keys = [track_key(track) for track in tracks]
            # A matched local file of a SoundCloud track, as the desktop shows it.
            files = dict(_select_in(conn, 'SELECT key, path FROM track_local_files WHERE key', keys))
            for key, track in zip(keys, tracks):
                if key in files:
                    track['local_path'] = files[key]
                elif not track.get('local_id'):
                    track.pop('local_path', None)
            if members:
                from .services.local_library import media_track
                media = self.media_many(row['media_id'] for row in members if row['media_id'] is not None)
                provider_keys = set(keys)
                for member in members:
                    if member['media_id'] is not None:
                        track = media_track(self, media[member['media_id']])
                        tracks.append(track if as_record else asdict(track))
                    else:
                        track = json.loads(member['track_json'])
                        if track_key(track) not in provider_keys:
                            track['local_path'] = member['path']
                            tracks.append(track)
            if self.pending_renames:
                blocked = self.pending_sources()
                for track in tracks:
                    if isinstance(track, dict):
                        if track.get('local_path') in blocked:
                            track.pop('local_path', None)
                    elif track.local_path in blocked:
                        track.local_path = None
            if as_record:
                tracks = [track_from_json(track) if isinstance(track, dict) else track
                          for track in record.get('tracks') or ()]
                return CrateRecord.from_json(record, tracks=tracks)
            return record

    @owned
    def soundcloud_additions(self, source):
        """SoundCloud tracks added here to ``source``, in order, as stored track dicts."""
        with self.connection() as conn:
            return [json.loads(row[0]) for row in conn.execute(
                """SELECT track_json FROM local_playlist_soundcloud_items WHERE source=?
                   AND COALESCE(json_extract(track_json, '$.provider'), 'soundcloud')='soundcloud' ORDER BY position""", (source,))]

    @owned
    def local_playlist_media(self, source):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute('''SELECT m.* FROM local_playlist_items p
                   JOIN media_files m ON m.id=p.media_id JOIN crates c ON c.source=p.source
                   WHERE p.source=? AND ('local:' || p.media_id) NOT IN
                   (SELECT value FROM json_each(c.record_json, '$.removed_track_keys'))
                   ORDER BY p.position''', (source,))]

    @owned
    def record_media_operation(self, operation_id, record):
        with self.connection(write=True) as conn:
            conn.execute('INSERT OR REPLACE INTO media_operations VALUES(?,?)', (operation_id, json.dumps(record)))

    @owned
    def copy_results(self, operation, *, migrate=False):
        with self.connection(write=migrate) as conn:
            if migrate:
                row = conn.execute("SELECT json_extract(record_json, '$.results') FROM media_operations WHERE id=?", (operation,)).fetchone()
                if row and row[0] is not None:
                    for result in json.loads(row[0]):
                        self.record_copy_result(operation, result)
                    conn.execute("UPDATE media_operations SET record_json=json_remove(record_json,'$.results','$.missing') WHERE id=?", (operation,))
            return {row['source']: json.loads(row['result_json']) for row in conn.execute(
                'SELECT source,result_json FROM copy_results WHERE operation=?', (operation,))}

    @owned
    def record_copy_result(self, operation, result):
        with self.connection(write=True) as conn:
            conn.execute('INSERT OR REPLACE INTO copy_results VALUES(?,?,?)',
                         (operation, result['source'], json.dumps(result)))

    @owned
    def finish_copy_item(self, operation, result, target, signature):
        with self.connection(write=True):
            self.register_media(target, signature, parent_id=result['parent_id'])
            complete = {k: v for k, v in result.items() if k not in ('temporary', 'parent_id')}
            complete['status'] = 'complete'
            self.record_copy_result(operation, complete)

    @owned
    def finish_copy_report(self, operation):
        with self.connection(write=True) as conn:
            conn.execute("UPDATE media_operations SET record_json=json_set(record_json,'$.stage','done') WHERE id=?", (operation,))

    @owned
    def media_operations(self, *, unfinished=False):
        with self.connection() as conn:
            return {row['id']: json.loads(row['record_json']) for row in conn.execute(
                "SELECT * FROM media_operations WHERE id NOT GLOB 'rename:*' AND json_extract(record_json,'$.stage') != 'done' ORDER BY rowid"
                if unfinished else "SELECT * FROM media_operations WHERE id NOT GLOB 'rename:*' ORDER BY rowid")}

    @owned
    def commit_media_replacement(self, media_id, old_path, new_path, signature, metadata):
        with self.connection(write=True) as conn:
            existing = conn.execute('SELECT path FROM media_files WHERE id=?', (media_id,)).fetchone()
            if existing is None or existing['path'] not in (old_path, new_path):
                raise ValueError('Media identity changed before replacement commit')
            conn.execute('UPDATE media_files SET path=?,signature=?,metadata_json=? WHERE id=? AND path IN (?,?)',
                         (new_path, signature, json.dumps(metadata), media_id, old_path, new_path))
            self._relink_path(conn, old_path, new_path)
        if old_path != new_path:
            self.moved_media[media_id] = {new_path}

    def _relink_path(self, conn, old_path, new_path):
        conn.execute('UPDATE track_local_files SET path=? WHERE path=?', (new_path, old_path))
        conn.execute('DELETE FROM local_files WHERE path=?', (old_path,))
        for row in conn.execute("SELECT source,record_json FROM crates WHERE instr(record_json,?) > 0", (json.dumps(old_path, ensure_ascii=False)[1:-1],)).fetchall():
            raw = json.loads(row['record_json'])
            for track in raw.get('tracks', []):
                if track.get('local_path') == old_path:
                    track['local_path'] = new_path
            self.save_crate(raw)

    @owned
    def media_at_identity(self, signature):
        info = json.loads(signature)
        with self.connection() as conn:
            # Let SQLite extract large IDs from JSON instead of binding Python
            # integers. Its numeric index can round them, so verify exact IDs
            # before applying the two-match limit.
            rows = conn.execute("SELECT * FROM media_files WHERE json_extract(signature,'$[0]')=json_extract(?,'$[0]') AND json_extract(signature,'$[1]')=json_extract(?,'$[1]')", (signature, signature))
            matches = []
            for row in rows:
                if json.loads(row['signature'])[:2] == info[:2]:
                    matches.append(dict(row))
                    if len(matches) == 2:
                        break
            return matches

    @staticmethod
    def _check_move_target(conn, media_id, new_path):
        if conn.execute('SELECT 1 FROM media_files WHERE path=? AND id<>?', (new_path, media_id)).fetchone():
            raise MediaError('A file with this name already exists')

    @owned
    def relocate_media(self, media_id, old_path, new_path, old_signature, new_signature):
        with self.connection(write=True) as conn:
            if old_path != new_path:
                self._check_move_target(conn, media_id, new_path)
                if media_id in self.pending_renames:
                    # A refused rename target must not fall through to external
                    # relocation. Only an unambiguous third name can supersede it.
                    source, target = self.pending_renames[media_id]
                    path = Path(new_path)
                    if (source != old_path or not target or target == new_path or path.is_symlink()
                            or path.stat().st_nlink != 1 or signature(path) != new_signature):
                        raise MediaError('File changed since selection; select it again')
            changed = conn.execute('UPDATE media_files SET path=?,signature=? WHERE id=? AND path=? AND signature=?',
                                   (new_path, new_signature, media_id, old_path, old_signature)).rowcount
            if changed:
                conn.execute('UPDATE recording_copies SET signature=? WHERE media_id=? AND signature=?',
                             (new_signature, media_id, old_signature))
                conn.execute('UPDATE media_analysis SET signature=? WHERE media_id=? AND signature=?', (new_signature, media_id, old_signature))
                if old_path == new_path:
                    conn.execute('UPDATE waveforms SET signature=? WHERE key=? AND signature=?',
                                 (new_signature, 'local:' + media_id, old_signature))
                else:
                    conn.execute('UPDATE track_local_files SET path=? WHERE path=?', (new_path, old_path))
                    conn.execute('DELETE FROM media_operations WHERE id=?', ('rename:' + media_id,))
        if changed and old_path != new_path:
            self.moved_media[media_id] = {new_path}
            self.pending_renames.pop(media_id, None)
        return bool(changed)

    @owned
    def rename_media(self, media_id, old_path, new_path, old_signature, *, move_on_disk):
        folder = Path(old_path).parent.stat()
        intent = json.dumps(dict(source=old_path, target=new_path, signature=old_signature,
                                 folder=[folder.st_dev, folder.st_ino], token=uuid4().hex))
        with self.connection(write=True) as conn:
            self._check_move_target(conn, media_id, new_path)
            if not conn.execute("""INSERT OR IGNORE INTO media_operations
                                   SELECT ?,? FROM media_files WHERE id=? AND path=? AND signature=?""",
                                ('rename:' + media_id, intent, media_id, old_path, old_signature)).rowcount:
                raise MediaError('File changed since selection; select it again')
        try:
            self._finish_rename(media_id, old_path, new_path, old_signature, move_on_disk, intent)
            self.moved_media[media_id] = {new_path}
            return True
        except BaseException:
            self.recover_rename(media_id, failed_intent=intent)
            raise

    @owned
    def recover_rename(self, media_id, *, failed_intent=None):
        """Reconcile the index only. Never replay or undo a filesystem operation."""
        try:
            with self.connection(write=True) as conn:
                row = conn.execute("""SELECT path,signature,record_json FROM media_files m
                                    JOIN media_operations o ON o.id='rename:'||m.id WHERE m.id=?""",
                                   (media_id,)).fetchone()
                if not row:
                    if current := self.media(media_id):
                        self.moved_media[media_id] = {current['path']}
                    self.pending_renames.pop(media_id, None)
                    return False
                source, expected, raw = row
                if failed_intent is not None and failed_intent != raw:
                    return False
                self.pending_renames[media_id] = (source, None)
                intent = json.loads(raw)
                old, new = Path(source), Path(intent['target'])
                if (intent['source'] != source or intent['signature'] != expected
                        or not old.is_absolute() or old.parent != new.parent or old.name == new.name):
                    return False
                self.pending_renames[media_id] = (source, str(new))
                folder = old.parent.stat()
                if [folder.st_dev, folder.st_ino] != intent['folder'] or old.parent.resolve(strict=True) != old.parent:
                    return False
                if old.is_file() and not old.is_symlink() and signature(old) == expected:
                    conn.execute('DELETE FROM media_operations WHERE id=?', ('rename:' + media_id,))
                    changed = False
                elif failed_intent is not None:
                    return False
                else:
                    def observed():
                        current = signature(new)
                        if (new.is_symlink() or new.stat().st_nlink != 1
                                or json.loads(current)[:4] != json.loads(expected)[:4]):
                            raise MediaError('File changed since selection; select it again')
                        return current

                    observed()
                    changed = self._finish_rename(media_id, source, str(new), expected, observed, raw)
        except (OSError, MediaError, ValueError, TypeError, KeyError, sqlite3.Error):
            return False
        if changed:
            self.moved_media[media_id] = {str(new)}
        self.pending_renames.pop(media_id, None)
        return changed

    def _finish_rename(self, media_id, old_path, new_path, old_signature, move_on_disk, intent):
        with self.connection(write=True) as conn:
            # Another connection may have reconciled or replaced this intent since reservation.
            if not conn.execute('DELETE FROM media_operations WHERE id=? AND record_json=?',
                                ('rename:' + media_id, intent)).rowcount:
                raise MediaError('File changed since selection; select it again')
            self._check_move_target(conn, media_id, new_path)
            if not conn.execute('UPDATE media_files SET path=? WHERE id=? AND path=? AND signature=?',
                                (new_path, media_id, old_path, old_signature)).rowcount:
                raise ValueError('Media identity changed before rename commit')
            self._relink_path(conn, old_path, new_path)
            # A rename may change ctime. Refresh the file, its analysis and waveform together.
            observed = move_on_disk()
            if not self.relocate_media(media_id, new_path, new_path, old_signature, observed):
                raise ValueError('Media identity changed before rename commit')
            return True

    @owned
    def observe_root(self, path, device, inode):
        with self.connection(write=True) as conn:
            old = conn.execute('SELECT device,inode FROM media_roots WHERE path=?', (path,)).fetchone()
            if old is None:
                # BLOB avoids INTEGER affinity rounding oversized Windows IDs
                # to REAL; int() reads both legacy INTEGERs and decimal bytes.
                stored = tuple(value if -(1 << 63) <= value < (1 << 63)
                               else str(value).encode('ascii') for value in (device, inode))
                conn.execute('INSERT INTO media_roots VALUES(?,?,?)', (path, *stored))
                return True
            return (int(old['device']), int(old['inode'])) == (device, inode)

    @owned
    def media_roots(self):
        with self.connection() as conn:
            return [dict(row, device=int(row['device']), inode=int(row['inode']))
                    for row in conn.execute('SELECT * FROM media_roots')]

    @owned
    def mark_media_deleted(self, media_id, path):
        with self.connection(write=True) as conn:
            conn.execute('UPDATE media_files SET available=0 WHERE id=? AND path=?', (media_id, path))
            conn.execute('DELETE FROM local_files WHERE path=?', (path,))
            conn.execute('DELETE FROM track_local_files WHERE path=? AND key NOT IN (SELECT key FROM manual_files)', (path,))

    @owned
    def mark_directory_missing(self, folder, seen, device):
        prefix = os.path.join(folder, '')
        # Bound the indexed path range, then discard deeper descendants before fetching rows.
        upper = prefix[:-1] + chr(ord(os.sep) + 1)
        with self.connection(write=True) as conn:
            rows = conn.execute("""SELECT id,path,signature FROM media_files WHERE path >= ? AND path < ?
                AND instr(substr(path, ?), ?) = 0 AND available=1""", (prefix, upper, len(prefix) + 1, os.sep))
            missing = [(row['id'],) for row in rows if row['path'] not in seen and json.loads(row['signature'])[0] == device]
            conn.executemany('UPDATE media_files SET available=0 WHERE id=?', missing)

    @owned
    def link_playlist_alias(self, provider_id, source, generations):
        with self.connection(write=True) as conn:
            raw = self.load_crate(source)
            if not (raw and raw.get('provider', 'soundcloud') == 'soundcloud'
                    and type(provider_id) is int and provider_id > 0
                    and generations.get(source, 'initial') == self.crate_generation(source)):
                return
            alias = str(provider_id)
            if not conn.execute('INSERT OR IGNORE INTO playlist_aliases VALUES(?,?)', (alias, source)).rowcount:
                return
            promoted = self._promote_scope(conn, source, alias)
        self._publish_scope(source, alias, promoted)

    @owned
    def playlist_aliases(self):
        with self.connection() as conn:
            return {key: source for key, source in conn.execute('SELECT provider_id, source FROM playlist_aliases')
                    if key.isdecimal()}

    @owned
    def unaliased_playlists(self):
        with self.connection() as conn:
            return [row['source'] for row in conn.execute(
                """SELECT source FROM crates WHERE source NOT IN (SELECT source FROM playlist_aliases)
                   AND COALESCE(json_extract(record_json, '$.provider'), 'soundcloud')='soundcloud'""")]
