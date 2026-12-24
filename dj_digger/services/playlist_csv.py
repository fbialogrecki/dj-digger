"""Offline imports of provider playlists: written whole, or not at all. Run in an IO worker."""

import csv
import hashlib
import io
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from ..crate_models import CrateRecord
from ..models import REMOTE_PROVIDERS, Cancelled, Crate, Track, check_cancelled

MAX_BYTES = 8 * 1024 * 1024
MAX_TRACKS = 20_000
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Exportify's column names depend on its language. Ignore unrelated columns
# (including preview, artwork, added-by and album/artist URIs).
_COLUMNS = {
    "title": ("title", "track name", "name", "track title", "video title", "nom du titre",
              "nombre de la canción", "nome della traccia"),
    "artist": ("artist", "artists", "artist name", "artist names", "artist name(s)",
               "nom(s) de l'artiste", "nombre(s) del artista", "nome dell'artista", "künstlername(n)"),
    "channel": ("channel", "channel name", "channel title"),
    "album": ("album", "album name", "nom de l'album", "nombre del álbum", "nome dell'album"),
    "version": ("version", "track version"),
    "ms": ("duration ms", "duration (ms)", "track duration (ms)", "track duration ms",
           "durée du titre (ms)", "duración de la canción (ms)", "durata della traccia (ms)", "track dauer (ms)"),
    "duration": ("duration", "duration (s)", "duration seconds"),
    "isrc": ("isrc",),
    "id": ("id", "track id", "video id", "spotify id", "tidal id", "youtube id"),
    "uri": ("uri", "track uri", "spotify uri", "uri du titre", "uri de la canción", "uri della traccia"),
    "url": ("url", "track url", "video url", "source url", "spotify url", "tidal url", "youtube url"),
}
_FIELDS = {name: key for key, names in _COLUMNS.items() for name in names}


class PlaylistCsvError(ValueError):
    def __init__(self, code: str, line: int = 0):
        self.code = code
        self.line = line
        super().__init__(code, line)


def provider_identity(provider, value):
    if provider == "spotify":
        pattern = r"[A-Za-z0-9]{22}"
        canonical = "https://open.spotify.com/track/"
    elif provider == "tidal":
        pattern = r"[1-9][0-9]{0,18}"
        canonical = "https://tidal.com/browse/track/"
    else:
        pattern = r"[A-Za-z0-9_-]{11}"
        host = "music" if provider == "youtube_music" else "www"
        canonical = f"https://{host}.youtube.com/watch?v="

    identifier = value
    if provider == "spotify" and value.startswith("spotify:track:"):
        identifier = value.removeprefix("spotify:track:")
    elif value.startswith("https://") and not re.search(r"[\s\\\x00-\x1f\x7f]", value):
        url = urlsplit(value)
        host = url.netloc.lower()
        path = url.path
        if provider == "spotify" and host == "open.spotify.com":
            match = re.fullmatch(r"/(?:intl-[a-z]{2}/)?track/([^/]+)/?", path)
        elif provider == "tidal" and host in {"tidal.com", "www.tidal.com", "listen.tidal.com"}:
            match = re.fullmatch(r"/(?:browse/)?track/([^/]+)/?", path)
        elif provider in {"youtube", "youtube_music"} and host == "youtu.be":
            match = re.fullmatch(r"/([^/]+)/?", path)
        elif (provider in {"youtube", "youtube_music"} and path == "/watch"
              and host in {"youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com"}):
            identifier, = parse_qs(url.query, keep_blank_values=True, max_num_fields=32).get("v", [])
            match = None
        else:
            raise ValueError
        if match:
            identifier = match[1]
    if not re.fullmatch(pattern, identifier):
        raise ValueError
    return identifier, canonical + identifier


def _duration(row, line):
    value = row.get("ms") or row.get("duration")
    if not value:
        return 0
    if row.get("ms") and row.get("duration"):
        raise PlaylistCsvError("duration", line)
    if re.fullmatch("[0-9]{1,10}", value):
        ms = int(value) * (1 if row.get("ms") else 1000)
    elif not row.get("ms") and re.fullmatch(r"[0-9]{1,5}(?::[0-5][0-9]){1,2}", value):
        ms = 0
        for part in value.split(":"):
            ms = ms * 60 + int(part) * 1000
    else:
        raise PlaylistCsvError("duration", line)
    if ms > 2**31 - 1:
        raise PlaylistCsvError("duration", line)
    return ms


