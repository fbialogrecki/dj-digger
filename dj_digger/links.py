"""Turn tracks into categorised store links, and write them out.

On the API path a track already tells us where to buy it via ``purchase_url``,
so no page scraping is needed. That field is not trustworthy on its own though -
artists also hang interviews and press articles off it - so a link only earns a
store category by matching a known domain. Anything else falls back to
``others``.
"""

import csv
import io
import json
import logging
import os
import re
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from itertools import chain
from pathlib import Path
from urllib.parse import urlparse, urlsplit, urlunparse

from .http import is_fetchable, is_openable
from .models import REMOTE_PROVIDERS, LinkRecord, Track
from .private_json import atomic_csv, write_json_atomic
from .services.playlist_csv import MAX_BYTES, MAX_TRACKS, provider_identity, read_csv_text
from .store_urls import STORE_HOME, canonical_store_url

# What the table calls each gate site: one "gate" filter, but a row says whose gate it is.
GATE_NAMES = {
    "hypeddit.com": "Hypeddit",
    "hypd.it": "Hypeddit",
    "gaterush.me": "GateRush",
    "droploud.com": "Droploud",
    "wump.io": "Wump",
    "theartistunion.com": "Artist Union",
    "pumpyoursound.com": "PumpYourSound",
    "hitsdistrict.com": "HitsDistrict",
    "click.dj": "click.dj",
}

# Closed for good, so a link to one is no link: it is neither collected nor shown, and one saved earlier is
# passed over when a track is read. ToneDen's site says it "has been decommissioned" (seen 2026-12-04); fanlink
# and streamlink were its link pages and only forward to it now, or have no address left (seen 2026-12-25).
DEAD_HOSTS = ("toneden.io", "fanlink.to", "fanlink.tv", "streamlink.to")

# Domains grouped by where a link actually takes you. The membership here comes
# from surveying purchase_url across 53 playlists / 3497 tracks rather than from
# guesswork: smart links (lnk.to, ffm.to, orcd.co and labels' own .link
# domains) turned out to be the single biggest group that used to land in
# "others", followed by follow-to-download gates like wump.io.
STORE_DOMAINS = {
    "bandcamp": {"bandcamp.com"},
    "beatport": {"beatport.com", "btprt.dj"},
    "traxsource": {"traxsource.com"},
    "junodownload": {"junodownload.com", "juno.co.uk"},
    "apple": {"apple.com", "apple.co"},
    # Real shops that individually turn up too rarely to deserve their own
    # category - their badge shows the domain, so you still know which one.
    "shop": {
        "boomkat.com",
        "redeyerecords.co.uk",
        "volumo.com",
        "gumroad.com",
        "hardwax.com",
        "decks.de",
        "deejay.de",
        "clone.nl",
        "phonicarecords.com",
        "rushhour.nl",
        "bleep.com",
    },
    # Follow-or-like gates: the track is free, but you have to earn it. Hypeddit
    # is the big one, but from where you sit they are all the same chore, so they
    # share a category rather than splitting the count across near-synonyms.
    "gate": set(GATE_NAMES),
    "smartlink": {
        "distrokid.com",
        "lnk.to",
        "ffm.to",
        "smarturl.it",
        "orcd.co",
        "linktr.ee",
        "found.ee",
        "snd.click",
        "hyperfollow.com",
        "hyperurl.co",
        "push.fm",
        "songwhip.com",
        "li.sten.to",
        "gate.fm",
        "linksr.io",
        "lnk.fuga.com",
    },
    "streaming": {
        "open.spotify.com",
        "spotify.com",
        "spoti.fi",
        "youtube.com",
        "youtu.be",
        "deezer.com",
        "tidal.com",
        "music.amazon.com",
    },
}

# Labels buy their own smart-link domains on this TLD, which is what it exists for.
SMARTLINK_TLD = ".link"

# Ordered so that the best outcome comes first, which is also the order the desktop
# opens links in: a file SoundCloud will simply give you, then somewhere to buy,
# then a gate to earn it free, then a click-through, then stream-only, then no
# idea. Tracks with no recognised link get their own category so they cannot be
# mistaken for a SoundCloud download.
CATEGORY_NAMES = [
    "soundcloud",
    "no-link",
    "bandcamp",
    "beatport",
    "traxsource",
    "junodownload",
    "apple",
    "shop",
    "gate",
    "smartlink",
    "streaming",
    "others",
]

