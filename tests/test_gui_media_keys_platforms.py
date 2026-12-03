"""Adapter tests for Windows SMTC and macOS MediaPlayer against fake platform modules.

These are not system tests: the fakes only mirror the pywinrt and pyobjc surfaces the adapters
use, so routing by the real OS stays unverified here.
"""
import enum
import logging
import os
import sys
import threading
import types

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
pytest.importorskip('PySide6')

from test_gui import app  # noqa: E402,F401 (fixture)

ADAPTERS = ('dj_digger.gui.smtc', 'dj_digger.gui.now_playing_macos')


def media(epoch, track=3, playing=True, next=True, previous=True):
    return dict(epoch=epoch, track=track, playing=playing, next=next, previous=previous)


class PassiveBackend:
    def __init__(self, emit):
        self.calls = []

    def submit(self, *args):
        self.calls.append(args)


@pytest.fixture
def bridge(app, tmp_path, monkeypatch):  # noqa: F811
    from dj_digger.gui.bridge import Bridge

    for name in ('XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(name, str(tmp_path / name))
    for name in ADAPTERS:
        monkeypatch.delitem(sys.modules, name, raising=False)
    bridge = Bridge(None, backend_factory=PassiveBackend, home_path=tmp_path)
    bridge.backend.calls.clear()  # its start request
    yield bridge
    bridge.stop_media()
    for name in ADAPTERS:  # Their imports bound the fakes; the next test imports afresh.
        sys.modules.pop(name, None)
        if hasattr(sys.modules['dj_digger.gui'], name.rsplit('.', 1)[1]):
            delattr(sys.modules['dj_digger.gui'], name.rsplit('.', 1)[1])
    bridge.deleteLater()


@pytest.fixture
def qt_window(app):  # noqa: F811
    from PySide6.QtGui import QWindow
    from PySide6.QtTest import QTest

    window = QWindow()
    window.show()
    window.requestActivate()
    assert QTest.qWaitForWindowActive(window)
    yield window
    window.destroy()


def from_os_thread(call):
    """Run an OS callback on a thread of its own, as WinRT's pool and Cocoa may do."""
    result = []
    thread = threading.Thread(target=lambda: result.append(call()))
    thread.start()
    thread.join(3)
    return result[0]


def spin():
    from PySide6.QtCore import QCoreApplication
    QCoreApplication.processEvents()


def press_qt(window, key):
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    event = QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier)
    QCoreApplication.sendEvent(window, event)
    return event.isAccepted()


# --- Windows: strict fakes of the pywinrt surface (winrt-Windows.Media 4.x stubs) ---

class MediaPlaybackStatus(enum.IntEnum):
    CLOSED = 0
    CHANGING = 1
    STOPPED = 2
    PLAYING = 3
    PAUSED = 4


class MediaPlaybackType(enum.IntEnum):
    UNKNOWN = 0
    MUSIC = 1


class Button(enum.IntEnum):
    PLAY = 0
    PAUSE = 1
    STOP = 2
    RECORD = 3
    FAST_FORWARD = 4
    REWIND = 5
    NEXT = 6
    PREVIOUS = 7


class DisplayUpdater:
    __slots__ = ('type', 'updates')

    def __init__(self):
        self.type, self.updates = MediaPlaybackType.UNKNOWN, 0

    def update(self):
        self.updates += 1


class Controls:
    __slots__ = ('is_enabled', 'is_play_enabled', 'is_pause_enabled', 'is_stop_enabled', 'is_next_enabled',
                 'is_previous_enabled', 'playback_status', 'display_updater', 'handlers', 'tokens')

    def __init__(self):
        self.is_enabled = self.is_play_enabled = self.is_pause_enabled = self.is_stop_enabled = False
        self.is_next_enabled = self.is_previous_enabled = False
        self.playback_status = MediaPlaybackStatus.CLOSED
        self.display_updater = DisplayUpdater()
        self.handlers, self.tokens = {}, iter(range(1, 100))

    def add_button_pressed(self, handler):
        token = next(self.tokens)
        self.handlers[token] = handler
        return token

    def remove_button_pressed(self, token):
        del self.handlers[token]

    def fire(self, button):
        args = types.SimpleNamespace(button=button)
        for handler in list(self.handlers.values()):
            handler(self, args)

    def enabled(self):
        return dict(play=self.is_play_enabled, pause=self.is_pause_enabled, stop=self.is_stop_enabled,
                    next=self.is_next_enabled, previous=self.is_previous_enabled)


