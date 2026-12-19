"""Local file identities, lazy folder pages and centrally hydrated metadata."""

import json
import os
import re
import sys
from functools import partial
from pathlib import Path

from ..config import DEFAULT_BPM_RANGE, AppConfig, valid_bpm_range
from ..media import FORMATS, MediaError, install_new, probe, signature
from ..models import Track, _year, check_cancelled

PAGE_SIZE = 250


def _is_audio_entry(entry):
    """Shared by the visible page and complete export selection."""
    return (entry.name.lower().endswith(tuple(FORMATS))
            and not re.search(r'\.[0-9a-f]{32}\.partial\.', entry.name)
            and entry.is_file())


class _EstimatedBpm(float):
    """Keep provenance through track copies and file assignment, serialize as a plain number."""


def resolved_bpm(track: Track, config: AppConfig | None) -> float | None:
    """Read the estimate in the preferred octave without changing the track or its cache."""
    raw = track.bpm
    if not isinstance(raw, _EstimatedBpm):
        return raw
    low = getattr(config, 'analysis_bpm_min', DEFAULT_BPM_RANGE[0])
    high = getattr(config, 'analysis_bpm_max', DEFAULT_BPM_RANGE[1])
    if not valid_bpm_range(low, high):
        return float(raw)
    bpm = float(raw)
    if bpm < low:
        while bpm < low:
            bpm *= 2
    else:
        while bpm > high:
            bpm /= 2
    return bpm if low <= bpm <= high else float(raw)


def media_analysis_values(db, record: dict) -> dict:
    """Resolve each displayed value with its source; presentation only, never serialized."""
    return _media_values(db, record, json.loads(record['metadata_json']))[0]


def _positive_bpm(value, *, tag=False):
    if tag and isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    return value if type(value) in (int, float) and 0 < value <= sys.float_info.max else None


def _media_values(db, record: dict, metadata: dict):
    """The resolved BPM and key with their sources, and the artist: set by hand, else tagged."""
    if 'analysis_signature' in record:
        values, analysis_signature = record, record['analysis_signature']
    else:
        values = db.media_values(record['id'])
        analysis_signature = values.get('signature')
    manual = json.loads(values.get('manual_json') or '{}')
    analysis = json.loads(values.get('result_json') or '{}') if analysis_signature == record['signature'] else {}
    manual['bpm'] = _positive_bpm(manual.get('bpm'))
    estimate = _positive_bpm(analysis.get('bpm'))
    analysis['bpm'] = _EstimatedBpm(estimate) if estimate is not None else None
    tags = metadata.get('tags', {})
    bpm = _positive_bpm(tags.get('bpm'), tag=True) or _positive_bpm(tags.get('tbpm'), tag=True)
    embedded = {'bpm': bpm, 'key': tags.get('initialkey', '')}
    resolved = {}
    for field in ('bpm', 'key'):
        resolved[field] = (None if field == 'bpm' else '', 'Not available')
        for source, candidates in (('Manual', manual), ('Analysis (estimate)', analysis), ('File tag', embedded)):
            if candidates.get(field):
                resolved[field] = (candidates[field], source)
                break
    return resolved, str(manual.get('artist') or tags.get('artist') or '')


def filename_artist(stem: str) -> str:
    """"Artist - Title" names carry the artist before the first dash; a track number is not one."""
    artist, dash, _ = stem.partition(' - ')
    artist = artist.strip()
    return artist if dash and artist and not artist.isdigit() else ''


def media_track(db, record: dict) -> Track:
    # The name is the file's own name on disk, so renaming it in the table renames the file.
    metadata = json.loads(record['metadata_json'])
    resolved, artist = _media_values(db, record, metadata)
    stem = Path(record['path']).stem
    # Tag names as FFprobe reports them, lower-cased: ID3 TPUB is "publisher", Vorbis has LABEL or ORGANIZATION.
    tags = metadata.get('tags', {})
    year = next((y for name in ('date', 'year', 'originaldate', 'original_year') if (y := _year(str(tags.get(name) or '')))), None)
    label = next((str(tags[name]).strip() for name in ('label', 'publisher', 'organization') if str(tags.get(name) or '').strip()), '')
    # The extension is known at once; the bitrate once the file has been probed (lossless streams often report none).
    kbps = round(int(metadata.get('bit_rate') or 0) / 1000)
    audio_format = Path(record['path']).suffix[1:].upper() + (f' {kbps} kbps' if kbps else '')
    return Track(title=stem, permalink_url='', artist=artist or filename_artist(stem),
                 local_id=record['id'], local_path=None if record['id'] in db.pending_renames else record['path'],
                 duration=int(metadata.get('duration', 0) * 1000),
                 bpm=resolved['bpm'][0], key_signature=resolved['key'][0],
                 genre=str(tags.get('genre') or '').strip(), release_year=year, label_name=label,
                 audio_format=audio_format, comment=' '.join(str(tags.get('comment') or '').split()))


