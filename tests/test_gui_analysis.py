"""Analysis starts at once with the settings from Preferences, in the real window.

The real Backend runs behind the real Bridge and Main.qml. Playback uses a null output and the
analysis engine is replaced. The keyboard drives every dialog. Range and notation changes must
reach the visible table and the playing track without analyzing again or touching the audio files.
"""
import json
import sys
import threading
import wave
from functools import partial
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip('PySide6')
from PySide6.QtCore import Qt

from tests import test_gui_preferences as preferences

ui, minimum = preferences.ui, preferences.minimum  # ui is a shared fixture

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
    if 'librosa' not in sys.modules:  # only looked up here, so the analyze extra is not needed
        engine = ModuleType('librosa')
        engine.__spec__ = ModuleSpec('librosa', None)
        monkeypatch.setitem(sys.modules, 'librosa', engine)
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


def analyze(ui, key=Qt.Key_J, modifiers=Qt.NoModifier):
    """J, the Analyze BPM / key shortcut, from the track list."""
    ui.qml('table.forceActiveFocus()')
    ui.key(key, modifiers)


def retype(ui, text):
    ui.key(Qt.Key_A, Qt.ControlModifier)
    ui.key(Qt.Key_Delete)
    ui.type(text)


def close(ui):
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible'))


def test_analysis_starts_at_once_and_preferences_reapply_range_and_notation(library, monkeypatch):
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
    seen = len(ui.questions)
    analyze(ui)
    assert finished(ui, 1) and ui.analyzed == [ui.files[0]] and len(ui.questions) == seen
    # Preferences hold the settings; changing them needs no new analysis and no file read.
    monkeypatch.setattr(ui.bridge.backend.local, 'register', lambda *a, **kw: pytest.fail('a file was read'))
    monkeypatch.setattr(ui.bridge.backend.services.state.db, 'media_many', lambda *a, **kw: pytest.fail('unnecessary reload'))
    for low, notation, shown in (('110', 'classic', ('128', 'Am')), ('60', 'camelot', ('64', '8A'))):
        fields = {f['name'] for f in ui.open()['fields']}
        assert 'ask_before_analysis' not in fields
        ui.category('section_analysis')
        ui.tab_to('analysis_bpm_min')
        retype(ui, low)
        ui.tab_to('keyNotation')
        ui.choose(notation)
        ui.save(analysis_bpm_min=int(low))
        assert ui.wait(lambda: cells(ui) == list(shown))
        assert ui.wait(lambda: ui.item('nowPlayingBpm').property('text') == f'{shown[0]} BPM' and ui.qml('keyChip.text') == shown[1])
    assert ui.qml('previewStart') == '30'
    assert ui.jobs == ['Analyzing audio'] and stamp(*ui.files) == before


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


def test_selection_and_folders_start_without_asking(library):
    ui = library
    folder = ui.files[0].parent
    ui.bridge.backend.submit('folder', {'path': str(folder)})
    assert ui.wait(lambda: len(ui.bridge.table.visible) == 2)
    seen = len(ui.questions)
    ui.qml('table.forceActiveFocus()')
    ui.key(Qt.Key_A, Qt.ControlModifier)
    analyze(ui)
    assert finished(ui, 1) and sorted(ui.analyzed) == ui.files
    ui.bridge.folderAction('analyze_folder', str(folder))
    assert finished(ui, 2) and len(ui.analyzed) == 4
    analyze(ui, Qt.Key_J, Qt.ShiftModifier)  # the open folder
    assert finished(ui, 3) and len(ui.analyzed) == 6
    assert ui.jobs == ['Analyzing audio'] * 3 and len(ui.questions) == seen
    listed = ui.qml('shortcutList()')
    assert '  J\tAnalyze BPM / key' in listed and '  Shift+J\tAnalyze folder' in listed


def test_edit_saved_unchanged_keeps_the_estimate_automatic(library, monkeypatch):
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
