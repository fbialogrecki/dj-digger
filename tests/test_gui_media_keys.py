"""Offline transport checks using the Qt event boundary and an independent D-Bus client."""
import asyncio
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import qt
from qt import run_in
from test_gui_player import window  # noqa: F401 (fixture)


def media(epoch, track=3, playing=True, next=True, previous=True):
    return dict(epoch=epoch, track=track, playing=playing, next=next, previous=previous)


def test_foreground_pass_through_and_single_owner(window):  # noqa: F811
    from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt
    from PySide6.QtGui import QKeyEvent, QWindow
    from PySide6.QtTest import QTest

    from dj_digger.gui.media_keys import COMMANDS, MediaKeys

    root, bridge = window
    root.requestActivate()
    assert QTest.qWaitForWindowActive(root)
    passed = []

    class Recorder(QObject):
        def eventFilter(self, watched, event):
            if event.type() == QEvent.KeyPress:
                passed.append(event.key())
            return False

    class Native:
        epoch = 0

        def owns(self, epoch):
            return self.epoch == epoch

    def press(key, repeat=False):
        QCoreApplication.sendEvent(root, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier, '', repeat))

    native = Native()
    recorder = Recorder(root)
    root.installEventFilter(recorder)
    controls = MediaKeys(root, bridge, native)
    bridge.backend.calls.clear()
    for key in COMMANDS:
        press(key)
    assert passed == list(COMMANDS)
    assert not bridge.backend.calls

    bridge.receive('media', media(1, track=0, playing=False, next=False, previous=False))
    press(Qt.Key_MediaPlay)
    press(Qt.Key_MediaStop)
    assert passed[-1] == Qt.Key_MediaPlay
    assert bridge.backend.calls == [('media', dict(epoch=1, command='stop'))]

    bridge.receive('media', media(1))
    bridge.backend.calls.clear()
    for key in COMMANDS:
        press(key)
    press(Qt.Key_MediaTogglePlayPause, repeat=True)
    assert bridge.backend.calls == [('media', dict(epoch=1, command=op)) for op in COMMANDS.values()]

    native.epoch = 1
    bridge.backend.calls.clear()
    press(Qt.Key_MediaTogglePlayPause)
    assert passed[-1] == Qt.Key_MediaTogglePlayPause
    assert not bridge.backend.calls
    native.epoch = 0
    press(Qt.Key_MediaTogglePlayPause)
    assert bridge.backend.calls == [('media', dict(epoch=1, command='toggle'))]

    other = QWindow()
    other.show()
    other.requestActivate()
    assert qt.wait(lambda: not root.isActive())
    press(Qt.Key_MediaNext)
    assert passed[-1] == Qt.Key_MediaNext and len(bridge.backend.calls) == 1, 'another window has the keys'
    other.destroy()
    root.requestActivate()
    assert QTest.qWaitForWindowActive(root)

    root.showMinimized()
    press(Qt.Key_MediaPlay)
    assert passed[-1] == Qt.Key_MediaPlay
    bridge.stop_media()
    bridge.receive('media', media(2))
    assert not bridge.media_command(1, 'stop') and not bridge.media_command(2, 'stop')
    root.removeEventFilter(controls)


