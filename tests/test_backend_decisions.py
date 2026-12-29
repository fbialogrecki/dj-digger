"""Backend commands without a window, devices, accounts or network."""

import asyncio
import itertools
import shutil
import wave
from types import SimpleNamespace

import pytest

from dj_digger.crate_models import CrateRecord
from dj_digger.gui.backend import Backend
from dj_digger.models import GOT, NEW, SKIP, Track
from dj_digger.rows import Row
from dj_digger.services.library import LibraryService
from dj_digger.services.local_library import LocalLibrary
from dj_digger.services.operations import OperationCoordinator
from dj_digger.state import TrackState


@pytest.mark.parametrize("method,args", [("submit", ("logs",)), ("answer", ("late", {})), ("close", ())])
def test_delivery_racing_early_shutdown(monkeypatch, method, args):
    backend = Backend(lambda *_: None)
    post = backend.loop.call_soon_threadsafe

    def close_before_post(*params):
        post(lambda: backend.loop.create_task(backend._close()))
        backend.thread.join(5)
        assert backend.loop.is_closed()
        post(*params)

    with monkeypatch.context() as patch:
        patch.setattr(backend.loop, "call_soon_threadsafe", close_before_post)
        getattr(backend, method)(*args)
    getattr(backend, method)(*args)  # Another queued event after shutdown.


def test_overlapping_close_requests_run_teardown_once(monkeypatch):
    backend = Backend(lambda *_: None)
    closed = []
    monkeypatch.setattr(backend.youtube, "close", lambda: closed.append(True))

    def close_twice():
        backend.close()
        backend.close()

    backend.loop.call_soon_threadsafe(close_twice)
    backend.thread.join(5)
    assert backend.loop.is_closed()
    assert closed == [True]


def test_open_loop_scheduling_errors_propagate(monkeypatch, worker):
    def fail(*args):
        raise RuntimeError("scheduling failed")

    with monkeypatch.context() as patch:
        patch.setattr(worker.loop, "call_soon_threadsafe", fail)
        with pytest.raises(RuntimeError, match="scheduling failed"):
            worker.submit("logs")


@pytest.fixture
def worker(tmp_path):
    events = []
    backend = Backend(lambda kind, values: events.append((kind, values)))
    backend.ready.wait()
    state = TrackState(tmp_path / 'db')
    backend.services = SimpleNamespace(operations=OperationCoordinator(), state=state, library=LibraryService(state), io=asyncio.to_thread,
                                       player=SimpleNamespace(ended=False, loaded=None))
    backend.services.current_player = backend.services.player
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


def audio(path):
    if not shutil.which('ffprobe'):
        pytest.skip('ffprobe required for media inspection')
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, 44100, 0, 'NONE', ''))
        stream.writeframes(bytes(8820))
    return str(path)


def last(worker, kind):
    return next(value for event, value in reversed(worker.events) if event == kind)


def test_linked_playback_and_prefetch_reuse_only_current_metadata(worker, tmp_path, monkeypatch):
    from dj_digger import local_audio
    from dj_digger.media import signature

    path = tmp_path / 'linked.wav'
    path.write_bytes(b'original')
    track = Track('Tune', '', id=1, local_path=str(path))
    db = worker.services.state.db
    probes = []

    def probe(file, cancel=None):
        probes.append(file)
        return {'signature': signature(file), 'duration': 2, 'artwork': []}

    monkeypatch.setattr(local_audio, 'probe', probe)
    monkeypatch.setattr(local_audio, 'LocalSource', lambda _: SimpleNamespace())
    assert run(worker, worker.prepare_track(track)).stream.duration == 2
    assert probes == [path]
    mark = signature(path)
    row = db.register_media(str(path), mark)
    db.update_media_metadata(row['id'], mark, {'signature': mark, 'duration': 1, 'artwork': []})
    assert run(worker, worker.prepare_track(track)).stream.duration == 1
    pending = SimpleNamespace(track=track, generation=worker.play_generation)
    prepared, _ = run(worker, worker.prefetch(pending))
    assert prepared.stream.duration == 1 and probes == [path]

    path.write_bytes(b'changed')
    assert run(worker, worker.prepare_track(track)).stream.duration == 2
    assert probes == [path, path]

    row.update(signature=signature(path), metadata_json='{')
    monkeypatch.setattr(db, 'media_many', lambda keys, by_path: {str(path): row})
    assert run(worker, worker.prepare_track(track)).stream.duration == 2
    assert probes == [path] * 3


