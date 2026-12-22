"""Local mount metadata and fail-closed folder access. No Qt or application state."""
import asyncio
import ntpath
import os
import plistlib
import re
import select
import stat
import subprocess
import sys
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

ID = re.compile(r'(?:linux|mac|win):[a-z0-9{}-]{1,100}')
UNAVAILABLE = 'The folder or its device is unavailable'


class VolumeUnavailable(ValueError):
    def __init__(self):
        super().__init__(UNAVAILABLE)


def absolute(path):
    return os.path.abspath(os.path.expanduser(path))


def within(path, root):
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def valid_binding(value):
    if not isinstance(value, dict):
        return False
    volume, path = value.get('volume'), value.get('path')
    return (isinstance(volume, str) and ID.fullmatch(volume) is not None
            and isinstance(path, str)
            and (path == '.' or all(safe_component(part) for part in path.split('/'))))


def safe_component(part):
    if not part or part in {'.', '..'} or any(char in part for char in '\\:\0'):
        return False
    return sys.platform != 'win32' or (part == part.rstrip(' .') and not PureWindowsPath(part).is_reserved())


@dataclass(frozen=True)
class Mount:
    path: str
    stamp: str
    volume: str = ''
    name: str = field(default='', compare=False)
    system: bool = False
    device: str = ''
    eligible: bool = True
    kind: str = field(default='', compare=False)  # File system type; read on Linux only.

    def checked(self, path, mounts):
        """Walk plain directories on this mount, stopping before links and nested mounts."""
        if containing(path, mounts) != self:
            raise VolumeUnavailable()
        try:
            info = os.lstat(self.path)
            device = info.st_dev
            if self.device and self.device != f'{os.major(device)}:{os.minor(device)}':
                raise VolumeUnavailable()
            cursor = self.path
            for part in Path(path).relative_to(self.path).parts:
                if not plain_directory(info) or not safe_component(part):
                    raise VolumeUnavailable()
                cursor = os.path.join(cursor, part)
                info = os.lstat(cursor)
                if not self.system and info.st_dev != device:
                    raise VolumeUnavailable()
            if plain_directory(info):
                return info.st_dev
        except (OSError, ValueError):
            pass
        raise VolumeUnavailable()


def plain_directory(info):
    return (stat.S_ISDIR(info.st_mode)
            and not getattr(info, 'st_file_attributes', 0)
            & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_HIDDEN))


def containing(path, mounts):
    matches = [mount for mount in mounts if within(path, mount.path)]
    if not matches:
        return None
    # Stacked records are deliberately ambiguous, even if one is overmounted.
    length = max(len(mount.path) for mount in matches)
    deepest = [mount for mount in matches if len(mount.path) == length]
    if len(deepest) > 1:
        return Mount(deepest[0].path, '')
    return deepest[0]


def connected_devices(mounts):
    return tuple(mount for mount in mounts if mount.eligible and not mount.system
                 and containing(mount.path, mounts) == mount)


def devices(mounts):
    """Connected mounts eligible for a durable binding and guarded browsing."""
    return {mount.volume: mount for mount in mounts
            if mount.volume and mount.eligible and not mount.system
            and sum(item.volume == mount.volume for item in mounts) == 1
            and containing(mount.path, mounts) == mount}


def resolve(value, mounts, available):
    if valid_binding(value) and (mount := available.get(value['volume'])):
        path = os.path.normpath(os.path.join(mount.path, *value['path'].split('/')))
        with suppress(VolumeUnavailable):
            mount.checked(path, mounts)
            return mount, path
    return None


def pin_target(path, mounts):
    """No new path-only pins on external or unidentified mounts."""
    mount = containing(path, mounts)
    if mount is None or not mount.system and devices(mounts).get(mount.volume) != mount:
        raise VolumeUnavailable()
    mount.checked(path, mounts)
    if mount.system:
        return None
    value = dict(volume=mount.volume, path=Path(path).relative_to(mount.path).as_posix())
    if not valid_binding(value):
        raise VolumeUnavailable()
    return value


def directory_children(path, access):
    children = []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False) and access.entry(entry):
                children.append(entry.path)
    return sorted(children, key=str.casefold)


