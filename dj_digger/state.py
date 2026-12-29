"""Remember which tracks you already grabbed, across every playlist.

Ownership and listening history follow a stable track key. Skip overlays
that history only in the playlist where it was chosen.

Until 0.9 every change was also mirrored into state.json, which nothing ever
read back - ``get`` has always asked SQLite. The mirror existed to be migrated
from, and it cost a full rewrite of the file on every single mark, which is why
a library scan needed ``batched()`` to hold it back. The current database has no
JSON import path; a state.json written by an older version is left alone.
"""

import threading
from dataclasses import dataclass, field, replace
from pathlib import Path

from .db import REFUSED_FILE, UndoScope, database
from .models import GOT, NEW, OPENED, PLAYED, SKIP, STATUSES


@dataclass(frozen=True)
class FileObservation:
    path: str | None
    revision: int
    manual: bool = False


@dataclass(frozen=True)
class Decision:
    key: str
    scope: str
    status: str
    path: str | None
    manual: bool
    skipped: bool
    revision: int = field(compare=False)
    previous: "Decision | None" = field(default=None, compare=False)
    origin: UndoScope | None = field(default=None, compare=False)
    media_id: str | None = field(default=None, compare=False)
    # The person took the file or the ownership away: an automatic match may only suggest a file.
    refused: bool = field(default=False, compare=False)

    @property
    def resolved_scope(self):
        return self.origin.scope if self.origin else self.scope

    @property
    def touched(self):
        """What this decision was about: the track in one playlist (a skip), its global status and file, or both."""
        old = self.previous
        skip = self.skipped or old.skipped
        same = (self.status, self.path, self.manual) == (old.status, old.path, old.manual)
        return ({(self.key, self.resolved_scope)} if skip else set()) | (set() if skip and same else {self.key})


@dataclass(frozen=True)
class FileMatch:
    key: str
    path: str | None
    confident: bool
    stale: bool
    revision: int