def test_provider_assignment_replacement_detach_and_reopen(worker, tmp_path):
    track = Track('Tune', '', provider='spotify', provider_track_id='x')
    record = CrateRecord('spotify:A', 'P', tracks=[track], provider='spotify')
    worker.record = record
    worker.rows = [Row(0, track, [])]
    state = worker.services.state
    state.db.save_crate(record.to_json())
    selection = {'generation': 0, 'keys': [track.key]}
    state.set(track.key, SKIP, record.scope)
    for name in ('bad.mp3', 'bad.txt'):
        path = tmp_path / name
        path.write_text('broken')
        run(worker, worker.action_assign_file(dict(selection, path=str(path))))
        assert last(worker, 'ownedError')['code'] == 'invalid_file'
        assert state.local_file(track.key) is None and not state.db.media_many([str(path)], by_path=True)
    with pytest.raises(ValueError, match='nothing to stream'):
        run(worker, worker.prepare_track(track))
    first = audio(tmp_path / 'one.wav')
    second = audio(tmp_path / 'two.wav')
    run(worker, worker.action_assign_file(dict(selection, path=first)))
    patch = last(worker, 'rowPatch')['patches'][track.key]
    assert patch['assigned'] and patch['manual'] and patch['path'] == first
    assert patch['playable'] and patch['analyzable'] and patch['exportable'] and patch['status'] == GOT
    row = state.db.media_many([first], by_path=True)[first]
    state.db.save_analysis(row['id'], row['signature'], 'fixture', {'bpm': 128, 'key': 'Cm'})
    run(worker, worker.refresh_rows())
    shown = last(worker, 'rows')['rows'][0]
    assert shown['key'] == track.key and shown['bpm'] == 128 and shown['keySignature'] == 'Cm'
    restored = LibraryService(TrackState(state.db.path)).load(record.source).tracks[0]
    assert (restored.key, restored.bpm, restored.key_signature, restored.local_path) == (track.key, 128, 'Cm', first)
    run(worker, worker.action_assign_file(dict(selection, path=second)))
    assert worker.playable(track).local_path == second
    run(worker, worker.action_detach_file(selection))
    assert state.local_file(track.key) is None and state.get(track.key) == GOT
    assert (tmp_path / 'two.wav').exists()
    for expected in [second, first, None]:
        run(worker, worker.action_undo({}))
        assert state.local_file(track.key) == expected
    assert state.get(track.key, record.scope) == SKIP and not state.observe_file(track.key).manual


@pytest.mark.parametrize("replacement, old_name", [(False, "free"), (True, "reused"), (False, "offline")])
def test_undo_follows_renamed_assignment(worker, tmp_path, replacement, old_name):
    state = worker.services.state
    library = LocalLibrary(state.db, state=state)
    record = CrateRecord('A', 'List', [Track('One', '', id=1)])
    state.db.save_crate(record.to_json())
    run(worker, worker.action_load({'source': 'A'}))
    selection = {'generation': worker.generation, 'keys': ['1']}
    old = tmp_path / 'old.wav'
    run(worker, worker.action_assign_file(dict(selection, path=audio(old))))
    original = library.register(old)
    if replacement:
        run(worker, worker.action_assign_file(dict(selection, path=audio(tmp_path / 'other.wav'))))
    else:
        run(worker, worker.action_detach_file(selection))
    moved = library.rename(original, 'moved')
    if old_name == "reused":
        old.write_bytes(b'unrelated')
        assert library.register(old).local_id != original.local_id
    elif old_name == "offline":
        moved.rename(tmp_path / 'offline.wav')
    run(worker, worker.action_undo({}))
    assert state.local_file('1') == str(moved)
    assert worker.rows[0].track.local_path == str(moved)
    state.db.close()
    reopened = TrackState(state.db.path)
    try:
        assert reopened.get('1') == GOT and reopened.is_manual('1')
        assert reopened.local_file('1') == reopened.db.media(original.local_id)['path'] == str(moved)
        assert LibraryService(reopened).load('A').tracks[0].local_path == str(moved)
    finally:
        reopened.db.close()


