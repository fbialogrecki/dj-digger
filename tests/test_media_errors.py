"""Media failures reach people and files as catalog sentences, never as decoder output (§13.1).

Fake FFmpeg tools write a benign artificial private-path marker to stderr. The marker must not
reach the exception, its chain, the log, the analyzer's report or the translated message.
"""
import asyncio
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from dj_digger import media
from dj_digger.diagnostics import log_safe_text
from dj_digger.media import MediaError

pytestmark = pytest.mark.skipif(os.name == 'nt', reason='the fake decoders are POSIX scripts')

MARKER = '/home/marker-user/Music/private-marker-7f3a.flac'
FAILED = 'Decoder failed'
MISSING = 'This action needs FFmpeg. Install FFmpeg and try again.'
WAVEFORM = 'The waveform is unavailable. {0}'
LANGUAGES = ('de', 'es', 'fr', 'it', 'pl', 'ru')


def fake_tool(folder: Path, name: str, body: str = 'sys.exit(1)') -> Path:
    """An executable that writes the marker to stderr, then runs ``body``."""
    folder.mkdir(exist_ok=True)
    script = folder / name
    script.write_text(f'#!{sys.executable}\nimport os, sys, time\nsys.stderr.write({MARKER!r} * 40)\n'
                      f'sys.stderr.flush()\n{body}\n')
    script.chmod(0o700)
    return script


def chain(exc):
    """The exception and every cause and context Python would print with it."""
    while exc is not None:
        yield exc
        exc = exc.__cause__ or exc.__context__


def assert_clean(exc, *texts):
    assert MARKER not in ''.join(f'{type(e).__name__}{e!r}{e}' for e in chain(exc))
    for text in texts:
        assert MARKER not in text and 'private-marker' not in text


def decoder_error(tmp_path, monkeypatch, body='sys.exit(1)'):
    """A real MediaError from pcm_blocks with a failing fake ffmpeg."""
    ffmpeg = fake_tool(tmp_path / 'bin', 'ffmpeg', body)
    monkeypatch.setattr(media, 'binary', lambda name: str(ffmpeg))
    source = tmp_path / 'track.wav'
    source.write_bytes(b'')
    with pytest.raises(MediaError) as caught:
        list(media.pcm_blocks(source))
    return caught.value


def test_decoder_stderr_goes_directly_to_devnull(tmp_path, monkeypatch):
    tool = fake_tool(tmp_path / 'bin', 'ffmpeg', "sys.stdout.buffer.write(b'audio')")
    monkeypatch.setattr(media, 'binary', lambda name: str(tool))
    with patch.object(subprocess, 'Popen', wraps=subprocess.Popen) as spawn:
        assert media.run([str(tool)], output_limit=5) == b'audio'
        assert b''.join(media.pcm_blocks(tmp_path / 'track.wav')) == b'audio'
    assert [call.kwargs['stderr'] for call in spawn.call_args_list] == [subprocess.DEVNULL] * 2


def test_decoder_rejects_stdout_over_the_limit(tmp_path):
    tool = fake_tool(tmp_path / 'bin', 'ffprobe', "sys.stdout.buffer.write(b'audio!')")
    with pytest.raises(MediaError) as caught:
        media.run([str(tool)], output_limit=5)
    assert str(caught.value) in (FAILED, 'Decoder output limit or timeout exceeded')
    assert_clean(caught.value)


def test_a_failed_child_process_reports_a_catalog_sentence_without_its_stderr(tmp_path, caplog):
    tool = fake_tool(tmp_path / 'bin', 'ffprobe')
    with caplog.at_level(logging.DEBUG), pytest.raises(MediaError) as caught:
        media.run([str(tool)], timeout=30)
    assert str(caught.value) == FAILED
    assert_clean(caught.value, caplog.text)


def test_a_failed_decoder_reports_a_catalog_sentence_without_its_stderr(tmp_path, monkeypatch, caplog):
    with caplog.at_level(logging.DEBUG):
        exc = decoder_error(tmp_path, monkeypatch)
    assert str(exc) == FAILED
    assert_clean(exc, caplog.text)


def test_a_decoder_that_closes_its_output_but_keeps_running_names_no_path(tmp_path, monkeypatch):
    # Its stdout ends while it keeps running, and the bounded wait gives up without quoting the command line.
    exc = decoder_error(tmp_path, monkeypatch, 'os.close(1)\ntime.sleep(30)')
    assert str(exc) == 'Decoder stalled'
    assert_clean(exc)
    assert str(tmp_path) not in ''.join(map(str, chain(exc)))


def test_missing_ffmpeg_is_one_catalog_sentence_for_either_tool(monkeypatch):
    monkeypatch.setattr('dj_digger.bundled.tool', lambda name: None)
    monkeypatch.setattr(media.shutil, 'which', lambda name: None)
    for name in ('ffmpeg', 'ffprobe'):
        with pytest.raises(MediaError) as caught:
            media.binary(name)
        assert str(caught.value) == MISSING