@dataclass(frozen=True)
class Access:
    mount: Mount
    mounts: tuple
    device: int

    def directory(self, path):
        if self.mount.checked(str(path), self.mounts) != self.device:
            raise VolumeUnavailable()

    def entry(self, entry):
        if entry.name.startswith('.') or containing(entry.path, self.mounts) != self.mount:
            return False
        info = entry.stat(follow_symlinks=False)
        if os.name == 'nt':
            # Enumeration reports st_dev = 0. Reject reparse points before opening
            # the path, then check its actual device and current file attributes.
            if info.st_file_attributes & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_HIDDEN):
                return False
            info = os.lstat(entry.path)
        return (info.st_dev == self.device and (plain_directory(info) or stat.S_ISREG(info.st_mode)
                and not getattr(info, 'st_file_attributes', 0)
                & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_HIDDEN)))


def volume_id(platform, value):
    candidate = f'{platform}:{value.lower()}' if isinstance(value, str) and value else ''
    return candidate if ID.fullmatch(candidate) else ''


def unescape(value):
    return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), value)


def system_mount(path, anchors, reserved=()):
    return (any(within(anchor, path) for anchor in anchors)
            or any(within(path, root) for root in reserved))


def linux_mounts(table, identify, anchors):
    mounts = []
    for line in table.splitlines():
        left, separator, right = line.partition(' - ')
        fields, filesystem = left.split(), right.split()
        if not separator or len(fields) < 6 or len(filesystem) < 3:
            continue
        instance, _, number, root, point = fields[:5]
        kind, source = filesystem[:2]
        path, source = unescape(point), unescape(source)
        local = (source.startswith('/dev/')
                 and not source.startswith(('/dev/loop', '/dev/ram', '/dev/zram', '/dev/nbd', '/dev/rbd', '/dev/fuse'))
                 and kind != 'fuse' and not kind.startswith('fuse.'))
        system = ((local and system_mount(path, anchors, ('/boot', '/efi', '/var', '/usr', '/nix')))
                  or path == '/' or (kind == 'tmpfs' and system_mount(path, anchors)))
        # Bind mounts remain boundaries. A directly mounted Btrfs subvolume is a local device root.
        local_root = local and (root == '/' or kind == 'btrfs' and f'subvol={root}' in filesystem[2].split(','))
        value, label = identify(number, source) if local_root else ('', '')
        hidden = any('x-gvfs-hide' in opts.split(',') for opts in (fields[5], filesystem[2], *fields[6:]))
        mounts.append(Mount(path, instance, volume_id('linux', value),
                            label or Path(path).name, system, number, eligible=local_root and not hidden, kind=kind))
    return tuple(mounts)


def read_linux(anchors):
    aliases = {}
    by_uuid = Path('/dev/disk/by-uuid')
    if by_uuid.is_dir():
        for link in by_uuid.iterdir():
            if link.is_symlink():
                aliases[os.path.realpath(link)] = link.name

    def identify(number, source):
        # Per-device udev metadata exposes duplicate UUIDs even when by-uuid has only one symlink.
        uuid, label = '', ''
        try:
            data = Path('/run/udev/data', 'b' + number).read_text(errors='replace')
            for line in data.splitlines():
                if line.startswith('E:ID_FS_UUID='):
                    uuid = line.partition('=')[2]
                elif line.startswith('E:ID_FS_LABEL='):
                    label = line.partition('=')[2]
        except OSError:
            pass
        return uuid or aliases.get(os.path.realpath(source), ''), label

    return linux_mounts(Path('/proc/self/mountinfo').read_text(errors='surrogateescape'), identify, anchors)


def system_command(*args):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=1.5)


def mac_mounts(table, info, images, anchors):
    mounts = []
    for line in table.splitlines():
        entry, marker, flags = line.rpartition(' (')
        source, delimiter, path = entry.partition(' on ')
        if not marker or not delimiter or not path.startswith('/'):
            continue
        path = unescape(path)
        local = source.startswith('/dev/disk') and 'local' in flags.rstrip(')').split(', ')
        system = local and system_mount(path, anchors, ('/System', '/private/var/vm'))
        eligible = local and source not in images
        data = info(source) if eligible and not system else {}
        value = volume_id('mac', data.get('VolumeUUID'))
        name = data.get('VolumeName')
        mounts.append(Mount(path, source, value, name if isinstance(name, str) else Path(path).name,
                            system, eligible=eligible))
    return tuple(mounts)


