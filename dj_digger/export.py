"""Reviewable club export plans and recoverable per-file replacement commits."""

import array
import errno
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import volumes, wav
from .decks import (
    DEFAULT_DECKS,
    MAX_FOLDER_LEVELS,
    RULE_VERSION,
    Profile,
    best_profile,
    chosen,
    compatibility,
)
from .media import (
    MediaError,
    binary,
    digest,
    fsync_directory,
    input_args,
    install_new,
    pcm_blocks,
    probe,
    run,
    signature,
)
from .models import Cancelled, check_cancelled
from .paths import portable_stem
from .private_json import write_json_atomic


@dataclass(frozen=True)
class Item:
    source: str
    signature: str
    sha256: str
    destination: str
    action: str
    bits: int
    rate: int
    metadata_json: str
    reason: str = ''
    output_format: str = ''
    parent_identity: tuple = ()


@dataclass(frozen=True)
class ExportPlan:
    id: str
    items: tuple[Item, ...]
    profile: Profile
    mode: str
    folder: str
    rules: str = RULE_VERSION
    # The decks this export is for; plans saved before the choice existed meant the original CDJ set.
    decks: tuple[str, ...] = DEFAULT_DECKS
    # Warnings about the destination drive that do not stop the export.
    notes: tuple[str, ...] = ()
    requested_format: str = 'auto'
    skipped: int = 0
    destination_identity: tuple = ()

    def summary(self, results=None):
        """Count actual output formats, including per-track fallbacks and verified resumes."""
        by_source = {r['source']: r for r in results} if results is not None else {}
        copied, skipped, formats, issues = 0, self.skipped, {}, []
        for item in self.items:
            result = by_source.get(item.source)
            if results is not None and not result:
                continue  # pending after cancellation
            if item.action == 'exception' or result and result['status'] == 'failed':
                issues.append(dict(source=item.source, error=result['error'] if result else item.reason))
                skipped += 1
            elif item.action == 'copy':
                if self.mode == 'replace':
                    skipped += 1
                else:
                    copied += 1
            else:
                fmt = item.output_format or self.profile.format
                formats[fmt] = formats.get(fmt, 0) + 1
        return dict(copied=copied, converted=sum(formats.values()), formats=formats,
                    skipped=skipped, issues=issues)

    def compatibility(self):
        media = []
        for item in self.items:
            if item.action == 'exception':
                media.append({})
            elif item.action == 'copy':
                media.append(json.loads(item.metadata_json))
            else:
                media.append(Profile(item.output_format or self.profile.format).media(rate=item.rate, bits=item.bits))
        return compatibility(media, self.decks)


def portable(name: str, budget=180) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', unicodedata.normalize('NFC', name)).rstrip(' .')
    name = portable_stem(name.strip().lstrip('. '), budget)
    if re.fullmatch(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]', name.partition('.')[0].rstrip(), re.I):
        return portable_stem('_' + name, budget)
    return name


def _directory(path, *, create=False, optional=False):
    """Check every component, including ancestors of a journalled export root."""
    if not path.is_absolute() or '..' in path.parts:
        raise MediaError('Export directory changed; reconnect its original volume')
    identity = None
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if optional and identity:
                return identity
            if not create:
                raise MediaError('Export folder is unavailable; reconnect its volume') from None
            part.mkdir()
            info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise MediaError('Export directory changed; reconnect its original volume')
        identity = str(part), info.st_dev, info.st_ino
    return identity


def _name_key(name):
    return unicodedata.normalize('NFC', name).casefold()


def _output_folder(base, name, items):
    # Reserve room for temporary staging, WAV's .encoded suffix and the atomic report.
    limit = 259 if os.name == 'nt' else 1023 if sys.platform == 'darwin' else 4095
    longest = max((len(os.fsencode(Path(i.destination).relative_to(base))) for i in items
                   if i.action != 'exception'), default=0)
    budget = min(180, limit - len(os.fsencode(base)) - longest - 64)
    identity = _directory(base, optional=True)
    existing = {_name_key(p.name) for p in base.iterdir()} if identity[0] == str(base) else set()
    index, suffix = 1, ''
    while budget > len(suffix):
        candidate = portable(name, budget - len(suffix)) + suffix
        if _name_key(candidate) not in existing and not os.path.lexists(base / candidate):
            return base / candidate, identity
        index += 1
        suffix = f' ({index})'
    raise OSError(errno.ENAMETOOLONG, os.strerror(errno.ENAMETOOLONG), str(base))


def target_rate(rate: int, cap: int) -> int:
    if rate not in (44100, 48000, 88200, 96000):
        raise MediaError('Non-standard rate requires an explicit resampling decision')
    if rate <= cap:
        return rate
    family = (48000, 96000) if rate % 48000 == 0 else (44100, 88200)
    choices = [value for value in family if value <= cap]
    if not choices:
        # A 44.1 kHz cap explicitly requests a cross-family reduction.
        return 44100
    return max(choices)


def common_root(paths):
    """Separate Windows drives have no shared ancestor; retain drive labels."""
    try:
        return type(paths[0])(os.path.commonpath([str(path.parent) for path in paths]))
    except ValueError:
        return None


