"""Match saved playlists to local recordings without blocking the main operation."""

import asyncio
from copy import deepcopy

from .. import recognition
from ..models import SKIP, check_cancelled
from ..scanner import LocalScanner


class FileMatches:
    async def action_scan(self, values):
        tracks = deepcopy([r.track for r in self.rows if not r.track.youtube_api and not r.track.local_id
                           and self.services.state.get(r.track.key, self.view_scope()) != SKIP])
        await self.match_files(tracks, asked=True)

    def match_saved(self):
        self.match_imported(*(item['source'] for item in self.saved_playlists if not item['youtubeApi']))

    def match_imported(self, *sources):
        if sources and not self.closing:
            self.spawn(self.dispatch('match_imported', {'sources': sources}))

    async def action_match_imported(self, values):
        async with self.match_lock:
            def load():
                tracks = {}
                for source in values['sources']:
                    check_cancelled(self.refresh_cancel)
                    record = self.services.state.db.load_local_playlist(source, as_record=True)
                    if record:
                        for t in record.active_tracks:
                            if not t.youtube_api and not t.local_id and self.services.state.get(t.key, record.scope) != SKIP:
                                tracks.setdefault(t.key, t)
                return list(tracks.values())
            tracks = await self.io(load)
            while self.services.operations.active('scan') and not self.closing:
                await asyncio.sleep(.1)
            if tracks and not self.closing:
                await self.match_files(tracks)

    async def match_files(self, tracks, *, asked=False):
        state = self.services.state

        async def work(handle):
            observations = await self.io(lambda: {track.key: state.observe_file(track.key) for track in tracks})
            scanner = self.services.library.scanner(self.services.config.scan_directories)
            handle.files(0)
            await self.io(scanner.scan, cancel=handle.cancel, progress=handle.files)
            check_cancelled(handle.cancel)
            if isinstance(scanner, LocalScanner) and (tracks or asked):
                scanner.recordings = await self.io(
                    recognition.build_index, state.db, sorted(scanner.paths), tracks, observations, handle.cancel,
                    handle.files, local=self.local)
                self.recording_seeds = await self.io(state.db.recording_seeds)
                if self.now_playing:
                    self.publish_now_playing(self.now_playing_track)

            if tracks:
                await self.io(self.services.library.match_tracks, tracks, scanner, observations=observations,
                              cancel=handle.cancel, progress=lambda n, total: handle.report('', n, total))
            count = sum(bool(path := state.local_file(k)) and observations[k].path != path for k in observations)
            if count or asked or any(observations[t.key].path != state.local_file(t.key) for t in tracks):
                await self.refresh_rows()
            if count or asked:
                self.send('message', dict(text='Linked your files: {0}', args=[count]) if count
                          else dict(text='No new files found'))

        await self.job('Scanning', work, lane='scan', background=True)
