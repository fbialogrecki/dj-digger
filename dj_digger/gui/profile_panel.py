"""The panel a SoundCloud profile opens from the browser: tick playlists and likes, then import them."""

import asyncio
from threading import Event

from ..diagnostics import log_safe_text
from ..models import Cancelled
from ..services.collection import STAGE_HUBS, DigOptions
from ..services.operations import OperationBusy
from ..services.profile_import import list_profile
from ..soundcloud_errors import SoundCloudError


async def choose(worker, url, opened=None):
    """Show the panel at once, fill it when SoundCloud answers, then import what was ticked.

    ``opened`` tells the browser that the panel is on screen; nothing there waits for the choice."""
    if worker.profile_panel:
        worker.answer(worker.profile_panel, None)  # the latest profile takes the panel over
    shown, cancel, ident = asyncio.Event(), Event(), ''
    values = dict(url=url, name=url.rsplit('/', 1)[1], loading=True, error='', playlists=[], likes=0, own=False)

    async def fill():
        try:
            found = await worker.io(list_profile, worker.services.client, url, cancel=cancel)
            values.update(found, name=found['name'] or values['name'])
        except Cancelled:
            return
        except Exception as exc:
            values['error'] = log_safe_text(exc)
        values['loading'] = False
        worker.send('profileRows', dict(values, id=ident))

    async def confirm():
        try:
            await asyncio.wait_for(shown.wait(), 3)
        except TimeoutError:
            return  # no window took it; the browser reports that nothing answered
        await opened()

    def present(new):
        nonlocal ident
        ident = worker.profile_panel = new
        worker.send('activate', {'done': lambda code: None}, copy=False)

    if opened:
        worker.spawn(confirm())
    filling = worker.spawn(fill())
    try:
        while True:
            answer = await worker.request_answer(
                'profilePanel', dict(values, shown=lambda: worker._post(shown.set)), None, present)
            ticked = set(answer.get('ids') or ())
            only = {row['id']: row['title'] for row in values['playlists'] if str(row['id']) in ticked}
            likes = answer.get('likes') is True
            if not only and not likes:
                return
            private = any(row['private'] for row in values['playlists'] if row['id'] in only)
            try:
                return await worker.action_profile(dict(url=url, private=private, only=only, likes=likes))
            except OperationBusy as exc:
                # The same ticks again, as a form keeps what was typed.
                values.update(error=str(exc), ticked=sorted(ticked), likesTicked=likes)
    finally:
        cancel.set()
        filling.cancel()
        if worker.profile_panel == ident:
            worker.profile_panel = ''


async def import_likes(worker, url, handle, update):
    """The profile's likes as one collection, as its /likes link imports; one row of the import report."""
    def progress(stage, done, total):
        update(stage, done, total, 'links' if stage == STAGE_HUBS else 'tracks')
    row = {'id': 'likes', 'title': 'Likes'}
    try:
        async with worker.manual_collection_slot(handle.cancel):
            record = await worker.io(worker.services.collection.collect, url + '/likes', DigOptions(),
                                     worker.services.state.db.snapshot_generations(), 'none', None, handle.cancel, progress)
    except (SoundCloudError, ValueError) as exc:
        return dict(row, status='failed', message=str(exc))
    if not record:
        return dict(row, status='locally_changed')
    return dict(row, status='imported', source=record.source)
