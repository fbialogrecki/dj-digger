"""Remote playback on the real backend loop, with an isolated state and a silent device."""

import asyncio
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_backend_decisions import run, worker  # noqa: F401

from dj_digger.config import AppConfig
from dj_digger.crate_models import CrateRecord
from dj_digger.models import GOT, SKIP, Track
from dj_digger.rows import Row
from dj_digger.services.accounts import AccountService
from dj_digger.services.playback import Prepared, Stream
from dj_digger.webext.link import player_command


@pytest.fixture
def remote(worker, tmp_path, monkeypatch):  # noqa: F811
    services = worker.services
    services.config = AppConfig(tmp_path / 'preferences.json')
    services.accounts = AccountService(services.config, None, nullcontext)
    frames = []
    services.browser_link = SimpleNamespace(publish_player=frames.append)
    worker.frames = frames
    worker.rows = [Row(i, Track(f'Track {i}', '', id=i + 1, local_path='fixture.wav'), []) for i in range(3)]
    p = services.player
    p.position, p.duration = 0, 100
    p.playing = False
    p.take_event = lambda: None
    p.heard = lambda: 0
    p.kicks = lambda: (0, 0, [])
    p.pause = lambda: setattr(p, 'playing', False)
    p.play = lambda: setattr(p, 'playing', True)
    p.seek = lambda value: setattr(p, 'position', value)

    def unload():
        p.pause()
        p.loaded = None

    def load(track, *args):
        p.loaded = SimpleNamespace(track=track, stream=args[0])
        p.ended = False
        return p.loaded

    p.unload, p.load = unload, load
    prepare = worker.prepare_track

    async def prepare_fixture(track):
        if track.provider != 'soundcloud' and not track.local_path:
            return await prepare(track)
        return await asyncio.sleep(0, Prepared(track, Stream('fixture', duration=100)))

    worker.prepare_track = prepare_fixture
    worker.load_waveform = worker.load_artwork = lambda *args: asyncio.sleep(0)
    monkeypatch.setattr('dj_digger.gui.backend.BROWSER_DEBOUNCE', 0)
    run(worker, worker.action_play(dict(generation=0, keys=['1'])))
    yield worker

    async def close():
        worker.closing = True
        worker.ticker.cancel()
        await asyncio.gather(worker.ticker, *worker.tasks, return_exceptions=True)

    run(worker, close())


def command(remote, op, **values):
    return remote.action_remote(player_command(dict(op=op, **values)))


def test_confirmed_start_idempotent_pause_and_saved_opt_out(remote):
    async def exercise():
        config = remote.services.config
        player = remote.services.player
        state = remote.browser_state
        playback = state['playbackId']
        start = state['startedAt']
        assert state['mutualPause'] and state['playing'] and abs(start - time.time() * 1000) < 5000
        await command(remote, 'seek', fraction=.2)
        assert remote.browser_state['startedAt'] == start
        await command(remote, 'pause', startedAt=start)
        await command(remote, 'pause', startedAt=start)
        assert not player.playing and remote.browser_state['position'] == 20
        await command(remote, 'toggle')
        assert remote.browser_state['startedAt'] > start
        assert remote.browser_state['playbackId'] == playback
        await command(remote, 'pause', startedAt=start)
        assert player.playing
        assert await remote.io(remote.services.accounts.save_preferences, {'mutual_pause': False})
        remote.publish_browser()
        await command(remote, 'pause', startedAt=remote.started_at)
        assert player.playing and not remote.browser_state['mutualPause']
        assert not (await remote.io(AppConfig, config.path)).mutual_pause
        async with asyncio.timeout(2):
            while not remote.frames or remote.frames[-1]['at'] != remote.browser_state['at'] or remote.frames[-1].get('mutualPause'):
                await asyncio.sleep(.01)
        assert remote.frames[-1] == remote.browser_state

    run(remote, exercise())


def test_paused_token_renews_and_skip_follows_the_original_playlist(remote):
    async def exercise():
        state = remote.services.state
        scope = remote.play_queue.scope
        await command(remote, 'toggle')
        token = remote.browser_state['skipToken']
        playback = remote.browser_state['playbackId']
        remote.queue_token = token, time.monotonic() - 1
        async with asyncio.timeout(2):
            while remote.browser_state['skipToken'] == token:
                await asyncio.sleep(.01)
        await command(remote, 'skip-track', token=token)
        assert remote.browser_state['playbackId'] == playback
        assert remote.play_queue.index == 0 and not remote.undo
        assert 'skippedToken' not in remote.browser_state
        remote.record = CrateRecord('B', 'Other', provider_id=2)
        token = remote.browser_state['skipToken']
        await asyncio.gather(*(command(remote, 'skip-track', token=token) for _ in range(2)))
        assert remote.play_queue.index == 1 and len(remote.undo) == 1
        assert state.get('1', scope) == SKIP and state.get('1', remote.record.scope) != SKIP
        assert remote.browser_state['skipToken'] != token
        await command(remote, 'next')
        assert state.get('2', scope) != SKIP and remote.play_queue.index == 2
        assert remote.browser_state['skippedToken'] == token
        last = remote.browser_state['skipToken']
        await command(remote, 'skip-track', token=last)
        assert remote.browser_state['skippedToken'] == last
        assert state.get('3', scope) == SKIP and remote.play_queue is None
        assert not remote.services.player.loaded and not remote.browser_state.get('skipToken')
        await remote.action_undo({})
        assert state.get('3', scope) != SKIP and not remote.services.player.playing

    run(remote, exercise())


