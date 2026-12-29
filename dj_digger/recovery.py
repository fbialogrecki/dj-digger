"""Recover an existing file link from local evidence captured before inspection."""

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from . import copies, local_audio, media
from .models import check_cancelled


def _peaks(samples):
    if isinstance(samples, dict):
        samples = samples.get("peaks")
    if (isinstance(samples, list) and len(samples) == 1024
            and all(type(n) is int and 0 <= n <= 32768 for n in samples)):
        return samples
    return []


def _distinct(peaks):
    # Reject silence, loops and isolated spikes. Require unique peaks throughout the envelope.
    counts = Counter(peaks)
    return all(any(n and counts[n] == 1 for n in peaks[i:i + 256]) for i in range(0, 1024, 256))


def _analysis_hash(row, signature):
    if not row or row["signature"] != signature or row["analysis_signature"] != signature:
        return None
    try:
        result = json.loads(row["result_json"])
    except (TypeError, ValueError):
        return None
    if isinstance(result, dict) and result.get("signature") == signature:
        digest = result.get("sha256")
        if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
            return digest
    return None


def _exports(db, cancel):
    hashes = defaultdict(set)
    for row in db.completed_exports():
        check_cancelled(cancel)
        digest = row["digest"]
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            continue
        if row["action"] == "copy" and row["source_hash"] == digest:
            hashes[row["source"], row["source_signature"]].add(digest)
        elif row["action"] != "convert":
            continue
        # The hash of a transcode identifies its output only.
        if row["child_signature"] and row["parent_id"] == row["source_id"] and row["parent_id"]:
            hashes[row["target"], row["child_signature"]].add(digest)
    return hashes


class History:
    def __init__(self, db, rows, previous, cancel):
        self.db = db
        self.cancel = cancel
        self.rows = rows
        self.hashes = _exports(db, cancel)
        self.waves = {}
        for mark, data in db.local_waveforms(item.signature for item in previous):
            peaks = _peaks(data)
            if peaks and _distinct(peaks) and self.waves.setdefault(mark, peaks) != peaks:
                self.waves[mark] = None

    def unique(self, aliases):
        if len(aliases) > 1:
            # Offline source and export often have the same basename. Require one proof for all.
            hashes = [self.hashes.get((item.path, item.signature)) for item in aliases]
            if not hashes[0] or len(hashes[0]) != 1 or any(h != hashes[0] for h in hashes):
                return None
        return aliases[0]

    def _digest(self, item):
        cached = item.evidence.get("sha256") or item.evidence.get("export_sha256")
        if cached:
            return cached
        path = Path(item.path)
        digest = media.digest(path, self.cancel)
        if media.signature(path) != item.signature:
            return None
        if item.group and item.evidence:
            item.evidence["export_sha256"] = digest
            self.db.save_recording_copies([(item.path, item.signature, item.group, item.evidence)])
        return digest

    def _waveform(self, item):
        row = self.rows.get(item.path)
        if not row or row["signature"] != item.signature:
            row = self.db.media_many([item.path], by_path=True).get(item.path)
        if not row or row["signature"] != item.signature:
            return []
        key = "local:" + row["id"]
        cached = self.db.waveform(key, item.signature)
        if cached is not None:
            return _peaks(cached)
        path = Path(item.path)
        peaks = local_audio.waveform(path, self.cancel, metadata=json.loads(row["metadata_json"]))
        check_cancelled(self.cancel)
        if not peaks or media.signature(path) != item.signature:
            return []
        self.db.save_waveform(key, item.signature, peaks)
        return peaks

    def recover(self, index, old, credited):
        """A missing or contradictory proof must not fall through to a weaker name match."""
        identity = copies.file_identity(old.signature)
        hashes = self.hashes.get((old.path, old.signature))
        if hashes:
            if len(hashes) != 1:
                return []
            hits = []
            for item in index.by_size.get(json.loads(old.signature)[2], ()):
                check_cancelled(self.cancel)
                try:
                    if self._digest(item) in hashes:
                        hits.append(item)
                except (OSError, media.MediaError):
                    continue
            return hits
        if old.group:
            return index.groups.get(old.group, ())
        moved = index.by_identity.get(identity, ())
        if moved:
            return [item for item in moved if item.path != old.path or item.signature == old.signature]
        if not old.duration:
            return []
        peaks = self.waves.get(old.signature)
        hits = []
        for item in index.near(old.duration):
            check_cancelled(self.cancel)
            if item.path == old.path or item.duration != old.duration or not credited(item):
                continue
            if peaks:
                try:
                    if self._waveform(item) == peaks:
                        hits.append(item)
                except (OSError, media.MediaError, ValueError):
                    continue
            elif (identity and json.loads(item.signature)[2:4] == list(identity[2:])
                  and Path(old.path).name.casefold() == Path(item.path).name.casefold()):
                # Only veto a metadata-only copy. Retagged audio can still match by waveform.
                expected = _analysis_hash(self.rows.get(old.path), old.signature)
                try:
                    if not expected or self._digest(item) == expected:
                        hits.append(item)
                except (OSError, media.MediaError):
                    continue
        return hits