def read_mac(anchors):
    def info(source):
        try:
            return plistlib.loads(system_command('/usr/sbin/diskutil', 'info', '-plist', source))
        except (OSError, subprocess.SubprocessError, ValueError, plistlib.InvalidFileException):
            return {}

    images = {item.get('dev-entry') for image in plistlib.loads(
        system_command('/usr/bin/hdiutil', 'info', '-plist')).get('images', ())
        for item in image.get('system-entities', ())}
    return mac_mounts(os.fsdecode(system_command('/sbin/mount')), info, images, anchors)


def windows_mounts(kernel, anchors, last_error):
    import ctypes
    from ctypes import wintypes

    old_mode = wintypes.DWORD()
    if not kernel.SetThreadErrorMode(1, ctypes.byref(old_mode)):  # SEM_FAILCRITICALERRORS
        raise VolumeUnavailable()
    try:
        mask = kernel.GetLogicalDrives()
        if not mask:
            raise VolumeUnavailable()
        drives = {}
        for index in range(26):
            if mask & (1 << index):
                path = chr(65 + index) + ':\\'
                drives[path] = kernel.GetDriveTypeW(path)
        mounts = {path: Mount(path, '', eligible=False) for path in drives}
        guid = ctypes.create_unicode_buffer(128)
        kernel.FindFirstVolumeW.restype = wintypes.HANDLE
        handle = kernel.FindFirstVolumeW(guid, len(guid))
        if handle == ctypes.c_void_p(-1).value or handle is None:
            raise VolumeUnavailable()
        try:
            while True:
                volume = guid.value
                name = ctypes.create_unicode_buffer(261)
                size = wintypes.DWORD()
                paths = ctypes.create_unicode_buffer(32768)
                if kernel.GetVolumePathNamesForVolumeNameW(volume, paths, len(paths), ctypes.byref(size)):
                    for path in paths[:size.value].split('\0'):
                        drive = ntpath.splitdrive(path)[0].upper() + '\\'
                        if not path or drives.get(drive, 0) not in {2, 3}:
                            continue
                        root = ntpath.normpath(path)
                        # Folder-mounted volumes are boundaries too, even on the system drive.
                        system = system_mount(root, anchors)
                        value = volume_id('win', volume.removeprefix('\\\\?\\Volume').rstrip('\\'))
                        serial = wintypes.DWORD()
                        if not system and not kernel.GetVolumeInformationW(
                            volume, name, len(name), ctypes.byref(serial), None, None, None, 0
                        ):
                            value = ''
                        mounts[root] = Mount(root, f'{volume}:{serial.value}', value,
                                             name.value or Path(root).name, system)
                if not kernel.FindNextVolumeW(wintypes.HANDLE(handle), guid, len(guid)):
                    # ERROR_NO_MORE_FILES
                    if last_error() != 18:
                        raise VolumeUnavailable()
                    break
        finally:
            kernel.FindVolumeClose(wintypes.HANDLE(handle))
        return tuple(mounts.values())
    finally:
        kernel.SetThreadErrorMode(old_mode, None)


def discover_mounts(anchors):
    if sys.platform.startswith('linux'):
        return read_linux(anchors)
    if sys.platform == 'darwin':
        return read_mac(anchors)
    if sys.platform == 'win32':
        import ctypes
        return windows_mounts(ctypes.WinDLL('kernel32', use_last_error=True), anchors, ctypes.get_last_error)
    return (Mount(Path(anchors[0]).anchor, '', system=True),)