def _transformation(path, meta, profile, mode, cancel, decks=DEFAULT_DECKS, explicit=False):
    """Choose the minimal allowed audio change, retaining explicit exceptions.

    A file is kept as it is only when every chosen deck plays it."""
    action, reason, bits, rate = 'copy', '', meta['bits'], meta['rate']
    plays_everywhere = all(value == 'compatible' for value in compatibility([meta], decks).values())
    try:
        if meta['channels'] not in (1, 2):
            raise MediaError('Multichannel audio requires an explicit downmix decision')
        lossy = meta['codec'] in ('mp3', 'aac')
        if profile.format == 'mp3' and not (lossy or meta['codec'] in ('alac', 'flac')
                                            or meta['codec'].startswith('pcm_')):
            raise MediaError('Cannot verify a lossless source for MP3 encoding')
        if lossy and not plays_everywhere:
            if mode == 'replace':
                raise MediaError('Choose Copy to keep the lossy original and create a compatible file')
            if profile.format == 'mp3':
                profile = best_profile(decks)
            # Legacy MPEG sampling rates below 44.1 kHz need upsampling for deck PCM.
            if rate in (8000, 12000, 16000, 24000, 32000):
                rate = min(48000, profile.rate)
            elif rate in (11025, 22050):
                rate = 44100
            else:
                rate = target_rate(rate, profile.rate)
            bits, action = profile.bits, 'convert'
            reason = f'Compatible {profile.format.upper()} copy at {rate / 1000:g} kHz; original kept'
        elif not lossy:
            rate = target_rate(meta['rate'], profile.rate)
            bits = min(meta['bits'] or profile.bits, profile.bits)
            if bits not in (16, 24):
                bits = profile.bits
            if explicit:
                same_format = meta['container'] == profile.format
            else:
                same_format = meta['codec'].startswith('pcm_') or (
                    profile.format == 'flac' and meta['codec'] in ('flac', 'alac'))
            if not (same_format and plays_everywhere and rate == meta['rate'] and bits == meta['bits']):
                action = 'convert'
            if profile.format == 'mp3' and mode == 'replace':
                raise MediaError('Choose Copy to keep the original when encoding MP3')
            if path.suffix.lower() == '.wav' and action == 'copy':
                try:
                    if wav.inspect(path)['code'] != 1:
                        action = 'convert'
                except MediaError:
                    action = 'convert'
        expected_size = round(meta['duration'] * rate) * meta['channels'] * bits // 8 + 1048576
        if (action == 'copy' and path.stat().st_size > 0xffffffff) or (action == 'convert' and profile.format in ('wav', 'aiff') and expected_size > 0xffffffff):
            raise MediaError('Result exceeds the FAT32 / classic container size limit')
        if mode == 'replace' and (path.is_symlink() or path.stat().st_nlink != 1):
            raise MediaError('Replacement is disabled for symbolic and hard links')
        if action == 'convert':
            meta['source_pcm'] = pcm_summary(path, cancel=cancel)
            if meta['source_pcm'][2] > 1:
                raise MediaError('Source clips; explicit level adjustment is required')
            if rate != meta['rate']:
                meta['resampled_peak'] = pcm_summary(path, rate=rate, cancel=cancel)[2]
                if meta['resampled_peak'] > 1:
                    raise MediaError('Resampling would clip; automatic normalization is disabled')
    except MediaError as exc:
        action, reason = 'exception', str(exc)
    return action, reason, bits, rate, profile.format


def _copy_target(base, relative, source, extension, owners):
    """Files, directories and generated fallback names share one namespace."""
    parent = base
    for index, part in enumerate(relative.parts):
        leaf = index == len(relative.parts) - 1
        owner = source if leaf else Path(*relative.parts[:index + 1])
        suffix = extension if leaf else ''
        stem = portable(Path(part).stem if leaf else part)
        candidate = parent / (stem + suffix)
        attempt = 0
        while owners.setdefault(_name_key(str(candidate)), owner) != owner:
            key = hashlib.sha256(str(owner).encode()).hexdigest()[:12 if leaf else 10]
            attempt += 1
            extra = '' if attempt == 1 else f'-{attempt}'
            candidate = parent / f'{stem}-{key}{extra}{suffix}'
        parent = candidate
    return parent


# File system names as the deck manuals use them; FAT covers FAT16 and FAT32.
FILESYSTEMS = {'vfat': 'fat', 'msdos': 'fat', 'fat': 'fat', 'fat16': 'fat', 'fat32': 'fat', 'exfat': 'exfat',
               'hfsplus': 'hfs+', 'hfs': 'hfs+', 'ntfs': 'ntfs', 'ntfs3': 'ntfs'}
FILESYSTEM_LABELS = {'fat': 'FAT', 'exfat': 'exFAT', 'hfs+': 'HFS+', 'ntfs': 'NTFS'}


def mount_type(mounts: str, root: Path):
    """The type /proc/self/mounts gives ``root``; the last entry wins, as with stacked mounts."""
    kind = None
    for line in mounts.splitlines():
        fields = line.split()
        if len(fields) >= 3:
            point = re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), fields[1])
            if Path(point) == root:
                kind = fields[2]
    return kind


