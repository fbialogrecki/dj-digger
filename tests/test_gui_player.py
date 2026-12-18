"""The player panel: seeks, cues, previews and mute."""
import asyncio
import os
import threading
import time
from pathlib import Path

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QT_QUICK_BACKEND', 'software')
pytest.importorskip('PySide6')

from test_gui import FakeLink, app, backend, wait_event  # noqa: E402,F401  (fixtures)


def test_seeks_are_counted_and_mute_comes_from_the_player(backend, monkeypatch):  # noqa: F811
    worker, events = backend
    player = worker.services.player
    monkeypatch.setattr(player, 'seek', lambda seconds: None)
    monkeypatch.setattr(player, 'nudge', lambda seconds: None)
    counted = []
    monkeypatch.setattr(worker, 'publish_audio', lambda: counted.append(worker.seeks))
    run = lambda coroutine: asyncio.run_coroutine_threadsafe(coroutine, worker.loop).result(timeout=5)  # noqa: E731
    run(worker.apply_seek('nudge', 5))
    run(worker.apply_seek('seek', 30))
    assert counted == [1, 2]
    run(worker.action_transport({'operation': 'mute', 'value': 0}))
    assert wait_event(events, 'volume') == {'volume': .8, 'muted': True}
    # Setting a level unmutes, and the window hears so.
    run(worker.action_transport({'operation': 'volume', 'value': .5}))
    assert wait_event(events, 'volume') == {'volume': .5, 'muted': False}


@pytest.fixture
def window(app, tmp_path, monkeypatch):  # noqa: F811
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            self.calls = []

        def submit(self, *args):
            self.calls.append(args)

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda items: warnings.extend(str(w) for w in items))
    bridge = Bridge(engine, backend_factory=PassiveBackend, home_path=tmp_path)
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    root = engine.rootObjects()[0]
    root.setProperty('animations', False)
    bridge.receive('ready', {})
    try:
        yield root, bridge
        assert not warnings, warnings
    finally:
        import shiboken6
        shiboken6.delete(engine)


def qml(root, expression):
    from PySide6.QtQml import QQmlEngine, QQmlExpression
    return QQmlExpression(QQmlEngine.contextForObject(root), root, expression).evaluate()[0]


def settle(root):
    from PySide6.QtTest import QSignalSpy
    painted = QSignalSpy(root.frameSwapped)
    root.update()
    assert painted.wait(3000)


def seeks(bridge):
    return [c[1]['value'] for c in bridge.backend.calls if c[0] == 'transport' and c[1]['operation'] == 'seek']


def audio(key, position=0, seeks=0, playing=True, playback=1):
    # One playbackId per start of a track; pause and seek keep it.
    return dict(key=key, title=key, playing=playing, position=position, duration=100, seeks=seeks,
                playbackId=f'{key}-{playback}')


def kicks(key, start, levels, seeks=0, playback=1, step=.01):
    # The levels of that playback and served seek, as Backend.tick sends them.
    return dict(key=key, playbackId=f'{key}-{playback}', seeks=seeks, start=start, step=step, levels=levels)


@pytest.mark.parametrize('playing', [False, True])
def test_qml_waveform_gaps_survive_live_sidebar_resize(window, playing):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtTest import QTest

    root, bridge = window
    root.setWidth(1200)
    bridge.receive('audio', audio('flat', 25, playing=playing))
    bridge.receive('waveform', dict(key='flat', samples=[1000] * 1024))
    root.setProperty('animations', True)
    settle(root)
    handle = find(root.contentItem(), 'sidebarWidthHandle')
    waveform = find(root.contentItem(), 'waveform')
    point = handle.mapToScene(QPointF(handle.width() / 2, handle.height() / 2)).toPoint()
    background = root.property('panel').rgb()

    def painted_gaps():
        frame = root.grabWindow()
        scale = frame.width() / root.width()
        origin = waveform.mapToScene(QPointF(0, 0))
        y = round((origin.y() + waveform.height() * .75) * scale)
        for start, end in ((.08, .18), (.58, .68)):
            row = range(round((origin.x() + waveform.width() * start) * scale),
                        round((origin.x() + waveform.width() * end) * scale))
            assert .15 < sum(frame.pixel(x, y) == background for x in row) / len(row) < .55

    painted_gaps()
    QTest.mousePress(root, Qt.LeftButton, pos=point)
    widths = set()
    for delta in (17, 38, 53, -13, 24):
        QTest.mouseMove(root, point + QPoint(delta, 0))
        settle(root)
        widths.add(waveform.width())
        painted_gaps()
    QTest.mouseRelease(root, Qt.LeftButton, pos=point + QPoint(24, 0))
    assert len(widths) == 5 and any(width % 3 for width in widths)


