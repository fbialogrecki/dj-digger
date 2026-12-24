"""Non-SoundCloud commands for the desktop orchestration thread."""

import io
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .. import browser, links
from ..models import REMOTE_PROVIDERS, Track
from ..services.opening import soundcloud_track_url
from ..services.playlist_csv import (
    CsvBadRows,
    CsvRecovery,
    PlaylistCsvError,
    import_playlist_csv,
    provider_identity,
    read_csv_text,
)
from ..services.youtube import YouTubeError, playlist_reference, video_identity


def csv_path(value):
    if not isinstance(value, str) or not value.isprintable():
        raise PlaylistCsvError("file")
    if value.lower().startswith("file:"):
        # Decode the path only. url2pathname can reinterpret a leading // as an authority.
        if re.search(r"[\s?#\\]|%(?![0-9a-f]{2})|%2f|%5c", value, re.I):
            raise PlaylistCsvError("file")
        try:
            parts = urlsplit(value)
            value = unquote(parts.path, errors="strict")
        except ValueError:
            raise PlaylistCsvError("file") from None
        if parts.netloc not in {"", "localhost"} or not value.startswith("/"):
            raise PlaylistCsvError("file")
        if os.name == "nt" and re.match(r"/[A-Za-z]:/", value):
            value = value[1:]
    path = Path(value)
    if (not value.isprintable() or value.replace("\\", "/").startswith("//")
            or not path.is_absolute()):
        raise PlaylistCsvError("file")
    return path


# Hosts whose playlist links the desktop routes itself; anything else is not a provider link.
PROVIDER_HOSTS = {"spotify.com": "spotify", "www.spotify.com": "spotify", "open.spotify.com": "spotify",
                  "spotify.link": "spotify", "youtu.be": "youtube",
                  "tidal.com": "tidal", "www.tidal.com": "tidal", "listen.tidal.com": "tidal",
                  "www.youtube.com": "youtube", "youtube.com": "youtube", "m.youtube.com": "youtube",
                  "music.youtube.com": "youtube_music"}
CSV_PROVIDERS = [("spotify", "Spotify"), ("tidal", "TIDAL"), ("youtube", "YouTube"), ("youtube_music", "YouTube Music")]
# How to get each provider's CSV, or what it needs, shown in the import form (§8.2).
CSV_HINTS = {
    "spotify": "1. Open Exportify and sign in with Spotify. Save someone else's playlist to your Spotify library first.\n"
               "2. Click Export next to the playlist. Your browser downloads a CSV file.\n"
               "3. Choose that file below.",
    "tidal": "1. Open Tune My Music, choose TIDAL as the source and sign in there.\n"
             "2. Pick the playlist and export it to a CSV file.\n"
             "3. Choose that file below.",
    "youtube": "Each row needs a video title and a video ID or link. Store links in a Description column "
               "are recognised without opening them.",
    "youtube_music": "Each row needs a title and a video ID or link.",
}
# The site that makes the CSV of step 1: field name, its own name, address. Bridge.openPolicy opens only these.
CSV_TOOLS = {"spotify": ("exportify", "Exportify", "https://exportify.app/"),
             "tidal": ("tunemymusic", "Tune My Music", "https://www.tunemymusic.com/transfer/tidal-to-file")}
CSV_LINK_TEXT = {
    "spotify": "DJ Digger cannot read Spotify links. Bring the playlist in as a CSV file, in three steps:",
    "tidal": "DJ Digger cannot read TIDAL links. Bring the playlist in as a CSV file, in three steps:",
}


def pasted_link(value):
    """A link as typed or pasted, with the https:// a browser leaves out; the usual checks then run on the whole link."""
    value = value.strip()
    return value if re.match(r"[a-z][a-z0-9+.-]*:", value, re.I) else "https://" + value


def provider_host(target):
    """The provider a pasted link belongs to by its host ('' for none); the service checks the rest."""
    if not isinstance(target, str):
        return ""
    if target.startswith("spotify:"):
        return "spotify"
    try:
        parts = urlsplit(target)
    except ValueError:
        return ""
    return PROVIDER_HOSTS.get(parts.hostname or "", "") if parts.scheme in {"http", "https"} else ""


