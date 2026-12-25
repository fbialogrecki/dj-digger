"""Deciding whether a store product is the track that was asked for.

Title variants, version tokens, artist compatibility: the rules that make a
remix not match its original and an alias still match its artist.
"""

import re
import unicodedata
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from functools import lru_cache
from urllib.parse import urlparse

from .cart_models import CartItem, ProductUnavailable, StoreProduct, UnsafeMatch
from .links import store_for_url
from .models import Track
from .store_urls import (
    _beatport_track_id,
    _direct_beatport_track_url,
    canonical_store_url,
    is_store_url,
)

VERSION_PHRASES = (
    "original mix",
    "original version",
    "extended mix",
    "extended version",
    "club mix",
    "club version",
    "radio mix",
    "radio version",
    "live mix",
    "live version",
    "instrumental",
    "bootleg",
    "remix",
    "vip",
    "edit",
    "dub",
    "cut",
    "flip",
    "rework",
    "refix",
    "mashup",
)
# No phrase contains or overlaps another, so one pass finds them all.
_VERSION = re.compile(rf"\b(?:{'|'.join(VERSION_PHRASES)})\b")


ARTIST_STOP_WORDS = {"and", "feat", "featuring", "ft", "the", "versus", "vs", "with"}


# Only an entire, standalone promotion is disposable. Additional words may
# name a version or guest, including in an artist or separate mix field.
_PROMO = r"(?:premiere|free\s+(?:dl|download)|official\s+(?:audio|video)|out\s+now)"
PROMO_TAG = re.compile(r"[\[(]" + _PROMO + r"[\s!.]*[\])]", re.I)
_PROMO_START = re.compile(r"[\[(]\s*" + _PROMO + r"\b", re.I)


# What a title carries besides the artist, the name and the version. A bracket or a segment goes only
# when all of it is noise, and never when it holds a word that can name a version or a guest.
_NOISE = re.compile(
    _PROMO + r"|(?:[\w.&'’]+\s+){0,3}(?:premi[eèé]re?s?|exclusive)|(?:limited\s+)?free(?:\s*(?:dl|download))?"
    r"|clip|preview|teaser|snippets?|unreleased|reupload|forthcoming|wav|mp3|\d{3}\s*kbps|.*\b(?:records|recordings|recs?)",
    re.I,
)
_QUALIFIER = re.compile(
    rf"\b(?:{'|'.join(VERSION_PHRASES)}|mix|version|live|session|acoustic|unplugged|remaster(?:ed)?|feat|featuring|ft)\b",
    re.I,
)
# TWR11, TFT038GT, UNSR-012, UKM 041 or 001, but not Part 2, Vol. 10 or a year.
_CATALOGUE = re.compile(
    r"(?!(?:part|pt|vol|mix|ver|version|take|mk|rev|demo|bpm|day|phase|act|chapter|episode|ep|disc|cd|lp|side|"
    r"track|set|test|no)[-_. ]*\d)(?!.*(?:19|20)\d\d$)"
    r"(?:[a-z][a-z0-9&_.-]*[a-z][-_.]?\d{2,4}(?:\.\d)?[a-z]{0,3}|[a-z]{2,}\s(?:0\d{1,3}|\d{3})|0\d{1,3})",
    re.I,
)
_NOISE_PREFIX = re.compile(r"\W*(\w.*?)[\])*]*(?:\s*[^\w\s.,&'’\x22()\[\]+*#!?$@–—-]+\s*|\s+([-–—])\s+)(?=\S)")
_NOISE_SUFFIX = re.compile(r"\s*(?:\||//|\s[-–—]\s)\s*([^|/]+?)\W*$")


