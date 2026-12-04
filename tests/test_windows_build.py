import hashlib
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_cached_build_tools_are_reverified(tmp_path):
    download = runpy.run_path(str(ROOT / 'packaging/windows/build.py'))['download']
    source = tmp_path / 'upstream.zip'
    source.write_bytes(b'pinned tool')
    destination = tmp_path / 'cached.zip'
    spec = {'url': source.as_uri(), 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}
    download(spec, destination)
    source.unlink()
    download(spec, destination)  # a verified cache hit needs no download
    destination.write_bytes(b'damaged cache')
    source.write_bytes(b'unexpected download')
    with pytest.raises(ValueError, match='checksum mismatch'):
        download(spec, destination)
    assert destination.read_bytes() == b'damaged cache'


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows PowerShell entry point')
def test_update_install_windows(tmp_path, monkeypatch):
    upstream = tmp_path / 'upstream'
    checkout = tmp_path / 'checkout with spaces'
    upstream.mkdir()
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', os.devnull)
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')

    def git(*args):
        subprocess.run(['git', '-C', upstream, '-c', 'user.name=Test', '-c', 'user.email=test@example.org', *args], check=True)

    script = Path('scripts/update-install-windows.ps1')
    (upstream / script.parent).mkdir()
    shutil.copyfile(ROOT / script, upstream / script)
    git('init', '-b', 'main')
    git('add', '.')
    git('commit', '-m', 'Initial')
    git('clone', str(upstream), str(checkout))
    (upstream / 'latest').touch()
    git('add', 'latest')
    git('commit', '-m', 'New version')

    marker = tmp_path / 'uv-args.txt'
    monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])
    (tmp_path / 'uv.cmd').write_text(f'@echo %* > "{marker}"\n@exit /b %MOCK_UV_EXIT%\n')
    monkeypatch.setenv('MOCK_UV_EXIT', '0')
    command = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(checkout / script)]
    subprocess.run(command, cwd=tmp_path, check=True)
    assert (checkout / 'latest').exists()
    assert marker.read_text().strip().endswith('python packaging/windows/build.py --install')
    marker.unlink()
    (checkout / 'my-untracked-file').touch()
    assert subprocess.run(command, cwd=tmp_path).returncode != 0
    assert not marker.exists()
    monkeypatch.setenv('MOCK_UV_EXIT', '42')
    assert subprocess.run([*command, '-SkipUpdate'], cwd=tmp_path).returncode != 0
    assert marker.exists()
    marker.unlink()
    subprocess.run(['git', 'add', '.'], cwd=checkout, check=True)
    subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                    'commit', '-m', 'Local work'], cwd=checkout, check=True)
    assert subprocess.run(command, cwd=tmp_path).returncode != 0
    assert not marker.exists()