def test_folder_preview_requires_confirmation_and_preserves_later_decisions(worker, tmp_path):
    tracks = [Track(name, '', artist='DJ', id=i) for i, name in enumerate(
        ['Match', 'Two files', 'Missing', 'Loose title', 'Late'], 1)]
    worker.rows = [Row(i, t, []) for i, t in enumerate(tracks)]
    folder = tmp_path / 'selection'
    folder.mkdir()
    nested = folder / 'nested'
    nested.mkdir()
    for entry in ['nested/DJ - Match.wav', 'DJ - Two files.wav', 'nested/DJ - Two files.wav', 'Loose title.wav']:
        audio(folder / entry)
    state = worker.services.state
    other = audio(tmp_path / 'DJ - Missing.wav')
    state.db.upsert_local_files([(other, 1, 'djmissing')])
    values = {'generation': 0, 'keys': [track.key for track in tracks], 'folder': str(folder)}
    run(worker, worker.action_scan_owned(values))
    result = last(worker, 'ownedMatches')
    assert (result['matched'], result['ambiguous'], result['missing']) == (1, 2, 2)
    assert not state.db.all_track_local_files() and not state.db.all_track_statuses()
    run(worker, worker.action_discard_owned(result))
    run(worker, worker.action_apply_owned(result))
    assert last(worker, 'ownedError')['code'] == 'stale' and not state.db.all_track_statuses()
    run(worker, worker.action_scan_owned(values))
    result = last(worker, 'ownedMatches')
    state.set('5', SKIP, worker.view_scope())
    run(worker, worker.action_apply_owned(result))
    assert state.db.all_track_local_files() == {'1': str(nested / 'DJ - Match.wav')}
    assert all(state.get(str(i)) == GOT for i in range(1, 5))
    assert state.get('5', worker.view_scope()) == SKIP and state.get('5') == NEW
    run(worker, worker.action_undo({}))
    assert not state.db.all_track_statuses() and not state.db.all_track_local_files()
    run(worker, worker.action_scan_owned(values))
    (nested / 'DJ - Match.wav').write_bytes(b'replaced')
    run(worker, worker.action_apply_owned(last(worker, 'ownedMatches')))
    assert last(worker, 'ownedError')['code'] == 'invalid_file' and not state.db.all_track_statuses()


def test_scan_started_before_a_manual_decision_cannot_reattach(worker):
    from dj_digger.scanner import LocalMatch

    state = worker.services.state
    state.set_many([('1', GOT)], 'A', files={'1': '/disconnected/manual.wav'})
    worker.services.config = SimpleNamespace(scan_directories=[])
    scanner = SimpleNamespace(scan=lambda **kwargs: state.detach(['1'], 'A'),
                              match_track=lambda track: LocalMatch('/late.wav', True),
                              had_stale_match=lambda track: False)
    worker.services.library.scanner = lambda directories: scanner
    run(worker, worker.action_scan({}))
    assert state.local_file('1') is None
    scanner.scan = lambda **kwargs: state.set('1', SKIP, 'A')
    run(worker, worker.action_scan({}))
    assert state.local_file('1') is None and state.get('1', 'A') == SKIP


def test_reimport_between_token_check_and_skip_commit_is_rejected(worker, monkeypatch):
    state = worker.services.state
    db = state.db
    db.save_crate(worker.record.to_json())
    worker.play_queue = worker.capture_queue({'generation': 0, 'keys': ['1']})
    worker.playback = True
    token = worker.queue_position_token()
    apply_decisions = db.apply_decisions

    def reimport(*args, **kwargs):
        db.delete_crate(worker.record.source)
        db.save_crate(worker.record.to_json())
        return apply_decisions(*args, **kwargs)

    monkeypatch.setattr(db, 'apply_decisions', reimport)
    before = state.observe_file('1')
    assert not run(worker, worker.mark_queue_skip(token))
    assert state.observe_file('1') == before and not worker.undo
    assert state.get('1', worker.record.scope) == NEW
    db.close()
    assert TrackState(state.db.path).get('1', worker.record.scope) == NEW


