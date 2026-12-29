"""Conservative playlist-to-local matches. No remote audio is read here."""

import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from . import copies, media, recordings
from .db import REFUSED_FILE
from .models import check_cancelled
from .recovery import History
from .scanner import LocalMatch, LocalScanner, normalize_string
from .store_match import _artists, _search_identity, clean_title, search_credit
from .store_urls import _direct_beatport_track_url, canonical_store_url

_PREVIEW = re.compile(r"[\s_(-]+(?:low quality |short )?preview\)?\s*$", re.I)
_BARE = re.compile(r"\s+(radio edit|remix|edit|rework|bootleg|mashup|flip|refix|vip)$", re.I)
_SMALL = str.maketrans("ᴀʙᴄᴅᴇғɢʜɪᴊᴋʟᴍɴᴏᴘʀꜱᴛᴜᴠᴡʏᴢ", "abcdefghijklmnoprstuvwyz")


def _clean(text):
    text = unicodedata.normalize("NFKC", text).translate(_SMALL).replace("_", " ")
    text = re.sub(r"\s*\|+\s*|\s+[-–—−]+\s+", " - ", text)
    text = re.sub(r"(?: -)+ (?=(?:original|extended|club|radio) (?:mix|edit|version)$)", " ", text, flags=re.I)
    text = re.sub(r"(?: -)+ ", " - ", text)
    return re.sub(r"\s+master$", "", clean_title(text), flags=re.I)


def _fold(text):
    return normalize_string(unicodedata.normalize("NFKC", text).casefold().replace("_", " "))


def _artists_of(text):
    return {_fold(name) for name in _artists(re.sub(r"\s*\([A-Z]{2}\)", "", text))} - {""}


def _same_artists(group, names, delta):
    if not group or not names:
        return False
    if group <= names or (names <= group and delta <= 100):
        return True
    # Allow one misspelled collaborator only when two others and the timing agree.
    if delta > 100 or len(group & names) < 2 or len(group - names) != 1 or len(names - group) != 1:
        return False
    a, = group - names
    b, = names - group
    return len(a) == len(b) >= 7 and sum(x != y for x, y in zip(a, b)) == 1


def _title(text, version=""):
    base, mix, conflict = _search_identity(_clean(text), version)
    if not mix and (suffix := _BARE.search(base)):
        base, mix = base[:suffix.start()], suffix[1]
    return _fold(base), _fold(mix), conflict


def _credit(track):
    text = _PREVIEW.sub("", track.title)
    text = re.sub(r"^\d+#\s*PREMIERE:\s*", "", text, flags=re.I)
    text = re.sub(r"\s*[—–-]\s*\[[\w-]*#\d+\]\s*(?:\(FREE DL\))?$", "", text, flags=re.I)
    text = _clean(text)
    artist, title = search_credit(replace(track, title=text))
    if track.provider == "soundcloud" and " - " in title:
        prefix, rest = title.split(" - ", 1)
        if title == text and (_BARE.search(rest) or " - " in rest):
            artist, title = prefix, rest
        if " - " in title and (_fold(artist) == _fold(track.artist) or title.startswith(artist + " - ")):
            prefix, rest = title.split(" - ", 1)
            if not _BARE.search(rest) or _fold(prefix) == _fold(artist):
                artist, title = prefix, rest
    title = re.sub(r"^\d{1,2}\s+-\s+", "", title)
    if " - " in title and title == text and not track.version and re.search(r"\bcut \d+$", title, re.I):
        artist, title = title.split(" - ", 1)
    return artist, title


def _product(url):
    if not url:
        return ""
    if page := _direct_beatport_track_url(url):
        return "beatport:" + page.rsplit("/", 1)[-1]
    page = canonical_store_url(url, "bandcamp")
    if page and re.fullmatch(r"/track/[^/]+/?", urlsplit(page).path):
        return page.partition("?")[0].rstrip("/")
    return ""


