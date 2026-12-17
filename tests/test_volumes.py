"""Mount metadata and binding contracts with fixture-only inputs."""
import ctypes
import os
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from dj_digger import volumes
from dj_digger.config import AppConfig
from dj_digger.services.accounts import AccountService


@pytest.mark.skipif(os.name == 'nt', reason='POSIX mount paths')
def test_linux_mount_metadata_keeps_unsafe_boundaries():
    mounts = volumes.linux_mounts(
        r"""10 1 8:1 / / rw - ext4 /dev/sda1 rw
11 10 8:2 / /run/media/USB\040Drive rw - fuseblk /dev/sdb1 rw
12 11 0:44 / /run/media/USB\040Drive/network rw - nfs server:/share rw
13 10 8:2 /music /alias rw - ext4 /dev/sdb1 rw
14 10 7:0 / /snap/build rw - squashfs /dev/loop0 ro
15 10 8:3 / /home rw - ext4 /dev/sdc1 rw""",
        lambda number, source: {
            '8:1': ('system', ''), '8:2': ('AB-12', 'Sets'), '8:3': ('home', 'Home')
        }[number],
        ('/home/dj',),
    )
    [usb] = volumes.devices(mounts).values()
    assert (usb.path, usb.name, usb.volume, usb.device) == ('/run/media/USB Drive', 'Sets', 'linux:ab-12', '8:2')
    assert volumes.containing('/run/media/USB Drive/network/sets', mounts).volume == ''
    assert all(not item.volume for item in mounts if item.path in {'/alias', '/snap/build'})
    assert volumes.connected_devices(mounts) == (usb,)


@pytest.mark.skipif(os.name == 'nt', reason='POSIX mount paths')
def test_mac_metadata_skips_network_system_and_disk_images():
    seen = []

    def info(device):
        seen.append(device)
        return {'VolumeUUID': 'A0-123', 'VolumeName': 'Field recordings'}

    mounts = volumes.mac_mounts(
        '/dev/disk1s1 on / (apfs, local, read-only)\n'
        '//server/share on /Volumes/Network (smbfs, nodev)\n'
        '/dev/disk7s1 on /Volumes/Image (hfs, local)\n'
        '/dev/disk8s1 on /Volumes/Field recordings (exfat, local, nodev)',
        info, {'/dev/disk7s1'}, ('/Users/dj',),
    )
    assert seen == ['/dev/disk8s1']
    assert [mount.path for mount in volumes.devices(mounts).values()] == ['/Volumes/Field recordings']
    assert [mount.path for mount in volumes.connected_devices(mounts)] == ['/Volumes/Field recordings']


def test_windows_uses_guid_and_rechecks_serial_at_same_letter():
    guid = '\\\\?\\Volume{ABC-123}\\'
    seen = []
    kernel = SimpleNamespace(
        SetThreadErrorMode=lambda *_: True,
        GetLogicalDrives=lambda: (1 << 3) | (1 << 13),
        GetDriveTypeW=lambda path: 2 if path == 'D:\\' else 4,
        FindNextVolumeW=lambda *_: False,
        FindVolumeClose=lambda *_: True,
    )

    def first(buffer, size):
        buffer.value = guid
        return 12

    def paths(volume, buffer, length, size):
        values = 'D:\\\0D:\\Nested\\\0\0'
        for index, char in enumerate(values):
            buffer[index] = char
        size._obj.value = len(values)
        return True

    def information(volume, name, length, serial, *_):
        seen.append(volume)
        name.value = 'Sets'
        serial._obj.value = len(seen)
        return True

    kernel.FindFirstVolumeW = first
    kernel.GetVolumePathNamesForVolumeNameW = paths
    kernel.GetVolumeInformationW = information
    first_mounts = volumes.windows_mounts(kernel, (), lambda: 18)
    second_mounts = volumes.windows_mounts(kernel, (), lambda: 18)
    first_disk = next(m for m in first_mounts if m.path == 'D:\\')
    second_disk = next(m for m in second_mounts if m.path == 'D:\\')
    assert first_disk.volume == second_disk.volume == 'win:{abc-123}'
    assert first_disk.stamp != second_disk.stamp
    assert next(m for m in first_mounts if m.path == 'N:\\').volume == ''
    assert ctypes.sizeof(ctypes.c_void_p) == ctypes.sizeof(kernel.FindFirstVolumeW.restype)