# Where you can actually buy the record. What a link hub is worth opening for.
SHOP_CATEGORIES = frozenset(
    {"bandcamp", "beatport", "traxsource", "junodownload", "apple", "shop"}
)

# Categories whose page might turn out to be a list of shops rather than a
# download - see ``hub_links``. An unrecognised purchase link counts too, which
# is the None case there rather than a name here.
HUB_CATEGORIES = frozenset({"gate", "smartlink"})

# Descriptions are promo boilerplate - full of Spotify, YouTube and the label's
# linktree on every single track. Only destinations you can actually buy or
# download from are worth harvesting out of them.
DESCRIPTION_CATEGORIES = SHOP_CATEGORIES | {"gate"}

CATEGORY_CHOICES = CATEGORY_NAMES + ["all"]
EXPORT_FORMATS = ["json", "csv", "none"]

# A description names shops and gates without "https://" too; there the host has to be one of theirs, with a page
# behind it. SoundCloud shortens some of these with "…", which leads nowhere.
_BARE_HOSTS = "|".join(sorted(re.escape(domain) for name in DESCRIPTION_CATEGORIES for domain in STORE_DOMAINS[name]))
URL_RE = re.compile(
    r"https?://[^\s<>\"'\)\]]+"
    rf"|(?<![\w@/.:-])(?:[a-z0-9-]+\.)*(?:{_BARE_HOSTS})/[^\s<>\"'\)\]…]+(?![^\s<>\"'\)\]])", re.IGNORECASE)
TRAILING_PUNCTUATION = ".,;:!?)]}>\"'"

NO_STORE_LINK = "No link found"
FREE_DOWNLOAD = "Free download on SoundCloud"

LOGGER = logging.getLogger(__name__)


# The only gate provider worth chasing out of a track description rather than
# just purchase_url; shared so the desktop, the digger and the gate router all
# recognise the same hosts (compare via host_of, which strips www.).
HYPEDDIT_HOSTS = frozenset({"hypeddit.com", "hypd.it"})


def redact_url(url: str) -> str:
    """A log-safe URL: host and path only - never credentials, query or fragment.

    Built from ``hostname`` rather than ``netloc`` so ``user:pass@`` can never
    reach a log line; the port is dropped with it.
    """

    try:
        parsed = urlparse(url or "")
    except ValueError:
        return "<invalid-url>"
    host = parsed.hostname or "<unknown-host>"
    return urlunparse((parsed.scheme, host, parsed.path, "", "", ""))


def host_of(url: str) -> str:
    # ``hostname`` is already lowercase, and carries neither port nor userinfo.
    return (urlparse(url).hostname or "").removeprefix("www.")


def is_hypeddit_url(url: str) -> bool:
    return is_openable(url) and host_of(url) in HYPEDDIT_HOSTS


def gate_name(url: str) -> str:
    host = host_of(url)
    return next((name for domain, name in GATE_NAMES.items() if host_matches(host, domain)), "gate")


# The gates the browser extension finishes, on their own hosts only (host_of strips one www.).
BROWSER_GATE_HOSTS = ("hypeddit.com", "hypd.it", "droploud.com", "gaterush.me")


def browser_gate_site(url: str) -> str | None:
    """Whose gate the browser extension finishes at this URL (Hypeddit, Droploud, GateRush), or None."""

    host = host_of(url)
    return GATE_NAMES[host] if is_openable(url) and host in BROWSER_GATE_HOSTS else None


def host_matches(host: str, domain: str) -> bool:
    """Match on domain boundaries, so evil-bandcamp.com.attacker.net does not."""

    return host == domain or host.endswith("." + domain)


def is_dead_link(url: str) -> bool:
    return is_openable(url) and any(host_matches(host_of(url), domain) for domain in DEAD_HOSTS)


def store_for_url(url: str) -> str | None:
    # The scheme is checked before the host, because the host is the only thing
    # the domain tables look at: ``file://bandcamp.com/etc/passwd`` matches
    # bandcamp perfectly well, and a category is what makes a link openable.
    if not is_openable(url):
        return None
    host = host_of(url)
    for category, domains in STORE_DOMAINS.items():
        if any(host_matches(host, domain) for domain in domains):
            return category
    if host.endswith(SMARTLINK_TLD):
        return "smartlink"
    return None


def urls_in_text(text: str) -> list[str]:
    found = (match.rstrip(TRAILING_PUNCTUATION) for match in URL_RE.findall(text or ""))
    return [url if url[:4].lower() == "http" else f"https://{url}" for url in found]