@lru_cache(maxsize=16384)  # every saved match is judged again each time a playlist opens
def clean_title(title: str, *labels: str) -> str:
    """The one clean-up for searching, matching and the cart. The remix name always stays."""

    text = " ".join(unicodedata.normalize("NFKC", title or "").split())
    text = re.sub(r"\b(?:rmx|remiks)\b", "Remix", text, flags=re.I)
    text = re.sub(r'^([^"“]*[^"“\s)\]–—-])\s*["“]([^"”]+)["”](?=\s*(?:$|[\[(]))', r"\1 - \2 ", text)  # Artist "Title"
    names = {_normalise(label) for label in labels} - {""}

    def noise(part, catalogue=True):
        part = part.strip(" !.")
        return not _QUALIFIER.search(part) and bool(
            _NOISE.fullmatch(part) or _normalise(part) in names or catalogue and _CATALOGUE.fullmatch(part)
        )

    def bracket(match):
        inside = match[0][1:-1]
        return " " if all(map(noise, re.split(r"\s*[|,/]+\s*|\s+[-–—]\s+", inside.strip()))) else match[0]

    text = PROMO_PREFIX.sub("", re.sub(r"\[[^\[\]]*\]|\([^()]*\)|\*[^*]+\*", bracket, text)).strip()
    # Outside brackets a lone code or plain word is a name: "Artist - XR21", "Artist - Free". It is noise
    # only while the rest still reads "Artist - Title".
    while match := _NOISE_PREFIX.match(text):
        head, dash = match.groups()
        named = " - " in text[match.end():]
        position = named and (_CATALOGUE.fullmatch(head) or re.fullmatch(r"[A-D]\d", head))
        if not (position if dash else position or noise(head, False)):
            break
        text = text[match.end():]
    text = re.sub(r"(?:(?<=[)\]])|[\s|/*–—-]+)(?:free\s+(?:dl|download)|out\s+now)[^\w\])]*$", "", text, flags=re.I)
    while (match := _NOISE_SUFFIX.search(text)) and " - " in text[:match.start()] and noise(match[1]):
        text = text[:match.start()]
    return " ".join(text.split()).strip(" –—-") or (title or "").strip()


def _mixed_promo(*fields):
    return any(_PROMO_START.search(clean_title(field)) for field in fields if field)


def _artists(credit: str) -> frozenset[str]:
    """Everyone a credit names, whatever the order and the separator."""

    return frozenset(filter(None, (
        name.strip() for name in re.split(r",\s|\s(?:x|×|vs\.?|ft|and|with)\s", _credit(credit))
    )))


def _credit(value):
    """Keep punctuation in names, except equivalent separators in artist lists."""
    text = unicodedata.normalize("NFKC", value or "").casefold()
    text = PROMO_TAG.sub(" ", text)
    text = re.sub(r"\b(?:feat(?:uring)?|ft)\b\.?", "ft", text)
    return " ".join(re.sub(r"\s+&\s+|,\s+", ", ", text).split())


PROMO_PREFIX = re.compile(
    r"^\s*(?:premiere|free\s+(?:dl|download)|official\s+(?:audio|video))\s*[:\-]\s*",
    re.IGNORECASE,
)

MIX_SUFFIX = re.compile(
    r"^(.*?)\s*(?:\(\s*(original|extended)(?:\s+(?:mix|version))?\s*\)"
    r"|\[\s*(original|extended)(?:\s+(?:mix|version))?\s*\]"
    r"|\s+[-–—]\s+(original|extended)(?:\s+(?:mix|version))?"
    r"|\s+(original|extended)\s+(?:mix|version))$",
    re.IGNORECASE,
)


def _mix_title(title: str) -> tuple[str, str]:
    match = MIX_SUFFIX.fullmatch(title.strip())
    if match:
        return match[1].strip(), next(group.casefold() for group in match.groups()[1:] if group)
    return title, ""


def _normalise(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "").casefold()
    value = PROMO_TAG.sub(" ", value)
    value = re.sub(r"\b(?:feat(?:uring)?|ft)\.?\b", "ft", value)
    value = value.replace("–", "-").replace("—", "-")
    value = " ".join(re.sub(r"[^\w]+", " ", value, flags=re.UNICODE).split())
    return re.sub(r"\b(?:(re) (?=(?:work|fix)\b)|(mash) (?=up\b))", r"\1\2", value)  # Re-Work, Mash-Up


def _without_nonversion_context(title: str, *, guess: bool = False) -> str:
    """The title without square brackets that say nothing about the version.

    Two unknown words, as in [Kira Remode], can be a remixer's credit, so they go only to ``guess``
    what a person may pick. One word is a genre or a series, and a guest changes no version.
    """

    def keep(inside):
        words = _normalise(inside).split()
        guest = words[:1] == ["ft"]
        return bool(_mix_title(f"[{inside}]")[1] or _version_tokens(inside)
                    or not guest and (_QUALIFIER.search(inside) or len(words) > 1 and not guess))

    return re.sub(r"\[([^\]]+)\]", lambda match: match[0] if keep(match[1]) else " ", title or "")


