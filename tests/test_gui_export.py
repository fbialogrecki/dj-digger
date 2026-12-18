"""Audio export in the real window: the form, the review, progress, cancel, the result, Resume and Open folder.

The real Backend runs behind the real Bridge and Main.qml on synthetic WAV files in a temporary folder. Only
the media probe and the encoder are replaced, and opening a folder in the file manager is recorded instead.
"""
import os
import threading
import wave
from pathlib import Path

import pytest

pytest.importorskip('PySide6')
from PySide6.QtCore import QEvent, Qt  # noqa: E402

from tests import test_gui_preferences as preferences  # noqa: E402

app, ui, minimum = preferences.app, preferences.ui, preferences.minimum  # shared fixtures
# Set to a folder to keep a screenshot of each dialog as evidence.
SHOTS = os.environ.get('DJ_DIGGER_EXPORT_SHOTS')


def silence(path):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((2, 2, 44100, 0, 'NONE', 'not compressed'))
        stream.writeframes(path.name.encode() * 4 * 88)  # whole frames, different per file
    return path


@pytest.fixture
def library(ui, tmp_path, monkeypatch):
    """For the newest decks a.wav plays as it is, b.wav (32-bit float) is converted and c.wav (six channels)
    cannot be exported; each is linked to a Spotify playlist track, and a fourth track has no file."""
    from dj_digger import export
    from dj_digger.crate_models import CrateRecord
    from dj_digger.decks import Profile
    from dj_digger.gui.bridge import Bridge
    from dj_digger.media import signature
    from dj_digger.models import GOT, Track

    backend = ui.bridge.backend
    state = backend.services.state
    music = tmp_path / 'music'
    music.mkdir()
    files = [silence(music / name) for name in ('a.wav', 'b.wav', 'c.wav')]
    for path, bpm in zip(files, (128, 128, 90)):
        local = backend.local.register(path)
        state.db.update_media_metadata(local.local_id, signature(path), {'duration': 1, 'tags': {'bpm': str(bpm)}})
    assert backend.services.accounts.save_preferences({'export_decks': ['CDJ-3000', 'CDJ-3000X', 'OPUS-QUAD', 'XDJ-AZ']})
    media = {'a.wav': Profile('wav', 16, 44100).media(),
             'b.wav': dict(container='wav', codec='pcm_f32le', sample_format='flt', bits=32, rate=44100, channels=2),
             'c.wav': dict(Profile('wav', 16, 44100).media(), channels=6)}
    monkeypatch.setattr(export, 'probe', lambda path, cancel=None: dict(media[Path(path).name], duration=.01))
    monkeypatch.setattr(export, 'pcm_summary', lambda *args, **kw: ('', 882, 0))
    original, calls = export.prepare, []
    ui.hold, ui.held = threading.Event(), threading.Event()
    ui.hold.set()  # a test clears it to keep the second file writing

    def prepare(item, profile, target, *, cancel=None):
        calls.append(item.source)
        if len(calls) == 2:
            ui.held.set()
            ui.hold.wait(10)
        if item.action == 'convert':  # the encoder's stand-in: the reviewed format, no FFmpeg
            target.write_bytes(Path(item.source).read_bytes())
            return {}
        return original(item, profile, target, cancel=cancel)
    monkeypatch.setattr(export, 'prepare', prepare)
    tracks = [Track(str(i), '', provider='spotify', provider_track_id=str(i)) for i in range(4)]
    record = CrateRecord('csv:spotify:export', 'Peak Time: Techno', tracks, provider='spotify')
    state.db.save_crate(record.to_json())
    state.set_many([(t.key, GOT) for t in tracks[:3]], record.scope, files={t.key: p for t, p in zip(tracks, files)})
    opened = []
    monkeypatch.setattr(Bridge, '_show_folder', staticmethod(opened.append))
    ui.notices = []
    ui.bridge.notice.connect(lambda text, level: ui.notices.append((text, level)))
    ui.files, ui.music, ui.record, ui.opened, ui.out = files, music, record, opened, tmp_path / 'out'
    return ui


def asked(ui, seen):
    """The next question, open and painted."""
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened') and ui.qml('dialog.ident') == ui.questions[-1]['id']), \
        'no dialog'
    ui.settle()
    return ui.questions[-1]


def fields(question):
    return {f['name']: f for f in question['fields']}


def shown(ui, name):
    return ui.qml(f'fieldRepeater.itemAt(dialog.fields.findIndex(f => f.name === "{name}")).visible')


def focus_on(ui, name):
    """Tab until the control named ``name`` holds the keyboard focus."""
    for _ in range(40):
        if ui.window.activeFocusItem() and ui.window.activeFocusItem().objectName() == name:
            return
        ui.key(Qt.Key_Tab)
    pytest.fail(f'Tab never reached {name}')