def description_store_urls(description: str) -> Iterable[tuple[str, str]]:
    """Identify shop links offline. Callers decide which URLs may be retained."""
    for url in urls_in_text(description):
        if len(url) > 2048 or not url.isprintable() or "\\" in url:
            continue
        try:
            parts = urlsplit(url)
            if (parts.hostname and parts.hostname.isascii() and parts.port is None
                    and is_fetchable(url) and (category := store_for_url(url)) in SHOP_CATEGORIES):
                yield category, url
        except ValueError:
            continue


PURCHASE_FIELD = "purchase"
DESCRIPTION_FIELD = "description"


def names_release(url: str, store: str) -> bool:
    """Whether a Bandcamp or Beatport link names a track or a release, not an artist's or label's page."""

    if host_of(url) == "btprt.dj":
        return True  # a short link says nothing about its page until it is opened
    page = canonical_store_url(url, store)
    return bool(page) and urlparse(page).path.startswith(("/track/", "/album/", "/release/"))


# How the other shops name a page that sells something, beside label, artist, playlist and search pages.
_RELEASE_PATH = {
    "traxsource": re.compile(r"/(?:title|track)/"),
    "junodownload": re.compile(r"/products/"),
    "apple": re.compile(r"/(?:album|song)/"),
    "shop": re.compile(r"/."),
}


def sells_release(url: str) -> bool:
    """Whether a shop link names one release or track, for shops whose links nobody typed by hand."""

    store = store_for_url(url)
    if store in STORE_HOME:
        return names_release(url, store)
    return store in _RELEASE_PATH and bool(_RELEASE_PATH[store].search(urlsplit(url).path))


def candidate_links(track: Track) -> list[tuple[str, str, str]]:
    """Every link worth inspecting for one track as (url, text, source).

    Ordered best source first, which is what lets ``categorise`` keep the album
    link from ``purchase_url`` over the label homepage from the description.
    """

    if not (track.store_links or track.purchase_url or track.extra_links or track.description):
        return []
    candidates: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    def add(url: str, text: str, source: str) -> None:
        url = (url or "").strip().rstrip(TRAILING_PUNCTUATION)
        if not url or url in seen or is_dead_link(url):
            return
        seen.add(url)
        candidates.append((url, text, source))

    for url, source in track.store_links:
        if source == "manual":
            add(url, "Buy", source)
    if track.purchase_url:
        add(track.purchase_url, track.purchase_title or "Buy", PURCHASE_FIELD)
    for url, text in track.extra_links:
        add(url, text, PURCHASE_FIELD)
    for url in urls_in_text(track.description):
        add(url, "Link in description", DESCRIPTION_FIELD)

    for url, source in track.store_links:
        if source == "certain":
            add(url, "Buy", source)
    if len(candidates) < 2:
        return candidates
    # A track or release, given by the artist or found, beats a link to a page of the same store.
    pages = {link: names_release(link[0], store) for link in candidates
             if (store := store_for_url(link[0])) in STORE_HOME}
    named = {store_for_url(link[0]) for link, release in pages.items() if release}
    return sorted(candidates, key=lambda link: not pages.get(link, True) and store_for_url(link[0]) in named)


def automatic_store_link(track: Track, url: str) -> bool:
    """An artist link can win even when discovery supplied the same URL."""
    return bool(track.store_links) and any(
        candidate == url and source == "certain" for candidate, _, source in candidate_links(track)
    )


def hub_links(track: Track) -> list[str]:
    """Purchase links worth opening to see whether they are a shop list.

    A gate, a smart link, or a host nobody recognises: any of the three can turn
    out to hand over no file at all and just point at Bandcamp and Beatport.
    Description links are left out except for known Hypeddit hosts. That keeps
    generic promo boilerplate cheap while ensuring a download wrapper is
    inspected regardless of which SoundCloud field carried it.
    """

    found: list[str] = []
    for url, _text, source in candidate_links(track):
        known_hypeddit = is_hypeddit_url(url)
        if source != PURCHASE_FIELD and not known_hypeddit:
            continue
        category = store_for_url(url)
        if known_hypeddit or category in HUB_CATEGORIES or (
            category is None and is_openable(url)
        ):
            found.append(url)
    # Openable is the wrong bar for a list that exists to be fetched: nobody
    # pressed a key for these, a dig reads them by itself, and the addresses came
    # out of a purchase_url a stranger set.
    return [url for url in found if is_fetchable(url)]