def test_backend_session_lifecycle(backend, monkeypatch):
    from dj_digger.models import Track
    from dj_digger.player import Loaded, PlaybackEvent
    from dj_digger.rows import Row
    from dj_digger.services.playback import Prepared, Stream

    worker, _ = backend
    player = worker.services.player
    tracks = [Track(f'PRIVATE title {i}', '', artist='PRIVATE artist', id=i,
                    local_path=f'/PRIVATE/{i}.mp3') for i in range(1, 4)]
    stream = Stream('https://example.invalid/PRIVATE?secret=1', duration=100)
    updates, device, errors = [], [], []
    emit = worker.emit

    def capture(kind, values):
        if kind == 'media':
            updates.append(values)
        elif kind == 'error':
            errors.append(values['text'])
        emit(kind, values)

    def playing(value):
        device.append(value)
        player.playing = value
        player.ended = False

    def load(track, *args):
        player.loaded = Loaded(track, stream)
        return player.loaded

    def unload():
        playing(False)
        player.loaded = None

    monkeypatch.setattr(worker, 'emit', capture)
    monkeypatch.setattr(player, 'load', load)
    monkeypatch.setattr(player, 'unload', unload)
    monkeypatch.setattr(player, 'stop', lambda: playing(False))
    monkeypatch.setattr(player, 'play', lambda: playing(True))
    monkeypatch.setattr(player, 'pause', lambda: playing(False))
    monkeypatch.setattr(worker, 'load_waveform', lambda *args: asyncio.sleep(0))
    monkeypatch.setattr(worker, 'load_artwork', lambda *args: asyncio.sleep(0))

    async def exercise():
        started, proceed = asyncio.Event(), asyncio.Event()
        failures = set()

        async def prepare(track):
            started.set()
            await proceed.wait()
            if track.key in failures:
                raise ValueError('synthetic source failure')
            return Prepared(track, stream)

        monkeypatch.setattr(worker, 'prepare_track', prepare)
        worker.rows = [Row(i, track, []) for i, track in enumerate(tracks)]
        order = [tracks[2].key, tracks[0].key, tracks[1].key]

        def select(index):
            return worker.action_play(dict(generation=worker.generation, keys=[tracks[index].key], order=order))

        def command(epoch, op):
            return worker.action_media(dict(epoch=epoch, command=op))

        def ended(kind='finished'):
            player.playing = False
            player.ended = kind == 'finished'
            player._events.put(PlaybackEvent(kind, player._generation, 'synthetic decoder error'))

        async def wait_for(predicate):
            async with asyncio.timeout(3):
                while not predicate():
                    await asyncio.sleep(.01)

        await command(0, 'play')
        pending = asyncio.create_task(select(0))
        await started.wait()
        assert updates == [media(1, 0, False, False, False)]
        await command(1, 'play')
        assert device == []
        await command(1, 'stop')
        assert updates[-1] == {}
        proceed.set()
        await pending
        assert device == [False]

        failures.add(tracks[2].key)
        with pytest.raises(ValueError):
            await select(2)
        assert updates[-2:] == [media(2, 0, False, False, False), {}]

        await select(0)
        first = updates[-1]
        assert first == media(3, track=3)
        for op in ('pause', 'pause', 'play', 'play'):
            await command(3, op)
        assert device == [False, True, False, True]
        assert updates[-2:] == [dict(first, playing=False), first]
        await command(1, 'stop')
        assert player.playing

        # Opening a different view leaves the original queue intact.
        hidden = worker.rows.pop()
        worker.send('rows', {})
        assert updates[-1] == first
        await command(3, 'previous')
        assert player.loaded.track.key == tracks[0].key  # unavailable, no wrap
        failures.clear()
        await command(3, 'previous')
        assert player.loaded.track.key == hidden.track.key
        await command(3, 'next')
        assert player.loaded.track.key == tracks[0].key
        before = len(updates)
        ended()
        await wait_for(lambda: updates[-1].get('track') not in (0, updates[before - 1]['track']))
        assert all(update.get('epoch') == 3 for update in updates[before:])
        assert updates[-1]['playing'] and not updates[-1]['next'] and updates[-1]['previous']
        ended()
        await wait_for(lambda: updates[-1] == {})
        await command(3, 'play')
        assert not player.playing
        await worker.action_transport({'operation': 'toggle'})  # local replay of the retained track
        assert updates[-1]['epoch'] == 4 and player.playing
        ended('error')
        await wait_for(lambda: updates[-1] == {})
        assert 'PRIVATE' not in str(updates)

        worker.rows.append(hidden)
        await select(0)
        assert updates[-1]['epoch'] == 5
        for index, op in enumerate(('next', 'previous')):
            if index:
                await select(index)
            epoch = worker.media['epoch']
            errors.clear()
            ended('error')
            await command(epoch, op)
            assert errors == ['synthetic decoder error']
            assert not worker.media and not player.playing
            assert player.loaded.track.key == tracks[index].key

        await select(0)
        worker.close()
        await wait_for(lambda: updates[-1] == {})

    run_in(worker, exercise()).result(timeout=13)