def valid_file_name(name: str) -> str:
    """A new name for a file in the same folder: one visible path component, nothing else."""
    name = name.strip()
    if not name or name in {'.', '..'} or name.startswith('.') or any(c in name for c in '/\\\0'):
        raise MediaError('Enter a file name without slashes that does not start with a dot')
    if len(name.encode('utf-8')) > 240:
        raise MediaError('The file name is too long')
    return name


def matches_record(path, record):
    """Worker check for a detached selection. A remembered alias can now name another file."""
    if not record:
        return False
    try:
        resolved = Path(path).resolve(strict=True)
        return str(resolved) == record['path'] and signature(resolved) == record['signature']
    except (OSError, RuntimeError, ValueError):
        return False


def verified_sources(db, sources):
    records = db.media_many((key for key, _ in sources), identity_only=True)
    return {(key, path) for key, path in sources if matches_record(path, records.get(key))}


def media_tracks(db, media_ids) -> dict[str, Track]:
    """Current tracks for local media ids, in one query; ids no longer indexed are left out."""
    return {media_id: media_track(db, record) for media_id, record in db.media_many(media_ids).items()}


def _rename_file(old: Path, new: Path, expected: str) -> str:
    # Runs on the SQLite thread while the caller owns the playback and decision locks.
    if old.is_symlink() or old.resolve(strict=True) != old or signature(old) != expected:
        raise MediaError('File changed since selection; select it again')
    try:
        if new.exists():
            # Only a spelling change of the same directory entry may use rename.
            if (old.name.casefold() != new.name.casefold() or new.is_symlink()
                    or old.stat().st_nlink != 1 or not old.samefile(new)):
                raise MediaError('A file with this name already exists')
            os.rename(old, new)
        else:
            try:
                os.link(old, new)
            except OSError:
                install_new(old, new)
            else:
                if (old.is_symlink() or new.is_symlink() or not old.samefile(new)
                        or json.loads(signature(old))[:4] != json.loads(expected)[:4]):
                    raise MediaError('File changed since selection; select it again')
                os.unlink(old)
    except FileExistsError:
        raise MediaError('A file with this name already exists') from None
    observed = signature(new)
    if new.is_symlink() or json.loads(observed)[:4] != json.loads(expected)[:4]:
        raise MediaError('File changed since selection; select it again')
    return observed