def install_winrt(monkeypatch, get_for_window):
    media_module = types.ModuleType('winrt.windows.media')
    media_module.MediaPlaybackStatus = MediaPlaybackStatus
    media_module.MediaPlaybackType = MediaPlaybackType
    media_module.SystemMediaTransportControlsButton = Button
    interop = types.ModuleType('winrt.windows.media.interop')
    interop.get_for_window = get_for_window
    for name, module in {'winrt': types.ModuleType('winrt'), 'winrt.windows': types.ModuleType('winrt.windows'),
                         'winrt.windows.media': media_module, 'winrt.windows.media.interop': interop}.items():
        monkeypatch.setitem(sys.modules, name, module)


def test_smtc_adapter_session_command_path_and_qt_dedup(bridge, qt_window, monkeypatch):
    from PySide6.QtCore import Qt

    from dj_digger.gui.media_keys import MediaKeys, system_controls

    controls, windows = Controls(), []

    def get_for_window(hwnd):
        windows.append(hwnd)
        return controls

    install_winrt(monkeypatch, get_for_window)
    native = system_controls(bridge, qt_window, 'win32')
    assert type(native).__name__ == 'Smtc'
    keys = MediaKeys(qt_window, bridge, native)
    calls = bridge.backend.calls

    # No session: nothing is registered, so the key stays with whichever player has one.
    assert not windows and not controls.handlers and not controls.is_enabled
    assert not native.owns(0)

    bridge.receive('media', media(1, track=0, playing=False, next=False, previous=False))
    assert windows == [int(qt_window.winId())]
    assert len(controls.handlers) == 1 and controls.is_enabled and native.owns(1)
    assert controls.display_updater.type == MediaPlaybackType.MUSIC and controls.display_updater.updates == 1
    assert controls.playback_status == MediaPlaybackStatus.CHANGING
    assert controls.enabled() == dict(play=False, pause=False, stop=True, next=False, previous=False)

    bridge.receive('media', media(1))
    assert controls.playback_status == MediaPlaybackStatus.PLAYING
    assert controls.enabled() == dict(play=True, pause=True, stop=True, next=True, previous=True)
    bridge.receive('media', media(1, playing=False, next=False))
    assert controls.playback_status == MediaPlaybackStatus.PAUSED and not controls.is_next_enabled
    bridge.receive('media', media(1))

    # ButtonPressed on a foreign thread reaches the single command path only on the Qt thread.
    from_os_thread(lambda: controls.fire(Button.PAUSE))
    assert calls == []
    spin()
    assert calls == [('media', dict(epoch=1, command='pause'))]
    calls.clear()
    for button in (Button.PLAY, Button.STOP, Button.NEXT, Button.PREVIOUS, Button.RECORD, Button.REWIND):
        controls.fire(button)
    spin()
    assert calls == [('media', dict(epoch=1, command=op)) for op in ('play', 'stop', 'next', 'previous')]

    # One physical press seen by both Windows and Qt runs once: Qt defers while SMTC owns the session.
    # The bridge's 200 ms pairing cannot do this, since SMTC says PAUSE where Qt says toggle.
    calls.clear()
    assert not press_qt(qt_window, Qt.Key_MediaTogglePlayPause)
    controls.fire(Button.PAUSE)
    spin()
    assert calls == [('media', dict(epoch=1, command='pause'))]

    # A press raised during the session but delivered after its end does nothing.
    calls.clear()
    from_os_thread(lambda: controls.fire(Button.PLAY))
    bridge.receive('media', {})
    spin()
    assert calls == []
    assert not controls.handlers and not controls.is_enabled
    assert controls.playback_status == MediaPlaybackStatus.CLOSED and not native.owns(1)

    # The next session re-registers the same window's controls.
    bridge.receive('media', media(2))
    assert windows == [int(qt_window.winId())] and len(controls.handlers) == 1 and native.owns(2)
    bridge.stop_media()
    assert not controls.handlers and not controls.is_enabled
    qt_window.removeEventFilter(keys)


# --- macOS: strict fakes of the pyobjc MediaPlayer surface (ObjC selectors) ---

class RemoteCommand:
    __slots__ = ('enabled', 'handlers')

    def __init__(self):
        self.enabled, self.handlers = True, []

    def addTargetWithHandler_(self, handler):
        target = object()
        self.handlers.append((target, handler))
        return target

    def removeTarget_(self, target):
        self.handlers = [item for item in self.handlers if item[0] is not target]

    def setEnabled_(self, value):
        self.enabled = value

    def fire(self):
        return [handler(object()) for _, handler in self.handlers]


