"""Worker-side discovery. No account, price or cart operations."""

import threading
import time
from dataclasses import asdict, dataclass, replace

from ..automation_errors import AutomationError
from ..links import categorise
from ..store_match import Candidate, _search_identity, match_search, search_credit
from ..stores.search import PAGES, Blocked, artwork_url, product_url, read_page
from ..webext import page

NEGATIVE_TTL = 30 * 86400
INTERVAL = 3.0
_batch = threading.Lock()
_next = {}


@dataclass(frozen=True)
class Result:
    key: str
    store: str
    status: str
    candidates: tuple[Candidate, ...] = ()
    revision: float | None = None


def _validated(store, item):
    if (item.store != store or not item.title.strip() or item.duration < 0
            or max(map(len, (item.title, item.artist, item.version, item.isrc))) > 500):
        raise ValueError
    url = product_url(store, item.url)
    artwork = artwork_url(item.artwork)
    version = item.version or _search_identity(item.title, "")[1]
    if url == item.url and artwork == item.artwork and version == item.version:
        return item
    return replace(item, url=url, artwork=artwork, version=version)


def _occurrences(tracks):
    by_key = {}
    for track in tracks:
        if not track.youtube_api:
            by_key.setdefault(track.key, []).append(track)
    return by_key


def _match(tracks, candidates, preferred="extended"):
    # A decision applies to every row with this key, even rows without a queryable title.
    if not candidates:
        return "none", ()
    matches = [match_search(track, candidates, preferred) for track in tracks]
    if all(match == matches[0] for match in matches):
        return matches[0]
    return "choose", tuple(dict.fromkeys(item for _, choices in matches for item in choices))


def _snapshot(db, by_key):
    rows = db.store_decisions(list(by_key))
    saved = {}
    for pair, (status, data, updated) in rows.items():
        key, store = pair
        if status in ("none", "rejected") and time.time() >= updated + NEGATIVE_TTL:
            continue
        candidates = tuple(_validated(store, Candidate(**c)) for c in data)
        if status == "certain" and _match(by_key[key], candidates)[0] != "certain":
            continue
        saved[pair] = Result(key, store, status, candidates, updated)
    return rows, saved


def decisions(db, tracks):
    return _snapshot(db, _occurrences(tracks))[1]


def apply_decisions(tracks, decisions):
    """Memory only. Reapply after loading or changing a playlist."""
    for track in tracks:
        if not decisions:
            track.store_saved = False
            track.store_links = ()
            track.automatic_products = ()
            continue
        key = track.key
        track.store_saved = any((key, store) in decisions for store in PAGES)
        products = [result for store in PAGES if (result := decisions.get((key, store)))
                    and result.status in ("manual", "certain")]
        track.store_links = tuple((r.candidates[0].url, r.status) for r in products)
        track.automatic_products = tuple(r.candidates[0] for r in products if r.status == "certain")


def decide(db, key, store, candidate, *, expected=..., current=None):
    if not isinstance(key, str) or not key or key.startswith("youtube:api:") or store not in PAGES:
        raise ValueError
    items = [] if candidate is None else [asdict(_validated(store, candidate))]
    return db.save_store_decision(key, store, "manual" if items else "rejected", items, time.time(),
                                  expected=expected, current=current)


def forget(db, key, store, *, expected=..., current=None):
    return db.save_store_decision(key, store, None, [], time.time(), expected=expected, current=current)


def permitted(track, user_supplied):
    return bool(track.key and track.title.strip() and not track.youtube_api
                and (track.provider not in ("youtube", "youtube_music") or user_supplied))


def _targets(tracks, saved, manual, user_supplied):
    seen = set()
    for track in tracks:
        if track.key in seen or not permitted(track, user_supplied):
            continue
        seen.add(track.key)
        # Re-evaluate the provider metadata alone. A prior hit in one store
        # must not suppress resuming the second store on a no-link track.
        categories = {r.category for r in categorise(replace(track))}
        if not manual and track.provider in ("soundcloud", "youtube") and "no-link" not in categories:
            continue
        for store in PAGES:
            if manual or ((track.key, store) not in saved and store not in categories):
                yield track, store


def eligible(db, tracks, *, manual=False, user_supplied=False):
    tracks = list(tracks)
    return list(_targets(tracks, decisions(db, tracks), manual, user_supplied))


def _lookup(tab, store, track, occurrences, cancel, preferred, current):
    artist, title = search_credit(track)
    full = " ".join((artist, title, track.version)).strip()
    if not title or len(full) > 500:
        raise ValueError
    simpler = " ".join((title, track.version)).strip()
    for query in dict.fromkeys((full, simpler)):
        if cancel.wait(max(0, _next.get(store, 0) - time.monotonic())) or (current and not current()):
            raise ValueError
        try:
            items, complete = read_page(tab, store, query, cancel)
        finally:
            _next[store] = time.monotonic() + INTERVAL
        if items:
            break
    status, choices = _match(occurrences, [_validated(store, item) for item in items], preferred)
    if not complete and status == "none":
        status = "unverified"
    return Result(track.key, store, status, choices)


def search(db, tracks, cancel, *, manual=False, user_supplied=False, preferred="extended",
           progress=None, listener=None, completed=(), current=None):
    """Resume manually with completed (key, store) pairs. Automatic batches use saved decisions."""
    tracks = list(tracks)
    results = []
    tabs = {}
    blocked = set()
    while not _batch.acquire(timeout=0.1):
        if cancel.is_set():
            return []
    try:
        by_key = _occurrences(tracks)
        rows, saved = _snapshot(db, by_key)
        targets = [(t, s) for t, s in _targets(tracks, saved, manual, user_supplied)
                   if (t.key, s) not in completed]
        if not targets or cancel.is_set() or (current and not current()):
            return []
        with page.session(listener=listener, background=True) as session:
            for track, store in targets:
                if cancel.is_set() or (current and not current()):
                    break
                pair = track.key, store
                occurrences = by_key[track.key]
                try:
                    if store in blocked:
                        raise Blocked
                    if store not in tabs:
                        tabs[store] = session.new_page()
                    result = _lookup(tabs[store], store, track, occurrences, cancel, preferred, current)
                except Blocked:
                    blocked.add(store)
                    result = Result(*pair, "blocked")
                except (AutomationError, page.PageError, OSError, ValueError):
                    result = Result(*pair, "unverified")
                if cancel.is_set() or (current and not current()):
                    break
                revision = rows[pair][2] if pair in rows else None
                if (result.status in ("certain", "choose", "none")
                        and not (pair in saved and saved[pair].status == "manual")):
                    updated = time.time()
                    if not db.save_store_decision(*pair, result.status, [asdict(c) for c in result.candidates],
                                                  updated, expected=revision, current=current):
                        result = decisions(db, occurrences).get(pair, Result(*pair, "unverified"))
                        revision = result.revision
                    else:
                        revision = updated
                result = replace(result, revision=revision)
                results.append(result)
                if progress:
                    progress(result, len(results), len(targets))
    finally:
        _batch.release()
    return results