class LocalLibrary:
    def __init__(self, db, *, state=None):
        self.db = db
        self.state = state

    def _move(self, move, record, new_path, **kwargs):
        commit = partial(move, record['id'], record['path'], str(new_path), record['signature'], **kwargs)
        if self.state is None:
            commit()
        else:
            self.state.commit_file_move(record['path'], str(new_path), commit)

    def delete(self, media_id, path: Path, expected: str):
        self.delete_many([(media_id, path, expected)])

    def delete_targets(self, tracks):
        """One confirmation entry per file; a symbolic link is refused before anyone confirms."""
        files = {}
        for track in tracks:
            if not track.local_id or track.local_id in files:
                continue
            path = Path(track.local_path)
            if path.is_symlink():
                raise MediaError('Select the original file rather than a symbolic link')
            record = self.db.media(track.local_id)
            if record:
                files[track.local_id] = (track.local_id, path, record['signature'])
        return list(files.values())

    def delete_many(self, files, cancel=None, *, progress=None):
        """Delete only confirmed files, and none unless all of them are still safe to delete."""
        from ..local_audio import LEASE_LOCK
        with LEASE_LOCK:
            if progress:
                progress(0, len(files))
            for media_id, path, expected in files:
                check_cancelled(cancel)
                self._deletable(media_id, path, expected)
            for index, (media_id, path, expected) in enumerate(files, 1):
                check_cancelled(cancel)
                resolved = self._deletable(media_id, path, expected)
                resolved.unlink()
                try:
                    self.db.mark_media_deleted(media_id, str(resolved))
                except Exception as exc:
                    raise MediaError('File deleted, but the library could not be updated; reopen its folder') from exc
                if progress:
                    progress(index, len(files))

    def rename(self, track, name: str) -> Path:
        """Give a local file a new name in its folder, keeping its extension; never replaces a file."""
        from ..local_audio import LEASE_LOCK, LEASES
        name = valid_file_name(name)
        path = Path(track.local_path)
        if path.is_symlink():
            raise MediaError('Select the original file rather than a symbolic link')
        with LEASE_LOCK:
            old = path.resolve(strict=True)
            record = self.db.media(track.local_id)
            if record is None or record['path'] != str(old) or signature(old) != record['signature']:
                raise MediaError('File changed since selection; select it again')
            # The player and the prefetch read the file by name while they hold it.
            if old in LEASES or path in LEASES:
                raise MediaError('Stop playback before renaming a loaded or prefetched file')
            new = old.with_name(name + old.suffix)
            if new.name == old.name:
                return old
            move = partial(_rename_file, old, new, record['signature'])
            self._move(self.db.rename_media, record, new, move_on_disk=move)
        return new

    def _deletable(self, media_id, path: Path, expected: str) -> Path:
        """Call with LEASE_LOCK held; loaded and prefetched audio is protected."""
        from ..local_audio import LEASES
        if path.is_symlink():
            raise MediaError('Select the original file rather than a symbolic link')
        resolved = path.resolve(strict=True)
        record = self.db.media(media_id)
        if (record is None or record['path'] != str(resolved)
                or signature(resolved) != expected):
            raise MediaError('File changed since selection; select it again')
        if resolved in LEASES:
            raise MediaError('Close the player before deleting a loaded or prefetched file')
        return resolved

    def register(self, path: Path, *, inspect=False, cancel=None) -> Track:
        selected_path = path.absolute()
        path = path.resolve(strict=True)
        if path.suffix.lower() not in FORMATS:
            raise MediaError('Unsupported audio file')
        for media_id, (old, new) in self.db.pending_renames.copy().items():
            if str(path) in (old, new):
                if self.state is None:
                    self.db.recover_rename(media_id)
                else:
                    self.state.reload_file_paths(recover_media_id=media_id)
        current_signature = signature(path)
        for existing in self.db.media_at_identity(current_signature):
            if (existing['path'] != str(path) and json.loads(existing['signature'])[:4] == json.loads(current_signature)[:4]):
                from ..scanner import confirmed_missing
                if confirmed_missing(Path(existing['path']), self.db):
                    self._move(self.db.relocate_media, existing, path, new_signature=current_signature)
        record = self.db.register_media(str(path), current_signature)
        if inspect and record['metadata_json'] == '{}':
            metadata = probe(path, cancel)
            if metadata['signature'] != current_signature or not self.db.update_media_metadata(record['id'], record['signature'], metadata):
                raise MediaError('File changed during inspection')
            record = self.db.media(record['id'])
        track = media_track(self.db, record)
        if track.local_path:
            track.local_path = str(selected_path)
            # Retain the selected spelling for symlink protections. Every move
            # replaces this set, invalidating aliases of the previous location.
            moved = self.db.moved_media.get(track.local_id)
            if moved and str(path) in moved:
                moved.add(track.local_path)
        return track

    def page(self, folder: Path, offset=0, *, cancel=None, access=None):
        """Read direct entries only. Permission errors never mark records deleted.

        Sorting names uses O(directory entries) memory, but probing/rows are paged.
        No recursion, hashing or decoding is triggered by opening a directory.
        """
        names, directories, failures = [], [], []
        if access:
            access.directory(folder)
        with os.scandir(folder) as entries:
            for entry in entries:
                check_cancelled(cancel)
                try:
                    if access and not access.entry(entry):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        directories.append(entry.name)
                    elif _is_audio_entry(entry):
                        names.append(entry.name)
                except OSError as exc:
                    failures.append(f'{entry.name}: {exc}')
        check_cancelled(cancel)
        if access:
            access.directory(folder)
        folder = folder.resolve(strict=True)
        folder_stat = folder.stat()
        if not access and not failures and self.db.observe_root(str(folder), folder_stat.st_dev, folder_stat.st_ino):
            self.db.mark_directory_missing(str(folder), {str(folder / name) for name in names}, folder_stat.st_dev)
        names.sort(key=str.casefold)
        directories.sort(key=str.casefold)
        tracks, rows = [], {}
        page = [folder / name for name in names[offset:offset + PAGE_SIZE]]
        cached = self.db.media_many(map(str, page), by_path=True)
        for path in page:
            check_cancelled(cancel)
            try:
                record = cached.get(str(path))
                if (record and record['available'] and not path.is_symlink()
                        and signature(path) == record['signature']):
                    track = media_track(self.db, record)
                else:
                    track = self.register(path)
            except (OSError, MediaError) as exc:
                failures.append(f'{path.name}: {exc}')
                continue
            # A link to a file on this page shares its identity, so it would share its selection.
            if track.local_id in rows:
                if Path(track.local_path).is_symlink():
                    continue
                tracks[rows[track.local_id]] = track
            else:
                rows[track.local_id] = len(tracks)
                tracks.append(track)
        return tracks, directories, len(names), failures

    def selection(self, folder: Path, *, recursive=False, cancel=None, access=None):
        """Frozen complete selection, independent of the currently displayed page."""
        result, seen = [], set()
        pending = [folder]
        while pending:
            current = pending.pop()
            if access:
                access.directory(current)
            with os.scandir(current) as entries:
                for entry in entries:
                    check_cancelled(cancel)
                    if access and not access.entry(entry):
                        continue
                    if recursive and entry.is_dir(follow_symlinks=False) and not entry.name.startswith('.dj-digger-'):
                        pending.append(Path(entry.path))
                    elif _is_audio_entry(entry):
                        path = Path(entry.path).resolve(strict=True)
                        stat = path.stat()
                        identity = (stat.st_dev, stat.st_ino)
                        if identity not in seen:
                            seen.add(identity)
                            result.append(Path(entry.path).absolute())
        return tuple(sorted(result, key=lambda path: str(path).casefold()))
