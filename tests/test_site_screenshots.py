"""scripts/site_screenshots.py read as text against today's window and panel. The script itself runs only in
an isolated profile, so these catch a renamed QML id or a chrome.* call its stub lacks before a capture does."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / 'scripts/site_screenshots.py').read_text(encoding='utf-8')


def test_every_qml_id_the_crops_name_is_in_the_window():
    main = (ROOT / 'dj_digger/gui/qml/Main.qml').read_text(encoding='utf-8')
    used = set(re.findall(r"(?:rect|down)\((\w+)", SCRIPT)) | set(re.findall(r"qml\('(\w+)\.", SCRIPT))
    used |= {'sidebar', 'table', 'header', 'foldersScroll', 'player', 'dialog', 'statusBox'}
    used -= {'i', 'root', 'column'}
    missing = sorted(name for name in used if not re.search(rf'\bid: {name}\b', main))
    assert not missing, missing


def test_the_panel_stub_answers_every_extension_call_of_the_popup():
    popup = (ROOT / 'dj_digger/webext/extension/popup.js').read_text(encoding='utf-8')
    stub = SCRIPT[SCRIPT.index('STUB = """'):SCRIPT.index('MEASURE = """')]
    calls = set(re.findall(r'\bapi\.(\w+)\.(\w+)', popup))
    assert calls, 'popup.js no longer reaches the extension API through api.*'
    missing = sorted(f'{ns}.{member}' for ns, member in calls
                     if not re.search(rf'\b{ns}: \{{[^\n]*\b{member}\b', stub))
    assert not missing, missing


def test_only_a_private_folder_of_its_own_and_the_browser_sandbox_stays_on():
    assert "mkdtemp(prefix='dj-digger-demo-')" in SCRIPT
    assert "'/tmp" not in SCRIPT and '--no-sandbox' not in SCRIPT and '.demo' not in SCRIPT
    # Only this run's own folder, or the panel's copy inside it, is ever removed.
    assert set(re.findall(r'rmtree\((\w+)', SCRIPT)) == {'DEMO', 'work'}
    assert "work = REPO / 'dj_digger/webext/extension', DEMO / 'popup'" in SCRIPT