def test_mixed_folder_confirmation_includes_native_media_once_and_undo_restores_skips(worker, tmp_path):
    state = worker.services.state
    folder = tmp_path / 'matches'
    folder.mkdir()
    original = tmp_path / 'DJ - Native.wav'
    original.write_bytes(b'original')
    native = worker.local.register(original)
    # A same-name file in the chosen folder must never replace a native media identity.
    (folder / original.name).write_bytes(b'different')
    linked = Track('Manual', '', provider='spotify', provider_track_id='x')
    missing = Track('No match', '', provider='tidal', provider_track_id='y')
    source = 'local-playlist:mixed'
    tracks = [native, linked, missing, native]
    state.db.save_local_playlist(source, 'Mixed', tracks, preserve_duplicates=True)
    state.set_many([(linked.key, GOT)], source, files={linked.key: 'offline.wav'})
    state.set(native.key, SKIP)  # folder overlay
    state.set(missing.key, SKIP, 'other')
    worker.record = worker.services.library.load(source)
    worker.rows = [Row(i, track, []) for i, track in enumerate(worker.record.active_tracks)]
    values = {'generation': 0, 'keys': [track.key for track in tracks], 'folder': str(folder)}
    run(worker, worker.action_mark(dict(values, status=SKIP)))
    run(worker, worker.action_scan_owned(values))
    result = last(worker, 'ownedMatches')
    assert (result['matched'], result['ambiguous'], result['missing']) == (2, 0, 1)
    assert all(state.get(key, source) == SKIP for key in values['keys'])
    run(worker, worker.action_apply_owned(result))
    assert len(worker.undo) == 2 and len(worker.undo[-1]) == 3
    assert all(state.get(key, source) == GOT for key in values['keys'])
    assert state.get(native.key) == SKIP and state.get(missing.key, 'other') == SKIP
    assert state.db.all_track_local_files() == {linked.key: 'offline.wav'}
    assert state.is_manual(linked.key) and state.db.media(native.local_id)['path'] == str(original)
    run(worker, worker.action_apply_owned(result))
    assert last(worker, 'ownedError')['code'] == 'stale' and len(worker.undo) == 2
    run(worker, worker.action_undo({}))
    assert all(state.get(key, source) == SKIP for key in values['keys'])
    assert state.get(native.key, 'other') == NEW
    run(worker, worker.action_mark(dict(values, status=NEW)))
    assert state.get(linked.key, source) == GOT and state.local_file(linked.key) == 'offline.wav'
    assert state.get(native.key, source) == NEW and state.get(native.key) == SKIP
    run(worker, worker.action_undo({}))
    run(worker, worker.action_undo({}))
    assert not worker.undo and state.get(native.key, source) == NEW
    assert state.get(linked.key, source) == GOT and state.is_manual(linked.key)


@pytest.mark.parametrize('during_commit', [False, True])
def test_folder_confirmation_cannot_mark_a_recreated_playlist(worker, tmp_path, monkeypatch, during_commit):
    state = worker.services.state
    state.db.save_crate(worker.record.to_json())
    run(worker, worker.action_scan_owned(dict(generation=0, keys=['1'], folder=str(tmp_path))))
    result = last(worker, 'ownedMatches')
    apply_decisions = state.db.apply_decisions

    def reimport(*args, **kwargs):
        state.db.delete_crate(worker.record.source)
        state.db.save_crate(worker.record.to_json())
        if args:
            return apply_decisions(*args, **kwargs)

    if during_commit:
        monkeypatch.setattr(state.db, 'apply_decisions', reimport)
    else:
        reimport()
    run(worker, worker.action_apply_owned(result))
    assert state.get('1') == NEW and not worker.undo
    assert last(worker, 'ownedError')['code'] == 'stale'


def test_folder_confirmation_preserves_an_existing_nonmanual_link(worker, tmp_path):
    state = worker.services.state
    worker.record = None
    state.set_local_file('1', 'download.wav')
    run(worker, worker.action_scan_owned(dict(generation=0, keys=['1'], folder=str(tmp_path))))
    run(worker, worker.action_apply_owned(last(worker, 'ownedMatches')))
    assert state.local_file('1') == 'download.wav' and not state.is_manual('1')