# Hosts whose links only forward somewhere. Unlike linktr.ee, a description uses them for one release.
SHORT_HOSTS = frozenset({"bit.ly", "tinyurl.com"})


def described_hubs(track: Track) -> list[str]:
    """Short and smart links in the description, worth opening only for a track that has no other way to a file or a shop."""

    if track.free_download or track.purchase_url or track.extra_links:
        return []
    urls = [url for url, _text, _source in candidate_links(track)]
    if any(store_for_url(url) in DESCRIPTION_CATEGORIES or is_file_link(url) for url in urls):
        return []
    return [url for url in urls if is_fetchable(url) and host_of(url) != "linktr.ee"
            and (host_of(url) in SHORT_HOSTS or store_for_url(url) == "smartlink")]


def is_file_link(url: str) -> bool:
    """A Dropbox link to one file; /sh/ and /scl/fo/ are folders."""

    return (is_openable(url) and host_of(url) in {"dropbox.com", "dl.dropboxusercontent.com"}
            and urlparse(url).path.startswith(("/s/", "/scl/fi/")))


def categorise(track: Track) -> list[LinkRecord]:
    """Categorise one track's links, never returning an empty list.

    At most one link per store: a track that lists an album on Bandcamp and also
    name-drops the label's Bandcamp page in its description only needs the first,
    and ``candidate_links`` already puts the best source first.
    """

    records: list[LinkRecord] = []
    claimed: set[str] = set()
    unmatched: list[tuple[str, str]] = []

    if track.free_download:
        # Nothing beats a file the artist is handing out directly, so this one
        # goes in even when the track also sells somewhere.
        records.append(
            LinkRecord(
                "soundcloud",
                track,
                track.download_url or track.permalink_url,
                FREE_DOWNLOAD,
            )
        )
        claimed.add("soundcloud")

    for url, text, source in candidate_links(track):
        category = store_for_url(url)
        if category:
            if source == DESCRIPTION_FIELD and category not in DESCRIPTION_CATEGORIES:
                continue
            if category in claimed:
                continue
            claimed.add(category)
            records.append(LinkRecord(category, track, url, text))
        elif is_file_link(url):
            if "others" not in claimed:
                claimed.add("others")
                records.append(LinkRecord("others", track, url, text))
        elif url == track.purchase_url and is_openable(url):
            # An explicit purchase field pointing somewhere we do not know. It
            # still has to be a web address: "others" is opened like any other
            # category, so an unrecognised destination is not a licence to hand
            # the OS a file:// path.
            unmatched.append((url, text))

    if records:
        return records

    if unmatched:
        return [LinkRecord("others", track, url, text) for url, text in unmatched]

    return [LinkRecord("no-link", track, track.permalink_url, NO_STORE_LINK)]


def categorise_all(tracks: Iterable[Track]) -> list[LinkRecord]:
    return list(chain.from_iterable(categorise(track) for track in tracks))


def _bucket(record: LinkRecord) -> str:
    return record.category if record.category in CATEGORY_NAMES else "others"


def build_summary(records: Sequence[LinkRecord]) -> dict[str, list[dict[str, object]]]:
    """Group records into the export shape, keyed by category."""

    summary: dict[str, list[dict[str, object]]] = {name: [] for name in CATEGORY_NAMES}
    for record in records:
        summary[_bucket(record)].append(record.as_dict())
    return summary


def count_by_category(records: Sequence[LinkRecord]) -> dict[str, int]:
    counts = Counter(map(_bucket, records))
    return {name: counts[name] for name in CATEGORY_NAMES}


def present_categories(records: Sequence[LinkRecord]) -> list[str]:
    """Categories this crate actually contains, in canonical order.

    With a dozen possible categories, showing or cycling through the empty ones
    is just noise.
    """

    counts = count_by_category(records)
    return [name for name in CATEGORY_NAMES if counts[name]]


_MAX_CSV_CELL = 4096
_CSV_FIELDS = ["category", "artist", "title", "track_url", "shop_link", "bpm", "key", "release_year",
               "label", "track_id", "provider", "provider_track_id", "link_text"]
_CSV_NUMBERS = {
    "track_id": (r"[1-9][0-9]{0,18}", int),
    "bpm": (r"[0-9]+(?:[.][0-9]+)?(?:[eE][+-]?[0-9]+)?", float),
    "release_year": (r"[0-9]{4}", int),
}


