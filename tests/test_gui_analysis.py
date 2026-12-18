"""Settings asked before analysis, and the same settings in Preferences, in the real window.

The real Backend runs behind the real Bridge and Main.qml. Playback uses a null output and the
analysis engine is replaced. The keyboard drives every dialog. Range and notation changes must
reach the visible table and the playing track without analyzing again or touching the audio files.
"""
import json
import threading
import wave
from functools import partial
from pathlib import Path

import pytest

pytest.importorskip('PySide6')
from PySide6.QtCore import Qt  # noqa: E402

from tests import test_gui_preferences as preferences  # noqa: E402

app, ui, minimum = preferences.app, preferences.ui, preferences.minimum  # shared fixtures

NEW_BRIDGE_TEXT = ('Analyze BPM / key', 'Analyze', 'Cancel', 'Lowest BPM', 'Highest BPM', 'Key notation', 'Classic (Am)',
                   "Don't ask again", 'Preferences can turn this question back on.', 'Enter a BPM above 0',
                   'The highest BPM must be above the lowest', 'BPM and key', 'Ask before each analysis',
                   'Shows these settings before tracks or a folder are analyzed.')


def silence(path, seconds=20):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        stream.writeframes(b'\0' * 16000 * seconds)
    return path


def stamp(*paths):
    return [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]


@pytest.fixture
def library(ui, tmp_path, monkeypatch):
    """A playlist row linked to a file and a folder of two files, both estimated at 64 BPM in A minor."""
    from dj_digger.crate_models import CrateRecord
    from dj_digger.media import signature
    from dj_digger.models import GOT, Track

    backend = ui.bridge.backend
    state = backend.services.state
    music = tmp_path / 'music'
    music.mkdir()
    files = [silence(music / 'a.wav'), silence(music / 'b.wav')]
    ui.media = []
    for path in files:
        local = backend.local.register(path)
        ui.media.append(local.local_id)
        state.db.save_analysis(local.local_id, signature(path), 'test', {'bpm': 64, 'key': 'Am'})
    track = Track('1', '', provider='spotify', provider_track_id='1')
    record = CrateRecord('csv:spotify:analysis', 'Linked set', [track], provider='spotify')
    state.db.save_crate(record.to_json())
    state.set_many([(track.key, GOT)], record.scope, files={track.key: files[0]})
    # The engine is replaced; the desktop flow around it (job, report, message, refresh) is real.
    analyzed, jobs, gate = [], [], threading.Event()
    gate.set()  # a test clears it to hold the job open
    monkeypatch.setattr('dj_digger.media.binary', lambda name: name)
    monkeypatch.setattr('dj_digger.analysis.analyze_track', lambda db, track, cancel: gate.wait(10) and {'bpm': 64, 'key': 'Am'})
    monkeypatch.setattr(backend.local, 'register', lambda path, cancel=None: analyzed.append(path) or path)
    original = backend.job

    async def job(name, work, *args, **kwargs):
        jobs.append(name)
        return await original(name, work, *args, **kwargs)
    monkeypatch.setattr(backend, 'job', job)
    ui.analyzed, ui.jobs, ui.files, ui.record, ui.reports, ui.gate = analyzed, jobs, files, record, [], gate
    ui.bridge.notice.connect(lambda text, level: text.startswith('Analysis:') and ui.reports.append(text))
    return ui


def finished(ui, jobs):
    """The job's summary arrived and the window is no longer busy."""
    return ui.wait(lambda: len(ui.reports) == jobs and not ui.qml('desktop.busy') and ui.qml('dialog.visible') is False)


def show_playlist(ui):
    ui.bridge.backend.submit('load', {'source': ui.record.source})
    assert ui.wait(lambda: len(ui.bridge.table.visible) == 1 and ui.bridge.table.visible[0]['bpm'] == 64)
    ui.bridge.table.select(0)
    ui.qml('table.forceActiveFocus()')
    ui.settle()


def cells(ui, row=0):
    """The BPM and key text the table shows for a row."""
    model = ui.bridge.table
    return [model.data(model.index(row, column)) for column in (4, 5)]