@pytest.mark.parametrize('duplicate', [False, True])
def test_seeks_stay_with_the_loaded_occurrence(remote, duplicate):
    remote.services.client = SimpleNamespace(session=None)

    async def exercise():
        p = remote.services.player
        if duplicate:
            await remote.action_transport({'operation': 'stop'})
            remote.rows[1] = Row(1, remote.rows[0].track, [])
            await remote.action_play(dict(generation=0, keys=['1']))
        old = remote.browser_state['playbackId']
        entered, release = asyncio.Event(), asyncio.Event()
        io = remote.io

        async def hold(function, *args, **kwargs):
            if function == p.load:
                entered.set()
                await release.wait()
            return await io(function, *args, **kwargs)

        remote.io = hold
        moving = asyncio.create_task(command(remote, 'next'))
        await entered.wait()
        seek = asyncio.create_task(command(remote, 'seek', fraction=.81))
        await asyncio.sleep(0)
        await remote.action_transport(dict(operation='seek', value=42))
        await remote.action_transport(dict(operation='nudge', value=5))
        release.set()
        await asyncio.gather(moving, seek)
        assert remote.play_queue.index == 1 and p.position == remote.seeks == 0
        current = remote.browser_state['playbackId']
        assert old != current
        await command(remote, 'seek', fraction=.81, playbackId=old)
        assert p.position == 0
        await command(remote, 'seek', fraction=.17, playbackId=current)
        assert p.position == 17 and remote.browser_state['playbackId'] == current

    run(remote, exercise())


def test_seek_during_start_uses_new_load_before_queue_is_published(remote):
    async def exercise():
        p = remote.services.player
        old = remote.browser_state['playbackId']
        pending = []
        io = remote.io

        async def hold(function, *args, **kwargs):
            if function == p.play:
                remote.publish_browser()
                current = remote.browser_state['playbackId']
                assert current != old and not remote.play_queue
                for target, fraction in [(current, .23), (old, .81)]:
                    pending.append(asyncio.create_task(command(remote, 'seek', fraction=fraction, playbackId=target)))
                await asyncio.sleep(0)
            return await io(function, *args, **kwargs)

        remote.io = hold
        await command(remote, 'next')
        await asyncio.gather(*pending)
        assert p.position == 23 and remote.seeks == 1

    run(remote, exercise())


def test_skip_receipt_survives_coalesced_browser_updates(remote, monkeypatch):
    monkeypatch.setattr('dj_digger.gui.backend.BROWSER_DEBOUNCE', 60)

    async def exercise():
        token = remote.browser_state['skipToken']
        await command(remote, 'skip-track', token=token)
        await command(remote, 'next')
        remote.browser_timer.cancel()
        frame = remote.browser_state
        remote.flush_browser()
        async with asyncio.timeout(2):
            while not remote.frames or remote.frames[-1] is not frame:
                await asyncio.sleep(.01)
        assert remote.frames[-1]['skippedToken'] == token
        assert remote.frames[-1]['skipToken'] != token

    run(remote, exercise())


def test_skip_exhausts_unavailable_tail(remote):
    async def unavailable(track):
        raise ValueError()

    remote.prepare_track = unavailable
    run(remote, command(remote, 'skip-track', token=remote.browser_state['skipToken']))
    assert [v['position'] for k, v in remote.events if k == 'queueUnavailable'] == [2, 3]
    assert not remote.services.player.loaded and remote.play_queue is None


@pytest.mark.parametrize('change_again', [False, True])
def test_replacement_while_prepared_track_waits_for_player(remote, change_again):
    async def exercise():
        state = remote.services.state
        ready, stale = asyncio.Event(), []
        prepare = remote.prepare_track

        async def prepared(track):
            result = await prepare(track)
            if track.key == '2' and (not stale or change_again):
                if stale:
                    assert not remote.player_lock.locked()
                    await remote.io(state.set_many, [('2', GOT)], files={'2': 'third.wav'})
                result.source = Mock()
                stale.append(result.source)
                ready.set()
            return result

        remote.prepare_track = prepared
        async with remote.player_lock:
            pending = asyncio.create_task(command(remote, 'next'))
            await ready.wait()
            await remote.io(state.set_many, [('2', GOT)], files={'2': 'new.wav'})
        await pending
        loaded = remote.services.player.loaded.track
        if change_again:
            assert loaded.key == '3' and len(stale) == 2
            assert [v['position'] for k, v in remote.events if k == 'queueUnavailable'] == [2]
        else:
            assert loaded.local_path == 'new.wav' and len(stale) == 1
        for source in stale:
            source.close.assert_called_once_with()

    run(remote, exercise())


