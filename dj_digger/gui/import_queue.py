"""Imports that arrive while other work runs: accepted at once, started in turn, kept in memory only."""

from ..services.operations import OperationBusy

WAITING_IMPORTS = 20


class ImportQueue:
    async def queue_import(self, action, key, title, values):
        """Whether this import must not start now, because the same one runs or waits already or because other work
        runs and it was put in line. ``values`` starts it later without asking anything again. False: start it now."""
        busy, key = self.services.operations.active(), (action, *key)
        if values.get('queued'):  # its turn, unless other work got in between
            if busy:
                self.running_import = None
                self.waiting_imports.insert(0, (key, action, title, values))
            return bool(busy)
        if key == self.running_import or key in [item[0] for item in self.waiting_imports]:
            text = {'text': 'This import is already running or waiting'}
        elif not busy and not self.waiting_imports and not self.running_import:
            self.running_import = key
            return False
        elif len(self.waiting_imports) >= WAITING_IMPORTS:
            raise OperationBusy('20 imports are already waiting. Try again when one of them is done.')
        else:
            self.waiting_imports.append((key, action, title, {**values, 'accepted': None, 'queued': True}))
            text = {'text': 'Accepted. Imports waiting: {0}. They start one by one and are lost if you close DJ Digger.',
                    'args': [len(self.waiting_imports)]}
        if accepted := values.get('accepted'):
            await accepted()
        self.send('message', text)
        self.send_sidebar()
        self.next_import()
        return True

    def next_import(self):
        """Start the import first in line when nothing runs; called after every operation."""
        if (self.closing or self.checking_update or self.running_import or not self.waiting_imports
                or self.services.operations.active()):
            return
        key, action, _, values = self.waiting_imports.pop(0)
        self.running_import = key

        async def run():
            await self.dispatch(action, values)
            if self.running_import == key:  # it ended before its operation started
                self.running_import = None
                self.next_import()
        self.spawn(run())

    def waiting_rows(self):
        """Their sidebar rows: names only, under no source, so a saved playlist of the same link stays usable."""
        return [dict(title=title, source=f'waiting:{index}', pending=True, waiting=True)
                for index, (_, _, title, _) in enumerate(self.waiting_imports)]