def _csv_cell(value):
    if isinstance(value, str) and len(value) > _MAX_CSV_CELL:
        raise ValueError("summary_csv_limit")
    # Quote every field in the writer, prefix formula candidates and escape literal
    # apostrophes too. Only the extended schema opts into this convention.
    if isinstance(value, str) and re.match(r"[\s\ufeff]*[=+@'\-＝＋＠－\t\r\n]", value):
        return "'" + value
    return value


def summary_csv_header(stream: io.StringIO) -> tuple[str, list[str]] | None:
    """Consume the first physical line and identify a supported summary schema."""
    header = stream.readline(1024)
    for delimiter in ",;\t":
        try:
            fields = next(csv.reader([header], delimiter=delimiter, strict=True))
        except csv.Error:
            continue
        if fields in (_CSV_FIELDS[:5], _CSV_FIELDS[:9], _CSV_FIELDS):
            return delimiter, fields
    return None


def _load_csv(path: Path) -> list[LinkRecord]:
    stream = io.StringIO(read_csv_text(path), newline="")
    schema = summary_csv_header(stream)
    if schema is None:
        raise ValueError("Invalid summary CSV header")
    delimiter, fields = schema
    records = []
    reader = csv.reader(stream, delimiter=delimiter, strict=True)
    try:
        for row in reader:
            if not row:
                continue
            if fields == _CSV_FIELDS:
                row = [cell.removeprefix("'") for cell in row]
            if len(records) >= MAX_TRACKS or any(len(cell) > _MAX_CSV_CELL for cell in row):
                raise ValueError
            item = dict(zip(fields, row, strict=True))
            for field, (pattern, number) in _CSV_NUMBERS.items():
                text = item.get(field)
                if text and not re.fullmatch(pattern, text):
                    raise ValueError
                item[field] = number(text) if text else None
            records.append(_record_from_item(item.pop("category"), item))
    except (csv.Error, ValueError):
        raise ValueError(f"Invalid summary CSV record ending on line {reader.line_num + 1}") from None
    return _without_dead_links(records)


def export_records(
    records: Sequence[LinkRecord],
    export_format: str,
    output_path: Path | None = None,
) -> Path | None:
    """Write categorised links to disk. Returns the path written, if any."""

    if export_format == "none":
        return None

    if any(record.track.youtube_api for record in records):
        raise ValueError("youtube_api")
    path = Path(output_path) if output_path else Path(f"soundcloud_links.{export_format}")
    if path.parent != Path(""):
        path.parent.mkdir(parents=True, exist_ok=True)

    if export_format == "csv":
        if len(records) > MAX_TRACKS:
            raise ValueError("summary_csv_limit")
        with atomic_csv(path) as handle:
            writer = csv.writer(handle, quoting=csv.QUOTE_ALL)
            characters = writer.writerow(_CSV_FIELDS)
            for record in records:
                item = record.as_dict()
                item.update(category=record.category, provider=record.track.provider, bpm=record.track.bpm_label)
                characters += writer.writerow(_csv_cell(item.get(field)) for field in _CSV_FIELDS)
                # Bound temporary writes before measuring the exact UTF-8 byte count.
                if characters > MAX_BYTES:
                    raise ValueError("summary_csv_limit")
            handle.flush()
            if os.fstat(handle.fileno()).st_size > MAX_BYTES:
                raise ValueError("summary_csv_limit")
        LOGGER.info("Saved %s links to %s", len(records), path)
        return path

    summary = build_summary(records)

    if export_format == "json":
        # Atomic, so a failed write never leaves half a summary where the last one was.
        write_json_atomic(path, summary, private=False, ensure_ascii=False)
        LOGGER.info("Saved %s links to %s", len(records), path)
        return path

    raise ValueError(f"Unknown export format: {export_format}")


def load_summary(path: Path) -> list[LinkRecord]:
    """Read a previously exported JSON or CSV summary back into records."""

    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Summary file not found: {path}")

    if path.suffix.lower() in {".yaml", ".yml"}:
        # Written by 0.5 and earlier. Saying so beats a parser error about a
        # colon on line one.
        raise ValueError(
            f"{path} is YAML, which this version no longer reads. Convert it to "
            "JSON, or re-dig the source."
        )
    if path.suffix.lower() == ".csv":
        return _load_csv(path)

    if not path.is_file():
        raise ValueError(f"Invalid JSON in {path}")
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"{path} should contain a mapping of category to links")

    records: list[LinkRecord] = []
    for category, items in data.items():
        if re.search(r"[\ud800-\udfff]", category):
            raise ValueError("Invalid summary text")
        if not isinstance(items, list):
            raise ValueError(f"Category '{category}' in {path} should contain a list")
        records.extend(_record_from_item(category, item) for item in items)
    return _without_dead_links(records)


