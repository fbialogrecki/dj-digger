"""Local-file reconciliation and field-specific playlist edits, independent of UI."""

from dataclasses import dataclass
from pathlib import Path

from ..crate_models import CrateHeader, CrateRecord
from ..db import REFUSED_FILE
from ..media import FORMATS, MediaError, probe, signature
from ..models import GOT, check_cancelled
from ..scanner import SCAN_BATCH, LocalScanner, confirmed_missing
from ..state import FileMatch
from .local_library import LocalLibrary, media_track


@dataclass(frozen=True)
class OwnedMatches:
    revisions: dict[str, int]
    files: dict[str, tuple[Path, str]]
    matched: int
    ambiguous: int
    missing: int


class LibraryService:
    def __init__(self, state):
        self.state = state

    def headers(self):
        headers = [CrateHeader(**row) for row in self.state.db.list_crate_headers() if row.get("source")]
        return sorted(headers, key=lambda header: header.title.lower())

    def load(self, source):
        record = self.state.db.load_local_playlist(source.strip(), as_record=True)
        if record:
            self.attach_file_metadata(record)
        return record

    def attach_file_metadata(self, record):
        attached = [t for t in record.tracks if t.local_path and not t.local_id]
        if attached:
            media = self.state.db.media_many((t.local_path for t in attached), by_path=True)
            for track in attached:
                if row := media.get(track.local_path):
                    file = media_track(self.state.db, row)
                    track.bpm = file.bpm or track.bpm
                    track.key_signature = file.key_signature or track.key_signature
                    track.audio_format = file.audio_format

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

    def scanner(self, directories):
        return LocalScanner([Path(d).expanduser() for d in directories], db=self.state.db)

    def scan_owned(self, tracks, folder, cancel, *, progress=None):
        observations = {key: self.state.observe_file(key) for key in dict.fromkeys(t.key for t in tracks)}
        revisions = {key: value.revision for key, value in observations.items()}
        # Native media are already identified by their own file ID, even on a disconnected drive.
        missing = [t for t in tracks if not t.local_id and not observations[t.key].path]
        if not missing:
            return OwnedMatches(revisions, {}, len(revisions), 0, 0)
        folder = folder.resolve(strict=True)
        paths = LocalLibrary(self.state.db).selection(folder, recursive=True, cancel=cancel)
        matches, ambiguous = LocalScanner.match_selection(missing, (p for p in paths if not p.is_symlink()),
                                                            cancel, progress=progress)
        files = {key: (path, signature(path)) for key, path in matches.items()}
        pending = len({track.key for track in missing})
        return OwnedMatches(revisions, files, len(revisions) - pending + len(files),
                            len(ambiguous), pending - len(files) - len(ambiguous))

    def register_owned(self, files, cancel=None, *, progress=None):
        """Validate selected media and pin batch matches to the files the user reviewed."""
        local = LocalLibrary(self.state.db, state=self.state)
        result = {}
        if progress:
            progress(0, len(files))
        for key, (path, expected) in files.items():
            check_cancelled(cancel)
            path = path.resolve(strict=True)
            if path.suffix.lower() not in FORMATS or (expected and signature(path) != expected):
                raise MediaError("Unsupported or changed file")
            metadata = probe(path, cancel)
            if expected and metadata['signature'] != expected:
                raise MediaError("Changed file")
            track = local.register(path, cancel=cancel)
            if not self.state.db.update_media_metadata(track.local_id, metadata['signature'], metadata):
                raise MediaError("Changed file")
            result[key] = track.local_path
            if progress:
                progress(len(result), len(files))
        return result

    def match_tracks(self, tracks, scanner, *, previews=None, observations=None, cancel=None, progress=None):
        """Resolve paths outside transactions; persist certain matches in short batches."""
        paths = {}
        pending = []
        recordings = getattr(scanner, "recordings", None)

        def flush():
            # A later candidate can take a full decode. Check earlier matches again before writing.
            ready = []
            for match in pending:
                item = recordings.by_path.get(match.path) if recordings and match.confident else None
                if item and not item.current():
                    paths[match.key] = self.state.local_file(match.key)
                else:
                    ready.append(match)
            check_cancelled(cancel)
            paths.update(self.state.apply_file_matches(ready, previews=previews))
            pending.clear()

        for index, track in enumerate(tracks):
            if progress:
                progress(index, len(tracks))
            check_cancelled(cancel)
            observed = observations[track.key] if observations is not None else self.state.observe_file(track.key)
            if observed.manual or (recordings and self.state.db.is_skipped(REFUSED_FILE, track.key)):
                paths[track.key] = self.state.local_file(track.key)
                continue
            remembered = observed.path or (track.local_path if track.local_id else None)
            # A file that is there needs no parent listing to prove it is not missing.
            unavailable = bool(remembered) and not Path(remembered).is_file()
            stale = unavailable and confirmed_missing(Path(remembered), self.state.db)
            replaced = recordings is not None and track.key in recordings.replaced
            if recordings is not None and not unavailable and (item := recordings.by_path.get(remembered)):
                try:
                    replaced = replaced or signature(Path(remembered)) != item.signature
                except (OSError, MediaError):
                    unavailable = True
            if remembered and not replaced and (not unavailable or (not stale and recordings is None)):
                path, confident = remembered, True
            else:
                match = scanner.match_track(track)
                path, confident = (match.path, match.confident) if match else (None, False)
                if unavailable and not stale and not confident:
                    paths[track.key] = remembered
                    continue
                stale = stale or replaced or scanner.had_stale_match(track)
            pending.append(FileMatch(track.key, path, confident, stale, observed.revision))
            if len(pending) == SCAN_BATCH:
                flush()
        flush()
        if recordings is not None:
            self.state.db.bind_recordings()
        if progress:
            progress(len(tracks), len(tracks))
        return paths