def test_the_analysis_worker_keeps_its_safe_message_and_logs_no_stderr(tmp_path, monkeypatch, caplog):
    """The spawned analyzer probes with a fake ffprobe. Its JSON carries the key, and its traceback is logged."""
    pytest.importorskip('librosa')
    from dj_digger.analysis import analyze_spawned
    fake_tool(tmp_path / 'bin', 'ffprobe')
    monkeypatch.setenv('PATH', f"{tmp_path / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}")
    source = tmp_path / 'track.wav'
    source.write_bytes(b'RIFF')
    with caplog.at_level(logging.DEBUG), pytest.raises(MediaError) as caught:
        analyze_spawned(source)
    assert str(caught.value) == FAILED
    assert 'Analyzer process failed' in caplog.text  # the worker's own traceback is still recorded
    assert_clean(caught.value, caplog.text)


def test_the_analysis_worker_still_sends_its_own_classification(tmp_path):
    """A reason the worker recognises itself arrives unchanged in its JSON result."""
    pytest.importorskip('librosa')
    from dj_digger.analysis import analyze_spawned
    source = tmp_path / 'track.ogg'
    source.write_bytes(b'OggS')
    with pytest.raises(MediaError) as caught:
        analyze_spawned(source)
    assert str(caught.value) == 'Unsupported local audio container'


def test_the_analysis_report_stores_the_catalog_sentence(tmp_path, monkeypatch):
    from dj_digger import analysis_report
    exc = decoder_error(tmp_path, monkeypatch)
    monkeypatch.setattr(analysis_report, 'report_path', lambda: tmp_path / 'report.jsonl')
    with analysis_report.AnalysisReport() as report:
        report.record(tmp_path / 'track.wav', error=exc)
    text = (tmp_path / 'report.jsonl').read_text(encoding='utf-8')
    assert f'"reason": "{FAILED}"' in text
    assert_clean(exc, text)


# Delivery in the window's language. Each needs the compiled catalogs and Qt.

def translator(code):
    pytest.importorskip('PySide6')
    from PySide6.QtCore import QTranslator
    catalog = QTranslator()
    assert catalog.load(f'dj_digger/gui/translations/{code}.qm')
    return lambda text: catalog.translate('Bridge', text) or text


@pytest.mark.parametrize('code', LANGUAGES)
def test_every_new_media_sentence_is_translated(code):
    tr = translator(code)
    for text in (FAILED, MISSING, WAVEFORM, 'Decoder stalled', 'Decoder output limit or timeout exceeded'):
        assert tr(text) != text and ';' not in tr(text), (code, text)
    assert '{0}' in tr(WAVEFORM)


@pytest.fixture(scope='module')
def app():
    pytest.importorskip('PySide6')
    from PySide6.QtGui import QGuiApplication
    return QGuiApplication.instance() or QGuiApplication([])


def polish_bridge():
    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass

        def submit(self, *args):
            pass

    bridge = Bridge(SimpleNamespace(retranslate=lambda: None), backend_factory=PassiveBackend)
    notices = []
    bridge.notice.connect(lambda text, level: notices.append((text, level)))
    bridge.language('pl')
    return bridge, notices


def test_a_decoder_failure_reaches_the_banner_in_polish(app, tmp_path, monkeypatch):
    exc = decoder_error(tmp_path, monkeypatch)
    bridge, notices = polish_bridge()
    try:
        # What Backend.dispatch and the player event send for an exception.
        bridge.receive('error', {'text': log_safe_text(exc)})
        bridge.receive('error', {'text': str(MediaError(MISSING))})
    finally:
        bridge.language('')
    tr = translator('pl')
    assert notices == [(tr(FAILED), 'error'), (tr(MISSING), 'error')]
    assert_clean(exc, *(text for text, _ in notices))


def test_a_decoder_failure_in_an_export_result_is_shown_in_polish(app, tmp_path, monkeypatch):
    from dj_digger.gui.backend import issues_field, line_text
    exc = decoder_error(tmp_path, monkeypatch)
    field = issues_field([{'source': str(tmp_path / 'track.wav'), 'error': str(exc)}])
    tr = translator('pl')
    shown = [line_text(line, tr) for line in field['lines']]
    assert shown == [tr('{0}: {1}').format('track.wav', tr(FAILED))]
    assert_clean(exc, *shown)


def test_a_waveform_failure_is_one_translated_sentence(app, tmp_path, monkeypatch):
    """Backend.load_waveform sends a template with the failure as a catalog word."""
    from dj_digger.gui.backend import Backend, line_text
    exc = decoder_error(tmp_path, monkeypatch)
    monkeypatch.setattr('dj_digger.services.playback.track_waveform', lambda *args: (_ for _ in ()).throw(exc))
    sent = []

    async def io(function, *args):
        return function(*args)

    loaded = SimpleNamespace(track=SimpleNamespace(key='1'))
    backend = SimpleNamespace(waveform_lock=asyncio.Lock(), player_lock=asyncio.Lock(), io=io,
                              services=SimpleNamespace(state=SimpleNamespace(db=None), player=SimpleNamespace(loaded=loaded)),
                              send=lambda kind, values, **_: sent.append((kind, values)))
    asyncio.run(Backend.load_waveform(backend, loaded, None, threading.Event()))
    error = [values for kind, values in sent if kind == 'error']
    assert error == [{'text': WAVEFORM, 'args': [[FAILED]]}]
    tr = translator('pl')
    shown = line_text([error[0]['text'], *error[0]['args']], tr)
    assert shown == tr(WAVEFORM).format(tr(FAILED))
    bridge, notices = polish_bridge()
    try:
        bridge.receive('error', error[0])
    finally:
        bridge.language('')
    assert notices == [(shown, 'error')]
    assert_clean(exc, shown)