# Only persist product pages, never account, redirect or media URLs on shop hosts.
_PRODUCT_PAGES = {
    "bandcamp": r"(?:[a-z0-9-]+\.)?bandcamp\.com/(?:track|album)/[\w-]+",
    "beatport": r"(?:www\.)?beatport\.com/(?:track|release)/[\w-]+/[0-9]+",
    "traxsource": r"(?:www\.)?traxsource\.com/(?:track|title)/[\w-]+(?:/[\w-]+)?",
    "junodownload": r"(?:www\.)?junodownload\.com/products/[\w-]+(?:/[\w-]+)?",
    "apple": r"music\.apple\.com/(?:[a-z]{2}/)?(?:album|song)/[\w-]+(?:/[0-9]+)?",
    "shop": r"(?:www\.)?[a-z0-9-]+\.[a-z.]+/products/[\w-]+",
}


def _description_links(description):
    # links also uses the CSV reader for summary imports.
    from ..links import description_store_urls

    seen = set()
    for category, url in description_store_urls(description):
        parts = urlsplit(url)
        page = parts.hostname + parts.path.removesuffix("/")
        if page not in seen and re.fullmatch(_PRODUCT_PAGES[category], page):
            seen.add(page)
            yield "https://" + page, ""


def _track(provider, row, line):
    try:
        # Validate every supplied reference. Never store the input URL or query.
        (identifier, url), = {provider_identity(provider, row[k]) for k in ("id", "uri", "url") if row.get(k)}
    except ValueError:
        raise PlaylistCsvError("identity", line) from None
    title = row["title"]
    artist = row.get("artist", "")
    if provider == "spotify":
        artist = artist.replace(r"\,", ",")
    elif provider in {"youtube", "youtube_music"} and not artist:
        channel = row.get("channel", "")
        topic = re.fullmatch(r"(.+) [-–] Topic", channel)
        pair = re.split(" [-–] ", title, maxsplit=1)
        if topic:
            artist = topic[1]
        elif len(pair) == 2:
            artist, title = pair
        else:
            artist = channel
    if not title:
        raise PlaylistCsvError("title", line)
    isrc = row.get("isrc", "").upper()
    if isrc and not re.fullmatch("[A-Z]{2}-?[A-Z0-9]{3}-?[0-9]{2}-?[0-9]{5}", isrc):
        raise PlaylistCsvError("isrc", line)
    return Track(title, url, provider=provider, provider_track_id=identifier, artist=artist,
                 album=row.get("album", ""), version=row.get("version", ""), isrc=isrc.replace("-", ""),
                 duration=_duration(row, line))


def _read_bytes(path):
    try:
        if path.suffix.lower() != ".csv" or not path.is_file():
            raise PlaylistCsvError("file")
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            data = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
    except OSError:
        raise PlaylistCsvError("file") from None
    if len(data) > MAX_BYTES:
        raise PlaylistCsvError("size")
    if len(data) != before.st_size or before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size:
        raise PlaylistCsvError("file")
    return data


def read_csv_text(path):
    return _decode(_read_bytes(path))


