"""Physical media keys delivered to the active Qt window, and the OS media session beside it."""
import logging
import sys

from PySide6.QtCore import QEvent, QObject, Qt, Signal, Slot

from .backend import media_allows

LOGGER = logging.getLogger(__name__)
COMMANDS = {
    Qt.Key_MediaTogglePlayPause: 'toggle', Qt.Key_MediaPlay: 'play', Qt.Key_MediaPause: 'pause',
    Qt.Key_MediaStop: 'stop', Qt.Key_MediaNext: 'next', Qt.Key_MediaPrevious: 'previous',
}


class MediaKeys(QObject):
    def __init__(self, window, bridge, native=None):
        super().__init__(window)
        self.bridge = bridge
        self.native = native
        window.installEventFilter(self)

    def eventFilter(self, window, event):
        if event.type() not in (QEvent.ShortcutOverride, QEvent.KeyPress):
            return False
        command = COMMANDS.get(event.key())
        state = self.bridge.media
        if (not media_allows(state, command) or event.modifiers() != Qt.NoModifier
                or not window.isActive() or not window.isVisible()
                or window.windowState() == Qt.WindowMinimized
                or (self.native is not None and self.native.owns(state['epoch']))):
            return False
        if event.type() == QEvent.ShortcutOverride:
            event.accept()
            return True
        if event.isAutoRepeat():
            return True
        return self.bridge.media_command(state['epoch'], command, source='qt')


class SessionControls(QObject):
    """An OS media session held exactly while the bridge has a transport session.

    Subclasses implement register(epoch), update(state) and unregister(); OS callbacks call
    press(epoch, command) from any thread with the epoch their registration was made for, so a late
    callback cannot act on a later session. A failing OS call drops the adapter for good, so the Qt
    path takes over.
    """
    pressed = Signal(int, str)

    def __init__(self, bridge):
        super().__init__(bridge)
        self.bridge = bridge
        self.epoch = 0
        self.failed = False
        self.pressed.connect(self._deliver)  # queued when the OS calls back on its own thread
        bridge.media_changed.connect(self.sync)
        self.sync()

    def owns(self, epoch):
        return not self.failed and bool(epoch) and epoch == self.epoch

    def press(self, epoch, command):
        if command:
            self.pressed.emit(epoch, command)

    @Slot(int, str)
    def _deliver(self, epoch, command):
        if self.owns(epoch):
            self.bridge.media_command(epoch, command, source='native')

    @Slot()
    def sync(self):
        if self.failed:
            return
        state = self.bridge.media
        epoch = state.get('epoch', 0)
        try:
            if epoch:
                if epoch != self.epoch:
                    if self.epoch:  # A new session without an intervening end: drop the old one's callbacks.
                        self.epoch = 0
                        self.unregister()
                    self.register(epoch)
                    self.epoch = epoch
                self.update(state)
            elif self.epoch:
                self.epoch = 0
                self.unregister()
        except Exception as exc:
            self.failed = True
            LOGGER.warning('System media controls are unavailable (%s)', type(exc).__name__)
            try:
                self.unregister()
            except Exception:
                pass  # Already logged; a half-made registration has nothing more to release.


def system_controls(bridge, window, platform=sys.platform):
    """The OS media session adapter for this platform, or None to leave Qt alone in charge."""
    if platform.startswith('linux'):
        try:
            from .mpris import Mpris
        except ImportError:
            return None  # QtDBus is optional for foreground controls.
        return Mpris(bridge)
    try:
        if platform == 'win32':
            from .smtc import Smtc
            return Smtc(bridge, window)
        if platform == 'darwin':
            from .now_playing_macos import NowPlaying
            return NowPlaying(bridge)
    except Exception as exc:
        LOGGER.warning('System media controls are unavailable (%s)', type(exc).__name__)
    return None
