"""Files matched after an import, no review queue, and an undo that names its own change."""
from types import SimpleNamespace

import pytest

pytest.importorskip('PySide6')
from test_backend_decisions import audio, last, run, worker  # noqa: E402, F401

from dj_digger.crate_models import CrateRecord  # noqa: E402
from dj_digger.db import REFUSED_FILE, Database  # noqa: E402
from dj_digger.models import GOT, NEW, SKIP, Track  # noqa: E402


@pytest.fixture
def music(worker, tmp_path):  # noqa: F811
    folder = tmp_path / 'Tunes'
    folder.mkdir()
    for name in ('DJ - Certain.wav', 'DJ - Looser (Extended Mix).wav', 'DJ - Only Remix (Alex Remix).wav'):
        audio(folder / name)
    worker.services.config = SimpleNamespace(scan_directories=[str(folder)])
    titles = ('Certain', 'Looser', 'Only Remix')
    tracks = [Track(title, f'https://soundcloud.com/dj/{i}', id=i, artist='DJ') for i, title in enumerate(titles, 11)]
    record = CrateRecord('https://soundcloud.com/dj/sets/new', 'New', provider_id=2)
    record.tracks = tracks
    worker.services.state.db.save_crate(record.to_json())
    return folder


def test_an_import_links_the_exact_file_without_prompting_for_the_rest(worker, music, monkeypatch):  # noqa: F811
    from dj_digger.scanner import LocalScanner
    walks, scan = [], LocalScanner.scan
    monkeypatch.setattr(LocalScanner, 'scan', lambda self, *a, **k: walks.append(1) or scan(self, *a, **k))
    before = {path.name: path.stat().st_mtime_ns for path in music.iterdir()}
    state, imported = worker.services.state, {'sources': ['https://soundcloud.com/dj/sets/new']}
    run(worker, worker.action_match_imported(imported))
    assert state.local_file('11') == str(music / 'DJ - Certain.wav')
    assert state.local_file('12') is None and state.local_file('13') is None
    assert last(worker, 'message')['args'] == [1]
    # Rescan names after a later import, but reuse the inspected recordings.
    monkeypatch.setattr('dj_digger.media.probe', lambda *args: pytest.fail('unchanged media was probed again'))
    run(worker, worker.action_match_imported(imported))
    assert len(walks) == 2
    assert not [kind for kind, _ in worker.events if kind in ('busy', 'question', 'fileSuggestions')]
    assert state.local_file('12') is None and state.get('12') == NEW
    assert before == {path.name: path.stat().st_mtime_ns for path in music.iterdir()}


def test_desktop_start_matches_closed_playlists_without_opening_a_dialog(tmp_path):
    import threading

    from dj_digger.config import AppConfig
    from dj_digger.gui.backend import Backend
    from dj_digger.services.runtime import ApplicationServices
    from dj_digger.state import TrackState

    folder = tmp_path / 'recordings'
    folder.mkdir()
    state = TrackState(tmp_path / 'state.db')
    config = AppConfig()
    config.scan_directories = [str(folder)]
    for i, title in enumerate(('Alpha', 'Beta', 'Skipped'), 1):
        audio(folder / f'DJ - {title}.wav')
        track = Track(title, '', artist='DJ', id=i, duration=100)
        record = CrateRecord(f'https://soundcloud.com/dj/sets/{i}', title, tracks=[track], provider_id=i)
        state.db.save_crate(record.to_json())
    state.set('3', SKIP, record.scope)
    finished, events = threading.Event(), []

    def emit(kind, values):
        events.append(kind)
        if kind == 'operationProgress' and values['state'] == 'finished':
            finished.set()

    backend = Backend(emit, lambda: ApplicationServices(state=state, config=config), scan_library=True)
    try:
        backend.submit('start')
        assert finished.wait(10)
        assert not {'question', 'error', 'busy', 'fileSuggestions'}.intersection(events)
        assert [state.get(str(i)) for i in range(1, 4)] == [GOT, GOT, NEW]
        assert state.get('3', record.scope) == SKIP and not state.local_file('3')
    finally:
        backend.close()
        backend.thread.join(5)


def test_a_notices_undo_takes_back_its_own_change_only(worker):  # noqa: F811
    state = worker.services.state
    tokens = []
    for key, status in (('1', GOT), ('2', SKIP), ('3', GOT)):
        tokens.append(worker.publish_decisions(state.set_many([(key, status)])))
    run(worker, worker.action_undo({'token': tokens[0]}))
    assert [state.get(key) for key in '123'] == [NEW, SKIP, GOT] and len(worker.undo) == 2
    run(worker, worker.action_undo({'token': tokens[0]}))  # a second press does nothing
    assert [state.get(key) for key in '123'] == [NEW, SKIP, GOT]
    # Changed again since: the later decision stays, and the notice says so.
    state.set_many([('2', GOT)])
    run(worker, worker.action_undo({'token': tokens[1]}))
    assert state.get('2') == GOT and 'changed again' in last(worker, 'message')['text']
    # Decided the same way again since: that later decision stays too, but a skip in one playlist is another matter.
    older = worker.publish_decisions(state.set_many([('5', GOT), ('6', GOT), ('7', GOT)]))
    newer = worker.publish_decisions(state.set_many([('6', GOT)]))
    skip = worker.publish_decisions(state.set_many([('7', SKIP)], 'A'))
    run(worker, worker.action_undo({'token': older}))
    assert [state.get(key) for key in '567'] == [NEW, GOT, NEW] and 'changed again' in last(worker, 'message')['text']
    assert state.get('7', 'A') == SKIP
    for token in (newer, skip):
        run(worker, worker.action_undo({'token': token}))
    assert state.get('6') == GOT and state.get('7', 'A') == NEW
    run(worker, worker.action_undo({}))  # Ctrl+Z still takes the latest one left
    assert state.get('3') == NEW and not worker.undo and not worker.undo_tokens


def test_a_match_respects_a_file_the_person_took_away(worker, music):  # noqa: F811
    state, imported = worker.services.state, {'sources': ['https://soundcloud.com/dj/sets/new']}
    file = str(music / 'DJ - Certain.wav')

    def again():
        run(worker, worker.action_match_imported(imported))
        return state.get('11'), state.local_file('11')
    assert again() == (GOT, file)
    detached = state.detach(['11'])
    assert again() == (GOT, None)
    state.reset_global(['11'])
    assert again() == (NEW, None)
    restarted = Database(state.db.path)
    assert restarted.is_skipped(REFUSED_FILE, '11')
    restarted.close()
    # An explicit file assignment overrides the rejection.
    linked = state.set_many([('11', GOT)], files={'11': file})
    assert again() == (GOT, file)
    # Undo gives back what was before each decision, the permission to link included.
    state.undo(linked)
    assert again() == (NEW, None)
    state.set_many([('11', GOT)])
    assert again() == (GOT, None)
    assert state.undo(detached) and again() == (GOT, file)
    # A reset alone keeps the link, but never lets the match say Owned again; a download does.
    state.reset_global(['11'])
    assert again() == (NEW, file)
    state.set_local_file('11', file)
    assert again() == (GOT, file) and not state.db.is_skipped(REFUSED_FILE, '11')