def _title_variants(title: str, artist: str = "") -> set[str]:
    cleaned = clean_title(title, artist)
    variants = {_normalise(cleaned)}
    without_context = _without_nonversion_context(cleaned)
    variants.add(_normalise(without_context))
    for quoted in re.findall(r"[\"'‘’“”]([^\"'‘’“”]{4,})[\"'‘’“”]", cleaned):
        variants.add(_normalise(quoted))
    for segment in re.split(r"\s+//\s+", cleaned):
        normalised = _normalise(segment)
        if len(normalised) >= 4 and not re.fullmatch(r"[a-z]{1,8}\d{2,}", normalised):
            variants.add(normalised)
    if artist:
        for separator in (" - ", " – ", " — ", " | "):
            if separator not in cleaned:
                continue
            left, right = cleaned.split(separator, 1)
            if _artist_tokens(left) & _artist_tokens(artist):
                variants.add(_normalise(right))
    base, mix = _mix_title(cleaned)
    if mix:
        variants.add(f"{_normalise(base)} {mix} mix")
        left, separator, right = base.partition(" - ")
        if separator and _normalise(left) == _normalise(artist):
            variants.add(f"{_normalise(right)} {mix} mix")
    return {variant for variant in variants if variant}


def _version_tokens(title: str) -> frozenset[str]:
    _, mix = _mix_title(title)
    return frozenset(_VERSION.findall(_normalise(title)) + ([f"{mix} mix"] if mix else []))


def _without_version_context(title: str) -> str:
    return re.sub(
        r"[\[(]([^\])]+)[\])]",
        lambda match: " " if _version_tokens(match.group(1)) else match.group(0),
        title or "",
    )


def _base_title(title: str) -> str:
    return " ".join(_VERSION.sub(" ", _normalise(title)).split())


def _trailing_title(title: str) -> tuple[str, bool]:
    """A release title after a possible artist prefix, without fuzzy matching."""

    cleaned = _without_nonversion_context(clean_title(title)).strip()
    for separator in (" - ", " – ", " — ", " | "):
        if separator in cleaned:
            return _normalise(cleaned.rsplit(separator, 1)[1]), True
    return _normalise(cleaned), False


def _artist_tokens(artist: str) -> set[str]:
    return {
        token
        for token in _normalise(artist).split()
        if len(token) > 1 and token not in ARTIST_STOP_WORDS
    }


def _artists_compatible(source: str, candidate: str) -> bool:
    source_tokens = _artist_tokens(source)
    candidate_tokens = _artist_tokens(candidate)
    return bool(
        source_tokens
        and candidate_tokens
        and (source_tokens <= candidate_tokens or candidate_tokens <= source_tokens)
    )


def _product_title_variants(product: StoreProduct) -> set[str]:
    variants = _title_variants(product.title, product.artist)
    if product.store == "beatport" and _normalise(product.mix) in {
        "original", "original mix", "original version",
    }:
        base, _mix = _mix_title(product.title)
        variants.add(f"{_normalise(base)} original mix")
    return variants


