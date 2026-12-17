"""Reviewable club export plans and recoverable per-file replacement commits."""

import array
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from . import wav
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


def portable(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', unicodedata.normalize('NFC', name)).rstrip(' .')
    return portable_stem(name, 180)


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


def _portable_parts(relative, directory_owners):
    """Preserve structure while assigning deterministic portable directory names."""
    parts = []
    for index, part in enumerate(relative.parts):
        candidate = portable(part)
        if index < len(relative.parts) - 1:
            key = '/'.join([*parts, candidate]).casefold()
            owner = '/'.join(relative.parts[:index + 1])
            if key in directory_owners and directory_owners[key] != owner:
                candidate += '-' + hashlib.sha256(owner.encode()).hexdigest()[:10]
                key = '/'.join([*parts, candidate]).casefold()
            directory_owners[key] = owner
        if index == len(relative.parts) - 1:
            candidate = portable(Path(part).stem) + Path(part).suffix.lower()
        parts.append(candidate)
    return parts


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
    root = Path(folder).absolute()
    while not os.path.ismount(root) and root.parent != root:
        root = root.parent
    try:
        if sys.platform.startswith('linux'):
            kind = mount_type(Path('/proc/self/mounts').read_text(encoding='utf-8', errors='replace'), root)
        elif sys.platform == 'darwin':
            kind = subprocess.run(['stat', '-f', '%T', str(root)], capture_output=True, text=True, timeout=5).stdout.strip()
        elif os.name == 'nt':
            import ctypes
            name = ctypes.create_unicode_buffer(64)
            ok = ctypes.windll.kernel32.GetVolumeInformationW(root.anchor, None, 0, None, None, None, name, 64)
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


def plan_export(paths, folder: Path, profile=None, *, decks=None, requested_format='auto', mode='copy', cancel=None, progress=None) -> ExportPlan:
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
    source_paths = tuple(dict.fromkeys(Path(path).expanduser().absolute().parent.resolve(strict=True) / Path(path).name for path in paths))
    if not source_paths:
        raise MediaError('No audio files selected')
    root = common_root(source_paths)
    destination_root = folder.absolute() / f'dj-digger-{operation[:12]}' if mode == 'copy' else (root or folder.absolute())
    items, used, directory_owners = [], set(), {}
    for path in source_paths:
        if progress:
            progress(len(items), len(source_paths))
        check_cancelled(cancel)
        before, sha = signature(path), digest(path, cancel)
        if signature(path) != before:
            raise MediaError('Source changed while planning')
        try:
            meta = probe(path, cancel)
        except MediaError as exc:
            items.append(Item(str(path), before, sha, str(destination_root / portable(path.name)), 'exception', 0, 0, '{}', str(exc)))
            continue
        action, reason, bits, rate, fmt = _transformation(path, meta, profile, mode, cancel, decks, requested_format != 'auto')
        relative = path.relative_to(root) if root is not None else Path(portable(path.anchor), *path.parts[1:])
        parts = _portable_parts(relative, directory_owners)
        target = destination_root.joinpath(*parts) if mode == 'copy' else path
        if action == 'convert':
            target = target.with_suffix('.' + fmt)
        normalized = unicodedata.normalize('NFC', str(target)).casefold()
        if normalized in used:
            if mode == 'replace':
                action, reason = 'exception', 'Destination conflicts with another selected file'
            else:
                target = target.with_name(f'{target.stem}-{hashlib.sha256(str(path).encode()).hexdigest()[:12]}{target.suffix}')
        used.add(unicodedata.normalize('NFC', str(target)).casefold())
        if mode == 'replace' and target != path and target.exists():
            action, reason = 'exception', 'Destination already exists'
        items.append(Item(str(path), before, sha, str(target), action, bits, rate, json.dumps(meta), reason, fmt if action == 'convert' else ''))
    if progress:
        progress(len(items), len(source_paths))
    notes = drive_notes(destination_root, [item.destination for item in items if item.action != 'exception'], decks)
    return ExportPlan(operation, tuple(items), profile, mode, str(destination_root), decks=decks, notes=notes, requested_format=requested_format)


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


def _prepare_copy(item, source, target, cancel):
    # Exclusive creation; never overwrite an unrelated destination.
    with source.open('rb') as original, target.open('xb') as output:
        hashed = hashlib.sha256()
        while block := original.read(1024 * 1024):
            check_cancelled(cancel)
            hashed.update(block)
            output.write(block)
        output.flush()
        os.fsync(output.fileno())
    if hashed.hexdigest() != item.sha256 or digest(target, cancel) != item.sha256:
        raise MediaError('Copy verification failed')
    pcm_summary(target, cancel=cancel)  # full decode, including copied files
    if signature(source) != item.signature:
        raise MediaError('Source changed during copy')
    return {'skipped_metadata': [], 'resampler': None}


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
    try:
        run([binary('ffmpeg'), '-v', 'error', '-xerror', '-nostdin', '-n', *input_args(source),
             '-map', '0:a:0', *cover_args, '-map_metadata', '-1', *tag_args, '-af', resampler, '-c:a', codec,
             *encoder_args, '-f', profile.format,
             *(['-rf64', 'never'] if profile.format == 'wav' else []), str(encoded)], cancel=cancel,
            timeout=max(300, metadata['duration'] * 5))
        skipped = wav.canonicalise(encoded, target) if profile.format == 'wav' else []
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
        with target.open('r+b') as stream:
            os.fsync(stream.fileno())
        os.chmod(target, stat.S_IMODE(source.stat().st_mode))
        if signature(source) != item.signature:
            raise MediaError('Source changed during conversion')
        omitted = [key for key in metadata.get('tags', {}) if key not in result.get('tags', {})]
        if cover and not cover_args:
            omitted.append('artwork')
        return {'skipped_metadata': sorted(set(skipped + omitted)), 'resampler': resampler}
    finally:
        if encoded != target:
            encoded.unlink(missing_ok=True)


def _save_report(path: Path, report):
    # Not private: the report sits in the user's export folder, beside the music.
    write_json_atomic(path, report, private=False, ensure_ascii=False, durable=True)


def _replace_one(db, media_id: str, item: Item, result: Path, *, protected=lambda: (), failpoint=lambda phase: None, operation_id=None):
    """Cancellation is intentionally excluded from this short commit section."""
    source, target = Path(item.source), Path(item.destination)
    if source.resolve() in {Path(path).resolve() for path in protected()}:
        raise MediaError('Stop playback and release its prepared next track before replacement')
    if source.is_symlink() or source.stat().st_nlink != 1 or signature(source) != item.signature or digest(source) != item.sha256:
        raise MediaError('Source changed or has links; replacement refused')
    if target != source and target.exists():
        raise MediaError('Destination already exists')
    operation = operation_id or uuid.uuid4().hex
    original = source.with_name(f'.{source.name}.{operation}.original')
    record = dict(stage='prepared', source=str(source), target=str(target), result=str(result), original=str(original),
                  media_id=media_id, old_hash=item.sha256, new_hash=digest(result))
    db.record_media_operation(operation, record)
    failpoint('prepared')
    install_new(source, original)
    fsync_directory(source.parent)
    record['stage'] = 'original_saved'
    db.record_media_operation(operation, record)
    failpoint('original_saved')
    # The app-wide instance lock excludes another exporter; recheck user-created targets.
    if target.exists():
        raise MediaError('Destination appeared during commit; recovery is required')
    install_new(result, target)
    fsync_directory(target.parent)
    record['stage'] = 'installed'
    db.record_media_operation(operation, record)
    failpoint('installed')
    db.commit_media_replacement(media_id, str(source), str(target), signature(target), probe(target))
    record['stage'] = 'committed'
    db.record_media_operation(operation, record)
    failpoint('committed')
    original.unlink()
    fsync_directory(original.parent)
    record['stage'] = 'done'
    db.record_media_operation(operation, record)
    failpoint('done')



def replace_one(db, media_id, item, result, *, protected=lambda: (), failpoint=lambda phase: None, operation_id=None):
    from .local_audio import LEASE_LOCK, LEASES
    with LEASE_LOCK:
        return _replace_one(db, media_id, item, result, protected=lambda: (*protected(), *LEASES), failpoint=failpoint, operation_id=operation_id)


def recover(db) -> list[str]:
    """Finish only states proved by hashes; preserve all ambiguous files."""
    messages = []
    for operation, record in db.media_operations(unfinished=True).items():
        if record.get('kind') == 'copy' or record['stage'] == 'done':
            continue
        source, target, original = (Path(record[key]) for key in ('source', 'target', 'original'))
        try:
            if target.is_file() and digest(target) == record['new_hash'] and original.is_file() and digest(original) == record['old_hash']:
                db.commit_media_replacement(record['media_id'], str(source), str(target), signature(target), probe(target))
                original.unlink()
                fsync_directory(original.parent)
                record['stage'] = 'done'
            elif original.is_file() and digest(original) == record['old_hash'] and not source.exists() and not target.exists():
                install_new(original, source)
                fsync_directory(source.parent)
                record['stage'] = 'done'
            elif source.is_file() and digest(source) == record['old_hash'] and not original.exists() and record['stage'] in ('preparing', 'prepared'):
                record['stage'] = 'done'
            elif record['stage'] == 'committed' and not original.exists() and target.is_file() and digest(target) == record['new_hash']:
                record['stage'] = 'done'
            else:
                messages.append(f'{source}: ambiguous recovery; files preserved')
                continue
            db.record_media_operation(operation, record)
        except Exception as exc:
            messages.append(f'{source}: {exc}')
    return messages


def _open_copy_journal(plan, db, resume):
    folder = Path(plan.folder)
    if resume:
        previous = db.media_operations(unfinished=True).get(plan.id, {})
        if previous.get('kind') != 'copy' or resume_plan(previous) != plan:
            raise MediaError('No matching trusted journal for this export')
        if folder.is_symlink() or not folder.is_dir():
            raise MediaError('Export folder is unavailable; reconnect its volume')
        return db.copy_results(plan.id, migrate=True)
    folder.mkdir(parents=True, exist_ok=False)
    fsync_directory(folder.parent)
    db.record_media_operation(plan.id, dict(kind='copy', stage='copy', plan=asdict(plan)))
    return {}


def _published_copy(plan, db, item, previous, cancel):
    """Reconcile an exclusive rename that may have happened before the database commit."""
    target = Path(item.destination)
    if previous['status'] == 'prepared':
        staged = Path(previous['temporary']) if previous.get('temporary') else None
        if staged and (staged.parent.parent != target.parent or staged.name != target.name
                       or not staged.parent.name.startswith(f'.dj-digger-{plan.id}-')
                       or staged.parent.is_symlink() or staged.is_symlink()):
            raise MediaError('Staging path changed; files preserved for inspection')
        if staged and staged.exists() and os.path.lexists(target):
            raise MediaError('Destination appeared before installation; both files preserved')
        if not os.path.lexists(target):
            if not staged or not staged.is_file():
                return None
            if digest(staged, cancel) != previous['sha256']:
                raise MediaError('Staged file changed; preserved for inspection')
            install_new(staged, target)
        if staged and staged.parent.exists() and not any(staged.parent.iterdir()):
            staged.parent.rmdir()
    if target.is_symlink() or not target.is_file():
        raise MediaError('Previously exported file is missing or no longer regular')
    observed = signature(target)
    if digest(target, cancel) != previous['sha256'] or signature(target) != observed:
        raise MediaError('Previously exported file changed; preserved for inspection')
    if previous['status'] == 'prepared':
        fsync_directory(target.parent)
        db.finish_copy_item(plan.id, previous, str(target), observed)
    return {key: value for key, value in dict(previous, status='complete').items() if key not in ('parent_id', 'temporary')}


def _export_item(plan: ExportPlan, db, index, item: Item, report, completed, cancel, protected, progress) -> bool:
    """Export one item into the report; False once cancelled."""
    temporary = None
    working_directory = None
    commit_started = False
    try:
        check_cancelled(cancel)
        if item.action == 'exception':
            raise MediaError(item.reason)
        target = Path(item.destination)
        if plan.mode == 'copy':
            # Create only descendants: unplugging a drive must never recreate its export root.
            folder = Path(plan.folder)
            if folder.is_symlink() or not folder.is_dir():
                raise MediaError('Export folder is unavailable; reconnect its volume')
            parent = folder
            for part in target.parent.relative_to(folder).parts:
                parent = parent / part
                if parent.is_symlink():
                    raise MediaError('Export directory changed; reconnect its original volume')
                parent.mkdir(exist_ok=True)
        previous = completed.get(item.source, {})
        if previous.get('status') in ('complete', 'prepared'):
            result = _published_copy(plan, db, item, previous, cancel)
            if result is not None:
                report['results'].append(result)
                return True
        if plan.mode == 'replace' and item.action == 'copy':
            if signature(Path(item.source)) != item.signature or digest(Path(item.source), cancel) != item.sha256:
                raise MediaError('Source changed since review')
            pcm_summary(Path(item.source), cancel=cancel)
            report['results'].append({'source': item.source, 'status': 'unchanged'})
            return True
        if plan.mode == 'replace':
            target.parent.mkdir(parents=True, exist_ok=True)
        working_directory = Path(tempfile.mkdtemp(prefix=f'.dj-digger-{plan.id}-', dir=target.parent))
        temporary = working_directory / target.name
        operation_id = uuid.uuid4().hex
        if plan.mode == 'replace':
            record = db.register_media(str(Path(item.source).resolve()), item.signature)
            db.record_media_operation(operation_id, dict(stage='preparing', source=item.source, target=item.destination,
                result=str(temporary), original=str(Path(item.source).with_name(f'.{Path(item.source).name}.{operation_id}.original')),
                media_id=record['id'], old_hash=item.sha256, new_hash=''))
        details = prepare(item, plan.profile, temporary, cancel=cancel)
        check_cancelled(cancel)
        if plan.mode == 'replace':
            commit_started = True
            replace_one(db, record['id'], item, temporary, protected=protected, operation_id=operation_id)
        else:
            if target.exists():
                raise MediaError('Destination already exists')
            parent = db.register_media(str(Path(item.source).resolve()), item.signature)
            checksum = item.sha256 if item.action == 'copy' else digest(temporary, cancel)
            result = dict(source=item.source, status='prepared', sha256=checksum,
                          parent_id=parent['id'], temporary=str(temporary), **details)
            db.record_copy_result(plan.id, result)
            completed[item.source] = result
            check_cancelled(cancel)
            install_new(temporary, target)
            fsync_directory(target.parent)
            db.finish_copy_item(plan.id, result, str(target), signature(target))
            report['results'].append(dict(source=item.source, status='complete', sha256=result['sha256'], **details))
            return True
        report['results'].append({'source': item.source, 'status': 'complete', 'sha256': digest(target), **details})
    except Cancelled:
        report['status'] = 'cancelled'
        return False
    except Exception as exc:
        failure = {'source': item.source, 'status': 'failed', 'error': str(exc)}
        report['results'].append(failure)
        if plan.mode == 'copy' and completed.get(item.source, {}).get('status') not in ('prepared', 'complete'):
            db.record_copy_result(plan.id, failure)
    finally:
        # A replacement journal may own this path after a failed commit.
        if working_directory and (not commit_started or not temporary.exists()):
            shutil.rmtree(working_directory)
        if report['status'] != 'cancelled':
            progress(index + 1, len(plan.items))
    return True


def execute(plan: ExportPlan, db, *, resume=False, cancel=None, protected=lambda: (), progress=lambda done, total: None):
    if plan.rules != RULE_VERSION:
        raise MediaError('Export rules changed; prepare a new plan')
    report = {'plan': asdict(plan), 'status': 'running', 'results': [], 'compatibility': plan.compatibility()}
    completed = _open_copy_journal(plan, db, resume) if plan.mode == 'copy' else {}
    for index, item in enumerate(plan.items):
        if not _export_item(plan, db, index, item, report, completed, cancel, protected, progress):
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
    if plan.mode == 'copy':
        _save_report(Path(plan.folder) / 'dj-digger-report.json', report)
        if report['status'] == 'complete':
            db.finish_copy_report(plan.id)
    return report


def resume_plan(record):
    """Only call with records loaded from the application's own operation table."""
    raw = record['plan']
    return ExportPlan(raw['id'], tuple(Item(**item) for item in raw['items']), Profile(**raw['profile']),
                      raw['mode'], raw['folder'], raw['rules'], tuple(raw.get('decks') or DEFAULT_DECKS),
                      tuple(raw.get('notes', ())), raw.get('requested_format', 'auto'))