def destination_drive(folder: Path):
    """The mount point holding ``folder`` and its file system in the manuals' terms,
    or None for anything else (an internal disk, a FUSE mount) or when it cannot be told."""
    mount = volumes.removable_mount(folder)
    if not mount:
        return folder, None
    root = Path(mount.path)
    try:
        if sys.platform.startswith('linux'):
            kind = mount_type(Path('/proc/self/mounts').read_text(encoding='utf-8', errors='replace'), root)
        elif sys.platform == 'darwin':
            kind = subprocess.run(['stat', '-f', '%T', str(root)], capture_output=True, text=True, timeout=5).stdout.strip()
        elif os.name == 'nt':
            import ctypes
            name = ctypes.create_unicode_buffer(64)
            ok = ctypes.windll.kernel32.GetVolumeInformationW(str(root).rstrip(os.sep) + os.sep, None, 0, None, None, None, name, 64)
            kind = name.value if ok else None
        else:
            kind = None
    except (OSError, subprocess.SubprocessError):
        kind = None
    return root, FILESYSTEMS.get((kind or '').lower())


def drive_notes(folder: Path, targets, decks):
    """What the manuals say about the drive the files land on: its file system, and
    folders deeper than the decks show. Only for the file systems decks can read."""
    root, kind = destination_drive(folder)
    if kind is None:
        return ()
    notes = []
    unreadable = [deck.name for deck in chosen(decks) if kind not in deck.filesystems]
    if unreadable:
        notes.append(f'The destination drive uses {FILESYSTEM_LABELS[kind]}, which {", ".join(unreadable)} '
                     'cannot read; FAT32 works on every deck.')
    deep = 0
    for target in targets:
        try:
            deep += len(Path(target).relative_to(root).parts) - 1 > MAX_FOLDER_LEVELS
        except ValueError:
            pass
    if deep:
        notes.append(f'{deep} {"file sits" if deep == 1 else "files sit"} more than {MAX_FOLDER_LEVELS} folders '
                     'below the drive root, where decks do not show them.')
    return tuple(notes)


def plan_export(paths, folder: Path, profile=None, *, decks=None, requested_format='auto', mode='copy',
                source_name='', skipped=0, cancel=None, progress=None, report_progress=None) -> ExportPlan:
    """Freeze the output format, per-file actions and deck compatibility for review."""
    if mode not in ('copy', 'replace'):
        raise ValueError('Unknown export mode')
    decks = tuple(deck.name for deck in chosen(DEFAULT_DECKS if decks is None else decks))
    if profile is not None:
        requested_format = profile.format
        cap = best_profile(decks, requested_format)
        if profile.rate > cap.rate or profile.bits > cap.bits:
            raise ValueError('Export profile exceeds the limits of the chosen decks')
    else:
        profile = best_profile(decks, requested_format)
    operation = uuid.uuid4().hex
    sources = []
    for path in paths:
        check_cancelled(cancel)
        path = Path(path).expanduser().absolute()
        sources.append(path if mode == 'replace' else path.parent.resolve() / path.name)
    source_paths = tuple(dict.fromkeys(sources))
    skipped += len(sources) - len(source_paths)
    if not source_paths:
        raise MediaError('No audio files selected')
    root = common_root(source_paths)
    destination_root = folder.absolute() if mode == 'copy' else (root or folder.absolute())
    identity = ()
    items, used, owners = [], set(), {}
    if mode == 'copy':
        owners[_name_key(str(destination_root / 'dj-digger-report.json'))] = None
    for path in source_paths:
        if report_progress:
            report_progress('checking', len(items), len(source_paths), 'files')
        if progress:
            progress(len(items), len(source_paths))
        check_cancelled(cancel)
        parent_identity = _directory(path.parent) if mode == 'replace' else ()
        before = sha = ''
        try:
            before, sha = signature(path), digest(path, cancel)
            if signature(path) != before:
                sha = ''
                raise MediaError('Source changed while planning')
            meta = probe(path, cancel)
        except (MediaError, OSError) as exc:
            if mode == 'replace' and (not sha or isinstance(exc, OSError)):
                raise
            items.append(Item(str(path), before, sha, str(destination_root / portable(path.name)), 'exception', 0, 0, '{}', str(exc)))
            continue
        action, reason, bits, rate, fmt = _transformation(path, meta, profile, mode, cancel, decks, requested_format != 'auto')
        relative = path.relative_to(root) if root is not None else Path(portable(path.anchor), *path.parts[1:])
        extension = '.' + fmt if action == 'convert' else path.suffix.lower()
        if mode == 'copy':
            target = _copy_target(destination_root, relative, path, extension, owners)
        else:
            target = path.with_suffix(extension) if action == 'convert' else path
            normalized = _name_key(str(target))
            if normalized in used:
                action, reason = 'exception', 'Destination conflicts with another selected file'
            used.add(normalized)
            if target != path and os.path.lexists(target):
                action, reason = 'exception', 'Destination already exists'
        items.append(Item(str(path), before, sha, str(target), action, bits, rate, json.dumps(meta), reason, fmt if action == 'convert' else '', parent_identity))
    if mode == 'copy':
        base = destination_root
        destination_root, identity = _output_folder(base, source_name or (root and root.name) or 'dj-digger', items)
        items = [replace(i, destination=str(destination_root / Path(i.destination).relative_to(base)))
                 for i in items]
    if report_progress:
        report_progress('checking', len(items), len(source_paths), 'files')
    if progress:
        progress(len(items), len(source_paths))
    notes = drive_notes(destination_root, [item.destination for item in items if item.action != 'exception'], decks)
    return ExportPlan(operation, tuple(items), profile, mode, str(destination_root), decks=decks, notes=notes,
                      requested_format=requested_format, skipped=skipped, destination_identity=identity)