def test_volume_entries_use_the_device_of_each_file_and_directory(tmp_path):
    (tmp_path / 'Sets').mkdir()
    (tmp_path / 'track.wav').touch()
    mount = volumes.Mount(str(tmp_path), 'instance')
    mounts = (mount,)
    device = mount.checked(str(tmp_path), mounts)
    access = volumes.Access(mount, mounts, device)
    other_device = volumes.Access(mount, mounts, device + 1)
    with os.scandir(tmp_path) as entries:
        selected = {entry.name for entry in entries if access.entry(entry)}
    assert {'Sets', 'track.wav'} <= selected
    with os.scandir(tmp_path) as entries:
        assert not any(other_device.entry(entry) for entry in entries)


def test_bindings_fail_closed_and_do_not_touch_detached_paths(tmp_path, monkeypatch):
    original = tmp_path / 'old'
    remount = tmp_path / 'new'
    (original / 'Sets').mkdir(parents=True)
    (remount / 'Sets').mkdir(parents=True)
    mount = volumes.Mount(str(remount), 'new-instance', 'linux:original')
    foreign = volumes.Mount(str(original), 'foreign-instance', 'linux:foreign')
    binding = {'volume': mount.volume, 'path': 'Sets'}
    snapshots = (mount, foreign)
    assert volumes.resolve(binding, snapshots, volumes.devices(snapshots)) == (mount, str(remount / 'Sets'))
    assert volumes.pin_target(str(remount), snapshots) == {'volume': mount.volume, 'path': '.'}

    clone = volumes.Mount(str(original), 'clone-instance', mount.volume)
    nested = volumes.Mount(str(remount / 'Sets'), 'nested', foreign.volume)
    empty_id = volumes.Mount(str(original), 'unknown')
    unsafe = [(foreign,), (mount, clone), (mount, nested), (empty_id,)]
    with monkeypatch.context() as patch:
        patch.setattr(volumes.os, 'lstat', lambda *_: pytest.fail('unmatched mounts must not be probed'))
        for snapshot in unsafe:
            assert volumes.resolve(binding, snapshot, volumes.devices(snapshot)) is None
        for snapshot in [(mount, clone), (empty_id,)]:
            with pytest.raises(volumes.VolumeUnavailable):
                volumes.pin_target(str(original / 'Sets'), snapshot)
        for path in ['../Sets', '/Sets', 'D:Sets', 'a\\Sets', 'a//Sets', '']:
            assert volumes.resolve(dict(binding, path=path), snapshots, volumes.devices(snapshots)) is None

    if os.name != 'nt':
        (remount / 'Escapes').symlink_to(original / 'Sets', target_is_directory=True)
        assert volumes.resolve(dict(binding, path='Escapes'), snapshots, volumes.devices(snapshots)) is None


def test_private_atomic_pins_preserve_legacy_text_and_fail_closed(tmp_path, monkeypatch):
    path = tmp_path / 'config.json'
    legacy, bound, invalid = '~/Music/Trailing ', str(tmp_path / 'Saved'), str(tmp_path / 'Broken')
    config = AppConfig(path)
    accounts = AccountService(config, lambda: None, nullcontext)
    binding = dict(volume='linux:abcd', path='Sets')
    assert accounts.store_preferences(dict(pinned_directories=[legacy, bound, invalid],
                                           pinned_volumes={bound: binding, invalid: None}))
    loaded = AppConfig(path)
    assert loaded.pinned_directories == [legacy, bound, invalid]
    assert loaded.pinned_volumes == {bound: binding, invalid: None}
    before = path.read_bytes()
    assert accounts.store_preferences(dict(pinned_directories=[legacy, bound, invalid]))
    assert path.read_bytes() == before
    if os.name == 'posix':
        assert path.stat().st_mode & 0o777 == 0o600

    with monkeypatch.context() as patch:
        patch.setattr(AppConfig, 'save', lambda self: False)
        assert not accounts.change_preferences(lambda current: dict(pinned_directories=[legacy]))
        assert config.pinned_volumes == {bound: binding, invalid: None}
        assert path.read_bytes() == before
    assert accounts.change_preferences(lambda current: dict(pinned_directories=[legacy, invalid]))
    assert AppConfig(path).pinned_volumes == {invalid: None}