def _release_choice(
    track: Track, products: list[StoreProduct], preferred: str, source_url: str, page_url: str
) -> StoreProduct | None:
    """Resolve an open choice only with two explicit, distinct release tracks."""

    if _mixed_promo(track.title, track.artist, track.version):
        raise UnsafeMatch("release does not prove the requested version and artist credit")
    hints = _title_variants(track.title, track.artist) | {_trailing_title(track.title)[0]}
    track = _credited(track)
    title = track.title
    if _explicit_version(title):
        return None
    target, artist = _normalise(title), _normalise(track.artist)
    linked_release = _same_track_url(source_url, page_url)
    host = urlparse(page_url).hostname
    families: dict[str, list[StoreProduct | None]] = {"original": [], "extended": []}
    bare = False
    explicit_original = False
    for product in products:
        base, kind = _mix_title(product.title)
        if product.mix:
            mix = _normalise(product.mix)
            kind = next(
                (name for name in ("original", "extended") if mix in {name, f"{name} mix", f"{name} version"}),
                "",
            )
            if not kind:
                continue
        left, sep, right = base.partition(" - ")
        if sep and _normalise(left) == _normalise(product.artist):
            base = right
        path = urlparse(product.url).path
        # A slug can expose ambiguity but cannot establish a mix.
        slug = path.split("/")[2] if path.startswith("/track/") else ""
        slug_base, slug_kind = _mix_title(slug.replace("-", " "))
        if not kind and not _version_tokens(product.title) and slug_kind and _normalise(slug_base) in hints:
            families[slug_kind].append(None)
            continue
        normalized_base = _normalise(base)
        if not normalized_base or (
            normalized_base not in hints and _trailing_title(base)[0] not in hints
        ):
            continue
        if not kind:
            bare = True
            continue
        explicit_original |= kind == "original"
        valid = (
            product.release_member
            and linked_release
            and product.product_id.isdigit()
            and artist
            and normalized_base == target
            and not title.endswith(("]", ")"))
            and _normalise(product.artist) == artist
            and _credit(product.artist) == _credit(track.artist)
            and not _mixed_promo(product.title, product.artist, product.mix)
            and is_store_url(product.url, product.store)
            and path.startswith("/track/")
            and urlparse(product.url).hostname == host
        )
        families[kind].append(product if valid else None)
    originals, extended = families["original"], families["extended"]
    if not originals and not extended:
        return None
    if not bare and len(originals) <= 1 and len(extended) <= 1:
        if len(originals + extended) == 1 and (lone := (originals + extended)[0]):
            return _check_credits(track, lone)
        if originals and extended:
            original, full = originals[0], extended[0]
            if original and full and original.product_id != full.product_id and not _same_track_url(original.url, full.url):
                return _check_credits(track, full if preferred == "extended" else original)
    if not extended and originals == [None] and not explicit_original:
        # A bare original-like slug does not prove there is a mix choice.
        return None
    raise UnsafeMatch("release does not prove a unique Original and Extended for this artist and title")


def _explicit_version(title: str) -> bool:
    return bool(_version_tokens(title) or re.search(r"\b(?:mix|version)\s*[\])]\s*$", title, re.I))


def _track_title(title: str, artist: str) -> str:
    parts = re.split(r"\s+[-–—|]\s+", title, maxsplit=1)
    return parts[1] if len(parts) == 2 and artist and _normalise(parts[0]) == _normalise(artist) else title


def _explicit_title(title: str, artist: str, mix: str = "") -> str:
    title = _track_title(clean_title(title, artist), artist)
    base, kind = _mix_title(title)
    if kind:
        return f"{_normalise(base)} {kind} mix"
    if _normalise(mix) in {"original", "original mix", "original version"}:
        return f"{_normalise(title)} original mix"
    return _normalise(title)


def _credited(track: Track) -> Track:
    """The track by the artist its title names; a SoundCloud uploader is often only the label."""

    artist, title = search_credit(track)
    return replace(track, artist=artist, title=title)


def _credited_product(product, artist: str):
    """The product by this artist, whom a label's own list names only inside the title."""

    parts = re.split(r"\s+[-–—|]\s+", clean_title(product.title, product.artist), maxsplit=1)
    if len(parts) == 2 and artist and _artists(parts[0]) == _artists(artist):
        return replace(product, artist=parts[0], title=parts[1])
    return product


def match_release_product(
    track: Track, products: list[StoreProduct], *, linked: bool = True
) -> StoreProduct:
    """An explicit version requires the full qualifier and the same artist credit.

    A release the artist linked vouches for its own tracks: there one shared name is enough,
    and the same length does when the upload does not say who the artist is. A store's search result
    (``linked=False``) vouches for nothing, so there a bare title needs the artist too, and two known
    lengths have to agree.
    """

    if not linked:
        products = [product for product in products
                    if not (track.duration and product.duration) or same_length(track, product)]
    requested = _credited(track)
    artists = _artists(requested.artist)
    explicit = _explicit_version(requested.title)
    if explicit or not linked:
        credits = [(product, _credited_product(product, requested.artist)) for product in products]
        by_artist = [pair for pair in credits if artists and _artists(pair[1].artist) == artists]
    if not explicit:
        chosen = match_product(track, products if linked else [product for product, _credited in by_artist])
        if track.version and linked and not chosen.release_member:
            raise UnsafeMatch("release does not prove the requested version and artist credit")
        return chosen
    title = _explicit_title(requested.title, requested.artist)
    def titled(pairs):
        return [
            (product, credited) for product, credited in pairs
            if (product.release_member or not linked)
            and _explicit_title(credited.title, credited.artist, credited.mix) == title
        ]

    matches = titled(by_artist)
    if linked and not matches:
        unnamed = requested.artist == track.artist.strip()
        matches = titled(
            pair for pair in credits
            if unnamed and same_length(track, pair[0]) or artists & _artists(pair[1].artist)
        )
    if len(matches) != 1:
        raise UnsafeMatch("release does not prove the requested version and artist credit")
    product, credited = matches[0]
    _check_credits(requested, credited)
    return product