@pytest.mark.parametrize('outcome', [
    'next', 'eof', 'replace', 'stop', 'retry', 'reject', 'ready-login', 'load-reject', 'shutdown',
])
def test_queue_occurrences_replacement_and_stale_preparation(backend, monkeypatch, outcome):
    from types import SimpleNamespace

    from dj_digger.models import NEW, PLAYED, Track
    from dj_digger.player import PlaybackEvent
    from dj_digger.rows import Row
    from dj_digger.services.playback import Prepared, Stream

    worker, _ = backend
    player = worker.services.player
    seen, attempts, closed = [], [], []
    a, b, c, missing = [Track(str(i), '', id=i, local_path=f'/fixture/{i}') for i in range(1, 5)]
    if outcome in ('next', 'reject', 'ready-login', 'load-reject'):
        c.local_path = None
        monkeypatch.setenv('SOUNDCLOUD_OAUTH_TOKEN', 'fixture')
        worker.services.on_token_rejected = None
    if outcome == 'load-reject':
        load = player.load

        def reject_during_load(track, *args):
            loaded = load(track, *args)
            if track.key == c.key:
                worker.services.client._reject_token('fixture')
            return loaded

        monkeypatch.setattr(player, 'load', reject_during_load)
    worker.rows = [Row(i, track, []) for i, track in enumerate([a, b, c, a, missing])]
    worker.record = SimpleNamespace(source='one', scope='scope1')
    device = SimpleNamespace(start=lambda _: None, close=lambda: None)
    monkeypatch.setattr(player, '_miniaudio', object())
    monkeypatch.setattr(player, '_device_for', lambda *args: device)
    monkeypatch.setattr(player, '_open_stream', lambda *_: iter(()))
    monkeypatch.setattr(worker, 'load_waveform', lambda *_: asyncio.sleep(0))
    monkeypatch.setattr(worker, 'load_artwork', lambda *_: asyncio.sleep(0))
    monkeypatch.setattr(worker, 'emit', lambda kind, data: seen.append((kind, data)) if kind.startswith('queue') else None)

    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()

        async def prepare(track):
            attempts.append(track.key)
            if track.key == missing.key:
                raise ValueError()
            if track.key == c.key:
                entered.set()
                await release.wait()
                if outcome == 'retry' and attempts.count(c.key) == 1:
                    raise ValueError('synthetic prefetch failure')
            source = SimpleNamespace(close=lambda: closed.append(track.key))
            return Prepared(track, Stream('fixture', duration=180), source)

        monkeypatch.setattr(worker, 'prepare_track', prepare)
        request = dict(keys=[a.key], generation=0, order=[a.key, a.key, missing.key, b.key, c.key],
                       positions=[4, 1, 5, 2, 3], position=0)
        await worker.action_play(request)
        token = worker.queue_position_token()
        assert token and token == worker.queue_position_token()
        worker.queue_token = token, time.monotonic() - 1
        assert worker.queue_position_token() != token
        token = worker.queue_position_token()
        await worker.action_step({'direction': 1})
        assert player.playing and worker.queue_position_token() != token
        assert seen.pop() == ('queueAdvanced', dict(generation=0, source='one', previousKey=a.key,
                                                    previousPosition=4, key=a.key, position=1))
        await worker.action_step({'direction': 1})
        assert attempts == [a.key, a.key, missing.key, b.key]
        assert seen[0] == ('queueUnavailable', dict(key=missing.key, position=5))
        assert seen[1][1]['previousPosition'] == 1 and seen[1][1]['position'] == 2
        seen.clear()
        # Explicitly choosing the second copy also works without the optional position array.
        await worker.action_play(dict(generation=0, order=[a.key, b.key, a.key, c.key],
                                      keys=[a.key], position=2))
        assert worker.play_queue.current[0] == 4
        if outcome == 'replace':
            worker.new_view()
            worker.record = SimpleNamespace(source='two', scope='scope2')
            worker.rows = [Row(0, a, [])]
        await worker.action_remote({'op': 'prev'})
        assert player.loaded.track.key == b.key
        assert worker.play_queue.scope == 'scope1'
        await worker.action_remote({'op': 'next'})
        assert player.loaded.track.key == a.key
        if outcome == 'replace':
            assert not seen
        seen.clear()
        old = worker.play_queue
        player._offset = 175
        async with asyncio.timeout(2):
            await entered.wait()  # ticker is prefetching C, despite a different visible list
        if outcome == 'ready-login':
            release.set()
            await worker.prefetching.task
            await worker.io(worker.services.adopt_login, None)
        if outcome == 'eof':
            player.playing, player.ended = False, True
            player._events.put(PlaybackEvent('finished', player._generation))
            async with asyncio.timeout(2):
                while not worker.play_loading:
                    await asyncio.sleep(.01)
        else:
            pending = worker.spawn(worker.dispatch('step', {'direction': 1}))
            await asyncio.sleep(0)
        assert worker.play_loading and attempts.count(c.key) == 1
        if outcome == 'replace':
            await worker.action_play(dict(keys=[a.key], generation=1))
            assert player.playing and worker.play_queue.scope == 'scope2'
            assert worker.play_queue is not old and not worker.step_target(1)
        elif outcome == 'stop':
            await worker.action_transport({'operation': 'stop'})
        elif outcome == 'reject':
            await worker.io(worker.services.client._reject_token, 'fixture')
        elif outcome == 'shutdown':
            worker.close()
            while not worker.closing:
                await asyncio.sleep(0)
        release.set()
        if outcome == 'eof':
            async with asyncio.timeout(2):
                while worker.services.state.get(c.key) != PLAYED:
                    await asyncio.sleep(.01)
        else:
            await pending
        assert worker.prefetching is None and not worker.play_loading
        assert attempts.count(c.key) == (2 if outcome == 'retry' else 1)
        if outcome in ('next', 'eof', 'retry'):
            assert player.loaded.track.key == c.key and not closed.count(c.key)
            assert worker.services.state.get(c.key) == PLAYED
            assert seen == [('queueAdvanced', dict(generation=0, source='one', previousKey=a.key,
                                                   previousPosition=4, key=c.key, position=3))]
        else:
            assert not seen and closed.count(c.key) == 1
            assert not player.loaded or player.loaded.track.key != c.key
            assert worker.services.state.get(c.key) == NEW
        if outcome == 'shutdown':
            return
        monkeypatch.setattr(worker.services.state.db, 'crate_generation', lambda _: 'recreated')
        assert worker.queue_position_token() is None
        await worker.action_transport({'operation': 'stop'})
        assert worker.play_queue is None and closed.count(c.key) == 1

    run_in(worker, exercise()).result(timeout=6)