def pcm_summary(path: Path, *, rate=None, cancel=None):
    hashed, samples, peak = hashlib.sha256(), 0, 0.0
    for block in pcm_blocks(path, rate=rate, cancel=cancel):
        values = array.array('d')
        values.frombytes(block)
        if sys.byteorder != 'little':
            values.byteswap()
        if any(not math.isfinite(value) for value in values):
            raise MediaError('Non-finite audio samples')
        if values:
            peak = max(peak, max(values), -min(values))
        samples += len(values)
        hashed.update(block)
    if not samples:
        raise MediaError('Empty audio stream')
    return hashed.hexdigest(), samples, peak


def _discard_unpublished(path, folder_identity, verified, checksum, *, original=None):
    """Only before a checkpoint, with proof from this invocation."""
    _check_folder(path.parent, folder_identity)
    if verified and _single_file(path) == verified and digest(path) == checksum:
        _check_folder(path.parent, folder_identity)
        if original and (any(entry != path for entry in path.parent.iterdir())
                         or json.dumps(_single_file(Path(original.source))) != original.signature):
            return
        if _single_file(path) == verified:
            path.unlink()


def _prepare_copy(item, source, target, cancel):
    # Exclusive creation; never overwrite an unrelated destination.
    folder = _directory(target.parent)
    created = None
    hashed = hashlib.sha256()
    try:
        with source.open('rb') as original, target.open('xb') as output:
            created = os.fstat(output.fileno())
            while block := original.read(1024 * 1024):
                check_cancelled(cancel)
                output.write(block)
                hashed.update(block)
            output.flush()
            os.fsync(output.fileno())
        verified = _single_file(target)
        if (not verified or verified[:2] != (created.st_dev, created.st_ino)
                or hashed.hexdigest() != item.sha256 or digest(target, cancel) != item.sha256):
            raise MediaError('Copy verification failed')
        pcm_summary(target, cancel=cancel)  # full decode, including copied files
        if signature(source) != item.signature or _single_file(target) != verified:
            raise MediaError('Source changed during copy')
        return {'skipped_metadata': [], 'resampler': None, '_verified': verified}
    except (Cancelled, OSError):
        if created:
            try:
                partial = _single_file(target)
                if partial and partial[:2] == (created.st_dev, created.st_ino):
                    _discard_unpublished(target, folder, partial, hashed.hexdigest())
            except (OSError, MediaError):
                pass  # Leave uncertain files intact and report the original error.
        raise


def prepare(item: Item, profile: Profile, target: Path, *, cancel=None) -> dict:
    source = Path(item.source)
    metadata = json.loads(item.metadata_json)
    if signature(source) != item.signature or digest(source, cancel) != item.sha256:
        raise MediaError('Source changed since export was reviewed')
    if item.action == 'copy':
        return _prepare_copy(item, source, target, cancel)
    profile = Profile(item.output_format or profile.format, profile.bits, profile.rate)
    mp3 = profile.format == 'mp3'
    old_hash, old_samples, old_peak = metadata.get('source_pcm') or pcm_summary(source, cancel=cancel)
    if old_peak > 1:
        raise MediaError('Source clips; choose an explicit level adjustment before export')
    quantize = (item.rate != metadata['rate'] or item.bits < metadata['bits']
                or metadata['sample_format'].startswith(('flt', 'dbl')))
    resampler = f'aresample={item.rate}:resampler=swr:dither_method={"triangular" if quantize else "none"}:output_sample_bits={item.bits}'
    if item.rate != metadata['rate']:
        resampled_peak = metadata.get('resampled_peak')
        if resampled_peak is None:
            _, _, resampled_peak = pcm_summary(source, rate=item.rate, cancel=cancel)
        if resampled_peak > 1:
            raise MediaError('Resampling would clip; automatic normalization is disabled')
    codec = profile.codec(item.bits)
    if mp3:
        resampler = f'aresample={item.rate}'
    encoder_args = ['-b:a', '320k'] if mp3 else ['-sample_fmt', 's16' if item.bits == 16 else 's32']
    encoded = target.with_name(target.name + '.encoded') if profile.format == 'wav' else target
    safe_tags = {'title', 'artist', 'album', 'date', 'genre', 'track', 'comment', 'copyright'}
    tag_args = [part for key, value in metadata.get('tags', {}).items() if key in safe_tags and len(str(value)) <= 65536 for part in ('-metadata', f'{key}={value}')]
    cover = metadata.get('artwork', [])
    cover_args = (['-map', f'0:{cover[0]["index"]}', '-c:v', 'copy', '-disposition:v', 'attached_pic']
                  if profile.format == 'flac' and len(cover) == 1 and cover[0]['codec'] in ('mjpeg', 'png') else [])
    working = _directory(target.parent)
    encoded_state = None
    try:
        run([binary('ffmpeg'), '-v', 'error', '-xerror', '-nostdin', '-n', *input_args(source),
             '-map', '0:a:0', *cover_args, '-map_metadata', '-1', *tag_args, '-af', resampler, '-c:a', codec,
             *encoder_args, '-f', profile.format,
             *(['-rf64', 'never'] if profile.format == 'wav' else []), str(encoded)], cancel=cancel,
            timeout=max(300, metadata['duration'] * 5))
        _check_folder(target.parent, working)
        encoded_state = _single_file(encoded)
        skipped = wav.canonicalise(encoded, target) if profile.format == 'wav' else []
        converted = _single_file(target)
        if target.stat().st_size > 0xffffffff:
            raise MediaError('File exceeds FAT32 file size limit')
        result = probe(target, cancel)
        codec_ok = (result['codec'] == 'mp3' and result['bit_rate'] == 320000 if mp3
                    else result['codec'] == codec and result['bits'] == item.bits)
        if not codec_ok or (result['rate'], result['channels']) != (item.rate, metadata['channels']):
            raise MediaError('Converted audio does not match the reviewed parameters')
        new_hash, new_samples, _ = pcm_summary(target, cancel=cancel)
        expected = round(old_samples / metadata['channels'] * item.rate / metadata['rate']) * metadata['channels']
        if abs(new_samples - expected) > 2 * metadata['channels']:
            raise MediaError('Converted audio length verification failed')
        if not mp3 and not quantize and (old_hash != new_hash or old_samples != new_samples):
            raise MediaError('Lossless conversion changed audio samples')
        if not converted or _single_file(target) != converted:
            raise MediaError('Staged file changed; preserved for inspection')
        with target.open('r+b') as stream:
            os.fsync(stream.fileno())
        os.chmod(target, stat.S_IMODE(source.stat().st_mode))
        if signature(source) != item.signature:
            raise MediaError('Source changed during conversion')
        omitted = [key for key in metadata.get('tags', {}) if key not in result.get('tags', {})]
        if cover and not cover_args:
            omitted.append('artwork')
        verified = _single_file(target)
        if not verified or verified[:4] != converted[:4]:
            raise MediaError('Staged file changed; preserved for inspection')
        return {'skipped_metadata': sorted(set(skipped + omitted)), 'resampler': resampler, '_verified': verified}
    finally:
        if encoded != target and encoded_state:
            _check_folder(target.parent, working)
            if _single_file(encoded) == encoded_state:
                encoded.unlink()