@pytest.mark.skipif(os.name == 'nt', reason='POSIX mount paths')
@pytest.mark.parametrize(('usb', 'flag', 'expected'), [(False, '0', False), (False, None, False),
                                                       (True, '0', True), (False, '1', True)])
def test_linux_export_requires_removable_or_usb_evidence(tmp_path, monkeypatch, usb, flag, expected):
    from pathlib import Path

    from dj_digger import export

    drive = tmp_path / 'secondary'
    device = tmp_path / ('usb1' if usb else 'pci') / 'sda'
    partition = device / 'sda1'
    partition.mkdir(parents=True)
    (partition / 'partition').touch()
    if flag is not None:
        (device / 'removable').write_text(flag)
    mount = volumes.Mount(str(drive), '1', device='8:1')
    monkeypatch.setattr(volumes.sys, 'platform', 'linux')
    monkeypatch.setattr(volumes, 'discover_mounts', lambda anchors: [mount])
    resolve, read_text = Path.resolve, Path.read_text
    monkeypatch.setattr(Path, 'resolve', lambda self, **kw: partition if str(self) == '/sys/dev/block/8:1'
                        else resolve(self, **kw))
    monkeypatch.setattr(Path, 'read_text', lambda self, **kw: f'/dev/sda1 {drive} ntfs3 rw'
                        if str(self) == '/proc/self/mounts' else read_text(self, **kw))
    notes = export.drive_notes(drive, [drive / ('a/' * 9 + 'song.wav')], ['CDJ-3000'])
    assert len(notes) == (2 if expected else 0)


@pytest.mark.parametrize(('metadata', 'expected'), [({}, False), ({'Internal': False}, False),
                                                    ({'BusProtocol': 'USB'}, True), ({'RemovableMedia': True}, True)])
def test_mac_export_requires_removable_or_usb_evidence(tmp_path, monkeypatch, metadata, expected):
    import plistlib

    mount = volumes.Mount(str(tmp_path), '/dev/disk1s2')
    monkeypatch.setattr(volumes.sys, 'platform', 'darwin')
    monkeypatch.setattr(volumes, 'discover_mounts', lambda anchors: [mount])
    monkeypatch.setattr(volumes, 'system_command', lambda *args: plistlib.dumps(metadata))
    assert bool(volumes.removable_mount(tmp_path)) == expected


@pytest.mark.parametrize(('drive_type', 'bus', 'expected'), [(2, None, True), (3, 7, True), (3, 17, False),
                                                             (3, None, False)])
def test_windows_export_checks_fixed_disk_bus(tmp_path, monkeypatch, drive_type, bus, expected):
    mount = volumes.Mount(str(tmp_path), 'volume:123')
    closed = []

    def query(handle, code, request, size, buffer, length, returned, overlapped):
        assert code == 0x2D1400
        if bus is None:
            return False
        buffer[28:32] = bus.to_bytes(4, 'little')
        returned._obj.value = 32
        return True

    kernel = SimpleNamespace(GetDriveTypeW=lambda path: drive_type, CreateFileW=lambda *args: 123,
                             DeviceIoControl=query, CloseHandle=lambda handle: closed.append(handle.value))
    monkeypatch.setattr(volumes.sys, 'platform', 'win32')
    monkeypatch.setattr(volumes, 'discover_mounts', lambda anchors: [mount])
    monkeypatch.setattr(ctypes, 'WinDLL', lambda *args, **kwargs: kernel, raising=False)
    assert bool(volumes.removable_mount(tmp_path)) == expected
    assert closed == ([] if drive_type == 2 else [123])
