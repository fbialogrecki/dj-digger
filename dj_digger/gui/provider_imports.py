"""Non-SoundCloud commands for the desktop orchestration thread."""

from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .. import browser
from ..models import REMOTE_PROVIDERS, Track
from ..services.opening import soundcloud_track_url
from ..services.playlist_csv import (
    CsvRecovery,
    PlaylistCsvError,
    import_playlist_csv,
    provider_identity,
)
from ..services.youtube import YouTubeError, playlist_reference, video_identity


def csv_path(value):
    if not isinstance(value, str):
        raise PlaylistCsvError("file")
    try:
        if value.lower().startswith("file:"):
            parts = urlsplit(value)
            if parts.netloc not in {"", "localhost"} or parts.query or parts.fragment:
                raise PlaylistCsvError("file")
            value = url2pathname(parts.path)
        if (not Path(value).is_absolute() or value.startswith(("//", "\\\\"))
                or not value.isprintable()):
            raise PlaylistCsvError("file")
        return Path(value)
    except ValueError:
        raise PlaylistCsvError("file") from None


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

    def import_event(self, provider, code, source="", *, line=0, omitted=0):
        self.send("providerImport", dict(provider=provider, code=code, source=source,
                                         line=line, omitted=omitted))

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
        provider = values.get("provider", "")
        if not isinstance(provider, str) or provider not in REMOTE_PROVIDERS:
            return self.import_event("", "provider")
        await self.provider_job(provider, values, csv=True)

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

        async def work(handle):
            report = self.import_progress(handle)
            omitted = 0
            if csv:
                report("Collecting tracks", 0, 1, "files")
                record = await self.io(import_playlist_csv, db, csv_path(values.get("path")), provider,
                                       target=target, cancel=handle.cancel, offer_recovery=True)
                if isinstance(record, CsvRecovery):
                    def current():
                        return generation == self.generation and not self.closing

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
            if generation == self.generation:
                await self.action_load({"source": record.source})
            self.import_event(provider, "ok", record.source, omitted=omitted)
            self.send("playlistImported", {"provider": provider, "source": record.source})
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
        try:
            host = urlsplit(target).hostname
        except ValueError:
            host = None
        if host in {"spotify.com", "www.spotify.com", "open.spotify.com"} or target.startswith("spotify:"):
            self.import_event("spotify", "csv")
        elif host in {"tidal.com", "www.tidal.com", "listen.tidal.com"}:
            self.import_event("tidal", "csv")
        elif host in {"www.youtube.com", "youtube.com", "music.youtube.com", "m.youtube.com"}:
            await self.action_import_youtube({"url": target})
        else:
            self.import_event("", "invalid")
