"""Worker-side discovery. No account, price or cart operations."""

import re
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from urllib.parse import urlsplit

from ..automation_errors import AutomationError
from ..links import categorise, names_release
from ..store_match import (
    Candidate,
    _normalise,
    _search_identity,
    match_search,
    same_length,
    search_credit,
    split_version,
)
from ..store_urls import canonical_store_url
from ..stores.search import PAGES, Blocked, artwork_url, product_url, read_page, read_products
from ..webext import page
from ..webext.link import ExtensionMissing

NEGATIVE_TTL = 30 * 86400
INTERVAL = 3.0
SUGGESTIONS = 3
# Automatic results saved before 2026-12-24 come from looser queries and matching, and are looked up again.
RULES_SINCE = 1798070400
# One track at a time per store: a small search takes its turns inside a long background one.
_turns = {store: threading.Lock() for store in PAGES}
_next = {}


@dataclass(frozen=True)
class Result:
    key: str
    store: str
    status: str  # certain, choose (likely, best first), none, unverified, blocked, manual, rejected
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
        return matches[0][0], matches[0][1][:SUGGESTIONS]
    return "choose", tuple(dict.fromkeys(item for _, choices in matches for item in choices))[:SUGGESTIONS]


def _snapshot(db, by_key):
    rows = db.store_decisions(list(by_key))
    saved = {}
    for pair, (status, data, updated) in rows.items():
        key, store = pair
        if status in ("none", "rejected") and time.time() >= updated + NEGATIVE_TTL:
            continue
        if status in ("none", "choose") and updated < RULES_SINCE:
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


def _targets(tracks, saved, manual, user_supplied, gates=False):
    seen = set()
    for track in tracks:
        if track.key in seen or not permitted(track, user_supplied):
            continue
        seen.add(track.key)
        # Re-evaluate the provider metadata alone. A prior hit in one store
        # must not suppress resuming the second store on a track without its own link.
        links = {r.category: r.link_url for r in categorise(replace(track))}
        named = {store for store in PAGES if store in links and names_release(links[store], store)}
        if not manual and track.provider in ("soundcloud", "youtube") and (
                named or not gates and not links.keys().isdisjoint(("soundcloud", "gate"))):
            continue
        for store in PAGES:
            if manual or ((track.key, store) not in saved and store not in named):
                yield track, store


def eligible(db, tracks, *, manual=False, user_supplied=False, gates=False):
    """Pairs still to look up. ``gates`` adds tracks that a gate or SoundCloud already offers for free."""
    tracks = list(tracks)
    return list(_targets(tracks, decisions(db, tracks), manual, user_supplied, gates))


def _owner(value):
    """Neoacid Records, NEOACID and neoacidrecords.bandcamp.com are one label."""
    name = _normalise(value).replace(" ", "")
    return re.sub(r"(?:records?|recordings?|rec|music|label|official|digital)$", "", name) or name


def _by_label(track, items):
    """A label's upload or page need not name the artist the store credits. Suggestions only."""
    artist, title = search_credit(track)
    labels = {_owner(track.artist), _owner(track.label_name)} - {""}
    unnamed = track.provider == "soundcloud" and artist == track.artist.strip()
    for item in items:
        owners = {_owner(item.artist)}
        if item.store == "bandcamp":
            owners.add(_owner(urlsplit(item.url).hostname.split(".")[0].replace("-", " ")))
        if (labels & owners or unnamed and same_length(track, item)) and match_search(
                replace(track, title=title, artist=item.artist), [item])[0] != "none":
            yield item


def _queries(track):
    """(query, exact): artist, title and version, then without the version, then the title at its label.

    What only the label query finds is for the user to confirm."""
    artist, title = search_credit(track)
    if not title or len(" ".join((artist, title, track.version))) > 500:
        raise ValueError
    if track.provider == "soundcloud" and artist == track.artist.strip() and " - " in title:
        artist = ""  # the title may name the artist itself
    base = split_version(title)[0]
    seen = set()
    for words, exact in (((artist, title, track.version), True), ((artist, base), True),
                         ((base, track.label_name or track.artist), False)):
        query = " ".join(" ".join(words).split())
        if (key := frozenset(_normalise(query).split())) not in seen:
            seen.add(key)
            yield query, exact


@contextmanager
def _turn(store, cancel):
    """This store for one track, its saved answer included, so that two searches never ask the same twice."""
    while not _turns[store].acquire(timeout=0.1):
        if cancel.is_set():
            raise ValueError
    try:
        yield
    finally:
        _turns[store].release()
        time.sleep(0.01)  # a lock is not fair: let a waiting search have it before this one's next track