@pytest.mark.parametrize('claimed', [False, True])
def test_stop_during_prefetch_session_check_never_opens_stream(remote, claimed):
    async def exercise():
        entered, release = asyncio.Event(), threading.Event()

        def pin(client):
            remote.loop.call_soon_threadsafe(entered.set)
            assert release.wait(3)
            return Mock()

        remote.rows[1].track.local_path = None
        remote.play_queue = remote.capture_queue(dict(generation=0, keys=['1']))
        remote.services.client = object()
        remote.services.pin_soundcloud_playback = pin
        remote.prepare_track = Mock()
        remote.services.player.position = 95
        await asyncio.wait_for(entered.wait(), 2)
        task = remote.prefetching.task
        if claimed:
            step = remote.spawn(command(remote, 'next'))
            await asyncio.sleep(0)
            assert remote.play_loading
        await remote.action_transport({'operation': 'stop'})
        release.set()
        await task
        if claimed:
            await step
        remote.prepare_track.assert_not_called()
        assert not remote.play_queue and not remote.play_loading and not remote.prefetching

    run(remote, exercise())


def test_skip_exhausts_tail_detached_during_preparation(remote):
    async def exercise():
        state = remote.services.state
        last = Track('Last', '', provider='spotify', provider_track_id='last')
        remote.rows[-1] = Row(2, last, [])
        await remote.io(state.set_many, [(last.key, GOT)], files={last.key: 'old.wav'})
        await remote.action_play(dict(generation=0, keys=['2']))
        scope = remote.play_queue.scope
        stale = Mock()

        async def prepare(track):
            if not track.local_path:
                return await type(remote).prepare_track(remote, track)
            await remote.io(state.detach, [track.key], scope)
            return Prepared(track, Stream('fixture', duration=100), stale)

        remote.prepare_track = prepare
        await command(remote, 'skip-track', token=remote.browser_state['skipToken'])
        assert state.get('2', scope) == SKIP and len(remote.undo) == 1
        assert not remote.services.player.loaded and remote.play_queue is None
        assert [v['position'] for k, v in remote.events if k == 'queueUnavailable'] == [3]
        stale.close.assert_called_once_with()

    run(remote, exercise())


@pytest.mark.parametrize('eof', [True, False])
def test_one_advance_when_playback_moves_during_skip(remote, eof):
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        io = remote.io

        async def hold(function, *args, **kwargs):
            if function == remote.services.state.set_many:
                entered.set()
                await release.wait()
            return await io(function, *args, **kwargs)

        remote.io = hold
        token = remote.browser_state['skipToken']
        pending = asyncio.create_task(command(remote, 'skip-track', token=token))
        await entered.wait()
        if eof:
            p = remote.services.player
            p.ended, p.playing = True, False
            events = [SimpleNamespace(kind='finished')]
            p.take_event = lambda: events.pop() if events else None
            async with asyncio.timeout(2):
                while remote.play_loading or remote.play_queue.index != 1:
                    await asyncio.sleep(.01)
        else:
            await command(remote, 'next')
        assert 'skippedToken' not in remote.browser_state
        current = remote.browser_state['skipToken']
        release.set()
        await pending
        assert remote.browser_state['skippedToken'] == token
        assert remote.browser_state['skipToken'] == current != token
        assert remote.play_queue.index == 1 and len(remote.undo) == 1
        assert remote.services.state.get('1', remote.play_queue.scope) == SKIP

    run(remote, exercise())


def test_unbound_or_deleted_playlist_refuses_skip(remote):
    async def exercise():
        token = remote.browser_state['skipToken']
        await remote.io(remote.services.state.db.delete_crate, remote.record.source)
        await command(remote, 'skip-track', token=token)
        assert not remote.browser_state['skipToken'] and not remote.undo
        assert 'skippedToken' not in remote.browser_state
        assert remote.services.player.playing and remote.play_queue.index == 0
        remote.record = None
        remote.provisional_scope = 'pending'
        remote.play_queue = remote.capture_queue(dict(generation=0, keys=['1']))
        assert not remote.queue_position_token()
        remote.publish_browser()
        await command(remote, 'seek', fraction=.37, playbackId=remote.browser_state['playbackId'])
        assert remote.services.player.position == 37

    run(remote, exercise())