def press(ui, name):
    focus_on(ui, name)
    ui.key(Qt.Key_Space)


def shot(ui, name):
    if SHOTS:
        ui.window.grabWindow().save(str(Path(SHOTS) / f'{name}.png'))


def export_view(ui):
    """Ctrl+E from the track list: the selection, else everything in view."""
    seen = len(ui.questions)
    ui.qml('table.forceActiveFocus()')
    ui.key(Qt.Key_E, Qt.ControlModifier)
    form = asked(ui, seen)
    assert form['fields'][0]['name'] == 'mode'  # the Export audio form, in any language
    return form


def destination(ui, text):
    """Type the destination folder and press Enter in it."""
    seen = len(ui.questions)
    if ui.focus() != 'field-folder':
        ui.tab_to('folder')
    ui.key(Qt.Key_A, Qt.ControlModifier)
    ui.key(Qt.Key_Delete)
    ui.type(text)
    ui.key(Qt.Key_Return)
    return seen


def show_playlist(ui):
    ui.bridge.backend.submit('load', {'source': ui.record.source})
    assert ui.wait(lambda: len(ui.bridge.table.visible) == 4)
    ui.settle()


def test_linked_playlist_review_details_result_and_open_folder(library):
    ui = library
    show_playlist(ui)
    assert '  Ctrl+E\tExport audio…' in ui.qml('shortcutList()')
    export_view(ui)
    # Only the text is checked in the form: a relative path is sent back with the focus on it.
    seen = destination(ui, 'relative/out')
    retry = asked(ui, seen)
    assert retry['error'] == 'Enter the full path of a folder' and ui.focus() == 'field-folder'
    # Whether the path is a folder is asked off the window's thread: a file ends the export with nothing written.
    (ui.out.parent / 'a-file').write_text('not a folder')
    destination(ui, str(ui.out.parent / 'a-file'))
    assert ui.wait(lambda: ('The destination is a file, not a folder', 'error') in ui.notices)
    assert not ui.qml('dialog.visible')

    export_view(ui)
    seen = destination(ui, str(ui.out))
    review = asked(ui, seen)
    shot(ui, 'review-copy')
    found = fields(review)
    assert review['title'] == 'Review export' and ui.qml('dialog.okText') == 'Export'
    assert found['summary']['value'].splitlines() == ['Copy unchanged: 1', 'Convert to FLAC: 1', 'Skip: 1', 'Problems: 1']
    assert found['issues']['value'] == 'c.wav: Multichannel audio requires an explicit downmix decision'
    # c.wav cannot be checked, so no deck is promised every file.
    assert found['decks']['value'].splitlines() == ['Converted files: FLAC, up to 24-bit / 96 kHz',
                                                    'Not verified on: CDJ-3000, CDJ-3000X, OPUS-QUAD, XDJ-AZ']
    assert found['folder']['value'] == str(ui.out / 'Peak Time_ Techno')
    # No warning about the drive: a temporary folder is no removable drive.
    assert 'notes' not in found
    # Every file is listed under Show details, folded until it is opened.
    operations = found['operations']['value'].splitlines()
    assert operations[0] == f'Copy: {ui.files[0]} → a.wav'
    assert operations[1] == f'Convert to FLAC: {ui.files[1]} → b.flac'
    assert operations[2].startswith(f'Problem: {ui.files[2]} (Multichannel')
    assert shown(ui, 'summary') and not shown(ui, 'operations')
    press(ui, 'section-details')
    assert shown(ui, 'operations')
    shot(ui, 'review-details')
    seen = len(ui.questions)
    ui.press_ok()
    result = asked(ui, seen)
    shot(ui, 'result-partial')
    found = fields(result)
    assert result['title'] == 'Export finished with problems'
    assert found['summary']['value'].splitlines() == ['Copied: 1', 'Converted to FLAC: 1', 'Skipped: 1', 'Failed: 1']
    assert found['issues']['value'] == 'c.wav: Multichannel audio requires an explicit downmix decision'
    folder = ui.out / 'Peak Time_ Techno'
    assert sorted(p.name for p in folder.iterdir()) == ['a.wav', 'b.flac', 'dj-digger-report.json']
    # c.wav was planned as a problem and would fail again: no Resume.
    assert ui.item('choice-open').property('primary') and not ui.item('choice-resume')
    # Open folder answers with a choice, never a path: the worker checks its journalled folder and names it.
    press(ui, 'choice-open')
    assert ui.wait(lambda: ui.opened == [str(folder)])
    assert not ui.qml('dialog.visible')
    # The window opens no folder but the last export's, whatever reaches it.
    for path in ('/etc', str(ui.music), ''):
        ui.bridge.receive('exportFolder', {'path': path})
    assert ui.opened == [str(folder)]