def gap_columns(root, waveform):
    """Window pixels in a row near the waveform's foot that show the panel colour: the gaps between bars."""
    from PySide6.QtCore import QPointF

    frame, background = root.grabWindow(), root.property('panel').rgb()
    scale = frame.width() / root.width()
    origin = waveform.mapToScene(QPointF(0, 0))
    # Every placeholder bar reaches this low, so the row alternates bar and gap.
    y = round((origin.y() + waveform.height() - 3) * scale)
    row = range(round(origin.x() * scale), round((origin.x() + waveform.width()) * scale))
    gaps = {x for x in row if frame.pixel(x, y) == background}
    for start, end in ((.08, .18), (.58, .68)):
        part = row[round(len(row) * start):round(len(row) * end)]
        assert .15 < len(gaps.intersection(part)) / len(part) < .55
    return gaps


@pytest.mark.parametrize('painted', [True, False])
@pytest.mark.parametrize('theme', ['dark', 'light'])
def test_the_loading_noise_keeps_its_gaps_with_few_nodes(window, theme, painted):
    """The moving bars keep the one-pixel gap after each bar in both themes, at the same pixels as the
    settled waveform's gaps, whether the covers are painted (software renderer) or rectangles (GPU).

    A gap rectangle per bar doubled the nodes the software renderer redraws on every frame of the
    noise. Frames took up to 249 ms while a waveform loaded, and a rectangle per cover still held
    the noise near 10 frames a second there."""
    root, bridge = window
    root.setProperty('themeChoice', theme)
    root.setWidth(1205)
    waveform = find(root.contentItem(), 'waveform')
    waveform.setProperty('paintCovers', painted)
    bridge.receive('audio', audio('loading', 25))
    settle(root)
    noise = find(root.contentItem(), 'noiseBars')
    assert noise.isVisible() and not waveform.property('ready') and waveform.width() % 3

    def count(item):
        return 1 + sum(count(child) for child in item.childItems())

    assert count(noise) <= (8 if painted else waveform.property('columns') + 8)
    loading = gap_columns(root, waveform)
    bridge.receive('waveform', dict(key='loading', samples=[1000] * 1024))
    settle(root)
    assert not noise.isVisible() and gap_columns(root, waveform) == loading


