"""Windows System Media Transport Controls of the desktop window (pywinrt)."""
from winrt.windows.media import (
    MediaPlaybackStatus,
    MediaPlaybackType,
    SystemMediaTransportControlsButton,
)
from winrt.windows.media.interop import get_for_window

from .backend import media_allows
from .media_keys import SessionControls

BUTTONS = {
    SystemMediaTransportControlsButton.PLAY: 'play', SystemMediaTransportControlsButton.PAUSE: 'pause',
    SystemMediaTransportControlsButton.STOP: 'stop', SystemMediaTransportControlsButton.NEXT: 'next',
    SystemMediaTransportControlsButton.PREVIOUS: 'previous',
}


class Smtc(SessionControls):
    def __init__(self, bridge, window):
        self.window = window
        self.controls = self.token = None
        super().__init__(bridge)

    def register(self, epoch):
        if self.controls is None:
            # A Win32 app has no CoreWindow; SMTC is reached through its own top-level HWND.
            self.controls = get_for_window(int(self.window.winId()))
        # A WinRT pool thread may call it late: read the plain value there and hand only that, with the
        # epoch of this registration, to the Qt thread.
        self.token = self.controls.add_button_pressed(
            lambda sender, args: self.press(epoch, BUTTONS.get(args.button)))
        updater = self.controls.display_updater
        updater.type = MediaPlaybackType.MUSIC  # No title: the session carries no track data.
        updater.update()
        self.controls.is_enabled = True

    def update(self, state):
        controls = self.controls
        controls.is_play_enabled = media_allows(state, 'play')
        controls.is_pause_enabled = media_allows(state, 'pause')
        controls.is_stop_enabled = media_allows(state, 'stop')
        controls.is_next_enabled = media_allows(state, 'next')
        controls.is_previous_enabled = media_allows(state, 'previous')
        # Windows turns the hardware Play/Pause key into PLAY or PAUSE from this status.
        controls.playback_status = (MediaPlaybackStatus.PLAYING if state['playing'] else
                                    MediaPlaybackStatus.PAUSED if state['track'] else MediaPlaybackStatus.CHANGING)

    def unregister(self):
        if self.controls is None:
            return
        self.controls.is_enabled = False  # First: releasing the key must survive a later failing call.
        if self.token is not None:
            self.controls.remove_button_pressed(self.token)
            self.token = None
        self.controls.playback_status = MediaPlaybackStatus.CLOSED