def test_filtered_folder_cancel_and_resume(library):
    ui = library
    ui.bridge.backend.submit('folder', {'path': str(ui.music)})
    assert ui.wait(lambda: len(ui.bridge.table.visible) == 3 and ui.qml('folderView'))
    # An advanced filter: the BPM range keeps a.wav and b.wav in view, and the worker applies it again.
    ui.bridge.table.filter('', {'bpmMin': 120, 'bpmMax': 130})
    assert ui.wait(lambda: len(ui.bridge.table.visible) == 2)
    export_view(ui)
    seen = destination(ui, str(ui.out))
    review = asked(ui, seen)
    assert fields(review)['summary']['value'].splitlines() == ['Copy unchanged: 1', 'Convert to FLAC: 1', 'Skip: 0']
    ui.hold.clear()
    seen = len(ui.questions)
    ui.press_ok()
    assert ui.held.wait(10)
    # Writing has its own stage, counted in files, with Cancel beside it.
    assert ui.wait(lambda: ui.qml('desktop.operation.text') == 'Writing files')
    assert ui.qml('desktop.operation.unit') == 'files' and ui.qml('desktop.operation.total') == 2
    cancel = ui.item('operationCancel')
    assert cancel.isVisible()
    shot(ui, 'writing')
    from PySide6.QtGui import QGuiApplication, QKeyEvent
    cancel.forceActiveFocus(Qt.TabFocusReason)
    for kind in (QEvent.KeyPress, QEvent.KeyRelease):
        QGuiApplication.sendEvent(ui.window, QKeyEvent(kind, Qt.Key_Space, Qt.NoModifier, ' '))
    assert ui.wait(lambda: ui.qml('desktop.operation.state') in ('cancelling', 'idle', 'finished'))
    ui.hold.set()
    stopped = asked(ui, seen)
    shot(ui, 'result-stopped')
    assert stopped['title'] == 'Export stopped'
    assert fields(stopped)['summary']['value'].splitlines() == ['Copied: 1', 'Converted: 0', 'Skipped: 0', 'Not started: 1']
    folder = Path(fields(stopped)['folder']['value'])
    assert folder.name == 'music' and sorted(p.name for p in folder.iterdir()) == ['a.wav', 'dj-digger-report.json']
    # Resume asks first, names the exact folder and what is already there, then finishes into it.
    seen = len(ui.questions)
    press(ui, 'choice-resume')
    again = asked(ui, seen)
    assert again['title'] == 'Resume export' and again['body'] == str(folder)
    assert fields(again)['progress']['value'] == 'Already exported: 1 of 2'
    seen = len(ui.questions)
    ui.press_ok()
    done = asked(ui, seen)
    assert done['title'] == 'Export finished'
    assert fields(done)['summary']['value'].splitlines() == ['Copied: 1', 'Converted to FLAC: 1', 'Skipped: 0']
    assert sorted(p.name for p in folder.iterdir()) == ['a.wav', 'b.flac', 'dj-digger-report.json']
    assert ui.qml('dialog.cancelText') == 'Close' and not ui.item('choice-resume')
    # Resume names its own export: once finished, it resumes nothing else.
    seen = len(ui.notices)
    ui.bridge.backend.submit('resume', {'id': ui.bridge.backend.last_export})
    assert ui.wait(lambda: ('This export is finished or no longer known, so it cannot be resumed', 'info') in ui.notices[seen:])
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible'))
    assert ui.opened == []


