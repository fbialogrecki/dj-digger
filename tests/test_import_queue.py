"""Imports that arrive during other work wait their turn, once each, up to twenty."""
import asyncio

import pytest

pytest.importorskip('PySide6')
import qt  # noqa: E402

from dj_digger.models import Crate, Track  # noqa: E402


def link(name):
    return f'https://soundcloud.com/a/sets/{name}'


def test_imports_wait_run_in_order_and_leave_the_open_view_alone(backend, monkeypatch):
    worker, events = backend
    order, gate = [], []
    service = worker.services.collection

    def collect(target, *args, **kwargs):
        order.append((target, args[0].manual_import))
        return service.remember(Crate(target, [Track(target, target + '/t', id=len(order))], title=target[-3:]))
    monkeypatch.setattr(service, 'collect', collect)

    async def idle():
        while worker.waiting_imports or worker.running_import:
            await asyncio.sleep(.01)

    async def scenario():
        lock = worker.services.operations.start('Downloading')
        before = worker.generation
        for name in ('one', 'two', 'one'):
            await worker.dispatch('dig', {'target': link(name), 'add': True})
        assert [row['title'] for row in worker.waiting_rows()] == [link('one'), link('two')] and not order
        for number in range(18):
            await worker.dispatch('dig', {'target': link(f'n{number}'), 'add': True})
        assert len(worker.waiting_imports) == 20
        await worker.dispatch('dig', {'target': link('late'), 'add': True})
        assert len(worker.waiting_imports) == 20
        del worker.waiting_imports[2:]
        worker.services.operations.finish(lock)
        worker.next_import()
        await idle()
        assert worker.generation == before and worker.record is None and not worker.waiting_rows()
        # Nothing runs: an import starts at once and opens.
        await worker.dispatch('dig', {'target': link('now'), 'add': True})
        assert worker.record.source == link('now')
        gate.append(True)

    qt.run_in(worker, scenario()).result(timeout=20)
    assert gate and [target for target, _ in order] == [link('one'), link('two'), link('now')]
    seen = []
    while not events.empty():
        seen.append(events.get_nowait())
    said = [values['text'] for kind, values in seen if kind == 'message']
    assert said.count('This import is already running or waiting') == 1
    assert [values['text'] for kind, values in seen if kind == 'error'] == [
        '20 imports are already waiting. Try again when one of them is done.']
    assert len([1 for kind, values in seen if kind == 'providerImport' and values['code'] == 'ok']) == 2


def test_an_import_whose_turn_was_taken_goes_back_first(backend):
    worker, _ = backend

    async def scenario():
        lock = worker.services.operations.start('Downloading')
        await worker.dispatch('profile', {'url': 'https://soundcloud.com/someone'})
        await worker.dispatch('dig', {'target': link('two'), 'add': True})
        first = worker.waiting_imports.pop(0)
        await worker.dispatch(first[1], first[3])
        assert [item[1] for item in worker.waiting_imports] == ['profile', 'dig']
        worker.waiting_imports.clear()
        worker.services.operations.finish(lock)

    qt.run_in(worker, scenario()).result(timeout=5)
