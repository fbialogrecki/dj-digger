"""Backend ticker timing across playback transitions."""

import asyncio

import pytest
from test_backend_decisions import run, worker  # noqa: F401
from test_backend_remote import remote  # noqa: F401

from dj_digger.player import PlaybackEvent


@pytest.mark.parametrize('transition', ['eof', 'short', 'resume', 'replace'])
def test_first_levels_do_not_wait_for_idle_poll(remote, transition):  # noqa: F811
    async def exercise():
        player = remote.services.player
        target = '1' if transition == 'resume' else '2'
        idle, started, levels = asyncio.Event(), asyncio.Event(), asyncio.Event()

        def observe(kind, data):
            if kind == 'audio' and not data.get('playing'):
                idle.set()
            if kind == 'audio' and data.get('playing') and data['key'] == target:
                if transition == 'short' and not started.is_set():
                    player.duration = .35
                    remote.loop.call_later(.35, player.pause)
                started.set()
            if kind == 'kicks' and data['key'] == target and data['levels']:
                levels.set()

        remote.emit = observe
        player.pause()
        if transition == 'short':
            remote.play_queue = remote.capture_queue(dict(generation=0, keys=['1'], order=['1', '2']))
        if transition in ('eof', 'short'):
            player.ended = True
            events = [PlaybackEvent('finished', 1)]
            player.take_event = lambda: events.pop() if events else None
        # Let the ticker observe the stopped state before starting playback.
        await asyncio.wait_for(idle.wait(), 1)
        player.kicks = lambda: (0, .01, [0., 1.])
        if transition == 'resume':
            await remote.action_transport({'operation': 'play'})
        elif transition == 'replace':
            await remote.action_play(dict(generation=0, keys=[target]))
        await asyncio.wait_for(started.wait(), 1)
        # Allow several 25 ms ticks but never the full 500 ms idle interval.
        try:
            await asyncio.wait_for(levels.wait(), .25)
        except TimeoutError:
            pytest.fail(f"No kick levels for {target} within 250 ms of playing audio")

    run(remote, exercise())


def test_paused_ticker_does_not_keep_playing_cadence(remote):  # noqa: F811
    async def exercise():
        idle = asyncio.Event()
        remote.emit = lambda kind, data: idle.set() if kind == 'audio' else None
        remote.services.player.pause()
        await asyncio.wait_for(idle.wait(), 1)
        idle.clear()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(idle.wait(), .12)

    run(remote, exercise())


def test_identical_levels_once_per_seek_and_playback(remote):  # noqa: F811
    async def exercise():
        player = remote.services.player
        packets = []
        ticks = asyncio.Queue()

        def levels():
            ticks.put_nowait(None)
            return 0, .01, [0., 1.]

        def observe(kind, data):
            if kind == 'kicks':
                packets.append(data)

        async def sample():
            for _ in range(2):
                await asyncio.wait_for(ticks.get(), 1)

        remote.emit = observe
        player.kicks = levels
        await sample()
        first = remote.playback_id
        await remote.apply_seek('seek', 0)
        await sample()
        await remote.action_transport({'operation': 'pause'})
        await remote.action_transport({'operation': 'play'})
        await sample()
        remote.playable = lambda track: track  # Keep the fixture path on reload.
        await remote.start_queue(remote.play_queue)
        await sample()
        assert first != remote.playback_id
        assert [(p['key'], p['seeks'], p['playbackId']) for p in packets] == [
            ('1', 0, first), ('1', 1, first), ('1', 1, remote.playback_id),
        ]

    run(remote, exercise())


def test_kicks_match_announced_playback_and_seek():
    pytest.importorskip('PySide6.QtCore')
    from PySide6.QtCore import QObject

    from dj_digger.gui.bridge import Bridge

    bridge = Bridge.__new__(Bridge)
    QObject.__init__(bridge)
    bridge._audio = bridge._kicks = bridge._artwork = bridge._now_playing = {}
    bridge._waveform_key = 'a'
    observed = []
    bridge.audioChanged.connect(lambda: observed.append(bridge.kicks))

    old = dict(key='a', playbackId='first', seeks=0)
    levels = dict(old, start=1., step=.01, levels=[1.])
    bridge.receive('audio', dict(old, playing=True))
    bridge.receive('kicks', levels)
    bridge.receive('audio', dict(old, playing=False))
    assert observed[-1] == levels
    for current in (dict(old, seeks=1), dict(old, playbackId='second', seeks=1)):
        bridge.receive('audio', current)
        assert observed[-1] == {}
        bridge.receive('kicks', levels)
        assert bridge.kicks == {}
        levels = dict(levels, **current)
        bridge.receive('kicks', levels)
        assert bridge.kicks == levels