def _check_credits(track, product):
    # The release matcher may ignore catalogue brackets and uploader aliases.
    # Neither may discard an explicit version or a mixed promotional credit.
    if (_mixed_promo(track.title, track.artist, track.version, product.title, product.artist, product.mix)
            or (_normalise(track.artist) == _normalise(product.artist)
                and _credit(track.artist) != _credit(product.artist))):
        raise UnsafeMatch("release does not prove the requested version and artist credit")
    _, requested, conflict = _search_identity(_track_title(track.title, track.artist), track.version)
    _, actual, inconsistent = _search_identity(_track_title(product.title, product.artist), product.mix)
    # A bare title may take the Original or the Extended, never a remix that only the mix field names.
    if (conflict or inconsistent or (requested and actual and requested != actual)
            or (not requested and actual not in ("", "original", "extended", "original mix", "extended mix"))):
        raise UnsafeMatch("version qualifier does not match")
    if track.version and (not requested or requested != actual or not track.artist
                          or _credit(track.artist) != _credit(product.artist)):
        raise UnsafeMatch("version qualifier does not match")
    return product


def _conflicting_products(left: StoreProduct, right: StoreProduct) -> bool:
    """Populated product fields must agree before either source can fill a gap."""

    # One source can name the artist only inside the title, so both titles lose the same prefix.
    titles = (
        _track_title(left.title, left.artist or right.artist),
        _track_title(right.title, right.artist or left.artist),
    )
    return (
        any(
            a and b and _normalise(a) != _normalise(b)
            for a, b in (titles, (left.artist, right.artist), (left.mix, right.mix), (left.currency, right.currency))
        )
        or (left.price is not None and right.price is not None and left.price != right.price)
    )


def _exact_by_title(track: Track, products: list[StoreProduct]) -> StoreProduct | None:
    """The one product a title variant matches outright; artists break a tie."""

    targets = _title_variants(track.title, track.artist)
    source = clean_title(track.title, track.artist)
    _, mix = _mix_title(source)
    if mix:
        targets = {title for title in targets if title.endswith(f" {mix} mix")}
    elif versions := _version_tokens(source):
        targets = {title for title in targets if versions <= _version_tokens(title)}
    exact = [
        product
        for product in products
        if targets & _product_title_variants(product)
    ]
    if not exact:
        return None
    if len(exact) == 1:
        return exact[0]
    same_artist = [
        product for product in exact if _normalise(product.artist) == _normalise(track.artist)
    ]
    if len(same_artist) == 1:
        return same_artist[0]
    source_artist = _artist_tokens(track.artist)
    by_artist = [
        product
        for product in exact
        if source_artist and _artists_compatible(track.artist, product.artist)
    ]
    if len(by_artist) == 1:
        return by_artist[0]
    raise UnsafeMatch("ambiguous exact product title")


def _exact_by_trailing_title(
    track: Track, products: list[StoreProduct]
) -> StoreProduct | None:
    """The one product with the same complete trailing title and version qualifier.

    Promo uploaders and labels often name the same recording with different
    artist aliases ("Phil:osophy - Remember" vs "Philth Tangent - Remember").
    The linked release still gives a safe exact fallback when one and only
    one product agrees on everything after the artist prefix.
    """

    target_tail, target_stripped = _trailing_title(track.title)
    if len(target_tail) < 4:
        return None
    target_versions = _version_tokens(track.title)
    trailing = []
    for product in products:
        tail, stripped = _trailing_title(product.title)
        if (
            tail == target_tail
            and (target_stripped or stripped)
            and _version_tokens(product.title) == target_versions
        ):
            trailing.append(product)
    if len(trailing) > 1:
        raise UnsafeMatch("ambiguous exact trailing product title")
    return trailing[0] if trailing else None