def _without_dead_links(records: list[LinkRecord]) -> list[LinkRecord]:
    """An older summary's dead links: the track keeps its other links, or reads as one without any."""

    linked = {record.track.key for record in records if not is_dead_link(record.link_url)}
    kept = []
    for record in records:
        if is_dead_link(record.link_url):
            if record.track.key in linked:
                continue
            linked.add(record.track.key)
            record = categorise(record.track)[0]
        kept.append(record)
    return kept


def _summary_identity(item: dict, track_url: str) -> tuple[str, str]:
    provider = item.get("provider", "soundcloud")
    identifier = item.get("provider_track_id", "")
    track_id = item.get("track_id")
    host = host_of(track_url)
    # Legacy flat exports had no identity columns. Recover provider IDs only
    # from a validated track URL, never from a store link or artist metadata.
    remote = next((name for domain, name in (
        ("spotify.com", "spotify"), ("tidal.com", "tidal"), ("youtu.be", "youtube"),
        ("music.youtube.com", "youtube_music"), ("youtube.com", "youtube"),
    ) if host_matches(host, domain)), None)
    if remote and "provider" not in item and track_id is None and not identifier:
        provider = remote
        identifier, _ = provider_identity(provider, track_url)
    if provider == "soundcloud":
        if remote or identifier != "":
            raise ValueError("Invalid SoundCloud identity")
        if track_id is not None and (type(track_id) is not int or not 0 < track_id < 2**63):
            raise ValueError("Invalid SoundCloud identity")
    elif (not isinstance(provider, str) or provider not in REMOTE_PROVIDERS
          or provider_identity(provider, track_url)[0] != identifier):
        raise ValueError("Conflicting provider identity")
    return provider, identifier


def _record_from_item(category: str, item: object) -> LinkRecord:
    """One summary entry validated into a record; raises on anything off-shape."""

    if not isinstance(item, dict):
        raise ValueError(f"Items in category '{category}' should be mappings")
    if not category.strip() or any(
        value is not None and (
            not isinstance(value, str) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", value)
        )
        for value in (category, *(item.get(k) for k in ("artist", "title", "key", "label", "link_text", "shop_link")))
    ):
        raise ValueError("Invalid summary text")
    bpm = item.get("bpm")
    year = item.get("release_year")
    if bpm is not None:
        # Check before casting: a JSON integer can overflow even math.isfinite().
        if type(bpm) not in (int, float) or not 0 < bpm <= sys.float_info.max:
            raise ValueError("Invalid summary text")
        bpm = float(bpm)
    if year is not None and (type(year) is not int or not 1000 <= year <= 9999):
        raise ValueError("Invalid summary text")
    track_url = item.get("track_url")
    link_url = item.get("shop_link") or track_url
    for field, value in (("track_url", track_url), ("shop_link", link_url)):
        if (not isinstance(value, str) or re.search(r"[\s\\\x00-\x1f\x7f\ud800-\udfff]", value)
                or not is_openable(value)):
            raise ValueError(f"Invalid '{field}'")
        parsed = urlparse(value)
        try:
            port = parsed.port
        except ValueError:
            raise ValueError(f"Invalid '{field}'") from None
        if not parsed.hostname or parsed.username is not None or port == 0:
            raise ValueError(f"Invalid '{field}'")

    provider, identifier = _summary_identity(item, track_url)
    track = Track(
        title=item.get("title") or "Unknown title",
        permalink_url=track_url,
        id=item.get("track_id"),
        provider=provider,
        provider_track_id=identifier,
        artist=item.get("artist") or "",
        bpm=bpm,
        key_signature=str(item.get("key") or ""),
        release_year=year,
        label_name=str(item.get("label") or ""),
        # Carried on the track so a summary can round-trip into a crate
        # and still categorise the same way.
        extra_links=[] if link_url == track_url else [(link_url, item.get("link_text") or "")],
    )
    return LinkRecord(
        category=category if category in CATEGORY_NAMES else "others",
        track=track,
        link_url=link_url,
        link_text=item.get("link_text") or "",
    )