def ask(ui):
    """J, the Analyze BPM / key shortcut, from the track list."""
    seen = len(ui.questions)
    ui.qml('table.forceActiveFocus()')
    ui.key(Qt.Key_J)
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened')), 'no analysis settings'
    ui.settle()
    return ui.questions[-1]


def retype(ui, text):
    ui.key(Qt.Key_A, Qt.ControlModifier)
    ui.key(Qt.Key_Delete)
    ui.type(text)


def resubmit(ui):
    """Enter in a number field; the same dialog comes back with the message when validation fails."""
    seen = len(ui.questions)
    ui.key(Qt.Key_Return)
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
    ui.settle()
    return ui.questions[-1]


def close(ui):
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible'))


def test_early_cancel_and_invalid_ranges_start_and_save_nothing(library):
    ui = library
    show_playlist(ui)
    saved = ui.config.read_bytes()
    question = ask(ui)
    assert (question['title'], question['ok'], question['cancel']) == ('Analyze BPM / key', 'Analyze', 'Cancel')
    assert [(f['name'], f['kind'], f['value']) for f in question['fields']] == [
        ('analysis_bpm_min', 'number', '60'), ('analysis_bpm_max', 'number', '200'),
        ('keyNotation', 'choice', 'camelot'), ('dont_ask', 'bool', False)]
    assert 'doubled or halved' in question['body'] and ui.focus() == 'field-analysis_bpm_min'
    close(ui)  # straight away: nothing runs, nothing is said
    assert ui.jobs == [] and ui.config.read_bytes() == saved
    ask(ui)
    retype(ui, '0')
    question = resubmit(ui)
    assert question['error'] == 'Enter a BPM above 0' and ui.focus() == 'field-analysis_bpm_min'
    error = ui.item('dialogError')
    assert error.isVisible() and error.property('text') == 'Enter a BPM above 0'
    retype(ui, '150')
    ui.tab_to('analysis_bpm_max')
    retype(ui, '120')
    question = resubmit(ui)
    assert question['error'] == 'The highest BPM must be above the lowest' and ui.focus() == 'field-analysis_bpm_max'
    assert [f['value'] for f in question['fields'][:2]] == ['150', '120'], 'the typed values stay for correction'
    retype(ui, '')
    assert resubmit(ui)['error'] == 'Enter a BPM above 0' and ui.focus() == 'field-analysis_bpm_max'
    ui.tab_to('dont_ask')
    ui.key(Qt.Key_Space)
    assert ui.qml('dialog.values.dont_ask') is True
    close(ui)
    config = ui.bridge.backend.services.config
    assert ui.jobs == [] and ui.analyzed == [] and ui.config.read_bytes() == saved
    assert (config.analysis_bpm_min, config.analysis_bpm_max, config.ask_before_analysis) == (60, 200, True)
    assert cells(ui) == ['64', '8A']