def _save_report(path: Path, report):
    # Not private: the report sits in the user's export folder, beside the music.
    write_json_atomic(path, report, private=False, ensure_ascii=False, durable=True)


def _single_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise MediaError('Source changed or has links; replacement refused')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _replacement_state(record):
    source, target, original = (Path(record[key]) for key in ('source', 'target', 'original'))
    identity = _directory(source.parent)
    if (identity != tuple(record.get('folder_identity', identity))
            or source.parent != target.parent or source.parent != original.parent
            or original in (source, target)):
        raise MediaError('Export directory changed; reconnect its original volume')
    current = _single_file(source)
    destination = current if source == target else _single_file(target)
    saved = _single_file(original)
    if target != source and destination and current:
        raise MediaError('Destination appeared during commit; recovery is required')
    # A rename preserves the file ID, but can change ctime. Legacy journals have only hashes.
    if saved and saved[:2] != tuple(record.get('original_id', saved[:2])):
        raise MediaError('Source changed or has links; replacement refused')
    if destination and (saved or record['stage'] == 'committed'):
        if destination[:2] != tuple(record.get('result_id', destination[:2])):
            raise MediaError('Source changed or has links; replacement refused')
    return current, destination, saved


def _finish_replacement(db, operation, record, failpoint):
    source, target, original = (Path(record[key]) for key in ('source', 'target', 'original'))
    state = _replacement_state(record)
    if (not state[1] or not state[2] or digest(target) != record['new_hash']
            or digest(original) != record['old_hash']):
        raise MediaError('Source changed or has links; replacement refused')
    metadata = probe(target)
    observed = signature(target)
    if state != _replacement_state(record):
        raise MediaError('Source changed or has links; replacement refused')
    db.commit_media_replacement(record['media_id'], str(source), str(target), observed, metadata)
    record['stage'] = 'committed'
    db.record_media_operation(operation, record)
    failpoint('committed')
    if state != _replacement_state(record):
        raise MediaError('Source changed or has links; replacement refused')
    original.unlink()
    fsync_directory(original.parent)


def _complete_replacement(db, operation, record, restored=None):
    """Only execute() owns scratch space. Legacy and caller-provided results stay untouched."""
    if record.get('working_identity'):
        target, result = Path(record['target']), Path(record['result'])
        folder = result.parent
        if (folder.parent != target.parent or result.name != target.name
                or not re.fullmatch(r'[0-9a-f]{32}', operation)
                or not folder.name.startswith(f'.dj-digger-{operation}-')):
            raise MediaError('Staging path changed; files preserved for inspection')
        _check_folder(target.parent, tuple(record['folder_identity']))
        if os.path.lexists(folder):
            identity = tuple(record['working_identity'])
            _check_folder(folder, identity)
            if any(folder.iterdir()):
                # Before 'prepared' we have no proof of ownership of any contents.
                expected = tuple(record.get('result_signature', ()))
                if (not restored or not expected
                        or expected[:2] != tuple(record['result_id']) or _single_file(result) != expected
                        or digest(result) != record['new_hash']):
                    raise MediaError('Staging path changed; files preserved for inspection')
                _check_folder(folder, identity)
                if (any(path != result for path in folder.iterdir())
                        or _replacement_state(record) != restored or _single_file(result) != expected):
                    raise MediaError('Staging path changed; files preserved for inspection')
                result.unlink()
            _check_folder(folder, identity)
            folder.rmdir()
            fsync_directory(target.parent)
    record['stage'] = 'done'
    db.record_media_operation(operation, record)


