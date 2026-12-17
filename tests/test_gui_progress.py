"""Operation snapshots at the desktop worker boundary."""
import asyncio

import pytest

pytest.importorskip('PySide6')

from test_gui import backend, wait_event  # noqa: E402,F401


def test_foreground_restores_latest_scan_and_hidden_scan_cannot_displace_it(backend):  # noqa: F811
    worker, events = backend

    async def scan(handle):
        handle.files(1)
        async def main(job):
            handle.files(23)
            job.report('Fetching tracks', 4, 10)
        await worker.job('Collecting tracks', main)
        assert worker.operation_progress['id'] == handle.id
        assert worker.operation_progress['done'] == 23 and worker.operation_progress['total'] == 0
        assert worker.operation_progress['unit'] == 'files'

    async def foreground(handle):
        await worker.job('Scanning', lambda h: asyncio.sleep(0), lane='scan')
        assert worker.operation_progress['id'] == handle.id

    asyncio.run_coroutine_threadsafe(worker.job('Scanning', scan, lane='scan'), worker.loop).result(timeout=5)
    asyncio.run_coroutine_threadsafe(worker.job('Collecting tracks', foreground), worker.loop).result(timeout=5)
    assert worker.progress_timer is None


def test_fast_scan_flushes_actual_files_without_a_total(backend, tmp_path):  # noqa: F811
    worker, events = backend
    folder = tmp_path / 'library'
    folder.mkdir()
    for name in ('a.mp3', 'b.wav', 'note.txt'):
        (folder / name).write_bytes(b'fixture')
    worker.services.config.scan_directories = [str(folder)]
    for _ in range(2):  # A second walk sees the cached files too.
        worker.submit('scan')
        frames = []
        while not frames or frames[-1]['state'] != 'idle':
            frames.append(wait_event(events, 'operationProgress'))
        final = frames[-2]
        assert final['state'] == 'finished' and not final['cancelled']
        assert final['done'] == 2 and final['total'] == 0 and final['unit'] == 'files'
        assert final['id'] == frames[0]['id']