class TrackState:
    """Track status, stored in SQLite - the shared database unless a path says otherwise."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db = database(db_path)
        self._lock = threading.Lock()
        # Status and file mirrors, loaded on first read. Painting a
        # crate asks for every row's status two or three times over, and a
        # SQLite round trip per ask made a 500-track crate stutter on each
        # keystroke in the search box. Every write goes through here, so the
        # mirror cannot drift from what this process wrote; another process
        # writing the same database is not something this app has ever handled.
        self._statuses: dict[str, str] | None = None
        self._files: dict[str, str] | None = None
        self._revisions: dict[str, int] = {}
        self._manual: set[str] = set()

    def _load(self) -> None:
        """Fill the mirrors; callers hold ``_lock``."""

        if self._statuses is None:
            self._manual = self.db.manual_files()
            self._statuses = {
                key: status
                for key, status in self.db.all_track_statuses().items()
                if status in STATUSES
            }
        if self._files is None:
            self._files = self.db.all_track_local_files(include_pending=True)

    def get(self, key: str, scope: str = "") -> str:
        if self._statuses is None:
            with self._lock:
                self._load()
        if self.db.is_skipped(scope, str(key)):
            return SKIP
        status = self._statuses.get(str(key), NEW)
        return NEW if scope and status == SKIP else status

    def _decision(self, key, scope):
        origin = self.db.undo_scope(scope) if scope and not scope.startswith("csv:") else None
        scope = origin.scope if origin and origin.scope else scope
        skipped = self.db.is_skipped(scope, key)
        return Decision(key, scope, self._statuses.get(key, NEW), self._files.get(key),
                        key in self._manual, skipped, self._revisions.get(key, 0), origin=origin,
                        refused=self.db.is_skipped(REFUSED_FILE, key))

    def _commit(self, decisions, *, expected_crate=None):
        # Pin both sides of each undoable decision while moves hold the same lock.
        paths = {path for item in decisions if item.previous
                 for path in (item.path, item.previous.path) if path}
        if paths:
            indexed = self.db.media_many(paths, by_path=True, identity_only=True)
            ids = {path: row['id'] for path, row in indexed.items()}
            decisions = [replace(item, media_id=ids.get(item.path),
                                 previous=replace(item.previous, media_id=ids.get(item.previous.path)))
                         if item.previous else item for item in decisions]
        return self._apply(decisions, expected_crate=expected_crate)

    def _apply(self, decisions, *, expected_crate=None):
        if decisions and not self.db.apply_decisions(decisions, expected_crate=expected_crate):
            return ()
        for item in decisions:
            self._remember(item.key, item.status)
            if item.path is not None:
                self._files[item.key] = item.path
            else:
                self._files.pop(item.key, None)
            if item.manual:
                self._manual.add(item.key)
            else:
                self._manual.discard(item.key)
        return tuple(decisions)

    def set(self, key: str, status: str, scope: str = ""):
        return self.set_many([(key, status)], scope)

    def set_many(self, changes, scope="", *, files=None, revisions=None, expected_crate=None):
        """Record user decisions, ignoring stale file-picker and scanner results."""
        changes = {str(key): status for key, status in changes}
        if unknown := set(changes.values()) - set(STATUSES):
            raise ValueError(f"Unknown status: {', '.join(sorted(unknown))}")
        with self._lock:
            self._load()
            decisions = []
            for key, status in changes.items():
                current = self._decision(key, scope)
                if revisions is not None and revisions.get(key) != current.revision:
                    continue
                if status == SKIP and (scope or key.startswith("local:")):
                    item = replace(current, skipped=True)
                elif status == NEW and current.skipped:
                    item = replace(current, skipped=False)
                elif status == GOT and files and files.get(key):
                    item = replace(current, status=GOT, path=str(files[key]), manual=True, skipped=False)
                elif scope or current.manual or (status == GOT and files is not None):
                    item = replace(current, status=status, skipped=False)
                else:
                    item = replace(current, status=status, path=None, skipped=False)
                if (item.status, item.path) != (current.status, current.path):
                    item = replace(item, refused=status in (NEW, SKIP) or (current.refused and item.path is None))
                if current.skipped and not item.skipped and current.scope.startswith("csv:"):
                    item = replace(item, origin=self.db.undo_scope(current.scope))
                decisions.append(replace(item, previous=current))
            return self._commit(decisions, expected_crate=expected_crate)

    def reset_global(self, keys, scope="", *, detach=False, expected_crate=None):
        forget = dict(path=None, manual=False) if detach else {}
        return self._change(keys, scope, expected_crate, status=NEW, **forget)

    def detach(self, keys, scope="", *, expected_crate=None):
        return self._change(keys, scope, expected_crate, path=None, manual=False)

    def _change(self, keys, scope, expected_crate, **values):
        with self._lock:
            self._load()
            decisions = []
            for key in dict.fromkeys(keys):
                item = self._decision(key, scope)
                change = replace(item, previous=item, **values)
                taken = (change.status, change.path) != (item.status, item.path)
                decisions.append(replace(change, refused=item.refused or taken))
            return self._commit(decisions, expected_crate=expected_crate)

    def undo(self, decisions):
        """Compare the committed values, allowing stacked undo without rewinding scan revisions."""
        with self._lock:
            self._load()
            decisions = tuple(decisions)
            ids = {d.media_id for item in decisions for d in (item, item.previous) if d and d.media_id}
            indexed = self.db.media_many(ids, identity_only=True) if ids else {}
            restored = []
            for item in decisions:
                before = item.previous
                scope = item.resolved_scope
                if before is None or scope is None:
                    continue
                if scope != item.scope:
                    before = replace(before, scope=scope)
                    item = replace(item, scope=scope)
                current = self._decision(item.key, scope)
                if replace(item, skipped=before.skipped) == before:
                    # An unrelated global mark in B cannot prevent undoing a skip in A.
                    if current.skipped == item.skipped:
                        restored.append(replace(current, skipped=before.skipped, origin=item.origin,
                                                previous=current))
                    continue
                if any(d.media_id and d.media_id not in indexed for d in (item, before)):
                    continue
                if item.media_id:
                    item = replace(item, path=indexed[item.media_id]['path'])
                if current == item:
                    if before.media_id:
                        before = replace(before, path=indexed[before.media_id]['path'])
                    restored.append(before)
            # Drop the comparison snapshot so undo cannot itself be undone.
            return tuple(replace(d, previous=None) if d.previous else d for d in self._apply(restored))

    def mark_opened(self, key: str, scope: str = "") -> None:
        """A completed browser handoff never replaces a later got/skip decision."""
        with self._lock:
            self._load()
            if self.get(key, scope) in (NEW, PLAYED):
                self.db.set_track_status(key, OPENED)
                self._remember(key, OPENED)

    def mark_played(self, key: str, scope: str = "") -> bool:
        """Playing a new track takes its "new" away; any other status stays. True if it changed."""
        with self._lock:
            self._load()
            if self.get(key, scope) != NEW:
                return False
            self.db.set_track_status(key, PLAYED)
            self._remember(key, PLAYED)
            return True

    def _remember(self, key: str, status: str) -> None:
        self._revisions[str(key)] = self._revisions.get(str(key), 0) + 1
        if status == NEW:
            self._statuses.pop(str(key), None)
        else:
            self._statuses[str(key)] = status

    def local_file(self, key: str) -> str | None:
        if self._files is None:
            with self._lock:
                self._load()
        path = self._files.get(str(key))
        if self.db.pending_renames and path in self.db.pending_sources():
            return None
        return path

    def current_source(self, track):
        """Check detached rows against moves without performing I/O on the UI thread."""
        path = track.local_path
        if not path:
            return True
        if track.local_id:
            moved = self.db.moved_media.get(track.local_id)
            return track.local_id not in self.db.pending_renames and (moved is None or path in moved)
        if self.db.pending_renames and path in self.db.pending_sources():
            return False
        return (self._files or {}).get(track.key, path) == path

    def is_manual(self, key: str) -> bool:
        if self._files is None:
            with self._lock:
                self._load()
        return key in self._manual

    def set_local_file(self, key: str, path: str | Path, *, download=None) -> None:
        with self._lock:
            self._load()
            blocked = str(key) in self._manual or (self.db.pending_renames and str(path) in self.db.pending_sources())
            if download is not None:
                blocked = blocked or Path(path).suffix.lower() in {".zip", ".rar", ".7z"}
                self.db.record_download(str(key), str(path), download, link=not blocked)
            if blocked:
                return
            if download is None:
                self.db.set_track_state(key, GOT, str(path))
                self.db.accept_file(str(key))
            self._remember(key, GOT)
            self._files[str(key)] = str(path)

    def observe_file(self, key: str) -> FileObservation:
        """Read provenance and its revision together before inspecting the disk."""
        with self._lock:
            self._load()
            key = str(key)
            if self.db.pending_renames and self._files.get(key) in self.db.pending_sources():
                # Invalidate old previews and prevent a held observation from matching a later scan.
                return FileObservation(None, -1, key in self._manual)
            return FileObservation(self._files.get(key), self._revisions.get(key, 0), key in self._manual)

    def apply_file_matches(self, matches: list[FileMatch], *, previews=None) -> dict[str, str | None]:
        """Commit one scanner batch, then publish its status/provenance mirrors."""
        with self._lock:
            self._load()
            updates = []
            paths = {}
            blocked = self.db.pending_sources() if self.db.pending_renames else None
            matches = [replace(match, confident=False) if self.db.is_skipped(REFUSED_FILE, match.key) else match
                       for match in matches]
            for match in matches:
                key, path = match.key, match.path
                confident, stale = match.confident, match.stale
                if (key in self._manual or match.revision != self._revisions.get(key, 0)
                        or (blocked and (path in blocked or self._files.get(key) in blocked))):
                    paths[key] = self.local_file(key)
                    continue
                if path or stale:
                    paths[key] = path
                if path and confident and self._files.get(key) == path and self._statuses.get(key) == GOT:
                    continue
                if path and confident:
                    updates.append((key, GOT, path))
                elif stale and key in self._files:
                    status = self._statuses.get(key, NEW)
                    if status == GOT:
                        status = NEW
                    updates.append((key, status, None))
            if updates:
                self.db.set_track_states(updates)
            for key, status, path in updates:
                self._remember(key, status)
                if path is None:
                    self._files.pop(key, None)
                else:
                    self._files[key] = path

            if previews is not None:
                for match in matches:
                    if match.path and not match.confident and paths.get(match.key) == match.path and match.key not in self._files:
                        previews[match.key] = match.path, self._revisions.get(match.key, 0)
            return paths

    def commit_file_move(self, old_path, new_path, commit):
        """Serialize the repository commit and mirror update with decisions and scan results."""
        with self._lock:
            if commit():
                for key, path in (self._files or {}).items():
                    if path == old_path:
                        self._files[key] = new_path
                        self._revisions[key] = self._revisions.get(key, 0) + 1

    def reload_file_paths(self, *, recover_media_id=None):
        """Refresh the mirror after a journaled operation, invalidating old scans."""
        with self._lock:
            self._load()
            previous = self._files
            if recover_media_id is not None:
                # A second connection may have consumed the intent. Keep the old
                # path out of lock-free reads until we have the committed links.
                blocked = self.db.pending_sources()
                self._files = {k: path for k, path in previous.items() if path not in blocked}
                self.db.recover_rename(recover_media_id)
            paths = self.db.all_track_local_files(include_pending=True)
            for key in set(paths) | set(previous):
                if paths.get(key) != previous.get(key):
                    self._revisions[key] = self._revisions.get(key, 0) + 1
            self._files = paths
            self._manual.intersection_update(paths)