def _replace_one(db, media_id: str, item: Item, result: Path, *, protected=lambda: (), failpoint=lambda phase: None,
                 operation_id=None, working_identity=None):
    """Cancellation is intentionally excluded from this short commit section."""
    source, target = Path(item.source), Path(item.destination)
    if source.resolve() in {Path(path).resolve() for path in protected()}:
        raise MediaError('Stop playback and release its prepared next track before replacement')
    identity = _directory(source.parent)
    if item.parent_identity and identity != item.parent_identity:
        raise MediaError('Export directory changed; reconnect its original volume')
    staging = _directory(result.parent)
    if working_identity and staging != working_identity:
        raise MediaError('Staging path changed; files preserved for inspection')
    prepared = _single_file(result)
    reviewed = _single_file(source)
    if not prepared or not reviewed or signature(source) != item.signature or digest(source) != item.sha256:
        raise MediaError('Source changed or has links; replacement refused')
    if target != source and os.path.lexists(target):
        raise MediaError('Destination already exists')
    operation = operation_id or uuid.uuid4().hex
    original = source.with_name(f'.{source.name}.{operation}.original')
    record = dict(stage='prepared', source=str(source), target=str(target), result=str(result), original=str(original),
                  media_id=media_id, old_hash=item.sha256, new_hash=digest(result), folder_identity=identity,
                  original_id=reviewed[:2], result_id=prepared[:2], old_signature=item.signature)
    if working_identity:
        record.update(working_identity=working_identity, result_signature=prepared)
    db.record_media_operation(operation, record)
    failpoint('prepared')
    current, _, saved = _replacement_state(record)
    _check_folder(result.parent, staging)
    if current != reviewed or saved or _single_file(result) != prepared:
        raise MediaError('Source changed or has links; replacement refused')
    install_new(source, original)
    fsync_directory(source.parent)
    record['stage'] = 'original_saved'
    db.record_media_operation(operation, record)
    failpoint('original_saved')
    current, destination, saved = _replacement_state(record)
    _check_folder(result.parent, staging)
    if current or destination or not saved or _single_file(result) != prepared:
        raise MediaError('Destination appeared during commit; recovery is required')
    install_new(result, target)
    fsync_directory(target.parent)
    record['stage'] = 'installed'
    db.record_media_operation(operation, record)
    failpoint('installed')
    _finish_replacement(db, operation, record, failpoint)
    _complete_replacement(db, operation, record)
    failpoint('done')


def replace_one(db, media_id, item, result, *, protected=lambda: (), failpoint=lambda phase: None,
                operation_id=None, working_identity=None):
    from .local_audio import LEASE_LOCK, LEASES
    with LEASE_LOCK:
        return _replace_one(db, media_id, item, result, protected=lambda: (*protected(), *LEASES), failpoint=failpoint,
                            operation_id=operation_id, working_identity=working_identity)


def _restored_source(db, record, source):
    # A second crash may leave the original back in place with a new ctime.
    state = _replacement_state(record)
    current, _, saved = state
    if (not current or saved or current[:2] != tuple(record.get('original_id', current[:2]))
            or digest(source) != record['old_hash'] or state != _replacement_state(record)):
        raise MediaError('Source changed or has links; replacement refused')
    if 'original_id' not in record:
        return  # Legacy hash-only journals cannot prove identity for a signature update.
    media = db.media(record['media_id'])
    observed = signature(source)
    if not media or media['path'] != str(source) or state != _replacement_state(record):
        raise MediaError('Media identity changed before replacement commit')
    previous = media['signature']
    if previous != observed and (
            previous != record.get('old_signature', previous) or tuple(json.loads(previous))[:4] != current[:4]
            or not db.relocate_media(media['id'], str(source), str(source), previous, observed)):
        raise MediaError('Media identity changed before replacement commit')
    return state


def recover(db) -> list[str]:
    """Finish only states proved by hashes; preserve all ambiguous files."""
    messages = []
    for operation, record in db.media_operations(unfinished=True).items():
        if record.get('kind') == 'copy' or record['stage'] == 'done':
            continue
        source, target, original = (Path(record[key]) for key in ('source', 'target', 'original'))
        try:
            stage = record['stage']
            restored = None
            state = _replacement_state(record)
            current, destination, saved = state
            if saved and destination and stage in ('original_saved', 'installed', 'committed'):
                _finish_replacement(db, operation, record, lambda phase: None)
            elif (saved and not current and not destination and stage in ('prepared', 'original_saved')
                  and digest(original) == record['old_hash'] and state == _replacement_state(record)):
                install_new(original, source)
                fsync_directory(source.parent)
                restored = _restored_source(db, record, source)
            elif current and not saved and stage in ('preparing', 'prepared', 'original_saved'):
                restored = _restored_source(db, record, source)
            elif stage == 'committed' and not saved and destination and digest(target) == record['new_hash']:
                pass
            else:
                messages.append(f'{source}: ambiguous recovery; files preserved')
                continue
            _complete_replacement(db, operation, record, restored)
        except Exception as exc:
            messages.append(f'{source}: {exc}')
    return messages