def bar_tops(root, waveform):
    """The top row of every bar in the window's pixels. Bars are the runs of non-panel pixels in a row near
    the waveform's foot, so a bar covered to the foot is missing from the list."""
    from PySide6.QtCore import QPointF

    frame, background = root.grabWindow(), root.property('panel').rgb()
    scale = frame.width() / root.width()
    origin = waveform.mapToScene(QPointF(0, 0))
    top, bottom = round(origin.y() * scale), round((origin.y() + waveform.height()) * scale)
    foot = round((origin.y() + waveform.height() - 3) * scale)
    runs, run = [], []
    for x in range(round(origin.x() * scale), round((origin.x() + waveform.width()) * scale)):
        if frame.pixel(x, foot) != background:
            run.append(x)
        elif run:
            runs.append(run)
            run = []
    runs += [run] if run else []
    return [next(y for y in range(top, bottom) if frame.pixel(r[len(r) // 2], y) != background) for r in runs]


@pytest.mark.parametrize('motion', [True, False])
@pytest.mark.parametrize('painted', [True, False])
def test_a_track_change_shows_every_bar_in_its_first_frame(window, painted, motion):
    """The first frame after a track change shows every bar, also after a theme and width change while the noise
    was hidden. With motion it is the settled waveform the bars scatter from, without motion the noise. The
    scatter is held at its start, because a first frame that takes 50 ms already moves bars by a pixel."""
    root, bridge = window
    root.setWidth(1200)
    waveform = find(root.contentItem(), 'waveform')
    waveform.setProperty('paintCovers', painted)
    bridge.receive('audio', audio('a', 0))
    settle(root)
    bridge.receive('waveform', dict(key='a', samples=[1000] * 1024))
    settle(root)
    root.setProperty('themeChoice', 'light' if root.property('dark') else 'dark')
    root.setWidth(1265)
    settle(root)
    root.setProperty('animations', motion)
    bridge.receive('audio', audio('b', 0))
    if motion:
        assert qml(root, 'blendAnimation.running && blendAnimation.duration === 450 && waveform.blend === 0')
        qml(root, 'blendAnimation.pause()')
    settle(root)
    tops = bar_tops(root, waveform)[1:]  # the first run holds the cursor at the start
    assert find(root.contentItem(), 'noiseBars').isVisible() and len(tops) >= waveform.property('columns') - 1
    shown = f"tops {sorted(set(tops))} at blend {waveform.property('blend')}"
    assert len(set(tops)) == 1 if motion else len(set(tops)) > 10, shown
    gap_columns(root, waveform)
    root.setProperty('animations', False)


def test_painted_covers_rest_while_the_noise_stands_still(window):
    """Without motion the painted noise stands still, and nothing repaints it frame after frame."""
    from PySide6.QtCore import SIGNAL
    from PySide6.QtTest import QSignalSpy, QTest

    root, bridge = window
    waveform, mask = find(root.contentItem(), 'waveform'), find(root.contentItem(), 'noiseMask')
    assert waveform.property('paintCovers')  # the suite runs on the software renderer
    bridge.receive('audio', audio('a', 0))
    settle(root)
    QTest.qWait(100)
    painted = QSignalSpy(mask, SIGNAL('paint(QRect)'))
    QTest.qWait(300)
    assert find(root.contentItem(), 'noiseBars').isVisible() and painted.count() == 0


def test_a_track_change_reuses_the_noise_bars(window):
    """The cover rectangles outlive the settled waveform. Re-creating them on every track change blocked the
    window for about 12 ms just as the next track's first kick played."""
    root, bridge = window
    root.setWidth(1200)
    noise, waveform = find(root.contentItem(), 'noiseBars'), find(root.contentItem(), 'waveform')
    waveform.setProperty('paintCovers', False)
    bridge.receive('audio', audio('a', 1))
    settle(root)
    bridge.receive('waveform', dict(key='a', samples=[1000] * 1024))
    settle(root)

    def bars():
        return [item for item in noise.childItems() if item.objectName() == 'noiseBar']

    assert not noise.isVisible() and len(bars()) == waveform.property('columns')
    bars()[0].setProperty('kept', True)
    bridge.receive('audio', audio('b', 0))
    settle(root)
    assert noise.isVisible() and bars()[0].property('kept') is True
    # The kept bars took the new placeholder's heights the moment the noise came back.
    assert len({round(bar.height()) for bar in bars()}) > 10


def test_keys_and_cues(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    root, bridge = window
    bridge.receive('audio', audio('a', 12))
    settle(root)
    QTest.keyClick(root, Qt.Key_5)
    QTest.keyClick(root, Qt.Key_0)
    assert seeks(bridge) == [50, 0]
    # Hot cues: Ctrl+n sets one at the playhead, Alt+n jumps to it; only this track's show.
    QTest.keyClick(root, Qt.Key_2, Qt.ControlModifier)
    assert qml(root, 'trackCues[1]') == pytest.approx(12)
    assert find(root.contentItem(), 'cue2').property('visible')
    assert not find(root.contentItem(), 'cue1').property('visible')
    QTest.keyClick(root, Qt.Key_2, Qt.AltModifier)
    QTest.keyClick(root, Qt.Key_3, Qt.AltModifier)  # No cue 3: nothing happens.
    assert seeks(bridge) == [50, 0, 12]
    bridge.receive('audio', audio('b'))
    assert qml(root, 'trackCues[1]') is None
    # The Help list names them: the Playback menu's Actions and the waveform keys.
    help = qml(root, 'shortcutList()')
    for text in ('}\tSeek forward 30 s', '1–9, 0\t', 'Ctrl+1–4\t', 'Alt+1–4\t'):
        assert text in help, text


def find(item, name):
    if item.objectName() == name:
        return item
    return next((found for child in item.childItems() if (found := find(child, name))), None)


def test_previews_start_at_30_percent_once(window):
    root, bridge = window
    root.setProperty('previewStart', '30')
    bridge.receive('audio', audio('a'))
    assert seeks(bridge) == [30]
    bridge.receive('audio', audio('a', 30, seeks=1))
    assert seeks(bridge) == [30], 'once per track'
    # The next track starts at 30 % too; one the listener already moved in stays put.
    bridge.receive('audio', audio('b', 0, seeks=1))
    bridge.receive('audio', audio('c', 0, seeks=2))
    bridge.receive('audio', audio('c', 20, seeks=3))
    assert seeks(bridge) == [30, 30, 30]


def test_a_late_snapshot_keeps_the_light_and_a_served_seek_clears_it(window):
    root, bridge = window
    root.setProperty('animations', True)
    bridge.receive('audio', audio('a', 1.5))
    qml(root, 'audioClock = -1; syncClock(1.0, 5000, 1.5, 5000)')
    root.setProperty('flash', 1)
    # An audio hiccup moves the position a second without a seek: re-anchored, still lit.
    qml(root, 'syncClock(2.6, 5100, 2.7, 5100)')
    assert root.property('flash') == 1 and qml(root, 'audioClock') == pytest.approx(2.6)
    bridge.receive('audio', audio('a', 2.8, seeks=1))
    qml(root, 'syncClock(9.0, 5200, 9.1, 5200)')
    assert root.property('flash') == 0


# Levels every 10 ms from 0 s with a kick at 20 ms that is faint from 40 ms.
KICK_AT_20MS = [0, .5, 1, 1, .4, .1] + [0] * 20


def next_track(root, bridge, levels):
    """The window as the previous track left it (its last frame sampled 1.24 s), then track b starting."""
    bridge.receive('audio', audio('b', 0))
    bridge.receive('kicks', kicks('b', 0, levels))
    root.setProperty('animations', True)  # after the snapshot, so each test hands the clock its own times
    qml(root, 'clockKey = "a"; audioClock = 1.2; clockAt = 900; lastPosition = 1.3; lastTick = 990; lastSample = 1.24')
    qml(root, 'syncClock(0, 1000, 0, 1005)')  # the first snapshot of b, taken before its audio was heard


def test_a_kick_right_after_a_track_change_shows_when_clock_and_levels_arrive_together(window):
    root, bridge = window
    next_track(root, bridge, KICK_AT_20MS)
    # Its first heard snapshot reaches the window just before the frame that moves the clock.
    qml(root, 'syncClock(.029, 1029, .1, 1033); pulseTick(1033)')
    assert qml(root, 'playhead') == pytest.approx(.033)
    assert root.property('flash') == pytest.approx(1)


def test_the_first_kick_never_shows_more_than_50_ms_after_its_sample(window):
    root, bridge = window
    next_track(root, bridge, [])
    qml(root, 'syncClock(.08, 1080, .2, 1085); pulseTick(1085)')
    bridge.receive('kicks', kicks('b', 0, KICK_AT_20MS))
    qml(root, 'pulseTick(1086)')  # the sample is at 126 ms, too far past the kick at 20-30 ms
    assert root.property('flash') == 0


@pytest.mark.parametrize('before', [1.24, 2.64])
def test_a_served_seek_never_shows_a_kick_from_before_its_target(window, before):
    root, bridge = window
    levels = [0] * 7 + [.5, 1, 1, .1] + [0] * 18 + [1, 1] + [0] * 10  # levels from 1.9 s with kicks at 1.98 s and 2.19 s
    bridge.receive('audio', audio('b', 2.1, seeks=1))
    bridge.receive('kicks', kicks('b', 1.9, levels, seeks=1))
    root.setProperty('animations', True)
    qml(root, 'clockKey = "b"; clockSeeks = 0; audioClock = 1.2; clockAt = 1900; lastPosition = 1.3; lastTick = 1990; '
              f'lastSample = {before}')  # a seek forward or back
    qml(root, 'syncClock(2.0, 2000, 2.1, 2000); pulseTick(2000)')
    assert root.property('flash') < .15
    qml(root, 'syncClock(2.1, 2100, 2.3, 2100); pulseTick(2150)')
    assert root.property('flash') == pytest.approx(1)


def test_a_resume_does_not_light_a_kick_shown_before_the_pause_again(window):
    root, bridge = window
    bridge.receive('audio', audio('b', 1.1))
    bridge.receive('kicks', kicks('b', 1.0, [.5, 1, 1] + [0] * 20))
    root.setProperty('animations', True)
    qml(root, 'audioClock = -1; syncClock(.99, 1000, 1.1, 1000); pulseTick(1000)')
    assert root.property('flash') == pytest.approx(1)  # 40 ms ahead of the speaker
    root.setProperty('animations', False)  # the light stops as on a pause, before the kick was heard
    root.setProperty('animations', True)
    qml(root, 'syncClock(.995, 3000, 1.1, 3000); pulseTick(3000); pulseTick(3017)')
    assert root.property('flash') == 0


def attach_panel(worker, events, publish):
    # The backend sends ready before it looks up the connected browser.
    wait_event(events, 'account')
    worker.services.browser_link = FakeLink(publish_player=publish)


def test_the_browser_panel_mirrors_the_player_and_drives_it(backend, monkeypatch):  # noqa: F811
    """webext player.state on every change (deduplicated) and player.command onto the window's own steps."""
    from dj_digger.gui import backend as module
    from dj_digger.models import Track
    from dj_digger.player import Loaded
    from dj_digger.services.playback import Stream

    assert [module.cover_hash(s) for s in ('', '123456', 'local:abc', 'https://soundcloud.com/a/b-ü')] == [
        7, 926833366, 1713381292, 1141811965]  # Main.qml's cover.hash, computed by node
    worker, events = backend
    monkeypatch.setattr(module, 'BROWSER_DEBOUNCE', 0)
    published = []
    attach_panel(worker, events, published.append)
    run = lambda coroutine: asyncio.run_coroutine_threadsafe(coroutine, worker.loop).result(timeout=5)  # noqa: E731

    def latest(count):
        for _ in range(250):
            if len(published) >= count:
                return {k: v for k, v in published[-1].items() if k != 'at'}
            run(asyncio.sleep(.02))
        raise AssertionError(published)

    steps = []
    monkeypatch.setattr(worker, 'action_step', lambda values: asyncio.sleep(0, steps.append(values)))
    monkeypatch.setattr(worker, 'action_transport', lambda values: asyncio.sleep(0, steps.append(values)))
    run(worker.action_remote({'op': 'next'}))  # nothing loaded: nothing to step
    run(worker.action_remote({'op': 'seek', 'fraction': .5}))
    pair = ['#b8286a', '#3a5fd6', '#ff2fa8', '#1e9bff']
    idle = dict(id='', name='', stage='', label='', done=0, total=0, unit='',
                state='idle', busy=False, cancelled=False, cancellable=False)
    run(worker.action_look({'colors': pair + ['red'], 'dark': True}))
    assert latest(1) == dict(title='', artist='', playing=False, position=0.0, duration=0.0, seed=7, artwork='', colors=pair,
                             dark=True, jobs=idle, needs=0)
    track = Track('Song', '', artist='Artist', local_path='synthetic.wav', local_id='abc')
    player = worker.services.player
    player._loaded = Loaded(track, Stream('synthetic.wav', duration=100))
    try:
        worker.loop.call_soon_threadsafe(worker.publish_now_playing)
        assert latest(2) == dict(title='Song', artist='Artist', playing=False, position=0.0, duration=100.0, seed=1713381292,
                                 artwork='', colors=pair, dark=True, jobs=idle, needs=0)
        assert abs(published[-1]['at'] - time.time()) < 5  # when the position was read: the panel's clock runs from there
        worker.browser_artwork = (track.key, 'data:image/jpeg;base64,AA==')
        worker.loop.call_soon_threadsafe(worker.publish_browser)
        worker.loop.call_soon_threadsafe(worker.publish_browser)  # unchanged: not sent again
        assert latest(3)['artwork'] == 'data:image/jpeg;base64,AA=='
        run(asyncio.sleep(.1))
        assert len(published) == 3
        # While playing the position alone goes at most every BROWSER_POSITION_EVERY seconds; a seek goes at once.
        player._playing, player._offset = True, 30.0
        worker.loop.call_soon_threadsafe(worker.publish_browser)
        assert latest(4)['playing'] and latest(4)['position'] == 30.0
        player._offset = 31.0
        worker.loop.call_soon_threadsafe(worker.publish_browser)
        run(asyncio.sleep(.1))
        assert len(published) == 4
        worker.browser_sent -= module.BROWSER_POSITION_EVERY
        worker.loop.call_soon_threadsafe(worker.publish_browser)
        assert latest(5)['position'] == 31.0
        player._offset, worker.seeks = 70.0, worker.seeks + 1
        worker.loop.call_soon_threadsafe(worker.publish_browser)
        assert latest(6)['position'] == 70.0
        player._playing = False
        for op in ('prev', 'toggle', 'next', 'stop'):
            run(worker.action_remote({'op': op}))
        run(worker.action_remote({'op': 'seek', 'fraction': .25}))
        assert steps == [{'direction': -1}, {'operation': 'toggle'}, {'direction': 1}, {'operation': 'seek', 'value': 25.0}]
    finally:
        player._loaded, player._playing, player._offset = None, False, 0.0


def test_the_browser_panel_follows_the_job_and_cancels_it(backend, monkeypatch):  # noqa: F811
    """A burst of reports is sampled. A terminal frame survives browser debouncing."""
    from dj_digger.gui import backend as module

    worker, events = backend
    monkeypatch.setattr(module, 'BROWSER_DEBOUNCE', .025)
    published = []
    sampled, idle = threading.Event(), threading.Event()

    def publish(state):
        frame = state['jobs']
        published.append(frame)
        if frame['done'] == 4999:
            sampled.set()
        if frame['state'] == 'idle':
            idle.set()

    attach_panel(worker, events, publish)

    async def job(handle):
        def burst():
            for n in range(5000):
                handle.report('', n, 2**34, 'bytes')
        await worker.io(burst)
        assert await asyncio.to_thread(sampled.wait, 3)
        assert published[-1] == dict(id=handle.id, name=handle.name, stage='', label=handle.name, done=4999,
                                     total=2**34, unit='bytes', state='running', busy=True, cancelled=False,
                                     cancellable=True)
        await worker.dispatch('cancel', {'id': 'stale'})
        assert not handle.cancel.is_set()
        await worker.dispatch('remote', {'op': 'cancel'})
        assert handle.cancel.is_set()
        handle.report('', 5000, 2**34, 'bytes')

    asyncio.run_coroutine_threadsafe(worker.job('Downloading desktop update', job), worker.loop).result(timeout=5)
    frames = []
    while not frames or frames[-1]['state'] != 'idle':
        frames.append(wait_event(events, 'operationProgress'))
    assert [f['state'] for f in frames] == ['running', 'running', 'cancelling', 'finished', 'idle']
    assert frames[-2]['done'] == 5000 and frames[-2]['cancelled'] and not frames[-2]['cancellable']
    assert idle.wait(3)
    assert published[-2:] == frames[-2:]


def test_the_browser_panel_answers_only_the_gates_question_on_screen(backend, monkeypatch):  # noqa: F811
    """needs counts the gates of the open "Gates need you" question; gates answers that one and no other."""
    from dj_digger.gui import backend as module

    worker, events = backend
    monkeypatch.setattr(module, 'BROWSER_DEBOUNCE', 0)
    published = []
    attach_panel(worker, events, published.append)
    run = lambda coroutine: asyncio.run_coroutine_threadsafe(coroutine, worker.loop).result(timeout=5)  # noqa: E731
    asked = []

    async def scenario():
        other = asyncio.ensure_future(worker.ask('Settings'))  # an older question is on screen first
        await asyncio.sleep(0)
        gates = asyncio.ensure_future(worker.ask('Gates need you', opened=lambda ident: (
            setattr(worker, 'gates_waiting', (ident, 3)), worker.publish_browser(), asked.append(ident))))
        await asyncio.sleep(.1)
        assert published[-1]['needs'] == 3
        await worker.action_remote({'op': 'gates', 'choice': 'skip'})
        await asyncio.sleep(.05)
        assert not gates.done() and not other.done()  # not the one on screen: ignored
        worker.answer(next(iter(worker.questions)), {})
        await other
        await worker.action_remote({'op': 'gates', 'choice': 'skip'})
        assert await gates == {'next': 'skip'}

    run(scenario())
    assert asked


def test_import_target_takes_only_soundcloud_sets_tracks_and_profiles():
    from dj_digger.gui.backend import import_target

    assert import_target('https://www.soundcloud.com/some-dj/a_track-2/?in=some-dj/sets/x') == ('track', 'https://soundcloud.com/some-dj/a_track-2')
    assert import_target('https://soundcloud.com/some-dj/sets/deep_cuts-2') == ('set', 'https://soundcloud.com/some-dj/sets/deep_cuts-2')
    assert import_target('https://m.soundcloud.com/some-dj/sets/x/?in=y#t') == ('set', 'https://soundcloud.com/some-dj/sets/x')
    assert import_target('https://soundcloud.com/discover/sets/new-for-you%3A%3Alistener?si=x') == (
        'system-set', 'https://soundcloud.com/discover/sets/new-for-you::listener')
    assert import_target('https://soundcloud.com/discover/sets/weekly::listener') == (
        'system-set', 'https://soundcloud.com/discover/sets/weekly::listener')
    for url in ('https://soundcloud.com/some-dj', 'https://www.soundcloud.com/some-dj/sets', 'https://soundcloud.com/some-dj/tracks?x=1'):
        assert import_target(url) == ('profile', 'https://soundcloud.com/some-dj'), url
    for url in ('http://soundcloud.com/some-dj', 'https://evil.com/some-dj', 'https://soundcloud.com.evil.com/a',
                'https://api.soundcloud.com/a', 'https://user@soundcloud.com/a', 'https://soundcloud.com:444/a',
                'https://soundcloud.com/a/likes', 'https://soundcloud.com/a/track/s-secret', 'https://soundcloud.com/a/sets/b/s-secret', 'https://soundcloud.com/',
                'https://soundcloud.com/a%2Fb', 'https://soundcloud.com//a', 'javascript:alert(1)', 'https://[::1', '',
                'https://soundcloud.com/discover/sets/unrelated', 'https://soundcloud.com/discover/sets/track-stations:123',
                'https://soundcloud.com/discover/sets/weekly%253A%253Alistener',
                'https://soundcloud.com/' + 'a' * 500):
        assert import_target(url) is None, url


def test_the_browser_import_starts_the_windows_own_import(backend, monkeypatch):  # noqa: F811
    worker, events = backend
    run = lambda coroutine: asyncio.run_coroutine_threadsafe(coroutine, worker.loop).result(timeout=5)  # noqa: E731
    started = []
    monkeypatch.setattr(worker, 'action_dig', lambda values: asyncio.sleep(0, started.append(('dig', values))))
    monkeypatch.setattr(worker, 'action_profile', lambda values: asyncio.sleep(0, started.append(('profile', values))))
    for url in ('https://soundcloud.com/a/sets/b?x=1', 'https://www.soundcloud.com/a/reposts', 'https://soundcloud.com/a/t',
                'https://soundcloud.com/a/likes', 'http://soundcloud.com/a/t'):
        run(worker.action_remote({'op': 'import', 'url': url}))
    assert started == [('dig', {'target': 'https://soundcloud.com/a/sets/b', 'add': True}),
                       ('profile', {'url': 'https://soundcloud.com/a'}),
                       ('dig', {'target': 'https://soundcloud.com/a/t', 'add': True})]  # a track: a one-track playlist


def test_browser_import_acknowledges_admission_and_retries_only_once(backend, monkeypatch):  # noqa: F811
    from dj_digger.services.collection import CollectionResult

    worker, _ = backend
    seen = []
    url = 'https://soundcloud.com/discover/sets/weekly::listener'
    date = '2026-11-18'
    def collect(target, *_args, snapshot_date):
        seen.append((target, snapshot_date))
        return CollectionResult(None, None)
    monkeypatch.setattr(worker.services.collection, 'collect', collect)

    async def scenario():
        command = {'op': 'import', 'url': url, 'date': date, 'request': 'one', 'reply': seen.append}
        lock = worker.services.operations.start('Downloading')
        before = worker.generation
        try:
            await worker.action_remote(command)
            assert worker.generation == before and worker.importing is None
        finally:
            worker.services.operations.finish(lock)
        await worker.action_remote(command)
        await worker.action_remote(command)
        await worker.action_remote(dict(command, url='https://soundcloud.com/a/sets/b'))

    asyncio.run_coroutine_threadsafe(scenario(), worker.loop).result(timeout=5)
    assert seen == ['busy', 'accepted', (url, date), 'accepted', 'invalid']


def test_pasting_a_system_playlist_in_the_desktop_captures_the_local_date(backend, monkeypatch):  # noqa: F811
    from datetime import date

    from dj_digger.services.collection import CollectionResult

    worker, _ = backend
    calls = []
    monkeypatch.setattr(worker, 'form', lambda *args, **kwargs: asyncio.sleep(0, {
        'target': 'https://www.soundcloud.com/discover/sets/weekly%3A%3Alistener/?share=x',
    }))

    def collect(target, *_args, snapshot_date):
        calls.append((target, snapshot_date))
        return CollectionResult(None, None)

    monkeypatch.setattr(worker.services.collection, 'collect', collect)
    asyncio.run_coroutine_threadsafe(worker.action_dig({}), worker.loop).result(timeout=5)
    assert calls == [('https://soundcloud.com/discover/sets/weekly::listener', date.today().isoformat())]


def test_browser_show_command_reaches_the_ui(backend):  # noqa: F811
    worker, events = backend
    replies = []
    request = asyncio.run_coroutine_threadsafe(worker.action_remote({'op': 'activate', 'reply': replies.append}), worker.loop)
    activation = wait_event(events, 'activate')
    assert not replies
    activation['done']('attention')
    request.result(timeout=5)
    assert replies == ['attention']


def test_browser_show_restores_the_minimized_window(window):
    from PySide6.QtCore import Qt

    root, bridge = window
    root.showMinimized()
    assert root.windowStates() & Qt.WindowMinimized
    bridge.receive('activate', {})
    assert not root.windowStates() & Qt.WindowMinimized


def test_browser_show_brings_the_window_up_maximized_and_keeps_full_screen(window):
    from PySide6.QtCore import Qt

    root, bridge = window
    for start in (root.showMinimized, root.showNormal):
        start()
        bridge.receive('activate', {})
        assert root.windowStates() & Qt.WindowMaximized, start
        assert not root.windowStates() & Qt.WindowMinimized, start
        assert root.isVisible()
    root.showFullScreen()
    bridge.receive('activate', {})  # the person's F11 full screen stays full screen
    assert root.windowStates() == Qt.WindowFullScreen


def test_the_window_tells_the_browser_panel_its_colours(window):
    root, bridge = window
    looks = [c[1] for c in bridge.backend.calls if c[0] == 'look']
    dark = qml(root, 'root.dark')
    assert looks and looks[-1] == {'colors': ['#b8286a', '#3a5fd6', '#ff2fa8', '#1e9bff'] if dark else
                                   ['#ff2187', '#4d77ff', '#ff0094', '#42b1ff'], 'dark': dark}
    root.setProperty('colorPair', 'green-yellow')
    assert [c[1] for c in bridge.backend.calls if c[0] == 'look'][-1]['colors'][0] == ('#1a8f45' if dark else '#069d3e')
    root.setProperty('themeChoice', 'light' if dark else 'dark')
    assert [c[1] for c in bridge.backend.calls if c[0] == 'look'][-1] == {
        'colors': ['#069d3e', '#a18606', '#00c43e', '#c1a900'] if dark else ['#1a8f45', '#a88d0a', '#2bff6e', '#ffe000'],
        'dark': not dark}


def test_cover_crop_uses_same_side_for_each_output():
    import base64

    from PySide6.QtCore import QBuffer, QByteArray
    from PySide6.QtGui import QColor, QImage

    from dj_digger.gui.artwork import label_image

    image = QImage(80, 20, QImage.Format_RGB32)
    image.fill(QColor('red'))
    for x in range(40, 80):
        for y in range(20):
            image.setPixelColor(x, y, QColor('blue'))
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QBuffer.WriteOnly)
    image.save(buffer, 'PNG')
    for circle, jpeg in ((True, False), (False, False), (False, True)):
        for offset, color in ((0, 'red'), (1, 'blue')):
            url = label_image(bytes(data), 16, circle, jpeg, offset)
            pixel = QImage.fromData(base64.b64decode(url.split(',')[1])).pixelColor(8, 8)
            assert (pixel.red() > pixel.blue()) == (color == 'red')


def test_preferences_cover_can_be_dragged(window, tmp_path):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QImage
    from PySide6.QtTest import QTest

    from dj_digger.gui.backend import field

    root, bridge = window
    path = tmp_path / 'album #1.jpg'
    image = QImage(192, 96, QImage.Format_RGB32)
    image.fill(Qt.red)
    assert image.save(str(path))
    bridge.receive('question', dict(id='prefs', title='Preferences', ok='Save', fields=[
        field('default_artwork', 'Cover', str(path), 'image'),
        field('artwork_crop', 'Drag to position the cover', .5, 'crop'),
    ]))
    preview = find(root.contentItem(), 'coverCropPreview')
    for _ in range(20):
        settle(root)
        if preview.childItems()[0].width() > preview.width():
            break
    assert preview.childItems()[0].width() > preview.width()
    center = preview.mapToScene(QPointF(64, 64)).toPoint()
    QTest.mousePress(root, Qt.LeftButton, pos=center)
    QTest.mouseMove(root, center + QPoint(45, 0))
    QTest.mouseRelease(root, Qt.LeftButton, pos=center + QPoint(45, 0))
    after = qml(root, 'dialog.values.artwork_crop')
    assert 0 < after < .5
    QTest.keyClick(root, Qt.Key_Right)
    assert qml(root, 'dialog.values.artwork_crop') > after


def frames_over(root, bridge, audio, *, phase=0., jitter=False):
    """Real KickEnergy levels crossing the bridge's Qt signal, then the window's frame loop at 60 Hz or jittery.

    Returns the levels' times and values and, per frame, the track time it showed and its flash."""
    import numpy as np
    from helpers import RATE

    from dj_digger.beats import KickEnergy

    energy = KickEnergy()
    for offset in range(0, len(audio), RATE):
        energy.feed(audio[offset:offset + RATE], offset / 2 / RATE)
    start, step, levels = energy.levels(-1, 1e9)
    bridge.event.emit('audio', dict(key='k', title='Kick', playing=True, position=1e3, duration=1e3, seeks=0, playbackId='k-1'))
    bridge.event.emit('kicks', kicks('k', start, levels, step=step))
    # Plain numbers on the QML side; a numpy float would reach it as an opaque object.
    assert qml(root, 'typeof kickStart === "number" && typeof kickStep === "number"'
                     ' && kickLevels.every(level => typeof level === "number")')
    assert qml(root, 'kickLevels.some(level => level > .05 && level < .95)')
    begin = start + .1
    qml(root, f'audioClock = {begin}; clockAt = 0; lastPosition = 1e3; clockKey = "k"; lastTick = 0; flash = 0; lastSample = 0')
    pace = np.random.default_rng(7).choice([8., 1000 / 60, 33.], size=10_000) if jitter else np.full(10_000, 1000 / 60)
    shown, now = [], phase
    for interval in pace:
        if begin + now / 1000 > start + len(levels) * step - .3:
            break
        qml(root, f'pulseTick({now})')
        shown.append((begin + now / 1000 + root.property('displayLead'), root.property('flash')))
        now += interval
    return start + np.arange(len(levels)) * step, np.array(levels), np.array(shown)


@pytest.mark.parametrize('jitter,phase', [(False, 0.), (False, 6.), (False, 12.), (True, 0.)])
def test_the_light_shows_each_kick_once_at_its_own_strength_at_any_frame_rate(window, jitter, phase):
    import numpy as np
    from helpers import KICKS, RATE, add, stereo
    from test_beats import sixteenths

    root, bridge = window
    root.setProperty('animations', True)
    # 145 BPM with a loud falling bass on every sixteenth, then kicks at three strengths.
    soft, strengths = np.zeros(4 * RATE), [.25, .75, 1.25, 1.75, 2.25, 2.75]
    for hit, gain in zip(strengths, [.6, .3, .15] * 2):
        add(soft, hit, KICKS['plain'], gain)
    for audio, hits in (*(sixteenths(KICKS[kick]) for kick in ('plain', 'driven', 'punch')), (stereo(soft), strengths)):
        times, levels, shown = frames_over(root, bridge, audio, phase=phase, jitter=jitter)
        at, flash = shown[:, 0], shown[:, 1]
        kicks = [k for k in hits if at[0] + .05 < k < at[-1] - .2]
        assert len(kicks) >= 3
        # Lit peaks: frames brighter than both neighbours and past the gate.
        lit = [at[i] for i in range(1, len(flash) - 1)
               if flash[i] > root.property('gate') and flash[i] >= flash[i - 1] and flash[i] > flash[i + 1]]
        assert all(any(-.03 < peak - k < .06 for k in kicks) for peak in lit), 'no light from a tail or the bass'
        for k in kicks:
            near = (at > k - .03) & (at < k + .06)
            # Exactly one lit peak: every kick shows past the gate, and only once.
            assert sum(-.03 < peak - k < .06 for peak in lit) == 1
            # The frame that passes the kick shows its full level, whichever 10 ms level fell between frames.
            assert flash[near].max() == pytest.approx(levels[(times > k - .03) & (times < k + .06)].max(), abs=.01)
    # The three strengths stay apart on the light, as on the levels.
    peaks = [flash[(at > k - .03) & (at < k + .06)].max() for k in (1.75, 2.25, 2.75)]
    assert peaks[0] > .9 and .4 < peaks[1] < .8 and .1 < peaks[2] < .4
    # Animations off (the motion kill switch) puts the light out at once and keeps it out.
    qml(root, 'flash = 1')
    root.setProperty('animations', False)
    assert root.property('flash') == 0 and root.property('glow') == 0 and not root.property('pulsing')