def summary_csv(path):
    """Whether a CSV file starts with a DJ Digger link-summary header, which links.load_summary reads."""
    return links.summary_csv_header(io.StringIO(read_csv_text(path), newline="")) is not None


def provider_url(track):
    if track.provider == "soundcloud":
        return soundcloud_track_url(track.permalink_url)
    if track.provider in REMOTE_PROVIDERS:
        try:
            identifier, url = provider_identity(track.provider, track.permalink_url)
            if track.youtube_api:
                identifier = video_identity(identifier)
            if url == track.permalink_url and track.provider_track_id == identifier:
                return url
        except (ValueError, TypeError):
            pass
    return None


def playback_identity(track):
    # Local audio needs only the opaque identity and file, even inside a mixed queue.
    if track.youtube_api:
        return Track("", "", provider=track.provider, provider_track_id=track.provider_track_id,
                     local_path=track.local_path)
    return track


class ProviderImports:
    async def provider_read(self, operation, *args):
        # A late database result must not restore a signed-out or deleted overlay.
        while True:
            revision = self.provider_revision
            result = await self.io(operation, *args)
            if revision == self.provider_revision:
                return result

    def import_event(self, provider, code, source="", *, line=0, omitted=0, rows=()):
        self.send("providerImport", dict(provider=provider, code=code, source=source,
                                         line=line, omitted=omitted, rows=list(rows)))

    def load_with_providers(self, source):
        record = self.services.library.load(source)
        if record and (record.youtube_api or any(t.youtube_api for t in record.tracks)):
            record = self.youtube.overlay(record, self.services.state.db.all_track_local_files())
            self.services.library.attach_file_metadata(record)
        return record

    def provider_headers(self):
        headers = self.services.library.headers()
        if self.youtube.connected:
            for i, header in enumerate(headers):
                if header.youtube_api:
                    raw = self.services.state.db.load_local_playlist(header.source, as_record=True)
                    if raw:
                        record = self.youtube.overlay(raw, {})
                        headers[i] = header._replace(title=record.title, count=len(record.active_tracks))
        return headers

    async def action_youtube_disconnected(self, values):
        """Invalidate display copies and reload only user references and remaining overlays."""
        self.provider_revision += 1
        self.saved_playlists = [item for item in self.saved_playlists if not item.get("youtubeApi")]
        self.sidebar_payload = None
        self.send("youtubeState", {"connected": self.youtube.connected})
        record = self.record
        if record and (record.youtube_api or any(t.youtube_api for t in record.tracks)):
            self.new_view()
            self.record, self.rows = None, []
            await self.publish([], "", self.generation)
            await self.action_load({"source": record.source})
        await self.sidebar()

    async def action_youtube_login(self, values):
        if self.youtube.connected:
            self.send("youtubeState", {"connected": True})
            return

        async def work(handle):
            await self.io(self.youtube.authorize, browser.open_url, cancel=handle.cancel,
                          callback_text=values.get("callbackText", ""), error_text=values.get("errorText", ""))
            self.send("youtubeState", {"connected": self.youtube.connected})

        try:
            await self.job("Signing in", work)
        except YouTubeError as error:
            self.import_event("youtube", error.code)

    async def action_youtube_logout(self, values):
        async def work(handle):
            try:
                await self.io(self.youtube.logout)
            except YouTubeError as error:
                self.import_event("youtube", error.code)

        await self.job("Sign out", work, cancellable=False)

    async def action_import_csv(self, values):
        """With provider and path, import at once; otherwise ask for what is missing (menu, drop, refresh, link)."""
        provider, path, target = values.get("provider") or "", values.get("path") or "", values.get("target") or ""
        if not isinstance(provider, str) or provider and provider not in REMOTE_PROVIDERS:
            return self.import_event("", "provider")
        if not provider or not path:
            try:
                # A dropped DJ Digger link summary opens as one; it names no provider.
                if path and not provider and await self.io(summary_csv, csv_path(path)):
                    return await self.action_import_summary({"path": str(csv_path(path))})
            except PlaylistCsvError as error:
                return self.import_event(provider, error.code, line=error.line)
            generation = self.generation
            # A new import may go into a saved CSV playlist of the same service instead (not for a Refresh).
            lists = {} if target else await self.io(self.csv_targets)
            answer = await self.form(*self.csv_form(provider, path, target, lists), ok="Update" if target else "Import")
            if generation != self.generation:
                return  # the view changed meanwhile: nothing is written over it
            provider, path = answer["provider"], answer["path"].strip()
            try:
                if await self.io(summary_csv, csv_path(path)):
                    return self.send("error", {"text": "This file is a DJ Digger link summary. Open it with Import saved summary."})
            except PlaylistCsvError as error:
                return self.import_event(provider, error.code, line=error.line)
            if (chosen := answer.get("target_" + provider, "new")) != "new":
                # Still listed for this service now, or the file goes nowhere.
                if chosen not in {option[0] for option in (await self.io(self.csv_targets)).get(provider, [])}:
                    return self.import_event(provider, "conflict")
                target = chosen
            values = dict(values, provider=provider, path=path, target=target)
        await self.provider_job(provider, values, csv=True)

    def csv_targets(self):
        """Saved CSV playlists of each service as choice options, in sidebar order: the source is only the value."""
        lists = {}
        for header in self.services.library.headers():
            provider = header.provider
            if header.source.startswith(f"csv:{provider}:") and provider in dict(CSV_PROVIDERS):
                options = lists.setdefault(provider, [])
                try:
                    updated = datetime.fromisoformat(header.updated).astimezone().strftime("%Y-%m-%d %H:%M")
                except (TypeError, ValueError):
                    updated = ""
                # Numbered first, so two lists of one title stay apart even when a long title is cut.
                number, title = len(options) + 1, header.title
                options.append([header.source, "{0}. {1} · tracks: {2} · updated {3}", number, title, header.count, updated]
                               if updated else [header.source, "{0}. {1} · tracks: {2}", number, title, header.count])
        return lists

    @staticmethod
    def csv_form(provider, path, target, lists=None):
        """Title, body, fields and validation of the CSV import form."""
        from .backend import FieldError, field, required
        names = dict(CSV_PROVIDERS)
        lists = lists or {}
        fields = [] if provider else [field("provider", "Playlist from", "spotify", "segment", CSV_PROVIDERS)]
        for name, hint in CSV_HINTS.items():
            if provider in ("", name) and not (path and name in CSV_TOOLS):  # the steps end with choosing the file
                how = [field("how_" + name, "", hint, "note")]
                if name in CSV_TOOLS:
                    tool, label, url = CSV_TOOLS[name]
                    how.append(field(tool, label, url, "link"))
                fields += [dict(f, **({} if provider else dict(requires="provider", requiresValue=name))) for f in how]
        fields.append(dict(field("path", "CSV file", path, "file"), filters=[["CSV", "*.csv *.CSV"]]))
        for name, options in lists.items():
            if provider in ("", name):
                fields.append(dict(field("target_" + name, "Import into", "new", "choice", [["new", "A new playlist"], *options]),
                                   hint="Choosing a saved playlist updates it: the file's tracks replace its tracks, in the "
                                        "file's order, and your statuses, linked files, removed tracks and its name stay. "
                                        "Saved playlists are numbered in sidebar order; a new playlist is separate.",
                                   **({} if provider else dict(requires="provider", requiresValue=name))))
        if target:
            fields.append(field("how_update", "", "The file's tracks replace this playlist's tracks, in the file's order. "
                                "Your statuses, linked files, removed tracks and the playlist's name stay.", "note"))

        def validate(answer):
            answer = dict(answer, provider=answer.get("provider", provider))
            if answer["provider"] not in names:
                raise FieldError("Choose where the playlist comes from", "provider")
            # Only the chosen service's own lists count; another service's hidden choice is ignored.
            chosen = answer.get("target_" + answer["provider"], "new")
            if chosen != "new" and chosen not in {option[0] for option in lists.get(answer["provider"], [])}:
                raise FieldError("Choose a new playlist or one of the saved playlists listed", "target_" + answer["provider"])
            return required("path")(answer)
        title = ("Update playlist from CSV file" if target else
                 {"spotify": "Import Spotify playlist", "tidal": "Import TIDAL playlist"}.get(provider, "Import playlist from CSV file"))
        # A service given without a playlist to update means its link was pasted.
        return title, "" if target or path else CSV_LINK_TEXT.get(provider, ""), fields, validate

    async def action_import_youtube(self, values):
        try:
            source, provider, _ = playlist_reference(values.get("url"))
        except YouTubeError as error:
            return self.import_event("youtube", error.code)
        await self.provider_job(provider, values, source=source)

    async def provider_job(self, provider, values, *, source="", csv=False, refresh=False):
        db = self.services.state.db
        generation = self.generation
        target = values.get("target") or None
        if target is not None and not isinstance(target, str):
            return self.import_event(provider, "target" if csv else "conflict")
        if not refresh:
            title = Path(values["path"]).name if csv else values["url"]
            key = (provider, values["path"] if csv else source, target)
            if await self.queue_import("import_csv" if csv else "import_youtube", key, title, values):
                return
        queued = values.get("queued")

        async def work(handle):
            report = self.import_progress(handle)
            omitted, rows = 0, ()
            if csv:
                report("Collecting tracks", 0, 1, "files")

                async def read(without=None):
                    return await self.io(import_playlist_csv, db, csv_path(values.get("path")), provider, target=target,
                                         cancel=handle.cancel, offer_recovery=True, without=without)

                def current():
                    return (queued or generation == self.generation) and not self.closing

                record = await read()
                if isinstance(record, CsvBadRows):
                    rows = record.rows
                    if target:  # a track missing from the file leaves the playlist, so the person decides
                        await self.request_answer("csvBadRows", dict(provider=provider, rows=list(rows)), handle.cancel,
                                                  current=current)
                    record = await read(record)
                if isinstance(record, CsvRecovery):
                    answer = await self.request_answer("csvRecovery", dict(provider=provider, options=record.options),
                                                       handle.cancel, current=current)
                    record = await self.io(record.finish, db, answer, cancel=handle.cancel, current=current)
                report("Collecting tracks", 1, 1, "files")
            else:
                def progress(done, total):
                    report("Collecting tracks", done, total)
                if refresh:
                    record, omitted = await self.io(self.youtube.refresh, db, source,
                                                    cancel=handle.cancel, progress=progress)
                else:
                    record, omitted = await self.io(self.youtube.import_playlist, db, values["url"],
                                                    target=target, cancel=handle.cancel, progress=progress)
            await self.sidebar()
            if generation == self.generation and (not queued or self.record and self.record.source == record.source):
                await self.action_load({"source": record.source})
            self.import_event(provider, "ok", record.source, omitted=omitted, rows=rows)
            self.send("playlistImported", {"provider": provider, "source": record.source})
            if csv:
                self.match_imported(record.source)
            if (csv and not target and not handle.cancel.is_set() and self.generation == generation + 1
                    and self.record and self.record.source == record.source):
                return self.record

        try:
            imported = await self.job("Collecting tracks", work)
            if imported:
                await self.store_imported(imported)
        except (PlaylistCsvError, YouTubeError) as error:
            self.import_event(provider, error.code, source, line=getattr(error, "line", 0))
        finally:
            self.send("importProgress", {})

    async def action_open_provider(self, values):
        tracks = {r.track.key: r.track for r in self.targets(values)}
        if len(tracks) != 1 or not (url := provider_url(next(iter(tracks.values())))):
            return self.import_event("", "blocked")
        if not await self.io(self.services.opening.open_one, url, None, self.services.config.browser):
            self.import_event(next(iter(tracks.values())).provider, "browser")

    async def provider_link(self, target):
        provider = provider_host(target)
        if provider in {"spotify", "tidal"}:
            self.import_event(provider, "csv")
        elif provider:
            await self.action_import_youtube({"url": target})
        else:
            self.import_event("", "invalid")