def test_analysis_preferences_refresh_assigned_player_and_rows(worker, tmp_path, monkeypatch):
    from dj_digger.config import AppConfig
    from dj_digger.media import signature

    db = worker.services.state.db
    config = worker.services.config = AppConfig(tmp_path / 'config.json')
    path = tmp_path / 'track.wav'
    path.write_bytes(b'fixture')
    local = worker.local.register(path)
    assigned = Track('assigned', '', id=5, bpm=77)
    worker.services.state.set_local_file(assigned.key, path)
    worker.record = CrateRecord('A', 'List', [assigned, Track('other', '', id=6, bpm=64)])
    db.save_crate(worker.record.to_json())
    worker.rows = [Row(i, t, []) for i, t in enumerate(worker.record.tracks)]
    worker.services.player.loaded = SimpleNamespace(track=assigned)
    worker.publish_now_playing()
    assert last(worker, 'nowPlaying')['bpm'] == 77
    db.save_analysis(local.local_id, signature(path), 'test', {'bpm': 64, 'key': 'Cm'})
    run(worker, worker.refresh_rows())
    assert last(worker, 'nowPlaying')['bpm'] == 64
    monkeypatch.setattr(db, 'media_many', lambda *_a, **_kw: pytest.fail('unnecessary reload'))
    config.analysis_bpm_min = 110
    worker.refresh_analysis_values()
    assert [r['bpm'] for r in last(worker, 'rows')['rows']] == [128, 64]
    assert last(worker, 'nowPlaying')['bpm'] == 128
    worker.rows = []
    config.analysis_bpm_min = 60
    worker.refresh_analysis_values()
    assert last(worker, 'nowPlaying')['bpm'] == 64
    assert assigned.bpm == 77


def test_scan_owned_keeps_conflicting_occurrences_until_matching(worker, tmp_path):
    from dj_digger.services.playlist_csv import import_playlist_csv

    path = tmp_path / 'playlist.csv'
    path.write_text('Title,Artist,ID\nOne,DJ,1\nTwo,DJ,1\n')
    state = worker.services.state
    worker.record = import_playlist_csv(state.db, path, 'tidal')
    worker.rows = [Row(i, t, []) for i, t in enumerate(worker.record.active_tracks)]
    for name in ('One', 'Two'):
        audio(tmp_path / f'DJ - {name}.wav')
    run(worker, worker.action_scan_owned(dict(generation=0, keys=['tidal:1'], folder=str(tmp_path))))
    result = last(worker, 'ownedMatches')
    assert (result['matched'], result['ambiguous'], result['missing']) == (0, 1, 0)
    run(worker, worker.action_apply_owned(result))
    assert state.get('tidal:1') == GOT and not state.local_file('tidal:1')


def test_published_rows_keep_occurrence_metadata_and_actions(worker, monkeypatch):
    from unittest.mock import Mock

    from dj_digger.gui import backend

    names = Mock(wraps=backend.key_names)
    scope = Mock(wraps=worker.view_scope)
    monkeypatch.setattr(backend, 'key_names', names)
    monkeypatch.setattr(worker, 'view_scope', scope)
    tracks = [
        Track('Original', '', id=1, key_signature='Am', purchase_url='https://artist.bandcamp.com/track/a'),
        Track('Dub', '', id=1, purchase_url='https://hypeddit.com/track/abc'),
        Track('Hub', '', id=2, purchase_url='https://armada.lnk.to/track'),
        Track('Direct', '', id=3, downloadable=True, has_downloads_left=True),
        Track('Unsafe', '', id=4, purchase_url='file:///not-a-link'),
        Track('Local', '', local_id='1', local_path='one.wav'),
        Track('Empty', '', id=5),
    ]
    worker.record.tracks = tracks
    run(worker, worker.publish(tracks, 'List', worker.generation))
    rows = last(worker, 'view')['rows']
    scope.assert_called_once_with()
    names.assert_called_once_with('Am')
    assert [r['stores'] for r in rows] == ['bandcamp', 'gate', 'smartlink', 'soundcloud', 'no-link', 'no-link', 'no-link']
    assert [r['downloadable'] for r in rows] == [False, True, False, True, False, False, False]
    assert [(r['title'], r['camelot']) for r in rows[:2]] == [('Original', '8A'), ('Dub', '')]
    assert rows[5]['path'] == 'one.wav' and rows[5]['analyzable']
    assert rows == [worker.row_value(row) for row in worker.rows]