def _open_copy_journal(plan, db, resume):
    folder = Path(plan.folder)
    if resume:
        previous = db.media_operations(unfinished=True).get(plan.id, {})
        if previous.get('kind') != 'copy' or resume_plan(previous) != plan:
            raise MediaError('No matching trusted journal for this export')
        identity = _directory(folder)
        if tuple(previous.get('folder_identity', identity)) != identity:
            raise MediaError('Export directory changed; reconnect its original volume')
        return db.copy_results(plan.id, migrate=True), identity
    if plan.destination_identity:
        _check_folder(Path(plan.destination_identity[0]), plan.destination_identity)
    _directory(folder.parent, create=True)
    folder.mkdir()
    identity = _directory(folder)
    fsync_directory(folder.parent)
    db.record_media_operation(plan.id, dict(kind='copy', stage='copy', plan=asdict(plan), folder_identity=identity))
    return {}, identity


def _check_folder(folder, identity):
    if _directory(folder) != identity:
        raise MediaError('Export directory changed; reconnect its original volume')


def _published_copy(plan, db, item, previous, cancel, identity):
    """Use the same publication checks for a new checkpoint and a restart."""
    target = Path(item.destination)
    folder = Path(plan.folder)
    _check_folder(folder, identity)
    parent = _directory(target.parent)
    prepared = previous['status'] == 'prepared'
    expected = tuple(previous.get('result_signature', ()))
    working = tuple(previous.get('working_identity', ()))
    staged = Path(previous['temporary']) if prepared and previous.get('temporary') else None
    actual = None
    if staged:
        if (staged.parent.parent != target.parent or staged.name != target.name
                or not staged.parent.name.startswith(f'.dj-digger-{plan.id}-')):
            raise MediaError('Staging path changed; files preserved for inspection')
        if os.path.lexists(staged.parent):
            actual = _directory(staged.parent)
            if working and actual != working:
                raise MediaError('Staging path changed; files preserved for inspection')
    if prepared and not os.path.lexists(target):
        current = _single_file(staged) if actual else None
        if not current:
            return None  # Older versions discarded temporary output on cancellation.
        if (expected and current != expected) or digest(staged, cancel) != previous['sha256']:
            raise MediaError('Staged file changed; preserved for inspection')
        check_cancelled(cancel)
        _check_folder(folder, identity)
        _check_folder(target.parent, parent)
        _check_folder(staged.parent, actual)
        if _single_file(staged) != current:
            raise MediaError('Staged file changed; preserved for inspection')
        install_new(staged, target)
        # Once installed, finish this item even if cancellation arrives.
        cancel = None
    elif staged and os.path.lexists(staged):
        raise MediaError('Destination appeared before installation; both files preserved')
    published = _single_file(target)
    if not published or (expected and published[:2] != expected[:2]):
        raise MediaError('Previously exported file is missing or no longer regular')
    observed = signature(target)
    if digest(target, cancel) != previous['sha256'] or _single_file(target) != published:
        raise MediaError('Previously exported file changed; preserved for inspection')
    _check_folder(folder, identity)
    _check_folder(target.parent, parent)
    result = {k: v for k, v in previous.items() if k not in ('working_identity', 'result_signature', 'temporary')}
    if prepared:
        if staged and working and os.path.lexists(staged.parent):
            _check_folder(staged.parent, working)
            if not any(staged.parent.iterdir()):
                staged.parent.rmdir()
        fsync_directory(target.parent)
        db.finish_copy_item(plan.id, result, str(target), observed)
    result.pop('parent_id', None)
    return dict(result, status='complete')