NAMES = ('playCommand', 'pauseCommand', 'togglePlayPauseCommand', 'stopCommand', 'nextTrackCommand',
         'previousTrackCommand')


class CommandCenter:
    def __init__(self):
        self.commands = {name: RemoteCommand() for name in NAMES}
        for name, command in self.commands.items():
            setattr(self, name, lambda command=command: command)


class InfoCenter:
    __slots__ = ('info', 'state')

    def __init__(self):
        self.info, self.state = None, 0

    def setNowPlayingInfo_(self, info):
        self.info = info

    def setPlaybackState_(self, state):
        self.state = state


def install_media_player(monkeypatch):
    center, info = CommandCenter(), InfoCenter()
    module = types.ModuleType('MediaPlayer')
    module.MPRemoteCommandCenter = types.SimpleNamespace(sharedCommandCenter=lambda: center)
    module.MPNowPlayingInfoCenter = types.SimpleNamespace(defaultCenter=lambda: info)
    values = dict(MPMediaItemPropertyTitle='title', MPNowPlayingInfoPropertyPlaybackRate='playbackRate',
                  MPNowPlayingPlaybackStatePlaying=1, MPNowPlayingPlaybackStatePaused=2,
                  MPNowPlayingPlaybackStateStopped=3, MPRemoteCommandHandlerStatusSuccess=0,
                  MPRemoteCommandHandlerStatusCommandFailed=200)
    for name, value in values.items():
        setattr(module, name, value)
    monkeypatch.setitem(sys.modules, 'MediaPlayer', module)
    return center, info


def test_now_playing_adapter_session_command_path(bridge, qt_window, monkeypatch):
    from dj_digger.gui.media_keys import system_controls

    center, info = install_media_player(monkeypatch)
    native = system_controls(bridge, qt_window, 'darwin')
    assert type(native).__name__ == 'NowPlaying'
    calls = bridge.backend.calls
    commands = center.commands

    assert all(not command.handlers for command in commands.values()) and info.info is None

    bridge.receive('media', media(1, track=0, playing=False, next=False, previous=False))
    assert all(len(command.handlers) == 1 for command in commands.values())
    assert {name: command.enabled for name, command in commands.items()} == dict(
        playCommand=False, pauseCommand=False, togglePlayPauseCommand=False, stopCommand=True,
        nextTrackCommand=False, previousTrackCommand=False)
    assert info.state == 2

    bridge.receive('media', media(1))
    assert all(command.enabled for command in commands.values())
    # The Now Playing entry names the app only; the session carries no track data.
    assert info.info == {'title': 'DJ Digger', 'playbackRate': 1.0} and info.state == 1
    bridge.receive('media', media(1, playing=False))
    assert info.info['playbackRate'] == 0.0 and info.state == 2

    assert from_os_thread(commands['togglePlayPauseCommand'].fire) == [0]
    assert calls == []
    spin()
    assert calls == [('media', dict(epoch=1, command='toggle'))]
    calls.clear()
    for name in NAMES:
        assert commands[name].fire() == [0]
    spin()
    assert calls == [('media', dict(epoch=1, command=op))
                     for op in ('play', 'pause', 'toggle', 'stop', 'next', 'previous')]

    calls.clear()
    from_os_thread(commands['playCommand'].fire)
    bridge.receive('media', {})
    spin()
    assert calls == [] and not native.owns(1)
    assert all(not command.handlers and not command.enabled for command in commands.values())
    assert info.info is None and info.state == 3

    bridge.receive('media', media(2))
    assert all(len(command.handlers) == 1 for command in commands.values()) and native.owns(2)


def test_missing_platform_modules_leave_no_adapter(bridge, qt_window, monkeypatch, caplog):
    from dj_digger.gui.media_keys import system_controls

    for name in ('winrt', 'winrt.windows', 'winrt.windows.media', 'winrt.windows.media.interop', 'MediaPlayer'):
        monkeypatch.setitem(sys.modules, name, None)
    with caplog.at_level(logging.WARNING, logger='dj_digger.gui.media_keys'):
        assert system_controls(bridge, qt_window, 'win32') is None
        assert system_controls(bridge, qt_window, 'darwin') is None
        assert system_controls(bridge, qt_window, 'freebsd') is None
    assert [record.getMessage() for record in caplog.records] == [
        'System media controls are unavailable (ModuleNotFoundError)'] * 2