def match_product(track: Track, products: list[StoreProduct]) -> StoreProduct:
    """Return the one exact product, refusing fuzzy or version-incompatible matches."""

    chosen = _exact_by_title(track, products) or _exact_by_trailing_title(track, products)
    if chosen is not None:
        return _check_credits(track, chosen)

    target_tail, _stripped = _trailing_title(track.title)
    target_versions = _version_tokens(track.title)
    target_version_core = _trailing_title(_without_version_context(track.title))[0]
    target_bases = {
        _base_title(variant) for variant in _title_variants(track.title, track.artist)
    }
    for product in products:
        if _version_tokens(product.title) == target_versions:
            continue
        if (
            len(target_tail) >= 4
            and _trailing_title(_without_version_context(product.title))[0]
            == target_version_core
        ) or _base_title(product.title) in target_bases:
            raise UnsafeMatch("version qualifier does not match")
    raise ProductUnavailable("linked release has no exact track")


def _product_url(product: CartItem | StoreProduct) -> str:
    return product.product_url if isinstance(product, CartItem) else product.url


def _same_product(
    expected: CartItem | StoreProduct, product: CartItem | StoreProduct
) -> bool:
    """Keep the verified track URL and any previously known product ID."""

    return _same_track_target(_product_url(expected), _product_url(product), expected.store) and (
        not expected.product_id or expected.product_id == product.product_id
    )


def _same_track_url(expected: str, current: str) -> bool:
    left, right = urlparse(expected), urlparse(current)
    return (left.hostname, left.path, left.params) == (right.hostname, right.path, right.params)


def _same_track_target(expected: str, current: str, store: str) -> bool:
    if _same_track_url(expected, current):
        return True
    return (
        store == "beatport"
        and all(
            is_store_url(url, store)
            and urlparse(url).hostname == "www.beatport.com"
            and _direct_beatport_track_url(url)
            for url in (expected, current)
        )
        and _beatport_track_id(expected) == _beatport_track_id(current)
    )


def _remember_exact_beatport_links(
    record, outcome, protected=()
) -> bool:
    """Replace stored Beatport release links only when an exact track URL is known."""

    exact_urls = {
        result.track_key: exact
        for result in outcome.results
        if result.store == "beatport"
        and result.code == "playlist_ready"
        and (exact := _direct_beatport_track_url(result.url)) is not None
    }

    def is_beatport(url):
        return store_for_url(url or "") == "beatport"

    def canonical(url):
        return is_beatport(url) and canonical_store_url(url, "beatport") or url

    changed = False
    for track in record.tracks:
        if track.key in protected:
            continue
        purchase = canonical(track.purchase_url)
        extra = [(canonical(url), text) for url, text in track.extra_links]
        if exact := exact_urls.get(track.key):
            slot = next((i for i, (url, _text) in enumerate(extra) if is_beatport(url)), None)
            if is_beatport(purchase):
                purchase = exact
            elif slot is not None:
                extra[slot] = exact, extra[slot][1]
            else:
                extra.append((exact, "Buy on Beatport"))
        changed |= (purchase, extra) != (track.purchase_url, track.extra_links)
        track.purchase_url, track.extra_links = purchase, extra
    return changed


@dataclass(frozen=True)
class Candidate:
    store: str
    url: str
    title: str
    artist: str = ""
    version: str = ""
    duration: int = 0  # milliseconds, like Track
    isrc: str = ""
    artwork: str = ""
    seller: str = ""  # the name of the Bandcamp page that sells it, known once the page was read


def search_credit(track: Track) -> tuple[str, str]:
    """Prefer a title prefix over a SoundCloud uploader, but keep structured credits."""
    title = clean_title(track.title, track.artist, track.label_name)
    parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
    # A dash can belong to the title. Never discard an independent artist field.
    if (len(parts) == 2 and track.provider != "soundcloud" and track.artist.strip()
            and _credit(parts[0]) != _credit(track.artist)):
        return track.artist.strip(), title
    # "Title - Artist", "Title (Someone Remix) - Artist"
    if len(parts) == 2 and (_normalise(parts[1]) == _normalise(track.artist)
                            or parts[0].endswith((")", "]")) and _version_tokens(parts[0])
                            and not _version_tokens(parts[1])):
        return parts[1], parts[0]
    if len(parts) == 2 and re.search(r"[\[(][^\])]*$", parts[0]):
        return track.artist.strip(), title
    if len(parts) == 2 and not re.search(
        r"\b(mix|version|remix|edit|original|extended|dub|vip|bootleg|live|instrumental|cut)\b", parts[1], re.I
    ):
        return parts[0], parts[1]
    if len(parts) == 2 and (parts[1].endswith((")", "]")) or
                            _normalise(parts[0]) == _normalise(track.artist)):
        return parts[0], parts[1]
    return track.artist.strip(), title