def _decode(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PlaylistCsvError("encoding", 1 + sum(1 for _ in re.finditer(rb"\r\n?|\n", data[:exc.start]))) from None


def _tracks(text, provider, cancel):
    stream = io.StringIO(text, newline="")
    header = stream.readline(65537)
    if len(header) > 65536 or "\x00" in header:
        raise PlaylistCsvError("header", 1)
    for delimiter in ",;\t":
        try:
            names = next(csv.reader([header], delimiter=delimiter, strict=True))
        except csv.Error:
            continue
        labels = [" ".join(n.casefold().replace("_", " ").replace("-", " ").split()) for n in names]
        fields = ["description" if provider == "youtube" and label in {"description", "video description"}
                  else _FIELDS.get(label) for label in labels]
        if "title" in fields and {"id", "url", "uri"}.intersection(fields):
            break
    else:
        raise PlaylistCsvError("header", 1)
    for label, field in zip(labels, fields):
        prefix = label.partition(" ")[0]
        if field in {"id", "url", "uri"} and prefix in {"spotify", "tidal", "youtube", "video"}:
            if ("youtube" if prefix == "video" else prefix) != provider.removesuffix("_music"):
                raise PlaylistCsvError("header", 1)
    known = list(filter(None, fields))
    if len(set(known)) != len(known) or len(fields) > 256:
        raise PlaylistCsvError("header", 1)
    reader = csv.reader(stream, delimiter=delimiter, strict=True)
    tracks, bad = [], []
    while True:
        check_cancelled(cancel)
        line = reader.line_num + 2
        try:
            try:
                values = next(reader, None)
            except csv.Error:
                raise PlaylistCsvError("syntax", line) from None
            if values is None:
                break
            if not values:
                continue
            if len(tracks) + len(bad) >= MAX_TRACKS:
                raise PlaylistCsvError("count", line)
            tracks.append(_row_track(provider, fields, values, line))
        except PlaylistCsvError as error:
            # A stray quote can swallow the good rows after it; then no line number could name what was lost.
            swallowed = error.code in {"syntax", "columns", "field"} and reader.line_num + 1 > line
            if error.code == "count" or swallowed:
                raise
            bad.append(error)
    if not tracks:
        raise bad[0] if bad else PlaylistCsvError("empty")
    return tracks, bad


def _row_track(provider, fields, values, line):
    if len(values) != len(fields):
        raise PlaylistCsvError("columns", line)
    # Two stray quotes in columns nobody reads would otherwise swallow the rows between them unnoticed.
    if any(not field and re.search(r"[\r\n]", value) for field, value in zip(fields, values)):
        raise PlaylistCsvError("syntax", line)
    row = {field: value.strip() for field, value in zip(fields, values) if field}
    # Optional descriptions may exceed the ordinary metadata field limit.
    # Skip oversized text entirely so a truncated URL can never be accepted.
    description = row.pop("description", "")
    if any(len(value) > 4096 or _CONTROL.search(value) for value in row.values()):
        raise PlaylistCsvError("field", line)
    track = _track(provider, row, line)
    if description and len(description) <= 10000 and not _CONTROL.search(description):
        track.extra_links = list(_description_links(description))
    return track


@dataclass(frozen=True)
class CsvBadRows:
    """Nothing is saved yet: these rows cannot be read, as (line, error code). Passed back as ``without``,
    it imports the same file without them."""
    rows: tuple
    fingerprint: bytes


@dataclass
class CsvRecovery:
    path: Path
    fingerprint: bytes
    incoming: dict
    candidates: dict
    options: list[dict]

    def finish(self, db, answer, *, cancel=None, current=None):
        def check():
            check_cancelled(cancel)
            if current and not current():
                raise Cancelled()

        check()
        source = answer.get("restore") if isinstance(answer, dict) else None
        if isinstance(source, str) and source in self.candidates and len(answer) == 1:
            recovery = self.candidates[source]
        elif isinstance(answer, dict) and len(answer) == 1 and answer.get("new") is True:
            source, recovery = f"csv:{self.incoming['provider']}:{uuid4().hex}", None
        else:
            raise PlaylistCsvError("conflict")
        if hashlib.sha256(_read_bytes(self.path)).digest() != self.fingerprint:
            raise PlaylistCsvError("conflict")
        saved = db.save_csv_choice(dict(self.incoming, source=source), recovery, check)
        if saved is None:
            raise PlaylistCsvError("conflict")
        return CrateRecord.from_json(saved)


def import_playlist_csv(db, path, provider: str, *, target: str | None = None, cancel=None,
                        offer_recovery=False, without: CsvBadRows | None = None) -> CrateRecord | CsvRecovery | CsvBadRows:
    """Create an independent playlist or refresh an explicit CSV source of the same provider."""
    check_cancelled(cancel)
    if provider not in REMOTE_PROVIDERS:
        raise PlaylistCsvError("provider")
    path = Path(path)
    prefix = f"csv:{provider}:"
    source = prefix + uuid4().hex if target is None else target
    generation = db.crate_generation(source)
    previous = None
    title = path.stem
    if not title.isprintable() or not title.strip():
        raise PlaylistCsvError("file")
    if target is not None:
        previous = db.load_crate(source)
        if not source.startswith(prefix) or not previous or previous.get("provider") != provider:
            raise PlaylistCsvError("target")
        title = previous["title"]
    data = _read_bytes(path)
    tracks, bad = _tracks(_decode(data), provider, cancel)
    fingerprint = hashlib.sha256(data).digest()
    found = CsvBadRows(tuple((error.line, error.code) for error in bad), fingerprint)
    if without is None and bad:
        return found
    if without is not None and without != found:
        raise PlaylistCsvError("conflict")
    incoming = CrateRecord.from_crate(Crate(source, tracks, title, provider=provider)).to_json()
    check_cancelled(cancel)
    if offer_recovery and target is None and (candidates := db.csv_recoveries(incoming)):
        positions = {}
        for index, track in enumerate(tracks, 1):
            positions.setdefault(track.key, []).append(index)
        options = []
        for scope, (_, keys) in candidates.items():
            check_cancelled(cancel)
            matches = sorted(i for key in keys for i in positions.get(key, ()))
            options.append(dict(source=scope, count=len(keys), matches=len(matches), positions=matches[:20]))
        return CsvRecovery(path, fingerprint, incoming, candidates, options)
    check_cancelled(cancel)
    saved = db.remember_collection(incoming, generation, unchanged=previous)
    if saved is None:
        raise PlaylistCsvError("conflict")
    return CrateRecord.from_json(saved)