def test_failing_os_call_hands_keys_back_to_qt(bridge, qt_window, monkeypatch, caplog):
    from PySide6.QtCore import Qt

    from dj_digger.gui.media_keys import MediaKeys, system_controls

    def get_for_window(hwnd):
        raise OSError('synthetic PRIVATE failure')

    install_winrt(monkeypatch, get_for_window)
    with caplog.at_level(logging.WARNING, logger='dj_digger.gui.media_keys'):
        native = system_controls(bridge, qt_window, 'win32')
        keys = MediaKeys(qt_window, bridge, native)
        bridge.receive('media', media(1))
        bridge.receive('media', media(1, playing=False))
        bridge.receive('media', {})
        bridge.receive('media', media(2))
    assert [record.getMessage() for record in caplog.records] == ['System media controls are unavailable (OSError)']
    assert not native.owns(2)
    bridge.backend.calls.clear()
    assert press_qt(qt_window, Qt.Key_MediaTogglePlayPause)
    assert bridge.backend.calls == [('media', dict(epoch=2, command='toggle'))]
    qt_window.removeEventFilter(keys)


def test_failing_status_update_mid_session_releases_smtc(bridge, qt_window, monkeypatch, caplog):
    from PySide6.QtCore import Qt

    from dj_digger.gui.media_keys import MediaKeys, system_controls

    class FlakyControls(Controls):
        @property
        def playback_status(self):
            return Controls.playback_status.__get__(self)

        @playback_status.setter
        def playback_status(self, value):
            if value == MediaPlaybackStatus.PAUSED:
                raise OSError('synthetic PRIVATE failure')
            Controls.playback_status.__set__(self, value)

    controls = FlakyControls()
    install_winrt(monkeypatch, lambda hwnd: controls)
    native = system_controls(bridge, qt_window, 'win32')
    keys = MediaKeys(qt_window, bridge, native)
    bridge.receive('media', media(1))
    assert native.owns(1) and controls.is_enabled and controls.handlers
    with caplog.at_level(logging.WARNING, logger='dj_digger.gui.media_keys'):
        bridge.receive('media', media(1, playing=False))
    assert [record.getMessage() for record in caplog.records] == ['System media controls are unavailable (OSError)']
    assert not native.owns(1) and not controls.is_enabled and not controls.handlers
    bridge.backend.calls.clear()
    assert press_qt(qt_window, Qt.Key_MediaTogglePlayPause)
    assert bridge.backend.calls == [('media', dict(epoch=1, command='toggle'))]
    qt_window.removeEventFilter(keys)


# --- A callback is bound to the session that registered it, not to whichever session is current ---

@pytest.mark.parametrize('direct', [False, True], ids=['via-no-session', 'epoch-change-only'])
def test_smtc_stale_handler_cannot_drive_the_next_session(bridge, qt_window, monkeypatch, direct):
    from dj_digger.gui.media_keys import system_controls

    controls = Controls()
    install_winrt(monkeypatch, lambda hwnd: controls)
    native = system_controls(bridge, qt_window, 'win32')
    calls = bridge.backend.calls
    bridge.receive('media', media(1))
    (old,) = controls.handlers.values()
    if not direct:
        bridge.receive('media', {})
    bridge.receive('media', media(2))
    assert native.owns(2) and len(controls.handlers) == 1

    pause = types.SimpleNamespace(button=Button.PAUSE)
    old(controls, pause)
    from_os_thread(lambda: old(controls, pause))
    spin()
    assert calls == []
    controls.fire(Button.PAUSE)
    spin()
    assert calls == [('media', dict(epoch=2, command='pause'))]


@pytest.mark.parametrize('direct', [False, True], ids=['via-no-session', 'epoch-change-only'])
def test_now_playing_stale_handler_cannot_drive_the_next_session(bridge, qt_window, monkeypatch, direct):
    from dj_digger.gui.media_keys import system_controls

    center, _ = install_media_player(monkeypatch)
    native = system_controls(bridge, qt_window, 'darwin')
    calls = bridge.backend.calls
    toggle = center.commands['togglePlayPauseCommand']
    bridge.receive('media', media(1))
    ((_, old),) = toggle.handlers
    if not direct:
        bridge.receive('media', {})
    bridge.receive('media', media(2))
    assert native.owns(2) and len(toggle.handlers) == 1

    assert old(object()) == 200  # MPRemoteCommandHandlerStatusCommandFailed
    assert from_os_thread(lambda: old(object())) == 200
    spin()
    assert calls == []
    assert toggle.fire() == [0]
    spin()
    assert calls == [('media', dict(epoch=2, command='toggle'))]