def watch_mounts(stop, changed):
    """Kernel notifications. Activation also refreshes when a watcher is unavailable."""
    try:
        if sys.platform.startswith('linux'):
            with open('/proc/self/mountinfo', 'rb') as table:
                table.read()
                poll = select.poll()
                poll.register(table, select.POLLPRI | select.POLLERR)
                while not stop.is_set():
                    if poll.poll(500) and not stop.is_set():
                        table.seek(0)
                        table.read()
                        changed()
        elif sys.platform == 'darwin':
            descriptor = os.open('/Volumes', os.O_RDONLY)
            try:
                with select.kqueue() as queue:
                    flags = select.KQ_NOTE_WRITE | select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE
                    event = select.kevent(descriptor, filter=select.KQ_FILTER_VNODE,
                                          flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR, fflags=flags)
                    queue.control([event], 0, 0)
                    while not stop.is_set():
                        if queue.control(None, 1, .5) and not stop.is_set():
                            changed()
            finally:
                os.close(descriptor)
    except OSError:
        pass


class VolumeWorker:
    """Bounded daemon work. A timed-out OS read keeps its slot until it actually ends."""
    def __init__(self, capacity):
        self.capacity = capacity
        self.pending = {}
        self.changed = asyncio.Event()
        self.closed = False

    def close(self):
        self.closed = True
        for future in self.pending.values():
            future.cancel()
        self.changed.set()

    async def call(self, operation, *, timeout, key=None):
        if key is None:
            key = object()
        try:
            async with asyncio.timeout(timeout):
                while not self.closed and (key in self.pending or len(self.pending) >= self.capacity):
                    self.changed.clear()
                    await self.changed.wait()
                if self.closed:
                    raise asyncio.CancelledError()
                loop = asyncio.get_running_loop()
                future = self.pending[key] = loop.create_future()

                def deliver(result):
                    self.pending.pop(key)
                    self.changed.set()
                    if not future.done():
                        future.set_result(result)

                def run():
                    try:
                        result = True, operation()
                    except Exception:
                        result = False, None  # OS errors can contain private mount metadata.
                    with suppress(RuntimeError):
                        loop.call_soon_threadsafe(deliver, result)

                threading.Thread(target=run, name='volume-metadata', daemon=True).start()
                success, result = await asyncio.shield(future)
                if success:
                    return result
        except TimeoutError:
            pass
        raise VolumeUnavailable()


def _windows_usb(kernel, volume):
    """Fixed USB disks also report DRIVE_FIXED. Query their storage bus without write access."""
    import ctypes
    from ctypes import wintypes

    kernel.CreateFileW.restype = wintypes.HANDLE
    handle = kernel.CreateFileW(volume.rstrip('\\'), 0, 3, None, 3, 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return False
    try:
        # IOCTL_STORAGE_QUERY_PROPERTY, StorageDeviceProperty, PropertyStandardQuery.
        query = ctypes.create_string_buffer(12)
        descriptor = ctypes.create_string_buffer(1024)
        size = wintypes.DWORD()
        ok = kernel.DeviceIoControl(wintypes.HANDLE(handle), 0x2D1400, query, len(query),
                                    descriptor, len(descriptor), ctypes.byref(size), None)
        return bool(ok and size.value >= 32 and int.from_bytes(descriptor[28:32], 'little') == 7)
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


def removable_mount(path):
    """Only positive OS evidence qualifies. An eligible secondary disk can be internal."""
    try:
        mount = containing(str(path), discover_mounts((str(Path.home()),)))
        if not mount or mount.system or not mount.eligible or not mount.stamp:
            return None
        if sys.platform.startswith('linux'):
            device = Path('/sys/dev/block', mount.device).resolve(strict=True)
            disk = device.parent if (device / 'partition').exists() else device
            if (any(re.fullmatch(r'usb\d+', part) for part in disk.parts)
                    or (disk / 'removable').read_text().strip() == '1'):
                return mount
        elif sys.platform == 'darwin':
            info = plistlib.loads(system_command('/usr/sbin/diskutil', 'info', '-plist', mount.stamp))
            if info.get('RemovableMedia') is True or info.get('BusProtocol') == 'USB':
                return mount
        elif sys.platform == 'win32':
            import ctypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            volume = mount.stamp.rsplit(':', 1)[0]
            if kernel.GetDriveTypeW(volume) == 2 or _windows_usb(kernel, volume):
                return mount
    except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException):
        pass
    return None