def test_replace_needs_its_own_tick_and_keeps_the_safety_notices(library):
    ui = library
    before = [p.read_bytes() for p in ui.files]
    ui.bridge.backend.submit('folder', {'path': str(ui.music)})
    assert ui.wait(lambda: len(ui.bridge.table.visible) == 3 and ui.qml('folderView'))
    ui.qml('table.forceActiveFocus()')
    ui.key(Qt.Key_A, Qt.ControlModifier)
    assert ui.qml('exportAudioAction.text') == 'Export 3 tracks…'
    form = export_view(ui)
    assert fields(form)['mode']['dangerHint'] == 'Overwrites the files in place. This cannot be undone.'
    press(ui, 'segment-mode-replace')
    assert not shown(ui, 'folder') and ui.qml('dialog.dangerous')
    seen = len(ui.questions)
    ui.press_ok()
    review = asked(ui, seen)
    shot(ui, 'review-replace')
    found = fields(review)
    assert review['body'] == 'Replacing originals permanently removes them after verification.'
    assert ui.qml('dialog.okText') == 'Replace' and not ui.qml('dialog.dangerous')
    assert found['summary']['value'].splitlines() == ['Replace with FLAC: 1', 'Skip: 1', 'Problems: 1']
    assert found['folder']['label'] == 'Files are replaced in' and found['folder']['value'] == str(ui.music)
    assert found['safeguards']['value'].splitlines() == [
        'Each new file is verified before its original is removed.',
        'Files that already play on every chosen deck stay as they are.',
        'Playing files, symbolic links and hard links are never replaced.',
        'An interrupted replacement is checked at the next start; no file is removed without proof.']
    # The safeguards and the tick stay in view under the folded details.
    assert shown(ui, 'safeguards') and shown(ui, 'confirm') and not shown(ui, 'operations')
    assert fields(review)['operations']['value'].splitlines()[0] == f'Keep as is: {ui.files[0]}'
    # Replace without the tick comes back with the reason and the focus on the tick.
    seen = len(ui.questions)
    ui.press_ok()
    retry = asked(ui, seen)
    assert retry['error'] == 'Tick the box to replace the originals' and ui.focus() == 'field-confirm'
    ui.key(Qt.Key_Space)
    assert ui.qml('dialog.values.confirm') is True and ui.qml('dialog.dangerous')
    assert ui.qml('dialog.standardButton(Dialog.Ok).danger')
    shot(ui, 'review-replace-ticked')
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: ('Cancelled', 'info') in ui.notices)
    assert [p.read_bytes() for p in ui.files] == before and not list(ui.music.glob('.dj-digger-*'))


def test_long_translations_fit_a_small_window(library, monkeypatch):
    from PySide6.QtCore import QTranslator

    from dj_digger import export
    from dj_digger.decks import DECK_GROUPS
    from dj_digger.gui.backend import REPLACE_SAFEGUARDS
    from dj_digger.gui.bridge import LANGUAGES
    ui = library
    # Every deck on an NTFS stick: the longest drive warning, naming all of them.
    decks = [name for group in DECK_GROUPS for name in group]
    assert ui.bridge.backend.services.accounts.save_preferences({'export_decks': decks})
    monkeypatch.setattr(export, 'destination_drive', lambda folder: (ui.out.parent, 'ntfs'))
    for code in LANGUAGES:
        translator = QTranslator()
        assert translator.load(f'dj_digger/gui/translations/{code}.qm')
        for text in ('Show details', 'Open folder', 'Export finished with problems', 'Copy unchanged: {0}',
                     'Convert to {2}: {0} → {1}', 'Multichannel audio requires an explicit downmix decision', *REPLACE_SAFEGUARDS):
            assert translator.translate('Bridge', text) not in ('', text), (code, text)
    minimum(ui)
    show_playlist(ui)
    for code in ('de', 'ru'):
        ui.bridge.language(code)
        ui.settle()
        export_view(ui)
        seen = destination(ui, str(ui.out / code))
        review = asked(ui, seen)
        assert review['title'] != 'Review export'
        warning = fields(review)['notes']['value']
        assert not warning.startswith('The destination') and decks[-1] in warning and 'FAT32' in warning
        press(ui, 'section-details')
        shot(ui, f'review-{code}')
        assert ui.qml('dialog.x >= 0 && dialog.y >= 0 && dialog.x + dialog.width <= root.width && dialog.y + dialog.height <= root.height')
        assert ui.qml('dialog.footer.x + dialog.footer.implicitWidth <= dialog.width')
        seen = len(ui.questions)
        ui.press_ok()
        result = asked(ui, seen)
        shot(ui, f'result-{code}')
        assert result['title'] not in ('Export finished with problems', 'Export finished')
        assert ui.qml('dialog.x + dialog.width <= root.width && dialog.y + dialog.height <= root.height')
        assert ui.qml('dialog.footer.x + dialog.footer.implicitWidth <= dialog.width')
        assert ui.item('choice-open').isVisible()
        ui.key(Qt.Key_Escape)
        assert ui.wait(lambda: not ui.qml('dialog.visible'))
        # Replace: its safeguards and the acknowledgement wrap inside the dialog.
        export_view(ui)
        press(ui, 'segment-mode-replace')
        seen = len(ui.questions)
        ui.press_ok()
        asked(ui, seen)
        focus_on(ui, 'bool-confirm')
        shot(ui, f'review-replace-{code}')
        # Tab brought the tick into view and it wraps inside the panel.
        box, panel = ui.item('bool-confirm'), ui.qml('dialogScroll')
        assert preferences.shown(box, panel)
        assert not box.property('contentItem').property('truncated')
        assert ui.qml('dialog.x + dialog.width <= root.width && dialog.y + dialog.height <= root.height')
        assert ui.qml('dialog.footer.x + dialog.footer.implicitWidth <= dialog.width')
        ui.key(Qt.Key_Escape)
        assert ui.wait(lambda: not ui.qml('dialog.visible'))
    ui.bridge.language('en')
