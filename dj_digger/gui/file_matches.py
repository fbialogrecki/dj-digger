"""Files already on this computer: certain matches are linked, the rest wait for the person's tick."""

import asyncio
from copy import deepcopy
from pathlib import Path

from ..models import GOT, check_cancelled


class FileMatches:
    # The scan folders are walked at most once per app start for imports; Scan local library walks them again.
    folders_scanned = False

    async def action_scan(self, values):
        await self.match_files(deepcopy([r.track for r in self.rows if not r.track.youtube_api]), walk=True, asked=True)

    def match_imported(self, *sources):
        if sources:
            self.spawn(self.dispatch('match_imported', {'sources': sources}))

    async def action_match_imported(self, values):
        """In the background after an import, one at a time and behind any scan the person started."""
        async with self.match_lock:
            def load():
                records = [self.services.library.load(source) for source in values['sources']]
                return list({t.key: t for r in records if r for t in r.active_tracks
                             if not t.youtube_api and not t.local_id}.values())
            tracks = await self.io(load)
            while self.services.operations.active('scan') and not self.closing:
                await asyncio.sleep(.1)
            if tracks and not self.closing:
                await self.match_files(tracks, walk=not self.folders_scanned)

    async def match_files(self, tracks, *, walk, asked=False):
        """Link the files named exactly like ``tracks`` and keep looser matches as suggestions. Reads the disk only."""
        state = self.services.state
        observations = {track.key: state.observe_file(track.key) for track in tracks}

        async def work(handle):
            scanner = self.services.library.scanner(self.services.config.scan_directories)
            if walk:
                self.folders_scanned = True
                handle.files(0)
                await self.io(scanner.scan, cancel=handle.cancel, progress=handle.files)
                check_cancelled(handle.cancel)
            previews = {}
            if tracks:
                await self.io(self.services.library.match_tracks, tracks, scanner, previews=previews,
                              observations=observations, cancel=handle.cancel,
                              progress=lambda n, total: handle.report('', n, total))
            for track in tracks:
                self.file_suggestions.pop(track.key, None)
                if track.key in previews:
                    self.file_suggestions[track.key] = previews[track.key][0], track.label
            linked = sum(not seen.path and bool(state.local_file(key)) for key, seen in observations.items())
            if linked or asked:
                await self.refresh_rows()
            self.send_suggestions()
            if previews:
                self.send('message', dict(text='Linked your files: {0}. Files to check: {1}.', args=[linked, len(previews)],
                                          action='check_files'))
            elif linked or asked:
                self.send('message', dict(text='Linked your files: {0}', args=[linked]) if linked else dict(text='No new files found'))
        await self.job('Scanning', work, lane='scan', background=not asked)

    def suggested_files(self):
        """Suggestions still open: the track has no file yet, chosen or found since."""
        state = self.services.state
        return {key: match for key, match in self.file_suggestions.items()
                if not (seen := state.observe_file(key)).path and not seen.manual}

    def send_suggestions(self):
        self.send('fileSuggestions', {'count': len(self.suggested_files())})

    async def action_check_files(self, values):
        """The suggested files, none ticked: only the ticked ones are linked, and one undo takes them back."""
        from .backend import field
        found = self.suggested_files()
        if not found:
            self.send_suggestions()
            return self.send('message', {'text': 'No files to check'})
        state = self.services.state
        revisions = {key: state.observe_file(key).revision for key in found}
        answer = await self.ask(
            'Are these your files?', 'These files look like your tracks, but the name or the version differs. '
            'Tick the ones that match. DJ Digger does not move or change them.',
            [dict(field('files', 'Files to check', kind='picks', options=[[key, label, path] for key, (path, label) in found.items()]),
                  ticked=[])], ok='Link ticked files', dismiss='Not now')
        ticks = answer.get('files')
        files = {key: (Path(path), None) for key, (path, _) in found.items() if isinstance(ticks, dict) and ticks.get(key) is True}

        async def link(handle):
            paths = await self.io(self.services.library.register_owned, files, handle.cancel, progress=handle.files)
            async with self.mark_lock:
                check_cancelled(handle.cancel)
                decisions = await self.io(state.set_many, [(key, GOT) for key in files], files=paths, revisions=revisions)
                token = self.publish_decisions(decisions)
            await self.refresh_rows()
            self.send('message', dict(text='Linked your files: {0}', args=[len(decisions)], undo=token))
        if files:
            await self.job('Scanning', link)
        # What was shown and left unticked is not asked about again until the next scan.
        for key in found:
            self.file_suggestions.pop(key, None)
        self.send_suggestions()