@dataclass
class Recording:
    path: str
    signature: str
    duration: int
    stem: str
    credits: list
    codes: set
    products: set
    raw: str
    group: str = ""
    evidence: dict = field(default_factory=dict)
    alternatives: dict = field(default_factory=dict)

    @classmethod
    def read(cls, path, signature, data):
        stem = Path(path).stem
        tags = data.get("tags", {})
        fp = data.get("chromaprint", {})
        codes = {recordings.isrc(tags.get("isrc") or tags.get("tsrc"))} - {""}
        products = {_product(tags.get(k, "")) for k in ("url", "website", "comment", "purl")} - {""}
        if match := re.match(r"^(\d{6,10})[_ -]", stem):
            products.add("beatport:" + match[1])
        credits, alternatives = [], {}
        for artist, name in [("", re.sub(r"^\d{1,10}[_ -]+", "", stem)),
                             (tags.get("artist", ""), tags.get("title", ""))]:
            if not name:
                continue
            text = _clean(name)
            parts = text.split(" - ")
            if len(parts) > 1:
                # A label, uploader or duplicated artist can precede the actual credit.
                # Keep "Title - Alex Remix" together when it is a separate qualifier.
                artist, text = parts[-2:]
                if len(parts) > 2 and _BARE.search(text):
                    alternatives[len(credits)] = (_artists_of(parts[-3]), _fold(artist), _fold(text))
            base, mix, _ = _title(text)
            credits.append((_artists_of(artist), base, mix))
        return cls(path, signature, round(data.get("duration", 0) * 1000), normalize_string(stem),
                   credits, codes, products, fp.get("raw", ""), alternatives=alternatives)

    def current(self):
        try:
            return media.signature(Path(self.path)) == self.signature
        except (OSError, media.MediaError):
            return False

    def interpreted(self, wanted, mix):
        for i, (names, base, version) in enumerate(self.credits):
            # A flattened credit has no reliable title/remixer boundary. Require the entire phrase.
            alt = self.alternatives.get(i)
            if alt and alt[1:] == (wanted, mix):
                names, base, version = alt
            elif (version and mix and base + version == wanted + mix
                    and (mix.endswith(version) or version.endswith(mix))):
                base, version = wanted, mix
            yield names, base, version


def _metadata(db, name, row, cancel, local):
    path = Path(name)
    current = media.signature(path)
    if local and not row and path.suffix.lower() in media.FORMATS and db.media_at_identity(current):
        # Let the library move existing IDs, analysis, file links and manual choices together.
        track = local.register(path, cancel=cancel)
        row = db.media(track.local_id)
    data = json.loads(row["metadata_json"]) if row and row["signature"] == current else {}
    if data and not row["available"]:
        db.register_media(name, current)
    inspected = "duration" in data
    if not inspected:
        data = media.probe(path, cancel)
        if data["signature"] != current:
            return None
        row = db.register_media(name, current)
    elif "chromaprint" in data:
        return Recording.read(name, current, data)
    try:
        data["chromaprint"] = recordings.fingerprint(path, cancel) if data["duration"] >= 20 else {}
    except (media.MediaError, OSError, ValueError):
        # Retry an unavailable tool on the next scan, without rewriting unchanged metadata.
        if inspected:
            return Recording.read(name, current, data) if current == media.signature(path) else None
    if current != media.signature(path):
        return None
    if not db.update_media_metadata(row["id"], current, data):
        return None
    return Recording.read(name, current, data)