def test_mixed_row_positions_links_and_preview_revision(worker):
    valid = Track('Valid', 'https://soundcloud.com/a/one', id=1)
    spoof = Track('Spoof', 'https://soundcloud.com.evil/a/one', id=1)
    local = Track('Local', '', local_id='1')
    identifier = 'a' * 22
    remote = Track('Spotify', f'https://open.spotify.com/track/{identifier}',
                   provider='spotify', provider_track_id=identifier)
    no_id = Track('Link only', 'https://soundcloud.com/a/two')
    worker.record.tracks = [valid, local, spoof, remote]
    state = worker.services.state
    state.set_many([('1', SKIP)], worker.record.scope)

    run(worker, worker.publish([remote, valid, spoof, local, no_id, valid], 'List', worker.generation))
    rows = last(worker, 'view')['rows']
    assert [r['position'] for r in rows] == [4, 1, 3, 2, 5, 6]
    assert [r['status'] for r in rows] == [NEW, SKIP, SKIP, NEW, NEW, SKIP]
    assert [r['openable'] for r in rows] == [True, True, False, False, True, True]
    assert [r['publishable'] for r in rows] == [False, True, False, False, False, True]
    assert not any(rows[0][field] for field in ('playable', 'path', 'local', 'assigned', 'analyzable', 'exportable'))
    state.set_local_file(remote.key, 'other.wav')
    fields = worker.file_fields(worker.rows[0])
    assert not fields['playable'] and not fields['path']


@pytest.mark.parametrize("during", ["selection", "commit"])
@pytest.mark.parametrize("action", ["mark", "reset_global", "detach_file"])
def test_decisions_and_queue_reject_a_replacement_at_the_same_url(worker, monkeypatch, during, action):
    from dj_digger.models import Crate
    from dj_digger.services.collection import CollectionService

    state = worker.services.state
    service = CollectionService(lambda: state.db)
    source = 'https://soundcloud.com/artist/sets/mix'
    tracks = [worker.rows[0].track]
    worker.record = service.remember(Crate(source, tracks))
    selection = {'generation': 0, 'keys': ['1']}
    worker.play_queue = worker.capture_queue(selection)
    worker.playback = True
    token = worker.queue_position_token()
    state.set_many([('1', GOT)], worker.record.scope, files={'1': 'pinned.wav'})
    obj, name = (worker, "targets") if during == "selection" else (state.db, "apply_decisions")
    original = getattr(obj, name)

    def replace_list(*args, **kwargs):
        service.remember(Crate(source, tracks, provider_id=42))
        state.db.delete_crate(source)
        service.remember(Crate(source, tracks, provider_id=43))
        return original(*args, **kwargs)

    monkeypatch.setattr(obj, name, replace_list)
    run(worker, getattr(worker, 'action_' + action)(dict(selection, status=SKIP)))
    assert not run(worker, worker.mark_queue_skip(token))
    assert state.get('1', 'soundcloud:43') == GOT
    assert state.local_file('1') == 'pinned.wav' and state.is_manual('1')
    assert not worker.undo


def test_refresh_during_load_cannot_replace_the_new_playlist(worker, monkeypatch):
    record = CrateRecord('B', 'Next', [Track('Two', '', id=2)])
    worker.services.state.db.save_crate(record.to_json())

    async def interleave():
        entered, release = asyncio.Event(), asyncio.Event()
        overlay = worker.overlay_stores

        async def hold(tracks):
            if tracks[0].id == 2:
                entered.set()
                await release.wait()
            else:
                release.set()
                await load
            return await overlay(tracks)

        monkeypatch.setattr(worker, 'overlay_stores', hold)
        load = asyncio.create_task(worker.action_load({'source': 'B'}))
        await entered.wait()
        await worker.refresh_rows()
        await load

    run(worker, interleave())
    assert worker.record.source == 'B'
    assert [row.track.key for row in worker.rows] == ['2']
    assert worker.events[-1][0] == 'view'


def test_reload_keeps_duplicate_metadata_linked_to_source_positions(worker):
    tracks = [Track('First', '', id=1), Track('New', '', id=2), Track('Last', '', id=1)]
    record = CrateRecord('A', 'List', tracks, new_track_keys=['2'])
    worker.services.state.db.save_crate(record.to_json())
    run(worker, worker.action_load({'source': 'A'}))
    run(worker, worker.refresh_rows())
    assert [(r.position, r.track.title) for r in worker.rows] == [(1, 'New'), (0, 'First'), (2, 'Last')]
    assert worker.rows[1].track is not worker.rows[2].track
    record.tracks.insert(0, Track('Inserted', '', id=3))
    worker.services.state.db.save_crate(record.to_json())
    refreshed = run(worker, worker.reloaded(worker.rows[1:], worker.record))
    assert [r.track.title for r in refreshed] == ['First', 'Last']


def test_refresh_does_not_create_an_audio_player(worker, tmp_path):
    from dj_digger.config import AppConfig
    from dj_digger.services.runtime import ApplicationServices

    worker.services = ApplicationServices(state=worker.services.state, config=AppConfig(tmp_path / 'prefs'))
    run(worker, worker.refresh_rows())
    worker.refresh_analysis_values()
    worker.services.browser_link = SimpleNamespace(publish_player=lambda _: None)
    run(worker, worker.action_look({}))
    assert worker.services._player is None