def _export_item(plan: ExportPlan, db, index, item: Item, report, completed, cancel, protected, progress, identity) -> bool:
    """Export one item into the report; False once cancelled."""
    temporary = None
    working_directory = None
    working_identity = None
    commit_started = False
    verified = None
    try:
        check_cancelled(cancel)
        if item.action == 'exception':
            raise MediaError(item.reason)
        target = Path(item.destination)
        if plan.mode == 'copy':
            # Create only descendants: unplugging a drive must never recreate its export root.
            folder = Path(plan.folder)
            _check_folder(folder, identity)
            parent = folder
            for part in target.parent.relative_to(folder).parts:
                if part == '..':
                    raise MediaError('Export directory changed; reconnect its original volume')
                parent = parent / part
                parent.mkdir(exist_ok=True)
                if not volumes.plain_directory(parent.lstat()):
                    raise MediaError('Export directory changed; reconnect its original volume')
        previous = completed.get(item.source, {})
        if previous.get('status') in ('complete', 'prepared'):
            result = _published_copy(plan, db, item, previous, cancel, identity)
            if result is not None:
                report['results'].append(result)
                return True
        if plan.mode == 'replace':
            identity = _directory(target.parent)
            if item.parent_identity and identity != item.parent_identity:
                raise MediaError('Export directory changed; reconnect its original volume')
            if not _single_file(Path(item.source)) or signature(Path(item.source)) != item.signature:
                raise MediaError('Source changed since review')
        if plan.mode == 'replace' and item.action == 'copy':
            if digest(Path(item.source), cancel) != item.sha256:
                raise MediaError('Source changed since review')
            pcm_summary(Path(item.source), cancel=cancel)
            report['results'].append({'source': item.source, 'status': 'unchanged'})
            return True
        operation_id = uuid.uuid4().hex
        owner = operation_id if plan.mode == 'replace' else plan.id
        working_directory = Path(tempfile.mkdtemp(prefix=f'.dj-digger-{owner}-', dir=target.parent))
        working_identity = _directory(working_directory)
        temporary = working_directory / target.name
        if plan.mode == 'replace':
            record = db.register_media(str(Path(item.source).resolve()), item.signature)
            preparing = dict(stage='preparing', source=item.source, target=item.destination,
                result=str(temporary), original=str(Path(item.source).with_name(f'.{Path(item.source).name}.{operation_id}.original')),
                media_id=record['id'], old_hash=item.sha256, new_hash='', folder_identity=identity, working_identity=working_identity)
            db.record_media_operation(operation_id, preparing)
        details = prepare(item, plan.profile, temporary, cancel=cancel)
        verified = details.pop('_verified', None) or _single_file(temporary)
        check_cancelled(cancel)
        if not verified or _single_file(temporary) != verified:
            raise MediaError('Staged file changed; preserved for inspection')
        if plan.mode == 'replace':
            _check_folder(working_directory, working_identity)
            commit_started = True
            replace_one(db, record['id'], item, temporary, protected=protected,
                        operation_id=operation_id, working_identity=working_identity)
        else:
            _check_folder(folder, identity)
            _check_folder(working_directory, working_identity)
            if os.path.lexists(target):
                raise MediaError('Destination already exists')
            parent = db.register_media(str(Path(item.source).resolve()), item.signature)
            checksum = item.sha256 if item.action == 'copy' else digest(temporary, cancel)
            if verified != _single_file(temporary):
                raise MediaError('Staged file changed; preserved for inspection')
            result = dict(source=item.source, status='prepared', sha256=checksum,
                          working_identity=working_identity, result_signature=verified,
                          parent_id=parent['id'], temporary=str(temporary), **details)
            db.record_copy_result(plan.id, result)
            completed[item.source] = result
            commit_started = True
            check_cancelled(cancel)
            published = _published_copy(plan, db, item, result, cancel, identity)
            if published is None:
                raise MediaError('Staged file changed; preserved for inspection')
            report['results'].append(published)
            return True
        report['results'].append({'source': item.source, 'status': 'complete', 'sha256': digest(target), **details})
    except Cancelled:
        report['status'] = 'cancelled'
        if working_identity and not commit_started:
            _check_folder(working_directory, working_identity)
            if verified and _single_file(temporary) == verified:
                checksum = item.sha256 if item.action == 'copy' else digest(temporary)
                _discard_unpublished(temporary, working_identity, verified, checksum,
                                   original=item if plan.mode == 'replace' else None)
            if plan.mode == 'replace' and not any(working_directory.iterdir()):
                _complete_replacement(db, operation_id, preparing)
        return False
    except Exception as exc:
        failure = {'source': item.source, 'status': 'failed', 'error': str(exc)}
        report['results'].append(failure)
        if plan.mode == 'copy' and completed.get(item.source, {}).get('status') not in ('prepared', 'complete'):
            db.record_copy_result(plan.id, failure)
    finally:
        # Checkpoints and foreign files can both survive cancellation.
        if working_identity and not commit_started and os.path.lexists(working_directory):
            _check_folder(working_directory, working_identity)
            if not any(working_directory.iterdir()):
                working_directory.rmdir()
        if report['status'] != 'cancelled':
            progress(index + 1, len(plan.items))
    return True


def execute(plan: ExportPlan, db, *, resume=False, cancel=None, protected=lambda: (), progress=None, report_progress=None):
    if plan.rules != RULE_VERSION:
        raise MediaError('Export rules changed; prepare a new plan')
    report = {'plan': asdict(plan), 'status': 'running', 'results': [], 'compatibility': plan.compatibility()}
    if report_progress:
        report_progress('writing', 0, len(plan.items), 'files')

    def advance(done, total):
        if report_progress:
            report_progress('writing', done, total, 'files')
        if progress:
            progress(done, total)

    completed, identity = _open_copy_journal(plan, db, resume) if plan.mode == 'copy' else ({}, None)
    for index, item in enumerate(plan.items):
        if not _export_item(plan, db, index, item, report, completed, cancel, protected, advance, identity):
            break
    if report['status'] != 'cancelled':
        report['status'] = 'partial' if any(item['status'] == 'failed' for item in report['results']) else 'complete'
    if report['status'] == 'cancelled' and resume:
        seen = {result['source'] for result in report['results']}
        report['results'].extend({k: v for k, v in record.items() if k not in ('parent_id', 'temporary')}
                                 for source, record in completed.items()
                                 if source not in seen and record['status'] == 'complete')
    completed_sources = {result['source'] for result in report['results']
                         if result['status'] in ('complete', 'unchanged')}
    report['missing'] = [item.source for item in plan.items if item.source not in completed_sources]
    report['summary'] = plan.summary(report['results'])
    if plan.mode == 'copy':
        _check_folder(Path(plan.folder), identity)
        report_path = Path(plan.folder) / 'dj-digger-report.json'
        if report_path.is_symlink() or report_path.is_junction():
            raise MediaError('Destination already exists')
        _save_report(report_path, report)
        if report['status'] == 'complete':
            db.finish_copy_report(plan.id)
    return report


def resume_plan(record):
    """Only call with records loaded from the application's own operation table."""
    raw = record['plan']
    items = tuple(Item(**dict(item, parent_identity=tuple(item.get('parent_identity', ())))) for item in raw['items'])
    return ExportPlan(raw['id'], items, Profile(**raw['profile']),
                      raw['mode'], raw['folder'], raw['rules'], tuple(raw.get('decks') or DEFAULT_DECKS),
                      tuple(raw.get('notes', ())), raw.get('requested_format', 'auto'), raw.get('skipped', 0),
                      tuple(raw.get('destination_identity', ())))