def split_version(title: str) -> tuple[str, str]:
    """The title without its version, and the version with the entire remixer credit."""

    base, kind = _mix_title(title)
    if kind:
        return base, kind
    # The brackets first: in "Artist - Title (Kira Remix)" the dash belongs to the artist.
    for pattern in (r"(.+?)\s*(?:\(([^()]+)\)|\[([^\[\]]+)\])", r"(.+?)\s+[-–—]\s+(.+)"):
        if suffix := re.fullmatch(pattern, title):
            tail = next(value for value in suffix.groups()[1:] if value)
            if _version_tokens(tail) or re.search(r"\b(mix|version|live)\b", tail, re.I):
                return suffix[1], _credit(tail)
    return title, ""


def _search_identity(title, version):
    """Keep the entire remixer credit. A bare title never implies Original."""
    base, qualifier = split_version(clean_title(title))
    separate = re.sub(r"^(original|extended) (mix|version)$", r"\1", _credit(version))
    conflict = bool(qualifier and separate and qualifier != separate)
    if _normalise(separate) in ("", "unknown", "none", "n a", "na", "unspecified", "tbd", "null"):
        separate = ""
    return _normalise(base), qualifier or separate, conflict


def _isrc(value):
    return value.upper().replace("-", "").strip()


DURATION_SLACK = 5000
PLAIN_SLACK = 2500  # a title that names no version has only its length to tell a cut from the full track
_GENERIC_VERSION = {word for phrase in VERSION_PHRASES for word in phrase.split()} - {
    "remix", "bootleg", "flip", "rework", "refix", "mashup"}


def _names_a_remix(version: str) -> bool:
    return not set(_normalise(version).split()) <= _GENERIC_VERSION


def _guests(base: str) -> tuple[str, frozenset[str]]:
    title, _, guests = base.partition(" ft ")
    return title, frozenset({guests} if guests else ())


def same_length(track: Track, item: Candidate | StoreProduct, slack: int = DURATION_SLACK) -> bool:
    return bool(track.duration and item.duration and abs(track.duration - item.duration) <= slack)


def owner(value: str) -> str:
    """Neoacid Records, NEOACID and neoacidrecords.bandcamp.com are one label."""

    name = _normalise(value).replace(" ", "")
    return re.sub(r"(?:records?|recordings?|rec|musi[ck]|tracks|label|official|digital)+$", "", name) or name


def page_owners(item: Candidate) -> set[str]:
    """Whose Bandcamp page sells it, by its address and its name. The artist a product credits proves nothing: anyone
    can type one."""

    if item.store != "bandcamp":
        return set()
    address = (urlparse(item.url).hostname or "").split(".")[0].replace("-", " ")
    # A taken address often gets a number: ineed1, excape303.
    return {owner(address), owner(address.rstrip("0123456789")), owner(item.seller)} - {""}


def _sellers(track: Track, artist: str) -> set[str]:
    """Who may sell this track on a page of their own: its uploader, its label and everyone its credits name."""

    credits = (artist, track.release_artist or "")
    return {owner(name) for name in (track.artist, track.label_name, *credits, *(
        one for credit in credits for one in _artists(credit)))} - {""}


def _other_readings(track: Track):
    """Looser readings of a title. They can only suggest."""

    title = clean_title(track.title, track.artist, track.label_name)
    plain = " ".join(_without_nonversion_context(title, guess=True).split())
    if plain != title:
        yield replace(track, title=plain)
    parts = re.split(r"\s+[-–—]\s+", plain, maxsplit=1)
    if track.provider == "soundcloud" and len(parts) == 2:
        yield replace(track, title=plain, artist=parts[0])
        yield replace(track, title=parts[1])


def match_search(track: Track, candidates: list[Candidate], preferred="extended"):
    """Discovery needs stronger proof than resolving a release already linked by its artist.

    ``certain`` has the same title, version and length from a proven seller: the same artists on Beatport, on
    Bandcamp a page whose address or name is the artist's, the label's or the uploader's. The same ISRC and length do too. A
    product whose length is unknown is never certain. ``choose`` lists what a person could still pick.
    """
    status, choices = _match_reading(track, candidates, preferred)
    if status == "none" and candidates:
        for reading in _other_readings(track):
            if choices := _match_reading(reading, candidates, preferred)[1]:
                return "choose", choices
    return status, choices