@pytest.mark.parametrize('consumer', ['ticker', 'ticker-successor-first', 'preparation', 'load', 'stale'])
def test_decoder_error_during_media_step(backend, monkeypatch, consumer):
    from types import SimpleNamespace

    from dj_digger.models import Track
    from dj_digger.rows import Row
    from dj_digger.services.playback import Prepared, Stream

    worker, _ = backend
    player = worker.services.player
    old_id, new_id = 11, 12
    tracks = [Track(f'Track {i}', '', id=i, local_path=f'/fixture/{i}.mp3') for i in (old_id, new_id)]
    worker.rows = [Row(i, track, []) for i, track in enumerate(tracks)]
    starts, closes, updates, errors = [], [], [], []
    at_load, allow_load = threading.Event(), threading.Event()
    decoding, allow_failure, callback_done = threading.Event(), threading.Event(), threading.Event()
    closing_device = threading.Event()
    first_closed = threading.Event()
    ticker = consumer.startswith('ticker')
    successor_first = consumer == 'ticker-successor-first'
    load = player.load

    def stream(_):
        yield from ()
        if consumer == 'stale':
            decoding.set()
            assert allow_failure.wait(3)
        raise OSError('synthetic decoder error')

    def gated_load(track, *args):
        if track.id == new_id:
            at_load.set()
            assert allow_load.wait(3)
        return load(track, *args)

    def capture(kind, values):
        if kind == 'media':
            updates.append(values)
            if not values:
                closes.append('idle')
        elif kind == 'error':
            errors.append(values['text'])
            reported.set()

    def finish():
        try:
            with pytest.raises(StopIteration):
                player._generator.send(1024)
        finally:
            callback_done.set()

    def close_device():
        if consumer == 'stale' and player.loaded.track.id == old_id:
            closing_device.set()
            # Like miniaudio, device teardown waits for its in-flight callback.
            assert callback_done.wait(3)

    device = SimpleNamespace(start=lambda _: starts.append(player.loaded.track.id), close=close_device)
    monkeypatch.setattr(worker, 'emit', capture)
    monkeypatch.setattr(player, '_miniaudio', SimpleNamespace(PlaybackDevice=lambda **_: device))
    if consumer == 'load':
        monkeypatch.setattr(player, 'load', gated_load)
    monkeypatch.setattr(worker, 'load_waveform', lambda *_: asyncio.sleep(0))
    monkeypatch.setattr(worker, 'load_artwork', lambda *_: asyncio.sleep(0))
    reported = asyncio.Event()

    async def exercise():
        entered, proceed = asyncio.Event(), asyncio.Event()

        async def prepare(track):
            if track.id == new_id:
                entered.set()
                await proceed.wait()
                if consumer == 'preparation':
                    assert not worker.player_lock.locked()
                    finish()

            def close_source():
                # The ticker stops the player while the superseded step discards its own source.
                if ticker and track.id == (old_id if successor_first else new_id):
                    assert first_closed.wait(3)
                closes.append(track.id)
                first_closed.set()

            source = SimpleNamespace(stream=stream, close=close_source)
            return Prepared(track, Stream('synthetic.mp3', duration=200), source)

        async def wait_for(event):
            while not event.is_set():
                await asyncio.sleep(.005)

        monkeypatch.setattr(worker, 'prepare_track', prepare)
        await worker.dispatch('play', dict(generation=worker.generation, keys=[tracks[0].key]))
        assert not worker.ticker.done()
        epoch = worker.media['epoch']
        pending_step = dict(epoch=epoch, command='next')
        before = len(updates)
        generation = player._generation
        callback = None
        changing = asyncio.create_task(worker.dispatch('media', pending_step))
        try:
            await entered.wait()
            assert player.loaded.track.id == old_id and player.playing
            if ticker:
                finish()
                await reported.wait()
                assert (worker.media, worker.play_loading) == ({}, False)
            elif consumer == 'load':
                proceed.set()
                await wait_for(at_load)
                assert worker.player_lock.locked() and player._events.empty()
                assert player._generation == generation and player.playing
                await asyncio.to_thread(finish)
                assert player._events.qsize() == 1 and not player.playing
            elif consumer == 'stale':
                callback = asyncio.create_task(asyncio.to_thread(finish))
                await wait_for(decoding)
                proceed.set()
                await wait_for(closing_device)
                assert player._generation != generation and not callback_done.is_set()
        finally:
            proceed.set()
            allow_load.set()
            allow_failure.set()
            await changing
            if callback is not None:
                await callback
        if ticker:
            # Awaiting the step alone does not wait for the ticker's stop under player_lock.
            async with worker.player_lock:
                assert player._source is None
        assert player.take_event() is None
        if consumer == 'stale':
            assert (player.loaded.track.id, player.playing, worker.play_loading) == (new_id, True, False)
            assert player._generator is not None
            assert worker.media['epoch'] == epoch and all(updates[before:])
            assert starts == [old_id, new_id] and closes == [old_id] and not errors
            await worker.dispatch('media', dict(epoch=epoch, command='stop'))
            assert closes == [old_id, 'idle', new_id]
            return
        for operation in ('next', 'previous', 'toggle', 'play', 'pause', 'stop'):
            await worker.dispatch('media', dict(epoch=epoch, command=operation))
        assert (player.loaded.track.id, player.playing, worker.media, worker.play_loading) == (old_id, False, {}, False)
        assert updates[before:] == [{}]
        assert starts == [old_id]
        if successor_first:
            assert closes == ['idle', new_id, old_id]
        else:
            assert closes == ['idle', old_id, new_id]
        assert errors == ['synthetic decoder error']

    run_in(worker, asyncio.wait_for(exercise(), 4)).result(timeout=5)


