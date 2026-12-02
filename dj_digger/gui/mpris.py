"""Linux MPRIS on a dedicated QtDBus connection for each transport session."""
from uuid import uuid4

from PySide6.QtCore import ClassInfo, Property, QMetaType, QObject, QThreadPool, Signal, Slot
from PySide6.QtDBus import (
    QDBusAbstractAdaptor,
    QDBusArgument,
    QDBusConnection,
    QDBusConnectionInterface,
    QDBusMessage,
    QDBusObjectPath,
    QDBusPendingCallWatcher,
    QDBusServiceWatcher,
)

ROOT = 'org.mpris.MediaPlayer2'
PLAYER = ROOT + '.Player'
SERVICE = ROOT + '.dj_digger'
PATH = '/org/mpris/MediaPlayer2'
DBUS = 'org.freedesktop.DBus'
TIMEOUT_MS = 1000


@ClassInfo(**{'D-Bus Interface': ROOT})
class Identity(QDBusAbstractAdaptor):
    Identity = Property(str, lambda self: 'DJ Digger', constant=True)
    DesktopEntry = Property(str, lambda self: 'dj-digger', constant=True)
    CanQuit = Property(bool, lambda self: False, constant=True)
    CanRaise = Property(bool, lambda self: False, constant=True)
    HasTrackList = Property(bool, lambda self: False, constant=True)
    SupportedUriSchemes = Property('QStringList', lambda self: [], constant=True)
    SupportedMimeTypes = Property('QStringList', lambda self: [], constant=True)

    @Slot()
    def Raise(self):
        pass

    @Slot()
    def Quit(self):
        pass


@ClassInfo(**{'D-Bus Interface': PLAYER})
class Player(QDBusAbstractAdaptor):
    PlaybackStatus = Property(str, lambda self: self.parent().properties['PlaybackStatus'])
    Metadata = Property('QVariantMap', lambda self: self.parent().properties['Metadata'])
    CanPlay = Property(bool, lambda self: self.parent().properties['CanPlay'])
    CanPause = Property(bool, lambda self: self.parent().properties['CanPause'])
    CanGoNext = Property(bool, lambda self: self.parent().properties['CanGoNext'])
    CanGoPrevious = Property(bool, lambda self: self.parent().properties['CanGoPrevious'])
    CanControl = Property(bool, lambda self: True, constant=True)
    CanSeek = Property(bool, lambda self: False, constant=True)
    Rate = Property(float, lambda self: 1.0, lambda self, value: None)
    Volume = Property(float, lambda self: 1.0, lambda self, value: None)
    MinimumRate = Property(float, lambda self: 1.0, constant=True)
    MaximumRate = Property(float, lambda self: 1.0, constant=True)
    Position = Property('qlonglong', lambda self: 0)

    @Slot()
    def PlayPause(self):
        self.parent().command('toggle')

    @Slot()
    def Play(self):
        self.parent().command('play')

    @Slot()
    def Pause(self):
        self.parent().command('pause')

    @Slot()
    def Stop(self):
        self.parent().command('stop')

    @Slot()
    def Next(self):
        self.parent().command('next')

    @Slot()
    def Previous(self):
        self.parent().command('previous')

    @Slot('qlonglong')
    def Seek(self, offset):
        pass

    @Slot(QDBusObjectPath, 'qlonglong')
    def SetPosition(self, track, position):
        pass

    @Slot(str)
    def OpenUri(self, uri):
        pass

    Seeked = Signal('qlonglong')