def _match_reading(track, candidates, preferred):
    raw_artist, title = search_credit(track)
    artist = _normalise(raw_artist)
    source_version = track.version
    identity = _search_identity(title, source_version)
    version, conflict = identity[1:]
    base, guests = _guests(identity[0])
    artists = _artists(raw_artist) | guests
    # "Title (Uploader Remix)" does not say whose original it is, but names the one remixer.
    unnamed = track.provider == "soundcloud" and raw_artist == track.artist.strip()
    own_remix = unnamed and _names_a_remix(version) and version.startswith(_credit(raw_artist) + " ")
    # "Orbit" uploaded by a label. "Label - Orbit" names its artist, even when that is the uploader.
    only_title = unnamed and not re.search(r"\s[-–—]\s", clean_title(track.title, track.artist, track.label_name))
    promo = _mixed_promo(title, track.artist, source_version)
    code = _isrc(track.isrc)
    sellers = _sellers(track, raw_artist)
    released = _artists(track.release_artist or "") | guests
    choices = []
    favourite = False
    certain = []
    for item in candidates:
        credited = _credited_product(item, raw_artist)
        item_title = _track_title(credited.title, credited.artist)
        target, mix, inconsistent = (
            identity if item_title == title and item.version == source_version
            else _search_identity(item_title, item.version)
        )
        target, other_guests = _guests(target)
        other = artist if credited.artist == raw_artist else _normalise(credited.artist)
        others = _artists(credited.artist) | other_guests
        other_code = _isrc(item.isrc)
        same_code = code == other_code and bool(re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}\d{7}", code))
        # What else such a tag says is unknown, so only a person can tell these versions apart.
        unclear = promo or _mixed_promo(item.title, item.artist, item.version)
        if not unclear and version != mix and _normalise(version) != _normalise(mix) and (
            version and mix or _names_a_remix(version or mix)
        ):
            continue
        # A product matching only the apparent prefix is still worth reviewing.
        if track.provider != "soundcloud" and artists != others:
            short = _track_title(title, item.artist)
            if short != title and _search_identity(short, track.version)[0] == target:
                choices.append(item)
                continue
        same_remix = own_remix and version == mix and base == target
        same_title = base and base == target
        related = not artist or not other or bool(artists & others) or same_remix or (
            _artists_compatible(artist, other) or SequenceMatcher(None, artist, other).ratio() >= 0.8
        )
        if pages := page_owners(item):
            # A label's upload need not name the artist its page credits. One that names another artist is another track.
            proven = (related or only_title) and pages & sellers or same_remix and owner(credited.artist) in pages
        else:
            proven = artists and artists == others or released and released == others or same_remix
        if not same_code and not (proven and same_title) and (not related or base != target and (
            artist != other or SequenceMatcher(None, base, target).ratio() < 0.78
        )):
            continue
        choices.append(item)
        favourite |= bool(same_title and not version and mix == preferred)
        if unclear or conflict or inconsistent:
            continue
        named = version and version == mix
        # The same recording often has another ISRC in the store, so a different one says nothing.
        if same_code and same_length(track, item) or proven and same_title and (
                # A playlist file can leave the track's own length out; the product's is always needed.
                named and item.duration and (same_length(track, item) or not track.duration)
                # A title without a version means the original.
                or {version, mix} <= {"", "original"} and same_length(track, item, PLAIN_SLACK)):
            certain.append(item)
    # One seller can list a track twice, alone and on a release. Two sellers, or a title that does not say which
    # version it is where the store has the preferred one too, are for a person.
    shops = {item.store == "bandcamp" and urlparse(item.url).hostname for item in certain}
    if len(shops) == 1 and not (favourite and preferred != "original"):
        return "certain", (certain[0],)
    # Search rows cannot prove release membership for the cart's Original/Extended rule.
    choices.sort(key=lambda c: (_isrc(c.isrc) != code if code else False,
                                _artists(_credited_product(c, raw_artist).artist) != artists,
                                _search_identity(c.title, c.version)[1] != preferred,
                                not same_length(track, c)))
    return ("choose" if choices else "none"), tuple(choices)