def test_analysis_keeps_first_path_order_and_counts_each_file_once(worker, tmp_path, monkeypatch):
    first, second = tmp_path / 'one.wav', tmp_path / 'two.wav'
    worker.rows = [Row(i, Track('Track', '', id=i + 1, local_path=str(path)), [])
                   for i, path in enumerate([first, second, first])]
    worker.rows.append(worker.rows[0])
    calls = []

    async def analyze(paths, **kwargs):
        calls.append(paths)

    monkeypatch.setattr(worker, 'analyze_paths', analyze)
    run(worker, worker.action_analyze({'generation': 0, 'keys': ['3', '2', '1']}))
    assert calls == [(first, second)]


def test_status_commands_need_only_keys_and_leave_row_snapshots_to_workers(worker, monkeypatch):
    def no_copy(*args):
        pytest.fail('A status-only command copied the track')

    monkeypatch.setattr(Track, '__deepcopy__', no_copy, raising=False)
    selection = {'generation': worker.generation, 'keys': ['1']}
    run(worker, worker.action_mark(dict(selection, status=GOT)))
    run(worker, worker.action_reset_global(selection))
    assert worker.services.state.get('1') == NEW
    run(worker, worker.action_undo({}))
    assert worker.services.state.get('1') == GOT


def test_full_source_order_needs_no_position_index(worker, monkeypatch):
    def unexpected(record):
        pytest.fail('A complete playlist in source order built a key index')

    monkeypatch.setattr(worker, 'source_positions', unexpected)
    for source in ('A', 'local-playlist:one'):
        worker.record = CrateRecord(source, 'List')
        run(worker, worker.publish([], 'List', worker.generation))
        assert not last(worker, 'view')['rows']
        worker.record.tracks = [Track('A', '', id=1), Track('B', '', id=1), Track('Local', '', local_id='1')]
        tracks = worker.record.active_tracks
        run(worker, worker.publish(tracks, 'List', worker.generation))
        assert [r['position'] for r in last(worker, 'view')['rows']] == [1, 2, 3]
        tracks.clear()
        assert len(worker.record.tracks) == 3


def test_row_file_flags_match_track_capabilities(worker):
    for provider, path in itertools.product(('soundcloud', 'local', 'tidal', 'spotify', 'youtube', 'youtube_music'),
                                            (None, 'song.wav')):
        track = Track('Tune', '', provider=provider, provider_track_id='x', local_path=path,
                      local_id='1' if provider == 'local' else None, downloadable=True, has_downloads_left=True)
        fields, caps = worker.file_fields(Row(0, track, [])), track.capabilities
        assert (fields['analyzable'], fields['exportable'], fields['downloadable']) == (
            caps.analysis, caps.export, caps.download), (provider, path)


def test_stale_folder_selection_cannot_use_another_recording(worker, tmp_path, monkeypatch):

    worker.record, worker.folder = None, tmp_path
    old = tmp_path / 'old.wav'
    old.write_bytes(b'original')
    original = worker.local.register(old)
    worker.rows = [Row(0, original, [])]
    values = dict(generation=0, keys=[original.key], selected=True)
    assert worker.playable(original).local_path == str(old)
    worker.local.rename(original, 'new')
    old.write_bytes(b'unrelated')
    other = worker.local.register(old)
    assert other.local_id != original.local_id
    assert worker.playable(original).local_path is None
    assert worker.playable(other).local_path == str(old)

    async def analyze(paths, **kwargs):
        assert not paths

    monkeypatch.setattr(worker, 'analyze_paths', analyze)
    run(worker, worker.action_analyze(values))
    run(worker, worker.action_export(values))
    assert old.read_bytes() == b'unrelated'


def test_registered_link_after_rename_remains_playable(worker, tmp_path):
    from conftest import make_symlink

    old = tmp_path / 'old.wav'
    old.write_bytes(b'original')
    original = worker.local.register(old)
    new = worker.local.rename(original, 'new')
    link = make_symlink(tmp_path / 'link.wav', new)
    current = worker.local.register(link)
    assert current.local_id == original.local_id
    assert worker.playable(current).local_path == str(link)
    assert worker.playable(original).local_path is None
