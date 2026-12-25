import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

pytest.importorskip('PySide6')
from PySide6.QtCore import QTranslator  # noqa: E402

from dj_digger.gui.bridge import LANGUAGES  # noqa: E402
from dj_digger.gui.model import HEADERS, STATUS_LABELS, STORE_LABELS  # noqa: E402

FOLDER = Path('dj_digger/gui/translations')
PLACEHOLDERS = re.compile(r'%n|%\d|\{\d*\}|<[^>]+>')
# Qt's plural rules: Polish and Russian have one / few / many, the others one / other.
PLURAL_FORMS = {'pl': 3, 'ru': 3}
QS_TR = re.compile(r'qsTr\(\s*"((?:[^"\\]|\\.)*)"')
# self.tr('...') in the bridge, including literals continued over several lines.
SELF_TR = re.compile(r"self\.tr\(\s*((?:'(?:[^'\\]|\\.)*'\s*)+)")
# MediaError('...') or MediaError("...") with a literal message. F-strings carry their own values.
MEDIA_ERROR = re.compile(r"""MediaError\(\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")\s*[,)]""")


def messages(code):
    return [(context.findtext('name'), message.findtext('source'), message.find('translation'), message.get('numerus') == 'yes')
            for context in ET.parse(FOLDER / f'{code}.ts').getroot().iter('context')
            for message in context.iter('message')]


@pytest.mark.parametrize('code', LANGUAGES)
def test_catalog_is_complete_and_the_compiled_one_is_current(code):
    entries, compiled = messages(code), QTranslator()
    assert compiled.load(str(FOLDER / f'{code}.qm'))
    assert [(context, source, numerus) for context, source, _, numerus in entries] == \
        [(context, source, numerus) for context, source, _, numerus in messages('pl')]
    for context, source, translation, numerus in entries:
        assert translation.get('type') is None, source
        texts = [form.text for form in translation.findall('numerusform')] if numerus else [translation.text]
        if numerus:
            assert len(texts) == PLURAL_FORMS.get(code, 2), source
        for text in texts:
            assert text, source
            assert sorted(PLACEHOLDERS.findall(text)) == sorted(PLACEHOLDERS.findall(source)), source
        # One track takes the first form in every language here.
        assert compiled.translate(context, source, '', 1 if numerus else -1) == texts[0], 'run lrelease'


def test_every_qml_string_is_in_the_catalog():
    """A qsTr literal added to a QML file without an entry in its context would show in English."""
    for path in Path('dj_digger/gui/qml').glob('*.qml'):
        used = {re.sub(r'\\(.)', r'\1', text) for text in QS_TR.findall(path.read_text(encoding='utf-8'))}
        catalog = {source for context, source, _, _ in messages('pl') if context == path.stem}
        assert used - catalog == set(), path.stem
        assert catalog - used == set(), f'obsolete {path.stem} entries'
    model = {source for context, source, _, _ in messages('pl') if context == 'TrackModel'}
    assert {*HEADERS, *STATUS_LABELS.values(), '✗ Failed'} <= model
    # Generic store words are translated; store and site names stay as they are.
    generic = {'No link', 'Shop', 'Gate', 'Hub', 'Streaming', 'Others'}
    assert generic <= model and model.isdisjoint(set(STORE_LABELS.values()) - generic)


def test_every_bridge_string_is_in_the_catalog():
    """Prompts the bridge builds itself (owned files, toasts) would show in English without an entry."""
    source = Path('dj_digger/gui/bridge.py').read_text(encoding='utf-8')
    used = {''.join(re.findall(r"'((?:[^'\\]|\\.)*)'", match)) for match in SELF_TR.findall(source)}
    assert 'Mark without file' in used
    assert used - {source for context, source, _, _ in messages('pl') if context == 'Bridge'} == set()


def test_every_media_error_is_in_the_catalog():
    """A file or export failure reaches the error banner or the export notice through Bridge.tr (§3.7)."""
    used = {single or double for path in Path('dj_digger').rglob('*.py')
            for single, double in MEDIA_ERROR.findall(path.read_text(encoding='utf-8'))}
    assert 'Media identity changed before replacement commit' in used
    assert used - {source for context, source, _, _ in messages('pl') if context == 'Bridge'} == set()


def test_every_line_of_the_run_report_is_in_the_catalog():
    from dj_digger.gui import acquire
    used = {*acquire.ACQUIRE_REASONS.values(), *acquire.NOTHING_FOUND.values(), *acquire.FAILURE_REASONS.values(),
            *acquire.PLAYLIST_NOTES.values(), *acquire.HANDOFF_NOTES.values(), *dict(acquire.ACQUIRE_SECTIONS).values()}
    used |= set(re.findall(r"offer\('\w+', '([^']+)'", Path(acquire.__file__).read_text(encoding='utf-8')))
    assert 'Try again ({0})' in used
    assert used - {source for context, source, _, _ in messages('pl') if context == 'Bridge'} == set()


def test_every_reason_a_protected_track_does_not_play_is_in_the_catalog():
    from dj_digger.webext import audio
    used = {audio.NEEDS_EXTENSION, audio.BUSY, audio.FAILED, 'Play on SoundCloud', 'Open SoundCloud', 'Not now'}
    assert used - {source for context, source, _, _ in messages('pl') if context == 'Bridge'} == set()
