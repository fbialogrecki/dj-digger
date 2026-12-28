"""Conservative playlist-to-local matches. No remote audio is read here."""

import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from . import media, recordings
from .models import check_cancelled
from .scanner import LocalMatch, LocalScanner, normalize_string
from .store_match import _artists, _search_identity, search_credit
from .store_urls import _direct_beatport_track_url, canonical_store_url

_PREVIEW = re.compile(r"[\s_(-]+(?:low quality |short )?preview\)?\s*$", re.I)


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
    base, mix, conflict = _search_identity(text, version)
    return _fold(base), _fold(mix), conflict


def _credit(track):
    text = _PREVIEW.sub("", track.title)
    text = re.sub(r"^\d+#\s*PREMIERE:\s*", "", text, flags=re.I)
    text = re.sub(r"\s*[—–-]\s*\[[\w-]*#\d+\]\s*(?:\(FREE DL\))?$", "", text, flags=re.I)
    artist, title = search_credit(replace(track, title=text))
    title = re.sub(r"^\d{1,2}\s+-\s+", "", title)
    if " - " in title and title == text and not track.version and re.search(r"\bcut \d+$", title, re.I):
        artist, title = title.split(" - ", 1)
    return artist, title


def _product(url):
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

    @classmethod
    def read(cls, path, signature, data):
        stem = Path(path).stem
        tags = data.get("tags", {})
        fp = data.get("chromaprint", {})
        online = fp.get("recording") or {}
        codes = {recordings.isrc(tags.get("isrc") or tags.get("tsrc"))} - {""}
        if not codes:
            codes.update(online.get("isrcs", []))
        products = {_product(tags.get(k, "")) for k in ("url", "website", "comment", "purl")} - {""}
        if match := re.match(r"^(\d{6,10})[_ -]", stem):
            products.add("beatport:" + match[1])
        artists, sep, title = re.sub(r"^\d{1,10}[_ -]+", "", stem).partition(" - ")
        if sep and title.startswith(artists + " - "):
            title = title[len(artists) + 3:]
        credits = []
        for artist, name in [(artists if sep else "", title if sep else stem),
                             (tags.get("artist", ""), tags.get("title", "")),
                             (online.get("artist", ""), online.get("title", ""))]:
            if name:
                base, mix, _ = _title(name)
                credits.append((_artists_of(artist), base, mix))
        return cls(path, signature, round(data.get("duration", 0) * 1000), normalize_string(stem),
                   credits, codes, products, fp.get("raw", ""))