def _lookup(tab, store, track, occurrences, cancel, preferred, current):
    def read(reader, *args):
        """One request at this store, three seconds after the previous one."""
        if cancel.wait(max(0, _next.get(store, 0) - time.monotonic())) or (current and not current()):
            raise ValueError
        try:
            return reader(tab, store, *args, cancel)
        except AutomationError as exc:
            if tab.context.lost:  # the browser went away: no other request can succeed
                raise ExtensionMissing(str(exc)) from exc
            raise
        finally:
            _next[store] = time.monotonic() + INTERVAL

    opened = {}

    def judge(items, exact=True):
        items = [_validated(store, item) for item in items]
        status, choices = _match(occurrences, items, preferred)
        if not exact and choices:
            return "choose", choices
        if status == "none":
            choices = tuple(_by_label(track, items))[:SUGGESTIONS]
            return ("choose" if choices else "none"), choices
        # Search rows can lack the length. The one product that needs nothing else states it on its page.
        guess, found = _match(occurrences, [replace(i, duration=i.duration or track.duration or 1) for i in items],
                              preferred)
        if status != "certain" and guess == "certain":
            row = next(item for item in items if item.url == found[0].url)
            try:
                if row.url not in opened:
                    opened[row.url] = ()
                    opened[row.url] = [_validated(store, item) for item in read(read_products, row.url)]
            except ExtensionMissing:
                raise
            except (AutomationError, page.PageError, OSError, ValueError):
                return status, choices
            if own := next((item for item in opened[row.url] if item.url == row.url), None):
                own = replace(own, artist=own.artist or row.artist, isrc=row.isrc, artwork=row.artwork)
                return _match(occurrences, [own if item is row else item for item in items], preferred)
        return status, choices

    link = {r.category: r.link_url for r in categorise(replace(track))}.get(store)
    if link and not names_release(link, store) and (url := canonical_store_url(link, store)):
        try:
            status, choices = judge(read(read_products, url))
        except ExtensionMissing:
            raise
        except (AutomationError, page.PageError, OSError, ValueError):
            pass  # the artist's page is only the first place to look
        else:
            if choices:
                return Result(track.key, store, status, choices)
    answered = False
    for query, exact in _queries(track):
        items, complete = read(read_page, query)
        answered |= complete
        status, choices = judge(items, exact)
        if choices:
            return Result(track.key, store, status, choices)
    return Result(track.key, store, "none" if answered else "unverified")


def search(db, tracks, cancel, *, manual=False, user_supplied=False, gates=False, preferred="extended",
           progress=None, listener=None, completed=(), current=None):
    """Resume manually with completed (key, store) pairs. Automatic batches use saved decisions.

    Every result is saved as it comes, so a stopped batch goes on where it ended. ``certain`` is
    good for the cart, ``choose`` holds up to three suggestions with the best first, ``none`` was
    not found. ``unverified`` and ``blocked`` say nothing about the track and are never saved.
    Raises ExtensionMissing as soon as the browser is gone.
    """
    tracks = list(tracks)
    results = []
    tabs = {}
    blocked = set()
    by_key = _occurrences(tracks)
    rows, saved = _snapshot(db, by_key)
    targets = [(t, s) for t, s in _targets(tracks, saved, manual, user_supplied, gates)
               if (t.key, s) not in completed]
    if not targets or cancel.is_set() or (current and not current()):
        return []
    with page.session(listener=listener, background=True) as session:
        for track, store in targets:
            if cancel.is_set() or (current and not current()):
                break
            pair = track.key, store
            occurrences = by_key[track.key]
            revision = rows[pair][2] if pair in rows else None
            try:
                if store in blocked:
                    raise Blocked
                with _turn(store, cancel):
                    # Another search, or the person, may have answered since this one began.
                    latest = db.store_decisions([track.key]).get(pair)
                    if latest and latest[2] != revision:
                        revision = latest[2]
                        result = decisions(db, occurrences).get(pair)
                    else:
                        result = None
                    if result is None:
                        if store not in tabs:
                            tabs[store] = session.new_page()
                        result = _lookup(tabs[store], store, track, occurrences, cancel, preferred, current)
                        if cancel.is_set() or (current and not current()):
                            break
                        if (result.status in ("certain", "choose", "none")
                                and not (pair in saved and saved[pair].status == "manual")):
                            updated = time.time()
                            if db.save_store_decision(*pair, result.status, [asdict(c) for c in result.candidates],
                                                      updated, expected=revision, current=current):
                                revision = updated
                            else:
                                result = decisions(db, occurrences).get(pair, Result(*pair, "unverified"))
                                revision = result.revision
            except Blocked:
                blocked.add(store)
                result = Result(*pair, "blocked")
            except ExtensionMissing:
                raise
            except (AutomationError, page.PageError, OSError, ValueError) as exc:
                if session.lost:
                    raise ExtensionMissing(str(exc)) from exc
                result = Result(*pair, "unverified")
            if cancel.is_set() or (current and not current()):
                break
            result = replace(result, revision=revision)
            results.append(result)
            if progress:
                progress(result, len(results), len(targets))
    return results
