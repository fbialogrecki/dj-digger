"""Local recording identity. Only compare contents, never playlist links or status."""

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import batched
from pathlib import Path
from uuid import uuid4

from . import media, recordings
from .models import check_cancelled


def available_copies(db):
    groups = defaultdict(list)
    for path, row in db.recording_copies().items():
        groups[row["recording_id"]].append((path, row["signature"]))
    result = []
    for members in groups.values():
        if len(members) < 2:
            continue
        current = []
        for path, signature in members:
            try:
                if media.signature(Path(path)) == signature:
                    current.append(path)
            except (OSError, media.MediaError):
                continue
        if len(current) > 1:
            result.append(sorted(current))
    return sorted(result)


def file_identity(signature):
    # A rename may change ctime. Size and mtime must still agree.
    values = json.loads(signature)
    return tuple(values[:4]) if len(values) >= 4 and values[1] else None


def _evidence(item, cancel):
    path = Path(item.path)
    try:
        seconds = item.duration / 1000
        evidence = item.evidence
        if not evidence and item.raw and seconds >= 150:
            evidence = {name: recordings.fingerprint(path, cancel, start=round(start, 3), length=28).get("raw", "")
                        for name, start in (("middle", seconds / 2 - 14), ("end", seconds - 30))}
        if not evidence or not all(evidence.values()):
            evidence = {"sha256": media.digest(path, cancel)}
        if media.signature(path) == item.signature:
            return evidence
    except (OSError, ValueError, media.MediaError):
        return {}
    return None


def same_recording(left, right):
    if abs(left.duration - right.duration) > 250 or (left.codes and right.codes and left.codes != right.codes):
        return False
    # In a flattened remix name the remixer can be part of the parsed title.
    hashes = [item.evidence.get("sha256") for item in (left, right)]
    versions = [{base + v for _, base, v in item.credits if v and (v != "original" or any(hashes))}
                for item in (left, right)]
    if any(len(values) > 1 for values in versions):
        return False
    if any(hashes):
        return hashes[0] == hashes[1] and (not all(versions) or versions[0] == versions[1])
    if versions[0] != versions[1]:
        return False
    return (recordings.same_audio(left.raw, right.raw)
            and all(recordings.same_audio(left.evidence.get(k), right.evidence.get(k))
                    for k in ("middle", "end")))


def identify(db, index, cached, historical, cancel, progress):
    """Reuse unchanged copies first. Never join two existing groups via a third file."""
    pending = []
    members = defaultdict(list)
    offline = defaultdict(list)
    offline_members = defaultdict(list)
    for item in historical:
        offline[item.duration // 1000].append(item)
        offline_members[item.group].append(item)
    for item in index.by_path.values():
        row = cached.get(item.path)
        if row and row["signature"] == item.signature:
            item.group = row["recording_id"]
            item.evidence = json.loads(row["evidence"])
        if not item.evidence or not all(item.evidence.values()):
            pending.append(item)
        else:
            members[item.group].append(item)

    # Keep decoding bounded. Only the scan thread groups files and publishes batches.
    done = 0
    with ThreadPoolExecutor(max_workers=2) as workers:
        for batch in batched(pending, 16):
            check_cancelled(cancel)
            saved = []
            for item, evidence in zip(batch, workers.map(lambda f: _evidence(f, cancel), batch)):
                check_cancelled(cancel)
                done += 1
                if progress:
                    progress(done, len(pending))
                if evidence is None:
                    continue
                item.evidence = evidence
                groups = {other.group for other in index.near(item.duration)
                          if other is not item and other.group and same_recording(item, other)}
                second = item.duration // 1000
                groups.update(other.group for n in range(second - 1, second + 2)
                              for other in offline[n] if same_recording(item, other))
                if len(groups) == 1:
                    group = groups.pop()
                    if all(same_recording(item, other) for other in members[group] + offline_members[group]):
                        item.group = group
                if not item.group:
                    item.group = uuid4().hex
                members[item.group].append(item)
                saved.append((item.path, item.signature, item.group, item.evidence))
            db.save_recording_copies(saved)
    return members