def _metadata(db, name, row, lookup, cancel, local):
    path = Path(name)
    current = media.signature(path)
    if local and not row and path.suffix.lower() in media.FORMATS and db.media_at_identity(current):
        # Let the library move existing IDs, analysis, file links and manual choices together.
        track = local.register(path, cancel=cancel)
        row = db.media(track.local_id)
    data = json.loads(row["metadata_json"]) if row and row["signature"] == current else {}
    if "duration" not in data:
        data = media.probe(path, cancel)
        if data["signature"] != current:
            return None
        row = db.register_media(name, current)
    elif "chromaprint" in data and not (lookup.key and data["chromaprint"].get("raw")
                                        and "query" not in data["chromaprint"]):
        return Recording.read(name, current, data)
    fp = data.get("chromaprint", {})
    if data["duration"] >= 20 and ("chromaprint" not in data or (lookup.key and not fp.get("query"))):
        try:
            fp = recordings.fingerprint(path, cancel, compressed=bool(lookup.key))
        except (media.MediaError, OSError, ValueError):
            # Missing optional tool or bad audio: metadata still works, retry on a later pass.
            pass
        else:
            data["chromaprint"] = fp
    elif data["duration"] < 20:
        data["chromaprint"] = {}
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

    def add(self, item):
        self.by_path[item.path] = item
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
        if conflict or not wanted:
            return None
        authors = [_artists_of(a) for a in (artist, track.release_artist or "") if a]
        codes = {recordings.isrc(track.isrc)} - {""}
        products = self.products[track.key] | ({_product(url) for url in
                   [track.purchase_url, *(u for u, _ in track.extra_links)] if url} - {""})
        exact = set(LocalScanner._exact_stems(track))
        preview = bool(_PREVIEW.search(track.title))
        prior = self.previous.get(track.key)
        possible = {item.path: item for item in self.near(track.duration)}
        for stem in exact:
            possible.update((item.path, item) for item in self.by_stem.get(stem, ()))
        for code in codes:
            possible.update((item.path, item) for item in self.by_code.get(code, ()))
        if prior:
            possible.update((item.path, item) for item in self.near(prior.duration))
        for product in products:
            possible.update((item.path, item) for item in self.by_product.get(product, ()))
        if preview:
            possible.update((item.path, item) for item in self.by_title.get(wanted, ()))

        hits = []
        for item in possible.values():
            if codes and item.codes and not codes.intersection(item.codes):
                continue
            delta = abs(item.duration - track.duration)
            # A different named mix is a veto, even for an identical length.
            versions = {v for _, _, v in item.credits if v}
            if versions - {mix} and not (not mix and versions == {"original"}):
                continue
            identified = codes.intersection(item.codes) or products.intersection(item.products)
            known = (prior and abs(prior.duration - item.duration) <= 250
                     and recordings.same_audio(prior.raw, item.raw))
            if known or (identified and (not track.duration or delta <= 2000 or preview and item.duration > track.duration)):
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
            for names, base, version in item.credits:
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
        if not hits:
            return None
        first = hits[0]
        if any(abs(other.duration - first.duration) > 250 or not recordings.same_audio(first.raw, other.raw)
               for other in hits[1:]):
            return None
        try:
            if media.signature(Path(first.path)) == first.signature:
                return LocalMatch(first.path, True)
        except (OSError, media.MediaError):
            pass
        return None


def build_index(db, paths, tracks, observations, cancel, progress=None, *, local=None):
    from .services.store_search import decisions

    index = RecordingIndex()
    lookup = recordings.Lookup()
    rows = db.media_many(paths, by_path=True)
    for position, name in enumerate(paths, 1):
        check_cancelled(cancel)
        if progress:
            progress(position, len(paths))
        try:
            item = _metadata(db, name, rows.get(name), lookup, cancel, local)
        except (OSError, media.MediaError, ValueError, OverflowError, TypeError, KeyError):
            continue
        if item:
            index.add(item)
    prior = {key: seen.path for key, seen in observations.items() if seen.path and seen.path not in index.by_path}
    old = db.media_many(prior.values(), by_path=True)
    for key, name in prior.items():
        if row := old.get(name):
            data = json.loads(row["metadata_json"])
            if data.get("chromaprint", {}).get("raw"):
                index.previous[key] = Recording.read(name, row["signature"], data)
    for (key, _), result in decisions(db, tracks).items():
        if result.status in ("certain", "manual") and result.candidates:
            if product := _product(result.candidates[0].url):
                index.products[key].add(product)
    return index


def enrich(db, index, cancel):
    """Run after local decisions. Only an explicit application key enables outgoing requests."""
    lookup = recordings.Lookup()
    if not lookup.key:
        return False
    changed = False
    for name, row in db.media_many(index.by_path, by_path=True).items():
        check_cancelled(cancel)
        item = index.by_path[name]
        data = json.loads(row["metadata_json"])
        fp = data.get("chromaprint", {})
        if item.codes or not fp.get("query") or "recording" in fp or item.signature != row["signature"]:
            continue
        result = lookup.lookup(fp["query"], item.duration / 1000, cancel)
        if result is None:
            break
        fp["recording"] = result
        if db.update_media_metadata(row["id"], item.signature, data) and result:
            changed = True
    return changed
