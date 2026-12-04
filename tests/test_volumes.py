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
