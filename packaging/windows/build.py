"""Build the offline Windows artifact from locked dependencies and verified tools."""
import argparse
import hashlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
import zipfile
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]


def sha256(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def download(spec, destination):
    if destination.is_file() and sha256(destination) == spec['sha256']:
        return
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        pending = Path(temp) / destination.name
        with urlopen(spec['url'], timeout=60) as source, pending.open('wb') as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)
        if sha256(pending) != spec['sha256']:
            raise ValueError(f'Downloaded tool checksum mismatch: {destination.name}')
        pending.replace(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install', action='store_true', help='Install for the current user with the default settings.')
    args = parser.parse_args()
    if sysconfig.get_platform() != 'win-amd64':
        raise SystemExit('Build the Windows installer on Windows x64.')
    os.chdir(ROOT)
    # installer.iss admits Windows 10 1809+, which Qt supports only up to 6.12.
    qt = tuple(int(part) for part in importlib.metadata.version('PySide6').split('.')[:2])
    if qt >= (6, 13):
        raise RuntimeError('Qt 6.13 drops Windows 10: raise MinVersion in installer.iss and the docs, or keep PySide6 below 6.13')
    tools = json.loads((ROOT / 'packaging/windows/tools.json').read_text())
    staging = ROOT / 'build/desktop-tools'
    staging.mkdir(parents=True, exist_ok=True)
    archive = staging / 'ffmpeg.zip'
    download(tools['ffmpeg'], archive)
    fpcalc = staging / 'fpcalc.zip'
    download(tools['fpcalc'], fpcalc)
    fpcalc_license = staging / 'fpcalc-license.md'
    download(tools['fpcalc_license'], fpcalc_license)
    compiler = staging / 'inno-setup.exe'
    download(tools['inno'], compiler)
    inno = staging / 'inno'
    subprocess.run([str(compiler), '/PORTABLE=1', '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER', f'/DIR={inno}'], check=True)
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', 'packaging/desktop.spec'], check=True)
    bundle = ROOT / 'dist/dj-digger'
    if any('qtwebengine' in file.name.lower() or 'qt6webengine' in file.name.lower() for file in bundle.rglob('*')):
        raise RuntimeError('Unexpected embedded Qt WebEngine in desktop bundle')
    (bundle / 'tools').mkdir(exist_ok=True)
    with zipfile.ZipFile(fpcalc) as source:
        executable, = [name for name in source.namelist() if Path(name).name == 'fpcalc.exe']
        (bundle / 'tools/fpcalc.exe').write_bytes(source.read(executable))
    (bundle / 'licenses/ffmpeg').mkdir(parents=True, exist_ok=True)
    shutil.copyfile(fpcalc_license, bundle / 'licenses/chromaprint.md')
    with zipfile.ZipFile(archive) as source:
        for member in source.infolist():
            name = Path(member.filename).name
            if name in {'ffmpeg.exe', 'ffprobe.exe'}:
                (bundle / 'tools' / name).write_bytes(source.read(member))
            elif not member.is_dir() and ('license' in name.lower() or 'readme' in name.lower()):
                (bundle / 'licenses/ffmpeg' / name).write_bytes(source.read(member))
    if not all((bundle / 'tools' / name).is_file() for name in ('ffmpeg.exe', 'ffprobe.exe')):
        raise RuntimeError('FFmpeg archive did not contain both tools')
    if not (bundle / 'dj-digger-host.exe').is_file():
        raise RuntimeError('Bundle is missing the browser-extension host next to dj-digger-gui.exe')
    versions = {}
    for distribution in importlib.metadata.distributions():
        name = distribution.metadata['Name']
        versions[name] = distribution.version
        for entry in distribution.files or ():
            if '.dist-info/' in str(entry).replace('\\', '/') and any(x in str(entry).lower() for x in ('license', 'copying', 'notice')):
                target = bundle / 'licenses' / name / str(entry).split('.dist-info', 1)[1].lstrip('/\\')
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(distribution.locate_file(entry), target)
    shutil.copyfile(ROOT / 'LICENSE', bundle / 'LICENSE')
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    manifest = {'commit': commit, 'python': sys.version, 'platform': sys.platform, 'dependencies': versions, 'tools': tools}
    (bundle / 'build-manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    version = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
    installer = ROOT / 'dist/installer' / f'dj-digger-{version}-windows-x64-test.exe'
    subprocess.run([str(inno / 'ISCC.exe'), f'/DAppVersion={version}', f'/F{installer.stem}', 'packaging/windows/installer.iss'], check=True)
    installer.with_suffix('.exe.sha256').write_text(f'{sha256(installer)}  {installer.name}\n', encoding='utf-8')
    if args.install:
        subprocess.run([str(installer), '/SP-', '/SILENT', '/SUPPRESSMSGBOXES', '/NORESTART'], check=True)


if __name__ == '__main__':
    main()