@pytest.mark.parametrize('length, direction', [(1, 1), (2, 1), (2, -1), (3, -1), (1000, 1)])
def test_metadata_gap_counts_occurrences_and_preserves_positions(remote, length, direction):
    async def exercise():
        missing = Track('No file', '', provider='spotify', provider_track_id='repeat')
        tracks = [remote.rows[1].track, *([missing] * length), remote.rows[-1].track]
        remote.rows = [Row(i, t, []) for i, t in enumerate(tracks)]
        start = 0 if direction == 1 else len(tracks) - 1
        await remote.action_play(dict(generation=0, keys=[tracks[start].key]))
        remote.events.clear()
        seq = remote.play_seq
        await remote.action_step(dict(direction=direction))
        assert remote.play_queue.index == len(tracks) - 1 - start
        assert remote.play_seq == seq + 1
        positions = [2, length + 1][::direction]
        expected = [dict(key=missing.key, position=i) for i in positions[:length]]
        if length >= 3:
            expected = [dict(expected[0], count=length)]
        assert [v for k, v in remote.events if k == 'queueUnavailable'] == expected
        assert [v for k, v in remote.events if k == 'playLoading'] == [
            dict(key=missing.key), dict(key=remote.play_queue.current[1].key), {}]

    run(remote, exercise())


@pytest.mark.parametrize('action', ['stop', 'replace'])
def test_metadata_gap_yields_to_superseding_playback(remote, action):
    async def exercise():
        missing = Track('No file', '', provider='spotify', provider_track_id='repeat')
        remote.rows = [remote.rows[0], *(Row(i, missing, []) for i in range(1, 1001)),
                       Row(1001, remote.rows[-1].track, [])]
        remote.play_queue = remote.capture_queue(dict(generation=0, keys=['1']))
        remote.events.clear()
        playable = remote.playable
        checked = 0

        def observe(track):
            nonlocal checked
            checked += 1
            if checked == 1:
                if action == 'stop':
                    remote.submit('transport', dict(operation='stop'))
                else:
                    remote.submit('play', dict(generation=0, keys=['3'], order=['3']))
            return playable(track)

        remote.playable = observe
        await remote.action_step(dict(direction=1))
        async with asyncio.timeout(2):
            while remote.play_loading or remote.tasks:
                await asyncio.sleep(.01)
        assert checked < 1000
        assert not any(k in ('queueUnavailable', 'queueAdvanced') for k, _ in remote.events)
        if action == 'stop':
            assert not remote.services.player.loaded and remote.play_queue is None
        else:
            assert remote.services.player.loaded.track.key == '3'
            assert len(remote.play_queue.entries) == 1

    run(remote, exercise())


def test_metadata_scan_rechecks_bindings_and_keeps_source_failures_separate(remote):
    async def exercise():
        missing = Track('No file', '', provider='spotify', provider_track_id='missing')
        assigned = Track('Assigned', '', provider='spotify', provider_track_id='assigned')
        stream = Track('Stream', '', id=77)
        tracks = [remote.rows[0].track, missing, missing, missing, stream, assigned]
        remote.rows = [Row(i, t, []) for i, t in enumerate(tracks)]
        with pytest.raises(ValueError):
            await remote.action_play(dict(generation=0, keys=[missing.key]))
        assert not remote.play_loading
        remote.play_queue = remote.capture_queue(dict(generation=0, keys=['1']))
        state = remote.services.state
        await remote.io(state.set_local_file, assigned.key, 'new.wav')
        stale = Mock()
        prepare = remote.prepare_track
        await remote.io(state.set_local_file, missing.key, 'old.wav')
        remote.prepare_track = lambda track: asyncio.sleep(0, Prepared(track, Stream('fixture'), stale))
        remote.services.player.position = 95
        async with asyncio.timeout(2):
            while not remote.prefetching:
                await asyncio.sleep(.01)
        await remote.prefetching.task
        remote.services.player.position = 0
        await remote.io(state.detach, [missing.key], remote.play_queue.scope)
        attempts = []

        async def prepare_source(track):
            attempts.append((track.key, track.local_path))
            if track.key == stream.key:
                raise ValueError()
            return await prepare(track)

        remote.prepare_track = prepare_source
        remote.events.clear()
        await remote.action_step(dict(direction=1))
        async with asyncio.timeout(2):
            while not stale.close.called:
                await asyncio.sleep(.01)
        stale.close.assert_called_once_with()
        assert attempts == [(stream.key, stream.local_path), (assigned.key, 'new.wav')]
        assert remote.play_queue.index == 5
        assert [v for k, v in remote.events if k == 'queueUnavailable'] == [
            dict(key=missing.key, position=2, count=3), dict(key=stream.key, position=5)]

    run(remote, exercise())