def test_submit_reapplies_range_and_notation_and_preferences_ask_again(library, monkeypatch):
    import miniaudio

    monkeypatch.setattr(miniaudio, 'PlaybackDevice',
                        partial(miniaudio.PlaybackDevice, backends=[miniaudio.Backend.NULL]))
    ui = library
    show_playlist(ui)
    ui.qml('previewStart = "30"')
    ui.bridge.action('play')
    assert ui.wait(lambda: ui.qml('desktop.nowPlaying.bpm') == 64 and ui.bridge.playing)
    ui.bridge.transport('toggle', 0)
    assert ui.wait(lambda: not ui.bridge.playing)
    assert (ui.item('nowPlayingBpm').property('text'), ui.qml('keyChip.text')) == ('64 BPM', '8A')
    before = stamp(*ui.files)
    ask(ui)
    asked = len(ui.questions)
    retype(ui, '110')
    ui.tab_to('keyNotation')
    ui.choose('classic')
    ui.tab_to('dont_ask')
    ui.key(Qt.Key_Space)
    ui.key(Qt.Key_J)  # the shortcut does not queue a second dialog over this one
    assert ui.qml('dialog.opened') and len(ui.questions) == asked
    ui.gate.clear()
    ui.press_ok()
    # Applied before the job ends: the change needs no new analysis.
    assert ui.wait(lambda: ui.qml('desktop.busy') and cells(ui) == ['128', 'Am'])
    assert ui.wait(lambda: ui.item('nowPlayingBpm').property('text') == '128 BPM' and ui.qml('keyChip.text') == 'Am')
    assert ui.reports == []
    ui.gate.set()
    assert finished(ui, 1) and ui.analyzed == [ui.files[0]]
    saved = json.loads(ui.config.read_text())
    assert (saved['analysis_bpm_min'], saved['analysis_bpm_max'], saved['ask_before_analysis']) == (110, 200, False)
    # The estimate shows in the new octave and the chosen notation, in the table and on the playing track.
    assert ui.wait(lambda: cells(ui) == ['128', 'Am'])
    assert ui.wait(lambda: ui.item('nowPlayingBpm').property('text') == '128 BPM' and ui.qml('keyChip.text') == 'Am')
    assert ui.qml('keyNotation') == 'classic' and ui.qml('previewStart') == '30'
    # Don't ask again: the next analysis starts straight away.
    seen = len(ui.questions)
    assert ui.qml('analyzeAction.enabled')
    ui.qml('table.forceActiveFocus()')
    ui.key(Qt.Key_J)
    assert finished(ui, 2) and len(ui.analyzed) == 2 and len(ui.questions) == seen
    # Preferences hold the same settings; going back needs no analysis and no file read.
    monkeypatch.setattr(ui.bridge.backend.local, 'register', lambda *a, **kw: pytest.fail('a file was read'))
    monkeypatch.setattr(ui.bridge.backend.services.state.db, 'media_many', lambda *a, **kw: pytest.fail('unnecessary reload'))
    question = ui.open()
    fields = {f['name']: f for f in question['fields']}
    assert [fields[n]['value'] for n in ('analysis_bpm_min', 'analysis_bpm_max', 'keyNotation', 'ask_before_analysis')] == \
        ['110', '200', 'classic', False]
    ui.category('section_analysis')
    ui.tab_to('analysis_bpm_min')
    retype(ui, '60')
    ui.tab_to('keyNotation')
    ui.choose('camelot')
    ui.tab_to('ask_before_analysis')
    ui.key(Qt.Key_Space)
    ui.save(analysis_bpm_min=60, ask_before_analysis=True)
    assert ui.wait(lambda: cells(ui) == ['64', '8A'])
    assert ui.wait(lambda: ui.item('nowPlayingBpm').property('text') == '64 BPM' and ui.qml('keyChip.text') == '8A')
    assert ui.qml('previewStart') == '30'
    assert [f['value'] for f in ask(ui)['fields'][:3]] == ['60', '200', 'camelot']
    close(ui)
    assert len(ui.analyzed) == 2 and stamp(*ui.files) == before


def test_invalid_preferences_range_keeps_the_saved_one(library):
    ui = library
    saved = ui.config.read_bytes()
    ui.open()
    ui.category('section_analysis')
    ui.tab_to('analysis_bpm_min')
    retype(ui, '0')
    seen = len(ui.questions)
    ui.press_ok()
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
    ui.settle()
    assert ui.questions[-1]['error'] == 'Enter a BPM above 0'
    assert ui.qml('dialog.category') == 'section_analysis' and ui.focus() == 'field-analysis_bpm_min'
    retype(ui, '201')
    seen = len(ui.questions)
    ui.press_ok()
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
    ui.settle()
    assert ui.questions[-1]['error'] == 'The highest BPM must be above the lowest' and ui.focus() == 'field-analysis_bpm_max'
    assert ui.item('panelError').property('text') == 'The highest BPM must be above the lowest'
    close(ui)
    config = ui.bridge.backend.services.config
    assert ui.config.read_bytes() == saved and (config.analysis_bpm_min, config.analysis_bpm_max) == (60, 200)