def test_mpris_wire(tmp_path):
    if sys.platform != 'linux' or not all(shutil.which(tool) for tool in ('dbus-run-session', 'gdbus')):
        pytest.skip('Linux, dbus-run-session and gdbus required')
    pytest.importorskip('PySide6.QtDBus')
    runtime = tmp_path / 'runtime'
    runtime.mkdir(mode=0o700)
    env = dict(os.environ, XDG_RUNTIME_DIR=str(runtime), QT_QPA_PLATFORM='offscreen', UV_OFFLINE='1')
    for name in ('DISPLAY', 'WAYLAND_DISPLAY', 'DBUS_SESSION_BUS_ADDRESS', 'DBUS_STARTER_ADDRESS', 'DBUS_STARTER_BUS_TYPE'):
        env.pop(name, None)
    with subprocess.Popen(['dbus-run-session', '--', sys.executable, str(Path(__file__).resolve()), '--wire'],
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          start_new_session=True) as process:
        try:
            out, err = process.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            out, err = process.communicate()
            pytest.fail(f'Private MPRIS wire check timed out: {out}{err}')
        assert process.returncode == 0 and 'Private MPRIS wire checks passed' in out, out + err


def check_wire():
    """Child of dbus-run-session. The only client of the exported interface is gdbus."""
    import xml.etree.ElementTree as ET
    from unittest.mock import patch

    from PySide6.QtCore import QCoreApplication, QEvent, QProcess, Qt, QThreadPool
    from PySide6.QtDBus import QDBusConnection, QDBusMessage
    from PySide6.QtGui import QGuiApplication, QKeyEvent, QWindow
    from PySide6.QtTest import QTest

    from dj_digger.gui.bridge import Bridge
    from dj_digger.gui.media_keys import MediaKeys
    from dj_digger.gui.mpris import DBUS, PATH, PLAYER, ROOT, SERVICE, Mpris

    application = QGuiApplication([])

    bridge = Bridge(None, backend_factory=qt.PassiveBackend, home_path=os.environ['XDG_RUNTIME_DIR'])
    native = Mpris(bridge)
    properties = DBUS + '.Properties'

    def wait_for(predicate):
        deadline = time.monotonic() + 3
        while not predicate():
            assert time.monotonic() < deadline, 'timed out waiting for the private bus'
            QTest.qWait(5)

    def client(command, args, *, dest=SERVICE, path=PATH):
        process = QProcess()
        process.start('gdbus', [command, '--session', '--dest', dest, '--object-path', path, *args])
        try:
            wait_for(lambda: process.state() == QProcess.ProcessState.NotRunning)
            assert process.exitCode() == 0, bytes(process.readAllStandardError()).decode()
            return bytes(process.readAllStandardOutput()).decode()
        finally:
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
                process.waitForFinished(1000)

    def call(method, *args, **options):
        return client('call', ['--method', method, *args], **options)

    daemon = dict(dest=DBUS, path='/org/freedesktop/DBus')

    def release(connection):
        message = QDBusMessage.createMethodCall(DBUS, daemon['path'], DBUS, 'ReleaseName')
        message.setArguments([SERVICE])
        pending = connection.asyncCall(message, 1000)
        wait_for(pending.isFinished)
        assert pending.reply().arguments() == [1]

    assert 'false' in call(DBUS + '.NameHasOwner', SERVICE, **daemon)
    competitor = QDBusConnection.sessionBus()
    assert competitor.registerService(SERVICE)
    bridge.receive('media', media(1))
    wait_for(lambda: not native.opening and native.connection is None)
    assert not native.owns(1)
    release(competitor)
    assert 'false' in call(DBUS + '.NameHasOwner', SERVICE, **daemon), 'a denied registration must not queue'

    bridge.receive('media', {})
    bridge.receive('media', media(2, track=0, playing=False, next=False, previous=False))
    wait_for(lambda: native.owns(2))
    document = ET.fromstring(client('introspect', ['--xml']))
    root = document.find(f"interface[@name='{ROOT}']")
    player = document.find(f"interface[@name='{PLAYER}']")
    assert root.find("property[@name='SupportedUriSchemes']").attrib['type'] == 'as'
    assert root.find("property[@name='SupportedMimeTypes']").attrib['type'] == 'as'
    for name, kind in {'Metadata': 'a{sv}', 'Position': 'x', 'Volume': 'd', 'Rate': 'd',
                       'PlaybackStatus': 's', 'CanSeek': 'b', 'CanControl': 'b'}.items():
        assert player.find(f"property[@name='{name}']").attrib['type'] == kind
    assert [arg.attrib['type'] for arg in player.findall("method[@name='SetPosition']/arg")] == ['o', 'x']
    assert 'NoTrack' in call(properties + '.Get', PLAYER, 'Metadata')
    assert 'false' in call(properties + '.Get', PLAYER, 'CanPlay')
    assert 'false' in call(properties + '.Get', PLAYER, 'CanPause')
    bridge.backend.calls.clear()
    call(PLAYER + '.PlayPause')
    call(PLAYER + '.Stop')
    assert bridge.backend.calls == [('media', dict(epoch=2, command='stop'))]

    monitor = QProcess()
    monitor.start('gdbus', ['monitor', '--session', '--dest', SERVICE, '--object-path', PATH])
    observed = bytearray()

    def monitoring(pattern):
        observed.extend(bytes(monitor.readAllStandardOutput()))
        return pattern in observed

    try:
        wait_for(lambda: monitoring(b'is owned by'))
        bridge.receive('media', media(2, track=19))
        wait_for(lambda: monitoring(b'PropertiesChanged') and monitoring(b'@as []'))
        assert b"'Playing'" in observed and b'objectpath' in observed and b'/track/19' in observed
        bridge.receive('media', media(2, track=19, playing=False))
        wait_for(lambda: monitoring(b"'Paused'"))
        assert observed.count(b'Metadata') == 1
    finally:
        monitor.terminate()
        if not monitor.waitForFinished(1000):
            monitor.kill()
            monitor.waitForFinished(1000)

    assert call(properties + '.Get', ROOT, 'Identity').strip() == "(<'DJ Digger'>,)"
    state = call(properties + '.GetAll', PLAYER)
    for item in ("'Paused'", "'Metadata': <{'mpris:trackid': <objectpath '/org/mpris/MediaPlayer2/track/19'>}",
                 "'CanSeek': <false>", "'CanControl': <true>", "'Position': <int64 0>"):
        assert item in state, state
    assert all(metadata not in state for metadata in ('xesam:', 'mpris:artUrl', 'mpris:length'))
    bridge.backend.calls.clear()
    for command, args in [('Seek', ('1',)), ('SetPosition', (PATH + '/track/19', '1')),
                          ('OpenUri', ('https://example.invalid/PRIVATE',))]:
        call(PLAYER + '.' + command, *args)
    call(ROOT + '.Raise')
    call(ROOT + '.Quit')
    call(properties + '.Set', PLAYER, 'Volume', '<0.5>')
    assert call(properties + '.Get', PLAYER, 'Volume').strip() == '(<1.0>,)'
    assert not bridge.backend.calls
    commands = {'Play': 'play', 'Pause': 'pause', 'PlayPause': 'toggle',
                'Next': 'next', 'Previous': 'previous', 'Stop': 'stop'}
    for name in commands:
        call(PLAYER + '.' + name)
    assert bridge.backend.calls == [('media', dict(epoch=2, command=op)) for op in commands.values()]

    event_window = QWindow()
    event_window.show()
    event_window.requestActivate()
    assert QTest.qWaitForWindowActive(event_window)
    controls = MediaKeys(event_window, bridge, native)

    def press_toggle():
        QCoreApplication.sendEvent(event_window, QKeyEvent(QEvent.KeyPress, Qt.Key_MediaTogglePlayPause, Qt.NoModifier))

    # A native delivery is followed by the Qt echo after loss of ownership.
    bridge.backend.calls.clear()
    for _ in range(2):
        call(PLAYER + '.PlayPause')
    release(native.connection)
    wait_for(lambda: not native.owns(2) and native.connection is None)
    press_toggle()
    toggle = ('media', dict(epoch=2, command='toggle'))
    assert bridge.backend.calls == [toggle, toggle]
    press_toggle()
    press_toggle()
    assert bridge.backend.calls == [toggle] * 4

    bridge.receive('media', media(2, track=20))
    assert 'false' in call(DBUS + '.NameHasOwner', SERVICE, **daemon)

    # The worker can own the bus name before Qt handles its registration result.
    bridge.backend.calls.clear()
    bridge.receive('media', media(3))
    assert QThreadPool.globalInstance().waitForDone(3000)
    assert native.opening and not native.owns(3)
    press_toggle()
    press_toggle()
    wait_for(lambda: native.owns(3))
    call(PLAYER + '.PlayPause')
    toggle = ('media', dict(epoch=3, command='toggle'))
    assert bridge.backend.calls == [toggle, toggle]
    call(PLAYER + '.PlayPause')
    call(PLAYER + '.PlayPause')
    assert bridge.backend.calls == [toggle] * 4
    event_window.removeEventFilter(controls)

    first_owner = native.connection.baseService()
    bridge.receive('media', {})
    bridge.receive('media', media(4))
    assert not native.owns(3) and not bridge.media_command(3, 'stop')
    wait_for(lambda: native.owns(4))
    assert native.connection.baseService() != first_owner
    bridge.receive('media', {})
    wait_for(lambda: native.connection is None)

    with patch.object(QDBusConnection, 'registerObject', side_effect=RuntimeError('synthetic object export failure')):
        bridge.receive('media', media(5))
        assert QThreadPool.globalInstance().waitForDone(3000)
        QTest.qWait(20)
        assert not native.opening and not native.owns(5)
        assert 'false' in call(DBUS + '.NameHasOwner', SERVICE, **daemon)

    bridge.receive('media', media(6))
    wait_for(lambda: native.owns(6))
    bridge.stop_media()
    wait_for(lambda: native.connection is None)
    assert 'false' in call(DBUS + '.NameHasOwner', SERVICE, **daemon)
    application.processEvents()