class Mpris(QObject):
    opened = Signal(object, bool)

    def __init__(self, bridge):
        super().__init__(bridge)
        self.bridge = bridge
        self.epoch = 0
        self.registered = False
        self.connection = None
        self.opening = False
        self.releasing = False
        self.pending = None
        self.owner = None
        self.properties = {}
        self.identity = Identity(self)
        self.player = Player(self)
        self.opened.connect(self._connected)
        bridge.media_changed.connect(self.sync)
        self.sync()

    def owns(self, epoch):
        return self.registered and epoch == self.epoch and self.connection.isConnected()

    def command(self, command):
        if self.owns(self.epoch):
            self.bridge.media_command(self.epoch, command, source='native')

    @Slot()
    def sync(self):
        state = self.bridge.media
        epoch = state.get('epoch', 0)
        if epoch != self.epoch and self.connection is not None:
            self._release()
        if not epoch or self.releasing or (self.opening and epoch != self.epoch):
            return
        track = state['track']
        properties = dict(
            PlaybackStatus='Playing' if state['playing'] else 'Paused',
            Metadata={'mpris:trackid': QDBusObjectPath(f'{PATH}/track/{track}') if track
                      else QDBusObjectPath(f'{PATH}/TrackList/NoTrack')},
            CanPlay=bool(track), CanPause=bool(track), CanGoNext=state['next'], CanGoPrevious=state['previous'],
        )
        changed = {key: value for key, value in properties.items() if value != self.properties.get(key)}
        self.properties = properties
        if self.owns(epoch) and changed:
            message = QDBusMessage.createSignal(PATH, DBUS + '.Properties', 'PropertiesChanged')
            invalidated = QDBusArgument()
            invalidated.beginArray(QMetaType.Type.QString)
            invalidated.endArray()
            message.setArguments([PLAYER, changed, invalidated])
            self.connection.send(message)
        elif epoch != self.epoch and not self.opening:
            self.epoch = epoch
            self.opening = True
            name = f'dj-digger-mpris-{uuid4().hex}'

            def connect():
                bus = None
                registered = False
                try:
                    bus = QDBusConnection.connectToBus(QDBusConnection.BusType.SessionBus, name)
                    if bus.isConnected() and bus.registerObject(PATH, self, QDBusConnection.RegisterOption.ExportAdaptors):
                        interface = bus.interface()
                        interface.setTimeout(TIMEOUT_MS)
                        reply = interface.registerService(
                            SERVICE, QDBusConnectionInterface.ServiceQueueOptions.DontQueueService,
                            QDBusConnectionInterface.ServiceReplacementOptions.DontAllowReplacement,
                        )
                        registered = reply.isValid() and reply.value() == 1
                except RuntimeError:
                    bus = None
                    QDBusConnection.disconnectFromBus(name)
                finally:
                    self.opened.emit(bus, registered)

            QThreadPool.globalInstance().start(connect)

    @Slot(object, bool)
    def _connected(self, bus, registered):
        self.opening = False
        if bus is None or not bus.isConnected():
            if bus is not None:
                QDBusConnection.disconnectFromBus(bus.name())
            self.sync()
            return
        self.connection = bus
        if not registered or self.epoch != self.bridge.media.get('epoch'):
            self._release()
            return
        self.owner = QDBusServiceWatcher(SERVICE, bus, QDBusServiceWatcher.WatchModeFlag.WatchForOwnerChange, self)
        self.owner.serviceOwnerChanged.connect(self._owner_changed)
        self.registered = True

    @Slot(str, str, str)
    def _owner_changed(self, name, old, new):
        if self.connection is not None and old == self.connection.baseService() and new != old:
            self._release()

    def _release(self):
        self.registered = False
        if self.releasing:
            return
        self.releasing = True
        self.connection.unregisterObject(PATH)
        if self.owner is not None:
            self.owner.deleteLater()
            self.owner = None
        # Send even after a timeout: the daemon may have granted the name before the reply was lost.
        message = QDBusMessage.createMethodCall(DBUS, '/org/freedesktop/DBus', DBUS, 'ReleaseName')
        message.setArguments([SERVICE])
        self.pending = QDBusPendingCallWatcher(self.connection.asyncCall(message, TIMEOUT_MS), self)
        self.pending.finished.connect(self._released)

    def _released(self, call):
        QDBusConnection.disconnectFromBus(self.connection.name())
        self.connection = self.pending = None
        call.deleteLater()
        self.releasing = False
        self.sync()