class RecordingIndex:
    def __init__(self):
        self.by_time = defaultdict(list)
        self.by_stem = defaultdict(list)
        self.by_code = defaultdict(list)
        self.by_product = defaultdict(list)
        self.by_title = defaultdict(list)
        self.products = defaultdict(set)
        self.by_path = {}
        self.previous = {}
        self.groups = {}
        self.links = {}
        self.replaced = set()
        self.by_identity = defaultdict(list)
        self.by_size = defaultdict(list)
        self.aliases = {}
        self.history = None

    def add(self, item):
        self.by_path[item.path] = item
        self.by_size[json.loads(item.signature)[2]].append(item)
        if identity := copies.file_identity(item.signature):
            self.by_identity[identity].append(item)
        self.by_time[item.duration // 1000].append(item)
        self.by_stem[item.stem].append(item)
        for code in item.codes:
            self.by_code[code].append(item)
        for product in item.products:
            self.by_product[product].append(item)
        for _, name, _ in item.credits:
            self.by_title[name].append(item)

    def near(self, duration):
        for second in range(duration // 1000 - 1, duration // 1000 + 2):
            yield from self.by_time.get(second, ())

    def match(self, track):
        artist, title = _credit(track)
        wanted, mix, conflict = _title(title, track.version)
        if conflict:
            return None
        authors = [_artists_of(a) for a in (artist, track.release_artist or "") if a]
        codes = {recordings.isrc(track.isrc)} - {""}

        prior = self.previous.get(track.key)

        def compatible(item, *, verified=False):
            if codes and item.codes and not codes.intersection(item.codes):
                return False
            versions = set()
            for _, base, version in item.interpreted(wanted, mix):
                if version:
                    if wanted and base.startswith(wanted) and base != wanted:
                        return False
                    versions.add(version)
            # Missing provider details are not a conflict for a verified historical file.
            if verified and not mix:
                if prior:
                    versions.update(v for _, _, v in prior.credits if v)
                return len(versions) <= 1
            return not versions - {mix or "original"}

        def credited(item):
            return compatible(item) and any(
                base == wanted and (version or "original") == (mix or "original") and names in authors
                for names, base, version in item.interpreted(wanted, mix))

        if group := self.links.get(track.key):
            return _unique([item for item in self.groups.get(group, ()) if compatible(item, verified=True)])
        if not prior and (aliases := self.aliases.get(track.key)):
            prior = self.history.unique(aliases)
            if not prior or not all(credited(item) for item in aliases):
                return None
        if prior and self.history:
            if not compatible(prior, verified=True):
                return None
            hits = self.history.recover(self, prior, credited)
            return _unique([item for item in hits if compatible(item, verified=True)
                            and not (prior.codes and item.codes and prior.codes != item.codes)])

        if not wanted:
            return None
        products = self.products[track.key] | ({_product(url) for url in
                   [track.purchase_url, *(u for u, _ in track.extra_links)] if url} - {""})
        exact = set(LocalScanner._exact_stems(track))
        preview = bool(_PREVIEW.search(track.title))
        possible = {item.path: item for item in self.near(track.duration)}
        for stem in exact:
            possible.update((item.path, item) for item in self.by_stem.get(stem, ()))
        for code in codes:
            possible.update((item.path, item) for item in self.by_code.get(code, ()))
        for product in products:
            possible.update((item.path, item) for item in self.by_product.get(product, ()))
        if preview:
            possible.update((item.path, item) for item in self.by_title.get(wanted, ()))

        hits = []
        for item in possible.values():
            if not compatible(item):
                continue
            delta = abs(item.duration - track.duration)
            credits = list(item.interpreted(wanted, mix))
            versions = {v for _, _, v in credits if v}
            identified = codes.intersection(item.codes) or products.intersection(item.products)
            if identified and (not track.duration or delta <= 2000 or preview and item.duration > track.duration):
                hits.append(item)
                continue
            if mix and mix != "original" and mix not in versions:
                continue
            if item.stem in exact and (not track.duration or delta <= 250):
                hits.append(item)
                continue
            if not track.duration or not item.duration:
                continue
            if delta > 250 and not (preview and item.duration > track.duration and mix and mix in versions):
                continue
            for names, base, version in credits:
                # Label captions can be appended in brackets to an otherwise complete title.
                if base != wanted and not (delta <= 100 and not mix and len(base) >= 8
                                           and base == _fold(re.sub(r"\s*\[[^\]]+\]$", "", title))):
                    continue
                # A credited remixer can also appear among the file's artists.
                if (any(_same_artists(group, names, delta) for group in authors)
                        or (not names and version and any(name in version for group in authors for name in group
                                                          if len(name) >= 4) and delta <= 100)):
                    hits.append(item)
                    break
        return _unique(hits)


def _unique(hits):
    if not hits:
        return None
    first = hits[0]
    if any(not first.group or other.group != first.group for other in hits[1:]):
        return None
    for item in hits:
        if item.current():
            return LocalMatch(item.path, True)
    return None


def _basename(name):
    path = Path(name)
    return _fold(path.stem), path.suffix.casefold()


def _downloads(db, index, prior):
    matches = []
    for event in db.audio_downloads():
        key, path, signature = event["key"], event["path"], event["signature"]
        if key and prior.get(key) == path and key not in index.previous:
            index.previous[key] = Recording.read(path, signature, {})
            if event["recording_id"]:
                index.links.setdefault(key, event["recording_id"])
        if event["recording_id"]:
            continue
        current = index.by_path.get(path)
        if current and current.signature == signature:
            matches.append((path, signature, event["id"]))
        elif not current:
            moved = index.by_identity.get(copies.file_identity(signature), ())
            if len(moved) == 1 and not Path(path).exists():
                matches.append((moved[0].path, moved[0].signature, event["id"]))
    if matches:
        db.identify_downloads(matches)


def build_index(db, paths, tracks, observations, cancel, progress=None, *, local=None):
    from .services.store_search import decisions

    index = RecordingIndex()
    cached = db.recording_copies()
    index.links = db.recording_links()
    prior = {key: seen.path for key, seen in observations.items()
             if seen.path and not db.is_skipped(REFUSED_FILE, key)}
    rows = db.media_many(paths, by_path=True)
    missing = {_basename(name) for key, name in prior.items() if name not in rows and key not in index.links}
    aliases = defaultdict(list)
    if missing:
        for name in db.media_paths():
            check_cancelled(cancel)
            if name not in rows and (base := _basename(name)) in missing:
                aliases[base].append(name)
    names = {name for paths in aliases.values() for name in paths}
    old = db.media_many((names | set(prior.values()) | cached.keys()) - rows.keys(), by_path=True)
    old.update((name, rows[name]) for name in prior.values() if name in rows)
    for position, name in enumerate(paths, 1):
        check_cancelled(cancel)
        if progress:
            progress(position, len(paths))
        try:
            item = _metadata(db, name, rows.get(name), cancel, local)
        except (OSError, media.MediaError, ValueError, OverflowError, TypeError, KeyError):
            continue
        if item:
            index.add(item)
    historical = []
    for name, row in old.items():
        if name in cached and (name not in index.by_path or row["signature"] != index.by_path[name].signature):
            previous = Recording.read(name, row["signature"], json.loads(row["metadata_json"]))
            previous.group = cached[name]["recording_id"]
            previous.evidence = json.loads(cached[name]["evidence"])
            historical.append(previous)
    index.groups = copies.identify(db, index, cached, historical, cancel, progress)
    _downloads(db, index, prior)

    def previous_file(name):
        row = old[name]
        item = Recording.read(name, row["signature"], json.loads(row["metadata_json"]))
        if name in cached:
            item.group = cached[name]["recording_id"]
        return item

    for key, name in prior.items():
        check_cancelled(cancel)
        download = index.previous.get(key)
        if name in old and (not download or download.signature == old[name]["signature"]):
            index.previous[key] = previous_file(name)
        elif not download and (others := aliases.get(_basename(name))):
            index.aliases[key] = [previous_file(path) for path in others if path in old]
        if previous := index.previous.get(key):
            current = index.by_path.get(name)
            if current and (previous.signature != current.signature or index.links.get(key, current.group) != current.group):
                index.replaced.add(key)
            elif not current:
                try:
                    if media.signature(Path(name)) != previous.signature:
                        index.replaced.add(key)
                except (OSError, media.MediaError):
                    pass
    recover = [item for key, item in index.previous.items()
               if key not in index.links and (item.path not in index.by_path or key in index.replaced)]
    recover.extend(item for items in index.aliases.values() for item in items)
    if recover:
        index.history = History(db, old | rows, recover, cancel)
    for (key, _), result in decisions(db, tracks).items():
        if result.status in ("certain", "manual") and result.candidates:
            if product := _product(result.candidates[0].url):
                index.products[key].add(product)
    return index
