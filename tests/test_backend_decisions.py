"""Backend commands without a window, devices, accounts or network."""

import asyncio
from types import SimpleNamespace

import pytest

from dj_digger.crate_models import CrateRecord
from dj_digger.gui.backend import Backend
from dj_digger.models import GOT, NEW, SKIP, Track
from dj_digger.rows import Row
from dj_digger.services.library import LibraryService
from dj_digger.services.local_library import LocalLibrary
from dj_digger.state import TrackState


@pytest.fixture
def worker(tmp_path):
    events = []
    backend = Backend(lambda kind, values: events.append((kind, values)))
    backend.ready.wait()
    state = TrackState(tmp_path / 'db')
    backend.services = SimpleNamespace(state=state, library=LibraryService(state), io=asyncio.to_thread,
                                       player=SimpleNamespace(ended=False, loaded=None))
    backend.local = LocalLibrary(state.db)
    backend.events = events
    backend.record = CrateRecord('A', 'List', provider_id=1)
    backend.rows = [Row(0, Track('One', 'https://soundcloud.com/a/one', id=1), [])]
    try:
        yield backend
    finally:
        backend.loop.call_soon_threadsafe(backend.loop.stop)
        backend.thread.join(5)
        state.db.close()


def run(worker, command):
    return asyncio.run_coroutine_threadsafe(command, worker.loop).result(timeout=5)


def test_scoped_backend_decisions_and_queue_token(worker):
    state = worker.services.state
    selection = {'generation': 0, 'keys': ['1']}
    state.set_local_file('1', 'one.wav')
    run(worker, worker.action_mark(dict(selection, status=SKIP)))
    assert not worker.unskipped(selection)
    assert worker.row_value(worker.rows[0])['status'] == SKIP
    run(worker, worker.action_mark(dict(selection, status=NEW)))
    assert state.get('1', worker.record.scope) == GOT
    worker.play_queue = worker.capture_queue(selection)
    worker.playback = True
    worker.record = CrateRecord('B', 'List', provider_id=2)
    token = worker.queue_position_token()
    assert run(worker, worker.mark_queue_skip(token))
    assert not run(worker, worker.mark_queue_skip(token))
    assert worker.events[-1][1]['patches']['1']['status'] == GOT
    assert state.get('1', worker.play_queue.scope) == SKIP
    run(worker, worker.action_undo({}))
    assert state.get('1', worker.play_queue.scope) == GOT and state.local_file('1') == 'one.wav'
    token = worker.queue_position_token()
    state.db.delete_crate('A')
    assert not run(worker, worker.mark_queue_skip(token))
    assert state.get('1', worker.record.scope) == GOT