if __name__ == '__main__' and sys.argv[1:] == ['--wire']:
    check_wire()
    print('Private MPRIS wire checks passed')


def test_the_window_play_request_starts_the_picked_copy_in_a_sorted_view(backend, app):
    """What the table submits on Play, read by the real backend: a repeated track starts where it was picked."""
    from dj_digger.crate_models import CrateRecord
    from dj_digger.gui.model import COLUMNS, TrackModel
    from dj_digger.models import Track
    from dj_digger.rows import Row

    worker, _ = backend
    a, b, c = [Track(title, f'https://soundcloud.com/x/{title}', id=i) for i, title in enumerate('acb', 1)]
    worker.rows = [Row(i, track, []) for i, track in enumerate([a, b, a, c, a])]
    worker.record = CrateRecord('one', 'Set', [a, b, a, c, a], provider_id=1)
    run = lambda call: run_in(worker, asyncio.to_thread(call)).result(timeout=5)  # noqa: E731
    model = TrackModel()
    model.replace(run(lambda: [worker.row_value(r) for r in worker.rows]))
    # Title descending: c, b, then the three copies of a in source order (rows 1, 3, 5).
    model.setSort(COLUMNS.index('title'), True)
    assert [(r['key'], r['position']) for r in model.visible] == [
        (b.key, 2), (c.key, 4), (a.key, 1), (a.key, 3), (a.key, 5)]
    for row, position in ((3, 3), (4, 5), (2, 1)):
        model.select(row)
        request = dict(keys=model.keys(), order=[r['key'] for r in model.visible], generation=worker.generation,
                       **model.play_request())
        assert request['position'] == row and request['positions'] == [2, 4, 1, 3, 5]
        queue = run(lambda: worker.capture_queue(request))
        assert queue.current[0] == position and queue.current[1].key == a.key
        # The queue keeps the visible order: after the picked copy come the copies below it.
        assert [p for p, _ in queue.entries] == [2, 4, 1, 3, 5]
