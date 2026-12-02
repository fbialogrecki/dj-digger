"""Desktop mount snapshots, opaque action tokens and bounded metadata work."""
import asyncio
import os
import threading
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .. import volumes
from ..paths import data_dir


@dataclass(frozen=True)
class Route:
    path: str
    mount: volumes.Mount | None = None
    pin: str = ''
    binding: tuple | None = None
    nested: tuple = ()
    browsable: bool = True


def binding_key(value):
    return (value['volume'], value['path']) if volumes.valid_binding(value) else None


class VolumeFolders:
    def __init__(self, backend, watch):
        self.backend = backend
        self.watch = watch
        self.stop = threading.Event()
        # Keep inventory independent of directory I/O. Newer events can overtake one stalled inventory.
        self.inventory = volumes.VolumeWorker(2)
        self.probes = volumes.VolumeWorker(4)
        self.mounts = None
        self.protected = set()
        self.resolved = {}
        self.routes = {}
        self.epoch = 0
        self.refresh_task = None
        self.settled = asyncio.Event()

    def start(self):
        if self.watch:
            def changed():
                if not self.stop.is_set():
                    with suppress(RuntimeError):
                        self.backend.loop.call_soon_threadsafe(self.backend._start, 'refresh_volumes', {})
            threading.Thread(target=volumes.watch_mounts, args=(self.stop, changed),
                             name='volume-events', daemon=True).start()
            self.backend._start('refresh_volumes', {})

    def discover(self):
        config = self.backend.services.config
        anchors = tuple(map(str, (Path.home(), config.path.parent, data_dir())))
        if system := os.environ.get('SystemRoot'):
            anchors += (system,)
        return volumes.discover_mounts(anchors)

    async def refresh(self, *, wait=False):
        self.epoch += 1
        if self.refresh_task is not None:
            self.refresh_task.cancel()
        self.settled.clear()
        self.refresh_task = asyncio.create_task(self.refresh_snapshot(self.epoch))
        if wait:
            await self.settled.wait()

    async def refresh_snapshot(self, epoch):
        try:
            await asyncio.sleep(.12)  # coalesce a burst from one mount operation
            try:
                mounts = await self.inventory.call(self.discover, timeout=5)
            except volumes.VolumeUnavailable:
                mounts = None
            if epoch != self.epoch:
                return
            self.mounts = mounts
            available = volumes.devices(mounts or ())
            if mounts is not None:
                self.protected.update(mount.path for mount in mounts if not mount.system)
            self.resolved = {key: match for key, match in self.resolved.items() if match
                             and available.get(key[0]) == match[0]
                             and volumes.containing(match[1], mounts) == match[0]}
            self.backend.send_sidebar(quiet=True)
            bindings = self.backend.services.config.pinned_volumes.copy()
            unique = {key: binding for binding in bindings.values() if (key := binding_key(binding))}
            await asyncio.gather(*(self.refresh_binding(key, binding, mounts, available, epoch)
                                   for key, binding in unique.items() if key[0] in available))
        finally:
            if epoch == self.epoch:
                self.settled.set()

    async def refresh_binding(self, key, binding, mounts, available, epoch):
        try:
            match = await self.probes.call(lambda: volumes.resolve(binding, mounts, available),
                                           timeout=2, key=available[key[0]])
        except volumes.VolumeUnavailable:
            match = None
        if epoch == self.epoch:
            self.resolved[key] = match
            self.backend.send_sidebar(quiet=True)

    def close(self):
        self.stop.set()
        if self.refresh_task is not None:
            self.refresh_task.cancel()
        self.inventory.close()
        self.probes.close()

    @staticmethod
    def saved_device_paths(bindings):
        return {volumes.absolute(pin) for pin in bindings if pin}

    def sidebar(self, pins, bindings):
        previous = {route: token for token, route in self.routes.items()}
        routes = {}

        def token(route):
            key = previous.get(route) or uuid4().hex
            routes[key] = route
            return key

        def route_for(path, mount, pin='', binding=None, browsable=True):
            nested = tuple(sorted((item for item in self.mounts or ()
                                   if item != mount and volumes.within(item.path, path)),
                                  key=lambda item: (item.path, item.stamp))) if mount else ()
            return Route(path, mount, pin, binding, nested, browsable)

        bound = {}
        for pin, binding in bindings.items():
            identity = binding_key(binding)
            match = self.resolved.get(identity)
            mount, path = match or (None, '')
            bound[pin] = dict(path=path or None, token=token(route_for(path, mount, pin, identity)))
        available = volumes.devices(self.mounts or ())
        devices = []
        for mount in sorted(volumes.connected_devices(self.mounts or ()), key=lambda m: m.path.casefold()):
            browsable = available.get(mount.volume) == mount
            devices.append(dict(path=mount.path, name=mount.name or mount.path, browsable=browsable,
                                token=token(route_for(mount.path, mount, browsable=browsable))))
        legacy = {}
        for pin in pins:
            if pin and pin not in bindings:
                path = volumes.absolute(pin)
                mount = volumes.containing(path, self.mounts or ())
                if mount and mount.volume in available and available[mount.volume] == mount:
                    legacy[pin] = token(route_for(path, mount, pin))
        self.routes = routes
        protected = self.protected | self.saved_device_paths(bindings)
        return dict(bound=bound, volumes=devices, legacy=legacy, protected=sorted(protected),
                    mountsPending=self.watch and self.mounts is None)

    def route(self, values):
        token = values.get('token')
        path = volumes.absolute(values['path'])
        if token:
            route = self.routes.get(token)
            if route is None or not route.browsable or route.mount is None or not volumes.within(path, route.path):
                raise volumes.VolumeUnavailable()
            if volumes.containing(path, self.mounts or ()) != route.mount:
                raise volumes.VolumeUnavailable()
            return route
        # Recent-folder actions can arrive before the first sidebar is published.
        protected = self.protected | self.saved_device_paths(self.backend.services.config.pinned_volumes)
        if any(volumes.within(path, root) for root in protected):
            raise volumes.VolumeUnavailable()
        return None

    async def guard(self, values, operation=None):
        route = self.route(values)
        startup_local = route is None and self.watch and self.mounts is None
        if route is None and (not startup_local or operation is not None):
            return None
        path = volumes.absolute(values['path'])

        def check(mount, mounts):
            access = volumes.Access(mount, mounts, mount.checked(path, mounts))
            if operation:
                return operation(path, access)
            return access

        try:
            async with asyncio.timeout(2):
                mounts = await self.inventory.call(self.discover, timeout=2)
                if startup_local:
                    mount = volumes.containing(path, mounts)
                    allowed = mount is not None and mount.system
                else:
                    mount = route.mount
                    allowed = volumes.devices(mounts).get(mount.volume) == mount
                if not allowed:
                    raise volumes.VolumeUnavailable()
                result = await self.probes.call(lambda: check(mount, mounts), timeout=2, key=mount)
            if self.route(values) != route:
                raise volumes.VolumeUnavailable()
        except (TimeoutError, volumes.VolumeUnavailable):
            self.backend._start('refresh_volumes', {})
            raise volumes.VolumeUnavailable() from None
        return result

    async def pin_target(self, path, values, *, selected=False):
        route = None if selected else self.route(values)

        try:
            async with asyncio.timeout(2):
                mounts = await self.inventory.call(self.discover, timeout=2)
                mount = volumes.containing(path, mounts)
                if route is not None and mount != route.mount:
                    raise volumes.VolumeUnavailable()
                result = await self.probes.call(lambda: volumes.pin_target(path, mounts), timeout=2, key=mount)
        except TimeoutError:
            raise volumes.VolumeUnavailable() from None
        if route is not None and self.route(values) != route:
            raise volumes.VolumeUnavailable()
        return result
