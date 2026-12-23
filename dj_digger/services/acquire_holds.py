"""Private SQLite reservations for combined-action mutations with uncertain outcomes."""

import os
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from ..media import fsync_directory

LEDGER_LIMIT = 256
_MAX_ALIASES = 4
_HOLDS = """CREATE TABLE holds (
    track TEXT PRIMARY KEY NOT NULL CHECK(length(track) = 64 AND track NOT GLOB '*[^0-9a-f]*'),
    kind TEXT NOT NULL CHECK(kind IN ('gate', 'cart')),
    token TEXT NOT NULL CHECK(length(token) = 32 AND token NOT GLOB '*[^0-9a-f]*')
) WITHOUT ROWID"""
_ALIASES = """CREATE TABLE aliases (
    target TEXT PRIMARY KEY NOT NULL CHECK(length(target) = 64 AND target NOT GLOB '*[^0-9a-f]*'),
    track TEXT NOT NULL REFERENCES holds(track) ON DELETE CASCADE
) WITHOUT ROWID"""


class HoldUnavailable(RuntimeError):
    """The pending mutation ledger could not safely admit another attempt."""


def digest(namespace: str, value: str) -> str:
    return sha256(f"{namespace}\0{value}".encode()).hexdigest()


def gate_target(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    # Queries may contain tokens and are not needed to fence the same gate path.
    # Conservative collisions hold for review instead of permitting another write.
    return digest("gate", host + unquote(parts.path).rstrip("/"))


def product_target(store: str, product_id: str) -> str:
    return digest("product", f"{store}:{product_id.lstrip('0')}")


@dataclass(frozen=True)
class Hold:
    track: str
    token: str


class AcquireHolds:
    def __init__(self, path: Path):
        self.path = path.absolute()

    @contextmanager
    def _transaction(self):
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                created = False
            else:
                os.close(fd)
                created = True
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or (
                os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077)
            ):
                raise HoldUnavailable("Acquisition holds are not private")
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True,
                                         timeout=2, isolation_level=None)) as conn:
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA synchronous=EXTRA")
                conn.execute("BEGIN IMMEDIATE")
                if created:
                    conn.execute(_HOLDS)
                    conn.execute(_ALIASES)
                shape = set(conn.execute("SELECT type, sql FROM sqlite_master WHERE sql IS NOT NULL"))
                if shape != {("table", _HOLDS), ("table", _ALIASES)} or (
                    conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                    or conn.execute("PRAGMA foreign_key_check").fetchone() is not None
                    or conn.execute("SELECT COUNT(*) FROM holds").fetchone()[0] > LEDGER_LIMIT
                    or conn.execute(
                        "SELECT 1 FROM holds LEFT JOIN aliases USING(track) GROUP BY track "
                        "HAVING COUNT(aliases.target) NOT BETWEEN 1 AND ?", (_MAX_ALIASES,),
                    ).fetchone() is not None
                ):
                    raise HoldUnavailable("Acquisition holds could not be validated")
                yield conn
                conn.commit()
            if created:
                fsync_directory(self.path.parent)
        except (OSError, sqlite3.Error) as exc:
            raise HoldUnavailable("Acquisition holds are unavailable") from exc

    def snapshot(self) -> tuple[dict[str, str], set[str]]:
        with self._transaction() as conn:
            tracks = dict(conn.execute("SELECT track, kind FROM holds"))
            aliases = {target for target, in conn.execute("SELECT target FROM aliases")}
            return tracks, aliases

    def ensure_room(self) -> None:
        with self._transaction() as conn:
            if conn.execute("SELECT COUNT(*) FROM holds").fetchone()[0] >= LEDGER_LIMIT:
                raise HoldUnavailable("Acquisition holds are full")

    def reserve(self, entries: list[tuple[str, str, str]]) -> list[Hold | None]:
        """Reserve supplied identities together. A collision never replaces the owner."""
        with self._transaction() as conn:
            count, = conn.execute("SELECT COUNT(*) FROM holds").fetchone()
            if count >= LEDGER_LIMIT:
                raise HoldUnavailable("Acquisition holds are full")
            claimed: list[Hold | None] = []
            for key, kind, target in entries:
                track = digest("track", key)
                if (conn.execute("SELECT 1 FROM holds WHERE track=?", (track,)).fetchone()
                        or conn.execute("SELECT 1 FROM aliases WHERE target=?", (target,)).fetchone()):
                    claimed.append(None)
                    continue
                if count >= LEDGER_LIMIT:
                    raise HoldUnavailable("Acquisition holds are full")
                token = uuid4().hex
                conn.execute("INSERT INTO holds VALUES (?, ?, ?)", (track, kind, token))
                # A read-only gate inspection may run before the link is resolved.
                # bind() claims the actual URL before a request can submit data.
                initial = digest("gate-admission", key) if kind == "gate" else target
                conn.execute("INSERT INTO aliases VALUES (?, ?)", (initial, track))
                claimed.append(Hold(track, token))
                count += 1
            return claimed

    def bind(self, hold: Hold, target: str) -> None:
        """Fence the resolved gate as well as the original link before dispatch."""
        with self._transaction() as conn:
            found = conn.execute("SELECT track FROM aliases WHERE target=?", (target,)).fetchone()
            if not conn.execute("SELECT 1 FROM holds WHERE track=? AND token=?",
                                (hold.track, hold.token)).fetchone() or (found and found != (hold.track,)):
                raise HoldUnavailable("The resolved gate is already held for review")
            if not found:
                count, = conn.execute("SELECT COUNT(*) FROM aliases WHERE track=?", (hold.track,)).fetchone()
                if count >= _MAX_ALIASES:
                    raise HoldUnavailable("Too many gate aliases to reserve safely")
                conn.execute("INSERT INTO aliases VALUES (?, ?)", (target, hold.track))

    def forget(self, key: str) -> None:
        """Drop one track's hold, whoever took it: only when the person asks to try that track again."""
        with self._transaction() as conn:
            conn.execute("DELETE FROM holds WHERE track=?", (digest("track", key),))

    def release(self, hold: Hold) -> bool:
        with self._transaction() as conn:
            return conn.execute("DELETE FROM holds WHERE track=? AND token=?",
                                (hold.track, hold.token)).rowcount == 1
