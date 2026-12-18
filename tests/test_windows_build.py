import hashlib
import os
import re
import runpy
import shutil
import struct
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


WINDOWS = ROOT / 'packaging/windows'
# Inno Setup's own messages (Default.isl and Languages/*.isl) already exist in every language.
BUILT_IN_MESSAGES = {'CreateDesktopIcon', 'AdditionalIcons', 'LaunchProgram'}


def custom_messages():
    entries = {}
    for script in ('installer.iss', 'installer-messages.iss'):
        for line in (WINDOWS / script).read_text(encoding='utf-8').splitlines():
            key, sep, value = line.partition('=')
            if sep and re.fullmatch(r'(polish\.)?[A-Za-z]+', key):
                entries[key] = value
    return entries


def test_installer_includes_fail_closed_and_every_text_is_translated():
    main = (WINDOWS / 'installer.iss').read_text(encoding='utf-8')
    ui = (WINDOWS / 'installer-ui.iss').read_text(encoding='utf-8')
    assert '#ifexist' not in main
    assert '#include "installer-messages.iss"' in main and '#include "installer-ui.iss"' in main
    # The UI hooks in through event attributes; the main script keeps the plain event functions.
    assert 'procedure InstallerProgress(Stage: String; Percent: Integer);' in ui
    assert 'procedure InstallerProgress' not in main
    assert not re.search(r'^(procedure|function) (InitializeWizard|CurPageChanged|InitializeSetup)\b', ui, re.M)
    assert re.findall(r"<event\('(\w+)'\)>", ui) == ['InitializeWizard', 'CurPageChanged']

    stages = re.findall(r"Report\('(\w+)'", main)
    assert sorted(set(stages)) == ['copy', 'finish', 'host', 'prepare', 'shortcuts']
    keys = re.findall(r"\d: Result := '(\w+)';|else\s+Result := '(\w+)';", ui)
    assert [a or b for a, b in keys] == ['Prepare', 'Host', 'Copy', 'Shortcuts', 'Finish']

    used = set(re.findall(r"CustomMessage\('(\w+)'\)", main + ui)) | set(re.findall(r'\{cm:(\w+)', main))
    used |= {'Stage' + key for key in ('Prepare', 'Host', 'Copy', 'Shortcuts', 'Finish')}
    entries = custom_messages()
    for name in used - BUILT_IN_MESSAGES:
        assert entries.get(name), f'{name} has no English default'
        assert entries.get(f'polish.{name}'), f'{name} has no Polish text'
    assert entries['polish.UpdatingTitle'] == 'Aktualizowanie dj-digger'
    assert (entries['polish.StageRunning'], entries['polish.StageDone']) == ('W toku', 'Gotowe')
    assert entries['polish.ShowMore'] == 'Pokaż więcej'
    assert not (WINDOWS / 'installer-messages.iss').read_bytes().startswith(b'\xef\xbb\xbf')


def test_upgrade_ready_page_keeps_next_clickable_and_brand_colours_need_the_dark_style():
    ui = (WINDOWS / 'installer-ui.iss').read_text(encoding='utf-8')
    main = (WINDOWS / 'installer.iss').read_text(encoding='utf-8')
    # installer.iss posts BM_CLICK to Next on the upgrade's Ready page: hiding or disabling it would hang Setup.
    assert '$00F5' in main
    assert not re.search(r'NextButton\.(Visible|Enabled)\s*:=', ui)
    assert 'NextButton.Left := NextLeft' in ui
    # Every hard-coded colour sits behind IsDarkInstallMode (high contrast and /NOSTYLE keep system colours).
    for block in re.split(r'\n(?=procedure|function|<event)', ui):
        if 'StrToColor' in block:
            assert 'if IsDarkInstallMode then' in block, block
    assert re.search(r'^WizardStyle=modern dark\b', main, re.M)
    # Report feeds no stages to a silent wizard, and /SILENT still shows the Installing page.
    assert 'if not WizardSilent then\n    InstallerProgress' in main
    assert re.search(r'procedure DesignWizard;.*?if WizardSilent then\n    Exit;.*?TNewButton\.Create', ui, re.S)


def png_size(path):
    data = path.read_bytes()
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    return struct.unpack('>II', data[16:24])


def test_wizard_images_cover_every_dpi_image_area():
    main = (WINDOWS / 'installer.iss').read_text(encoding='utf-8')
    large = sorted(WINDOWS.glob(re.search(r'^WizardImageFile=(.+)$', main, re.M)[1].replace('\\', '/')))
    small = sorted(WINDOWS.glob(re.search(r'^WizardSmallImageFile=(.+)$', main, re.M)[1].replace('\\', '/')))
    # Inno Setup 6.7 image areas at 100-250 % DPI: 164:314 for the tall image, squares for the small one.
    assert {png_size(path) for path in large} == {(202, 386), (269, 515), (336, 643), (430, 824), (534, 1022)}
    assert {png_size(path) for path in small} == {(n, n) for n in (58, 77, 97, 124, 159)}