def test_selection_and_sidebar_folder_both_ask_first(library):
    ui = library
    folder = ui.files[0].parent
    ui.bridge.backend.submit('folder', {'path': str(folder)})
    assert ui.wait(lambda: len(ui.bridge.table.visible) == 2)
    ui.qml('table.forceActiveFocus()')
    ui.key(Qt.Key_A, Qt.ControlModifier)
    question = ask(ui)
    assert 'folder' not in [f['name'] for f in question['fields']]
    ui.key(Qt.Key_Return)
    assert finished(ui, 1) and sorted(ui.analyzed) == ui.files
    # The sidebar folder menu names its folder in the dialog and opens on the notation the table shows.
    ui.qml('keyNotation = "classic"')
    seen = len(ui.questions)
    ui.bridge.folderAction('analyze_folder', str(folder))
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
    ui.settle()
    fields = {f['name']: f for f in ui.questions[-1]['fields']}
    assert (fields['folder']['kind'], fields['folder']['value'], fields['keyNotation']['value']) == ('path', str(folder), 'classic')
    assert ui.focus() == 'field-analysis_bpm_min'
    ui.key(Qt.Key_Return)
    assert finished(ui, 2) and len(ui.analyzed) == 4
    # Shift+J: the open folder, the same dialog naming it.
    seen = len(ui.questions)
    ui.qml('table.forceActiveFocus()')
    ui.key(Qt.Key_J, Qt.ShiftModifier)
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
    ui.settle()
    assert {f['name']: f['value'] for f in ui.questions[-1]['fields']}['folder'] == str(folder)
    ui.key(Qt.Key_Return)
    assert finished(ui, 3) and len(ui.analyzed) == 6
    assert ui.jobs == ['Analyzing audio'] * 3


def test_the_key_is_listed_and_long_translations_fit_a_small_window(library):
    from PySide6.QtCore import QTranslator

    from dj_digger.gui.bridge import LANGUAGES
    ui = library
    listed = ui.qml('shortcutList()')
    assert '  J\tAnalyze BPM / key' in listed and '  Shift+J\tAnalyze folder' in listed
    for code in LANGUAGES:
        translator = QTranslator()
        assert translator.load(f'dj_digger/gui/translations/{code}.qm')
        for text in NEW_BRIDGE_TEXT:
            assert translator.translate('Bridge', text) not in ('', text), (code, text)
    minimum(ui)
    show_playlist(ui)
    for code in ('de', 'ru'):
        ui.bridge.language(code)
        question = ask(ui)
        assert question['title'] != 'Analyze BPM / key'
        # The whole dialog, its footer buttons included, lies inside the smallest window.
        assert ui.qml('dialog.x >= 0 && dialog.y >= 0 && dialog.x + dialog.width <= root.width && dialog.y + dialog.height <= root.height')
        assert ui.qml('dialog.footer.x + dialog.footer.implicitWidth <= dialog.width')
        close(ui)
    ui.bridge.language('en')


def test_edit_saved_unchanged_keeps_the_estimate_automatic(library, monkeypatch):
    import threading
    ui = library
    backend = ui.bridge.backend
    db = backend.services.state.db
    edits, original = [], backend.action_edit

    async def edit(values):
        await original(values)
        edits.append(threading.get_ident())
    monkeypatch.setattr(backend, 'action_edit', edit)
    folder = ui.files[0].parent
    backend.submit('folder', {'path': str(folder)})
    assert ui.wait(lambda: len(ui.bridge.table.visible) == 2 and ui.bridge.table.visible[0]['bpm'] == 64)
    media = ui.media[[Path(r['path']) for r in ui.bridge.table.visible].index(ui.files[0])]
    ui.bridge.table.select(0)

    def manual():
        return json.loads(db.media_values(media).get('manual_json') or '{}')

    def edit_with(text):
        ui.qml('table.forceActiveFocus()')
        seen = len(ui.questions)
        ui.key(Qt.Key_E)
        assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
        ui.settle()
        assert ui.questions[-1]['fields'][0]['value'] == '64' and ui.focus() == 'field-bpm'
        if text is not None:
            retype(ui, text)
        ui.key(Qt.Key_Return)
        assert ui.wait(lambda: len(edits) == (1 if text is None else 2))
    edit_with(None)
    assert 'bpm' not in manual() and 'key' not in manual()
    edit_with('126')
    assert manual() == {'bpm': 126.0}
