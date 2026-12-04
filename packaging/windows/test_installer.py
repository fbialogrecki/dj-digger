"""Installer lifecycle integration check, restricted to disposable Windows CI."""
import ctypes
import filecmp
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

# With an isolated config there is no app key, so a working host's first frame says the app is offline.
READY = {'event': 'app-offline', 'canLaunch': True}
BUNDLED_HOST = Path('dist/dj-digger/dj-digger-host.exe')


def start_host(executable, env, processes):
    """The host as the browser keeps it: running from its folder, waiting on its stdin pipe."""
    host = subprocess.Popen([str(executable)], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    processes.append(host)
    return host


def assert_ready(host, timeout=30):
    """The host answers on its Native Messaging pipe (4-byte native-endian length, then JSON)."""
    frames = []

    def read():
        header = host.stdout.read(4)
        if len(header) == 4:
            frames.append(json.loads(host.stdout.read(struct.unpack('=I', header)[0])))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    assert frames == [READY], f'host gave no readiness frame: {frames}'


class Browser:
    """Restarts the host shortly after it exits, as the browser does, and counts refused restarts."""

    def __init__(self, executable, env, host, processes):
        self.host, self.refused, self.stopped = host, 0, threading.Event()
        self.thread = threading.Thread(target=self.run, args=(executable, env, processes), daemon=True)
        self.thread.start()

    def run(self, executable, env, processes):
        while not self.stopped.wait(0.2):
            if self.host.poll() is not None:
                try:
                    self.host = start_host(executable, env, processes)
                except OSError:  # parked: the file is not there to start
                    self.refused += 1

    def close(self):
        self.stopped.set()
        self.thread.join(5)


def lock(path):
    """Open with no sharing, so Setup can neither replace nor delete the file."""
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                     ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    handle = kernel32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)  # GENERIC_READ, OPEN_EXISTING
    assert handle not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()
    return handle


def unlock(handle):
    kernel32 = ctypes.WinDLL('kernel32')
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle(handle)


def main():
    if sys.platform != 'win32' or os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('Run only on a disposable Windows GitHub Actions runner.')
    installers = list(Path('dist/installer').glob('*.exe'))
    assert len(installers) == 1
    with tempfile.TemporaryDirectory(prefix='dj-digger-install-') as temporary:
        root = Path(temporary).resolve()  # The installer matches processes by folder text: no 8.3 alias.
        destination = root / 'Program files with spaces'
        host_path = destination / 'dj-digger-host.exe'
        env = dict(os.environ)
        for key in ('XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME'):
            env[key] = str(root / key)
        sentinel = root / 'XDG_DATA_HOME/dj-digger/user-data.txt'
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text('preserve this data', encoding='utf-8')
        command = [str(installers[0].resolve()), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
                   '/TASKS=desktopicon', f'/DIR={destination}']
        processes, handle = [], None

        def install(phase, *, check=True):
            log = root / f'{phase}.log'
            try:
                return subprocess.run([*command, f'/LOG={log}'], env=env, check=check, timeout=180)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                if log.exists():
                    print(log.read_text(encoding='utf-8-sig', errors='replace')[-6000:], flush=True)
                raise

        def assert_installed():
            assert (destination / 'dj-digger-gui.exe').is_file() and host_path.is_file()
            assert not list(destination.glob('dj-digger-host.exe.*.old'))
            assert sentinel.read_text(encoding='utf-8') == 'preserve this data'
            assert foreign.poll() is None, 'a same-named host from another folder was ended'

        def smoke():
            subprocess.run([sys.executable, 'scripts/gui_smoke.py', str(destination / 'dj-digger-gui.exe'),
                            '--runtime'], env=env, check=True, timeout=240)

        try:
            # A same-named host of another installation, which no step below may end.
            foreign = start_host(BUNDLED_HOST.resolve(), env, processes)
            assert_ready(foreign)

            # Clean install: no host runs from the new folder, which is not an error.
            install('first-install')
            assert_installed()
            metadata, = (destination / '_internal').glob('dj_sc_digger-*.dist-info/METADATA')

            # Controlled failure after the running host is parked and before the new one is copied:
            # a file Setup must replace (the GUI executable) is held open, so the silent install aborts and rolls back.
            host = start_host(host_path, env, processes)
            assert_ready(host)
            handle = lock(destination / 'dj-digger-gui.exe')
            failed = install('locked-file', check=False)
            unlock(handle)
            handle = None
            assert failed.returncode != 0, 'the locked file did not stop Setup'
            assert host.wait(timeout=30) is not None
            assert_installed()  # the previous host is back under its name, no parked copy remains
            assert metadata.is_file(), 'failed upgrade removed the installed version metadata'
            assert_ready(start_host(host_path, env, processes))
            smoke()

            # An older release's metadata sorts first; the upgrade must remove it or the app reports that version.
            stale = destination / '_internal/dj_sc_digger-0.0.1.dist-info'
            stale.mkdir()
            (stale / 'METADATA').write_text('Metadata-Version: 2.1\nName: dj-sc-digger\nVersion: 0.0.1\n', encoding='utf-8')

            # Upgrade while the browser runs the host and keeps restarting it.
            host = start_host(host_path, env, processes)
            assert_ready(host)
            browser = Browser(host_path, env, host, processes)
            try:
                install('upgrade')
            finally:
                browser.close()
            assert host.wait(timeout=30) is not None
            assert browser.refused, 'no restart attempt fell between parking the old host and copying the new'
            assert_installed()
            assert filecmp.cmp(host_path, BUNDLED_HOST, shallow=False)
            assert not stale.exists()
            assert len(list((destination / '_internal').glob('dj_sc_digger-*.dist-info'))) == 1
            assert_ready(start_host(host_path, env, processes))
            smoke()

            host = start_host(host_path, env, processes)
            assert_ready(host)
            subprocess.run([str(destination / 'unins000.exe'), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'],
                           env=env, check=True, timeout=120)
            assert host.wait(timeout=60) is not None
            assert not (destination / 'dj-digger-gui.exe').exists()
            assert not list(destination.glob('dj-digger-host.exe*'))
            assert sentinel.read_text(encoding='utf-8') == 'preserve this data'
            assert foreign.poll() is None, 'uninstall ended a same-named host from another folder'
        finally:
            if handle is not None:
                unlock(handle)
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=30)
        print('Install, failed upgrade, upgrade and uninstall with a running and restarting browser host passed; '
              'the previous install survived the failure, another folder\'s host survived, user data preserved.')


if __name__ == '__main__':
    main()
