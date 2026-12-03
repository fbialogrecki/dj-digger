"""macOS remote commands and Now Playing state (pyobjc MediaPlayer)."""
from MediaPlayer import (
    MPMediaItemPropertyTitle,
    MPNowPlayingInfoCenter,
    MPNowPlayingInfoPropertyPlaybackRate,
    MPNowPlayingPlaybackStatePaused,
    MPNowPlayingPlaybackStatePlaying,
    MPNowPlayingPlaybackStateStopped,
    MPRemoteCommandCenter,
    MPRemoteCommandHandlerStatusCommandFailed,
    MPRemoteCommandHandlerStatusSuccess,
)

from .backend import media_allows
from .media_keys import SessionControls

COMMANDS = {
    'playCommand': 'play', 'pauseCommand': 'pause', 'togglePlayPauseCommand': 'toggle',
    'stopCommand': 'stop', 'nextTrackCommand': 'next', 'previousTrackCommand': 'previous',
}


class NowPlaying(SessionControls):
    def __init__(self, bridge):
        self.targets = []
        super().__init__(bridge)

    def register(self, epoch):
        center = MPRemoteCommandCenter.sharedCommandCenter()
        for name, command in COMMANDS.items():
            remote = getattr(center, name)()
            self.targets.append((remote, remote.addTargetWithHandler_(self._handler(epoch, command))))

    def _handler(self, epoch, command):
        def handle(event):
            if not self.owns(epoch):
                return MPRemoteCommandHandlerStatusCommandFailed
            self.press(epoch, command)
            return MPRemoteCommandHandlerStatusSuccess
        return handle

    def update(self, state):
        center = MPRemoteCommandCenter.sharedCommandCenter()
        for name, command in COMMANDS.items():
            getattr(center, name)().setEnabled_(media_allows(state, command))
        info = MPNowPlayingInfoCenter.defaultCenter()
        # No track data: the session carries none, as with MPRIS.
        info.setNowPlayingInfo_({MPMediaItemPropertyTitle: 'DJ Digger',
                                 MPNowPlayingInfoPropertyPlaybackRate: 1.0 if state['playing'] else 0.0})
        # Apple: set on every start or halt of playback, or remote control may not work.
        info.setPlaybackState_(MPNowPlayingPlaybackStatePlaying if state['playing'] else MPNowPlayingPlaybackStatePaused)

    def unregister(self):
        while self.targets:
            remote, target = self.targets.pop()
            remote.removeTarget_(target)
            remote.setEnabled_(False)
        info = MPNowPlayingInfoCenter.defaultCenter()
        info.setNowPlayingInfo_(None)
        info.setPlaybackState_(MPNowPlayingPlaybackStateStopped)
