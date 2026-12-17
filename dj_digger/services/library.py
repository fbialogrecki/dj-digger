"""Local-file reconciliation and field-specific playlist edits, independent of UI."""

from pathlib import Path

from ..crate_models import CrateHeader, CrateRecord
from ..models import GOT
from ..scanner import SCAN_BATCH, LocalScanner, confirmed_missing
from ..state import FileMatch


class LibraryService:
    def __init__(self, state):
        self.state = state

    def headers(self):
        headers = [CrateHeader(**row) for row in self.state.db.list_crate_headers() if row.get("source")]
        return sorted(headers, key=lambda header: header.title.lower())

    def load(self, source):
        return self.state.db.load_local_playlist(source.strip(), as_record=True)

    def reset(self, keys, scope=""):
        return self.state.reset_global(keys, scope)

    def delete(self, source):
        self.state.db.delete_crate(source.strip())

    def remember_beatport(self, source, generation, outcome):
        raw = self.state.db.remember_beatport(source, generation, outcome)
        return CrateRecord.from_json(raw) if raw is not None else None

    def remove_tracks(self, source, generation, keys, *, removed):
        raw = self.state.db.set_removed_tracks(source, generation, keys, removed)
        return self.load(source) if raw is not None else None

    def forget_missing(self, track):
        observed = self.state.observe_file(track.key)
        if observed.manual:
            return False
        path = observed.path or track.local_path
        if not path or not confirmed_missing(Path(path), self.state.db):
            return False
        self.state.apply_file_matches([FileMatch(track.key, None, False, True, observed.revision)])
        track.local_path = self.state.local_file(track.key)
        return track.local_path is None

    def mark_existing(self, track):
        remembered = self.state.local_file(track.key)
        if remembered:
            track.local_path = remembered
        elif not track.local_id:
            # Only a confident match is remembered; a title-only path must not become `got`.
            return False
        if self.forget_missing(track) or not track.local_path:
            return False
        if self.state.get(track.key) != GOT or remembered != track.local_path:
            self.state.set_local_file(track.key, track.local_path)
        return True

    def needs_copy(self, path, directory):
        if not path:
            return False
        source = Path(path)
        return source.is_file() and not source.resolve().is_relative_to(directory.resolve())

    def scanner(self, directories):
        return LocalScanner([Path(d).expanduser() for d in directories], db=self.state.db)

    def match_tracks(self, tracks, scanner, *, previews=None):
        """Resolve paths outside transactions; persist certain matches in short batches."""
        paths = {}
        pending = []
        for track in tracks:
            observed = self.state.observe_file(track.key)
            if observed.manual:
                paths[track.key] = observed.path
                continue
            remembered = observed.path or (track.local_path if track.local_id else None)
            # A file that is there needs no parent listing to prove it is not missing.
            stale = (bool(remembered) and not Path(remembered).is_file()
                     and confirmed_missing(Path(remembered), self.state.db))
            if remembered and not stale:
                path, confident = remembered, True
            else:
                match = scanner.match_track(track)
                path, confident = (match.path, match.confident) if match else (None, False)
                stale = stale or scanner.had_stale_match(track)
            pending.append(FileMatch(track.key, path, confident, stale, observed.revision))
            if len(pending) == SCAN_BATCH:
                paths.update(self.state.apply_file_matches(pending, previews=previews))
                pending.clear()
        paths.update(self.state.apply_file_matches(pending, previews=previews))
        return paths
