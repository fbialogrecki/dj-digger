import json
import logging
import os
from io import StringIO

import pytest

from dj_digger.analysis_report import AnalysisReport, report_path
from dj_digger.diagnostics import RedactingFormatter, log_safe_text
from dj_digger.logging_setup import DiagnosticHandler, configure_logging, current_log_path
from dj_digger.models import Cancelled
from dj_digger.paths import log_dir


def test_diagnostics_remove_signed_urls_and_authorization_values():
    message = 'GET https://user:pass@cdn.example/file.wav?signature=private Authorization: OAuth abc123 cookie=session-value'
    safe = log_safe_text(message)
    # Authentication headers consume the rest of their line, including cookies.
    assert safe == 'GET https://cdn.example/file.wav Authorization=<redacted>'
    record = logging.LogRecord('test', logging.ERROR, __file__, 1, '%s', (message,), None)
    assert RedactingFormatter('%(message)s').format(record) == safe


def test_rotation_is_bounded_private_and_rebinds_native_fault_output(tmp_path, monkeypatch):
    bound = []
    neighbor = tmp_path / 'dj-digger-2020-01-01.log'
    neighbor.write_text('keep me')
    monkeypatch.setattr('dj_digger.logging_setup.faulthandler.enable', bound.append)
    monkeypatch.setattr('dj_digger.logging_setup.faulthandler.disable', lambda: None)
    path = configure_logging('INFO', str(tmp_path / 'app.log'))
    logger = logging.getLogger('dj_digger')
    handler = next(h for h in logger.handlers if isinstance(h, DiagnosticHandler))
    handler.maxBytes = 300
    for index in range(40):
        logger.info('Event %s: %s', index, 'x' * 70)
    files = list(tmp_path.glob('app.log*'))
    assert len(files) == 5
    assert all(p.stat().st_size <= 300 for p in files)
    assert bound[-1] is handler.stream
    assert len(bound) > 1
    if os.name != 'nt':
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in files)
    assert 'Event 39' in path.read_text(encoding='utf-8')
    assert neighbor.read_text() == 'keep me'
    assert not (tmp_path / '.dj-digger-log.lock').exists()


def test_logs_redact_headers_structured_secrets_and_tracebacks(tmp_path):
    path = configure_logging('DEBUG', str(tmp_path / 'private.log'))
    logger = logging.getLogger('dj_digger')
    logger.info("payload=%s", {'access_token': 'secret-token', 'password': 'secret phrase'})
    try:
        raise ValueError('Cookie: first=secret-cookie; second=another-secret')
    except ValueError:
        logger.exception('Analysis failed')
    content = path.read_text(encoding='utf-8')
    for secret in ('secret-token', 'secret phrase', 'secret-cookie', 'another-secret'):
        assert secret not in content
    assert 'Traceback' in content and 'ValueError' in content
    assert '<redacted>' in content


def test_logging_setup_failure_does_not_prevent_startup(tmp_path, capsys):
    parent = tmp_path / 'not-a-directory'
    parent.write_text('keep me')
    assert configure_logging('INFO', str(parent / 'app.log')) is None
    assert current_log_path() is None
    logger = logging.getLogger('dj_digger')
    assert not logger.propagate
    assert sum(isinstance(h, logging.NullHandler) for h in logger.handlers) == 1
    logger.error('public-marker-first-open-failed')
    assert capsys.readouterr().err == 'WARNING: File logging unavailable: open\n'
    assert parent.read_text() == 'keep me'


def test_logging_reconfiguration_closes_old_handler_without_duplicates(tmp_path):
    path = tmp_path / 'app.log'
    configure_logging('DEBUG', str(path))
    root = logging.getLogger()
    old = next(h for h in root.handlers if isinstance(h, DiagnosticHandler))
    configure_logging('INFO', str(path))
    logging.getLogger('dj_digger').info('unique-event')
    assert old.stream is None
    assert path.read_text(encoding='utf-8').count('unique-event') == 1


def read_report():
    entries = [json.loads(line) for line in report_path().read_text(encoding="utf-8").splitlines()]
    return [item for item in entries if item["type"] == "track"], entries[-1]


def test_report_distinguishes_results_without_losing_errors():
    with AnalysisReport() as report:
        for index in range(101):
            report.record(f'{index}.wav', {'key': 'Am', 'bpm': 128})
        report.record('ambiguous.wav', {'key': '', 'bpm': 120, 'key_reason': 'ambiguous_key'})
        report.record('broken.wav', error=ValueError('password=private-value'))
    rows, summary = read_report()
    assert len(rows) == 103
    assert (summary['keys'], summary['no_key'], summary['errors']) == (101, 1, 1)
    assert 'similar scores' in rows[-2]['reason']
    assert rows[-1]['status'] == 'errors'
    assert 'private-value' not in report_path().read_text(encoding='utf-8')
    if os.name != 'nt':
        assert report_path().stat().st_mode & 0o777 == 0o600


def test_cancelled_report_keeps_completed_rows_and_next_run_replaces_it():
    with pytest.raises(Cancelled):
        with AnalysisReport() as report:
            report.record('done.wav', {'key': 'C', 'bpm': 120})
            raise Cancelled()
    rows, summary = read_report()
    assert summary['status'] == 'cancelled' and rows[0]['file'] == 'done.wav'
    with AnalysisReport() as report:
        report.record('new.wav', {'key': '', 'key_reason': 'no_tonal_evidence'})
    rows, summary = read_report()
    assert len(rows) == 1 and rows[0]['file'] == 'new.wav'
    assert summary['status'] == 'complete'
    assert not list(report_path().parent.glob('.analysis-*'))


@pytest.mark.parametrize('platform,suffix', [
    ('linux', 'state/dj-digger'), ('win32', 'appdata/dj-digger/Logs'), ('darwin', 'Library/Logs/dj-digger'),
])
def test_log_directories_follow_the_platform(tmp_path, monkeypatch, platform, suffix):
    from pathlib import Path
    monkeypatch.setattr('dj_digger.paths.sys.platform', platform)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'appdata'))
    assert log_dir() == tmp_path / suffix


def test_failed_report_publication_keeps_previous_report(monkeypatch):
    with AnalysisReport() as report:
        report.record('previous.wav', {'key': 'Am'})
    before = report_path().read_bytes()
    def denied(*args):
        raise OSError('disk unavailable')
    monkeypatch.setattr('dj_digger.analysis_report.os.replace', denied)
    with pytest.raises(OSError):
        with AnalysisReport() as report:
            report.record('new.wav', {'key': 'C'})
    assert not report.published
    assert report_path().read_bytes() == before
    assert not list(report_path().parent.glob('.analysis-*'))


@pytest.fixture
def clock(monkeypatch):
    from datetime import date

    day = [date(2026, 1, 20)]
    monkeypatch.setattr('dj_digger.logging_setup._today', lambda: day[0])
    return day


def test_default_log_rotates_at_midnight_and_ignores_clock_reversal(clock, monkeypatch):
    from datetime import timedelta

    bound = []
    monkeypatch.setattr('dj_digger.logging_setup.faulthandler.enable', bound.append)
    monkeypatch.setattr('dj_digger.logging_setup.faulthandler.disable', lambda: None)
    logger = logging.getLogger('dj_digger')
    first = configure_logging('INFO')
    logger.info('before midnight')
    before = first.read_bytes()
    clock[0] += timedelta(days=1)
    logger.info('after midnight')
    second = current_log_path()
    assert (first.name, second.name) == ('dj-digger-2026-01-20.log', 'dj-digger-2026-01-21.log')
    assert first.read_bytes() == before and b'after midnight' in second.read_bytes()
    assert len(bound) == 2 and bound[0].closed and not bound[1].closed
    clock[0] -= timedelta(days=2)
    logger.info('clock reversed')
    assert current_log_path() == second and b'clock reversed' in second.read_bytes()
    if os.name != 'nt':
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in (first, second))


def test_retention_preserves_foreign_entries_and_skips_symlink_collision(clock, tmp_path):
    from datetime import timedelta

    from dj_digger.logging_setup import close_logging

    clock[0] -= timedelta(days=14)
    old = configure_logging('INFO')
    directory = old.parent
    close_logging()
    clock[0] += timedelta(days=14)
    names = ('dj-digger.log', 'dj-digger.log.1', 'last-analysis.jsonl',
             'dj-digger-2026-01-01.log.bak', 'dj-digger-2026-02-30.log',
             'dj-digger-2025-12-01.log', 'dj-digger-2026-01-07.log')
    for name in names:
        (directory / name).write_text('keep me')
    foreign_directory = directory / 'dj-digger-2026-01-01.log'
    foreign_directory.mkdir()
    target = tmp_path / 'foreign.txt'
    target.write_text('keep me')
    if os.name != 'nt':
        (directory / 'dj-digger-2026-01-02.log').symlink_to(target)
        (directory / 'dj-digger-2026-01-21.log').symlink_to(target)
    configure_logging('INFO')
    assert not old.exists()
    assert not list(directory.glob('.retention-*'))
    assert all((directory / name).read_text() == 'keep me' for name in names)
    assert foreign_directory.is_dir()
    clock[0] += timedelta(days=1)
    logging.getLogger('dj_digger').info('next day')
    assert target.read_text() == 'keep me'
    if os.name != 'nt':
        assert (directory / 'dj-digger-2026-01-02.log').is_symlink()
        assert (directory / 'dj-digger-2026-01-21.log').is_symlink()
        assert current_log_path().name == 'dj-digger-2026-01-21.1.log'


def test_default_limits_count_utf8_bytes_and_preserve_active_segment(clock, monkeypatch):
    from dj_digger import logging_setup as setup

    monkeypatch.setattr(setup, 'SEGMENT_BYTES', 240)
    monkeypatch.setattr(setup, 'MAX_TOTAL', 480)
    path = configure_logging('INFO')
    handler = setup._current_handler()
    handler.setFormatter(RedactingFormatter('%(message)s'))
    logger = logging.getLogger('dj_digger')
    used = path.stat().st_size
    logger.info('ż' * ((239 - used) // 2) + 'x' * ((239 - used) % 2))
    assert path.stat().st_size == 240
    logger.info('next')
    second = current_log_path()
    assert second != path
    # Each segment stores its own inode in the header; the digit count can change.
    remaining = 239 - second.stat().st_size
    logger.info('ż' * (remaining // 2) + 'a' * (remaining % 2))
    assert current_log_path() == second and second.stat().st_size == 240
    logger.info('third')
    assert not path.exists()
    assert sum(p.stat().st_size for p in path.parent.glob('*.log')) <= 480

    monkeypatch.setattr(setup, 'MAX_TOTAL', 240)
    logger.info('ż' * 118)  # The current segment is still held open and cannot be pruned.
    _, status, tail = setup.diagnostics_snapshot()
    assert status == 'File logging status: budget (dropped=1)'
    assert tail == 'third\n'


def test_default_io_failures_are_private_and_recover(clock, monkeypatch, capsys):
    from datetime import timedelta

    from dj_digger import logging_setup as setup

    bound = []
    monkeypatch.setattr(setup.faulthandler, 'enable', bound.append)
    monkeypatch.setattr(setup.faulthandler, 'disable', lambda: None)
    first = configure_logging('DEBUG')
    handler = setup._current_handler()
    logger = logging.getLogger('dj_digger')
    secret = 'token=SENTINEL /home/a/private'
    def fail(*args, **kwargs):
        raise OSError(secret)

    with monkeypatch.context() as m:
        m.setattr(handler.stream, 'write', fail)
        logger.info('lost marker')
    assert setup.diagnostics_snapshot()[1] == 'File logging status: write (dropped=1)'
    logger.info('write recovered')
    clock[0] += timedelta(days=1)
    with monkeypatch.context() as m:
        m.setattr(setup, '_open_log', fail)
        logger.info('old file fallback')
        assert setup.diagnostics_snapshot()[1] == 'File logging status: open (dropped=1)'
        assert current_log_path() == first and len(bound) == 1
    logger.info('opening recovered')
    assert current_log_path() != first and len(bound) == 2 and bound[0].closed
    assert 'write recovered' in first.read_text()
    assert 'old file fallback' in first.read_text()
    assert 'opening recovered' in current_log_path().read_text()
    assert 'lost marker' not in first.read_text() and capsys.readouterr().err == ''


def test_debug_redacts_relative_queries_bytes_and_header_pairs(tmp_path, capsys):
    path = configure_logging('DEBUG', str(tmp_path / 'app.log'))
    logger = logging.getLogger('urllib3.connectionpool')
    logger.debug('"GET /tracks?signature=SIG1&client_id=CID1 HTTP/1.1"')
    logger.debug("/c?sig=SIG2 and /file?name with run=abcd1234 op=11223344 play=1")
    logger.debug("%r", {'Authorization': b'OAuth TOK2', 'Cookie': b'sid=COOK3'})
    logger.debug("%r", [('Set-Cookie', "sid=COOK4'quoted"), (b'Authorization', b'Bearer TOK3')])
    try:
        raise ValueError('Cookie: a=COOK5; dj.person@example.com')
    except ValueError:
        logger.exception('Address: dj.person@example.com')
    contents = path.read_text()
    for sentinel in ('SIG1', 'CID1', 'SIG2', 'TOK2', 'TOK3', 'COOK3', 'COOK4', 'COOK5', 'dj.person@example.com'):
        assert sentinel not in contents
    assert '/tracks HTTP' in contents and '/file?name' in contents
    assert 'run=abcd1234 op=11223344 play=1' in contents
    blocked = tmp_path / 'token=PRIVATENAME'
    blocked.write_text('keep me')
    assert configure_logging('DEBUG', str(blocked / 'file.log')) is None
    assert capsys.readouterr().err == 'WARNING: File logging unavailable: open\n'
    assert not (tmp_path / '.dj-digger-log.lock').exists()


def test_debug_suppresses_cookiejar_records_at_the_source(tmp_path, monkeypatch, caplog, capsys):
    import http.cookiejar
    from urllib.request import Request

    from requests.cookies import create_cookie

    logger = logging.getLogger('http.cookiejar')
    monkeypatch.setattr(logger, 'disabled', False)
    monkeypatch.setattr(http.cookiejar, 'debug', True)
    path = configure_logging('DEBUG', str(tmp_path / 'http.log'))
    marker = 'SYNTHETIC_COOKIE_FOR_REQUEST'
    jar = http.cookiejar.CookieJar()
    jar.set_cookie(create_cookie('sid', marker, domain='example.invalid'))
    request = Request('https://example.invalid/tracks')
    jar.add_cookie_header(request)
    assert request.get_header('Cookie') == f'sid={marker}'

    logging.getLogger('urllib3.connectionpool').debug('other dependency remains visible')
    log = path.read_text()
    assert 'other dependency remains visible' in log
    assert 'http.cookiejar' not in log and not any(r.name == 'http.cookiejar' for r in caplog.records)
    assert marker not in log + capsys.readouterr().err


def test_explicit_paths_inside_daily_conflict_only_with_owned_objects(clock, tmp_path, capsys):
    from dj_digger.logging_setup import close_logging

    managed = tmp_path / 'logs' / 'daily'
    ordinary = managed / 'custom.log'
    assert configure_logging('INFO', str(ordinary)) == ordinary
    close_logging()
    before = ordinary.read_bytes()
    path = configure_logging('INFO')
    close_logging()
    assert ordinary.read_bytes() == before
    owned = path.read_bytes()
    assert configure_logging('INFO', str(path)) is None
    assert path.read_bytes() == owned
    assert not path.with_name(path.name + '.1').exists()
    lock = managed / '.dj-digger-log.lock'
    assert configure_logging('INFO', str(lock)) is None
    assert lock.read_bytes() == b''
    if os.name != 'nt':
        alias = tmp_path / 'alias'
        alias.symlink_to(managed, target_is_directory=True)
        assert configure_logging('INFO', str(alias / path.name)) is None
        assert configure_logging('INFO', str(alias / 'manual.log')) == alias / 'manual.log'
    assert 'File logging unavailable: open' in capsys.readouterr().err


def test_default_ignores_a_preexisting_dated_file_even_over_budget(clock, tmp_path, monkeypatch):
    from dj_digger import logging_setup as setup

    managed = tmp_path / 'logs' / 'daily'
    managed.mkdir(parents=True)
    prior = managed / 'dj-digger-2026-01-20.log'
    contents = b'preexisting file\n' * 100
    prior.write_bytes(contents)
    monkeypatch.setattr(setup, 'SEGMENT_BYTES', 256)
    monkeypatch.setattr(setup, 'MAX_TOTAL', 256)
    path = configure_logging('INFO')
    assert path == managed / 'dj-digger-2026-01-20.1.log'
    assert not setup.diagnostics_snapshot()[1]
    assert prior.read_bytes() == contents


def test_copied_default_log_with_changed_identity_is_foreign(clock):
    from datetime import timedelta
    from shutil import copyfile

    from dj_digger.logging_setup import close_logging

    path = configure_logging('INFO')
    close_logging()
    saved = path.with_suffix('.saved')
    path.rename(saved)
    copyfile(saved, path)
    contents = path.read_bytes()
    again = configure_logging('INFO')
    assert again != path and path.read_bytes() == contents
    close_logging()
    clock[0] += timedelta(days=14)
    configure_logging('INFO')
    assert path.read_bytes() == contents and not again.exists()


def test_default_creation_is_exclusive_when_a_file_appears_after_scanning(clock, monkeypatch):
    from dj_digger import logging_setup as setup

    open_log = setup._open_log
    def arrive(path, **kwargs):
        if kwargs.get('create') and path.name == 'dj-digger-2026-01-20.log':
            path.write_text('arrived concurrently')
        return open_log(path, **kwargs)

    monkeypatch.setattr(setup, '_open_log', arrive)
    path = configure_logging('INFO')
    assert path.name == 'dj-digger-2026-01-20.1.log'
    assert path.with_name('dj-digger-2026-01-20.log').read_text() == 'arrived concurrently'


@pytest.mark.parametrize('case', ['owned', 'different-identity', 'missing-provenance', 'symlink', 'occupied'])
def test_staged_prune_unlinks_only_the_verified_object(monkeypatch, case):
    import errno
    import stat
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock

    from dj_digger import logging_setup as setup

    path = Path('logs/daily/dj-digger-2026-01-01.log')
    opened = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_dev=1, st_ino=2, st_nlink=1)
    moved = SimpleNamespace(**vars(opened))
    if case in ('different-identity', 'occupied'):
        moved.st_ino = 3
    elif case == 'symlink':
        moved.st_mode = stat.S_IFLNK
    fs = SimpleNamespace(
        O_RDONLY=1, O_DIRECTORY=2, O_NOFOLLOW=4, path=os.path,
        open=Mock(side_effect=[10, 11]), mkdir=Mock(), rename=Mock(),
        stat=Mock(return_value=moved), fstat=Mock(return_value=opened),
        unlink=Mock(), rmdir=Mock(), close=Mock(),
    )
    restore = Mock()
    if case == 'occupied':
        fs.rmdir.side_effect = OSError(errno.ENOTEMPTY, 'staged entry kept')
    provenance = Mock(return_value=case != 'missing-provenance')
    monkeypatch.setattr(setup, 'os', fs)
    monkeypatch.setattr(setup, '_restore_staged', restore)
    monkeypatch.setattr(setup, '_owns_segment', provenance)

    assert setup._prune_staged_segment(path, 20) is (case == 'owned')
    stage = fs.mkdir.call_args.args[0]
    assert stage.startswith('.retention-')
    fs.mkdir.assert_called_once_with(stage, mode=0o700, dir_fd=10)
    fs.rename.assert_called_once_with(path.name, path.name, src_dir_fd=10, dst_dir_fd=11)
    fs.stat.assert_called_once_with(path.name, dir_fd=11, follow_symlinks=False)
    if case == 'owned':
        fs.unlink.assert_called_once_with(path.name, dir_fd=11)
        restore.assert_not_called()
    else:
        fs.unlink.assert_not_called()
        restore.assert_called_once_with(path.name, 11, 10)
    fs.rmdir.assert_called_once_with(stage, dir_fd=10)


@pytest.mark.parametrize(('platform', 'function', 'flag'), [
    ('linux', 'renameat2', 1),
    ('darwin', 'renameatx_np', 4),
])
def test_staged_restore_uses_atomic_no_replace(monkeypatch, platform, function, flag):
    import ctypes
    from types import SimpleNamespace
    from unittest.mock import Mock

    from dj_digger import logging_setup as setup

    rename = Mock(return_value=-1)
    monkeypatch.setattr(setup, 'sys', SimpleNamespace(platform=platform))
    monkeypatch.setattr(ctypes, 'CDLL', lambda *_: SimpleNamespace(**{function: rename}))
    setup._restore_staged('segment.log', 11, 10)
    rename.assert_called_once_with(11, b'segment.log', 10, b'segment.log', flag)


@pytest.mark.parametrize('case', ['owned', 'foreign', 'reparse', 'busy'])
def test_windows_prune_disposes_only_a_verified_exclusive_handle(monkeypatch, case):
    import ctypes
    import stat
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock

    from dj_digger import logging_setup as setup

    path = Path('logs/daily/dj-digger-2026-01-01.log')
    active = case == 'busy'
    handle = ctypes.c_void_p(-1).value if active else 41
    kernel = SimpleNamespace(CreateFileW=Mock(return_value=handle), SetFileInformationByHandle=Mock(return_value=1))
    crt = SimpleNamespace(open_osfhandle=Mock(return_value=20))
    info = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_nlink=1,
                           st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT if case == 'reparse' else 0)
    fs = SimpleNamespace(O_RDONLY=0, O_BINARY=0x8000, fstat=Mock(return_value=info), close=Mock())
    monkeypatch.setattr(ctypes, 'WinDLL', lambda *args, **kwargs: kernel, raising=False)
    monkeypatch.setitem(sys.modules, 'msvcrt', crt)
    monkeypatch.setattr(setup, 'os', fs)
    monkeypatch.setattr(setup, '_owns_segment', Mock(return_value=case == 'owned'))

    assert setup._prune_windows_segment(path) is (case == 'owned')
    assert kernel.CreateFileW.call_args.args[2] == 0
    if active:
        crt.open_osfhandle.assert_not_called()
    else:
        crt.open_osfhandle.assert_called_once_with(41, fs.O_BINARY)
        fs.close.assert_called_once_with(20)
    if case == 'owned':
        handle, info_class, payload, size = kernel.SetFileInformationByHandle.call_args.args
        assert (handle, info_class, size) == (41, 4, 1)
        assert ctypes.string_at(payload, size) == b'\x01'
    else:
        kernel.SetFileInformationByHandle.assert_not_called()


@pytest.mark.parametrize('lookup', ['default', 'expanduser', 'resolve', 'invalid'])
def test_setup_path_lookups_fail_soft(tmp_path, monkeypatch, capsys, lookup):
    from pathlib import Path

    from dj_digger import logging_setup as setup

    def fail(*args, **kwargs):
        raise OSError('SYNTHETIC_PRIVATE_PATH_ERROR')

    if lookup == 'default':
        monkeypatch.setattr(setup, 'log_dir', fail)
        path = None
    elif lookup == 'invalid':
        path = str(tmp_path / 'invalid\0.log')
    else:
        monkeypatch.setattr(Path, lookup, fail)
        path = str(tmp_path / 'logs' / 'daily' / 'dj-digger-2026-01-20.log')
    assert configure_logging('INFO', path) is None
    assert current_log_path() is None
    assert capsys.readouterr().err == 'WARNING: File logging unavailable: open\n'


def test_threads_cross_midnight_without_duplicating_records(clock):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from threading import Barrier

    directory = configure_logging('INFO').parent
    logger = logging.getLogger('dj_digger')
    barrier = Barrier(8, action=lambda: clock.__setitem__(0, clock[0] + timedelta(days=1)))
    def write(worker):
        for index in range(50):
            if index == 25:
                barrier.wait(timeout=5)
            logger.info('thread-marker-%s-%s;', worker, index)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(8)))
    files = sorted(directory.glob('*.log'))
    assert len(files) == 2
    for day, path in enumerate(files):
        content = path.read_text()
        assert content.count('thread-marker-') == 200
        for worker in range(8):
            for index in range(day * 25, (day + 1) * 25):
                assert content.count(f'thread-marker-{worker}-{index};') == 1


def saved_level_services(tmp_path):
    from contextlib import nullcontext

    from dj_digger.config import AppConfig
    from dj_digger.services.accounts import AccountService
    config = AppConfig(tmp_path / 'settings.json')
    return config, AccountService(config, lambda: '', nullcontext)


def run_ids(text):
    return {line.split(' run=', 1)[1][:8] for line in text.splitlines() if ' run=' in line}


@pytest.mark.parametrize(('saved', 'level'), [(None, 'INFO'), ('WARNING', 'WARNING'), ('TRACE', 'INFO'), (10, 'INFO')])
def test_desktop_reads_the_saved_level_after_the_lock_without_creating_config(monkeypatch, saved, level):
    import dj_digger.gui as gui
    from dj_digger import config

    path = config.default_config_path()
    if saved is None:
        path.unlink()
    else:
        path.write_text(json.dumps({'log_level': saved}))
    events = []

    class Lock:
        def __init__(self, _path):
            events.append('lock')

        def close(self):
            events.append('unlock')

    class Stop(Exception):
        pass

    def configure(name):
        events.append((name, path.exists()))
        raise Stop

    monkeypatch.setattr('dj_digger.instance.InstanceLock', Lock)
    monkeypatch.setattr('dj_digger.logging_setup.configure_logging', configure)
    with pytest.raises(Stop):
        gui.main()
    assert events == ['lock', (level, saved is not None), 'unlock']
    assert config.AppConfig().first_run is (saved is None)


def test_a_saved_warning_level_hides_app_info_even_from_explicitly_leveled_children(tmp_path):
    from dj_digger import config

    config.default_config_path().write_text(json.dumps({'log_level': 'WARNING'}))
    path = configure_logging(config.saved_log_level(), str(tmp_path / 'desktop.log'))
    child = logging.getLogger('dj_digger.leveled_child')
    child.setLevel(logging.DEBUG)
    try:
        child.debug('child-debug-hidden')
        child.info('child-info-hidden')
        child.warning('child-warning-shown')
        logging.getLogger('dj_digger.gui').info('app-info-hidden')
        logging.getLogger('urllib3.connectionpool').warning('dependency-warning-hidden')
    finally:
        child.setLevel(logging.NOTSET)
    content = path.read_text()
    assert 'child-warning-shown' in content
    assert 'hidden' not in content


def test_debug_to_info_keeps_the_run_and_drops_dependency_records(tmp_path):
    root = logging.getLogger()
    before = root.level
    config, accounts = saved_level_services(tmp_path)
    path = configure_logging('DEBUG', str(tmp_path / 'desktop.log'))
    handler = next(h for h in root.handlers if isinstance(h, DiagnosticHandler))
    dependency = logging.getLogger('urllib3.connectionpool')
    dependency.debug('dependency-debug-before Cookie: sid=SECRET_BEFORE')
    assert accounts.save_preferences({'log_level': 'INFO'}) is True
    dependency.warning('dependency-warning-after')
    logging.getLogger('dj_digger.gui').info('app-info-after')
    logging.getLogger('dj_digger.gui').debug('app-debug-after')
    content = path.read_text()
    assert 'dependency-debug-before' in content and 'SECRET_BEFORE' not in content
    assert 'dependency-warning-after' not in content and 'app-debug-after' not in content
    assert content.count('app-info-after') == 1
    assert len(run_ids(content)) == 1 and current_log_path() == path
    assert next(h for h in root.handlers if isinstance(h, DiagnosticHandler)) is handler
    assert root.level == before
    assert json.loads(config.path.read_text())['log_level'] == config.log_level == 'INFO'


def test_info_to_debug_redacts_dependencies_and_exit_restores_the_root_threshold(tmp_path):
    from dj_digger.logging_setup import close_logging

    root = logging.getLogger()
    before = root.level
    _, accounts = saved_level_services(tmp_path)
    path = configure_logging('INFO', str(tmp_path / 'desktop.log'))
    assert accounts.save_preferences({'log_level': 'DEBUG'})
    assert root.level == logging.DEBUG
    logging.getLogger('urllib3.connectionpool').debug('Authorization: OAuth SECRET_TOKEN')
    logging.getLogger('http.cookiejar').debug('raw-cookie SECRET_COOKIE')
    close_logging()
    content = path.read_text()
    assert 'Authorization=<redacted>' in content
    assert 'SECRET' not in content and 'http.cookiejar' not in content
    assert root.level == before


def test_a_failed_save_changes_neither_settings_nor_the_running_log(tmp_path, monkeypatch):
    config, accounts = saved_level_services(tmp_path)
    saved = config.path.read_text()
    path = configure_logging('INFO', str(tmp_path / 'desktop.log'))
    def refuse(*args, **kwargs):
        raise OSError('read-only')
    monkeypatch.setattr('dj_digger.config.write_private_json', refuse)
    assert accounts.save_preferences({'log_level': 'DEBUG', 'user_name': 'Changed'}) is False
    logging.getLogger('dj_digger.gui').debug('app-debug-hidden')
    logging.getLogger('urllib3.connectionpool').debug('dependency-debug-hidden')
    assert (config.log_level, config.user_name) == ('INFO', 'Music Listener')
    assert config.path.read_text() == saved
    assert 'hidden' not in path.read_text()


def test_concurrent_saves_leave_the_file_memory_and_log_in_agreement(tmp_path):
    import threading

    from dj_digger.config import LOG_LEVELS
    root = logging.getLogger()
    before = root.level
    config, accounts = saved_level_services(tmp_path)
    configure_logging('INFO', str(tmp_path / 'desktop.log'))
    handler = next(h for h in root.handlers if isinstance(h, DiagnosticHandler))
    start = threading.Barrier(len(LOG_LEVELS) * 4)
    def save(name):
        start.wait()
        accounts.save_preferences({'log_level': name})
    threads = [threading.Thread(target=save, args=(name,)) for name in LOG_LEVELS * 4]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    saved = json.loads(config.path.read_text())['log_level']
    assert saved == config.log_level and handler.level == getattr(logging, saved)
    assert root.level == (logging.DEBUG if saved == 'DEBUG' else before)
    if os.name != 'nt':
        assert config.path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('value', ['TRACE', 'debug', 10, None, ['DEBUG']])
def test_invalid_saved_levels_read_as_info(tmp_path, value):
    from dj_digger.config import AppConfig, saved_log_level

    path = tmp_path / 'settings.json'
    path.write_text(json.dumps({'log_level': value}))
    assert saved_log_level(path) == AppConfig(path).log_level == 'INFO'
    path.write_text('[]')
    assert saved_log_level(path) == 'INFO'


class ForeignSink(logging.Handler):
    """A handler some library or host put on the root logger."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.names = []

    def emit(self, record):
        self.names.append(record.name)


def test_app_records_never_reach_a_foreign_root_handler_at_any_level(tmp_path):
    from dj_digger.logging_setup import set_log_level

    root = logging.getLogger()
    sink = ForeignSink()
    root.addHandler(sink)
    try:
        path = configure_logging('INFO', str(tmp_path / 'desktop.log'))
        for level in ('INFO', 'DEBUG', 'WARNING', 'INFO'):
            set_log_level(level)
            logging.getLogger('dj_digger.gui').warning(f'app-{level} Cookie: sid=APP_SECRET')
            logging.getLogger('urllib3.connectionpool').warning(f'dependency-{level}')
    finally:
        root.removeHandler(sink)
    assert sink.names and not any(name.startswith('dj_digger') for name in sink.names)
    assert sink.names.count('urllib3.connectionpool') == 4
    content = path.read_text()
    assert all(content.count(f'app-{level} ') == (2 if level == 'INFO' else 1) for level in ('INFO', 'DEBUG', 'WARNING'))
    assert 'APP_SECRET' not in content
    assert 'dependency-DEBUG' in content and 'dependency-INFO' not in content and 'dependency-WARNING' not in content


def test_reconfiguration_and_repeated_close_keep_one_route_and_one_boundary(tmp_path, capsys, monkeypatch):
    from dj_digger.logging_setup import close_logging

    root, ours = logging.getLogger(), logging.getLogger('dj_digger')
    child = logging.getLogger('dj_digger.gui')
    before = root.level
    path = tmp_path / 'desktop.log'
    foreign_output = StringIO()
    foreign = logging.StreamHandler(foreign_output)
    root.addHandler(foreign)
    try:
        assert configure_logging('DEBUG', str(path)) == path
        quiet, = [h for h in ours.handlers if isinstance(h, logging.NullHandler)]
        remove = ours.removeHandler

        def check_routes(active):
            assert not ours.propagate
            assert [h for h in ours.handlers if isinstance(h, logging.NullHandler)] == [quiet]
            routes = [[h for h in logger.handlers if isinstance(h, DiagnosticHandler)] for logger in (ours, root)]
            assert routes[0] == routes[1] and len(routes[0]) == int(active)

        def detach(handler):
            assert not ours.propagate and quiet in ours.handlers
            remove(handler)
            child.error('public-marker-detached')

        def emit_marker(phase):
            child.error('public-marker-%s', phase)
            logging.getLogger('urllib3.connectionpool').critical('dependency-marker-%s', phase)

        monkeypatch.setattr(ours, 'removeHandler', detach)
        check_routes(True)
        assert root.level == logging.DEBUG
        emit_marker('first-open')
        assert configure_logging('INFO', str(path)) == path
        check_routes(True)
        assert root.level == before
        emit_marker('reconfigured')
        close_logging()
        check_routes(False)
        emit_marker('closed')
        close_logging()
        check_routes(False)
        emit_marker('double-close')

        blocked = tmp_path / 'not-a-directory'
        blocked.touch()
        assert configure_logging('DEBUG', str(blocked / 'app.log')) is None
        check_routes(False)
        assert root.level == before and current_log_path() is None
        emit_marker('failed-open')
        assert capsys.readouterr().err == 'WARNING: File logging unavailable: open\n'

        assert configure_logging('INFO', str(path)) == path
        check_routes(True)
        emit_marker('reopened')
        close_logging()
        check_routes(False)
        assert root.level == before and capsys.readouterr().err == ''
    finally:
        root.removeHandler(foreign)

    content = path.read_text()
    assert [line.rsplit('public-marker-', 1)[1] for line in content.splitlines() if 'public-marker-' in line] == [
        'first-open', 'reconfigured', 'reopened']
    assert content.count('Starting dj-digger') == 3 and content.count('Stopping dj-digger') == 3
    assert 'dependency-marker-first-open' in content and content.count('dependency-marker-') == 1
    assert foreign_output.getvalue().splitlines() == [
        f'dependency-marker-{phase}' for phase in ('first-open', 'reconfigured', 'closed', 'double-close', 'failed-open', 'reopened')]


def test_level_changes_racing_close_and_emits_neither_deadlock_nor_leak_the_root_level(tmp_path):
    import threading

    from dj_digger.logging_setup import close_logging, set_log_level

    root = logging.getLogger()
    before = root.level
    configure_logging('INFO', str(tmp_path / 'desktop.log'))
    stop = threading.Event()
    def retune():
        while not stop.is_set():
            set_log_level('DEBUG')
            set_log_level('INFO')
    def emit():
        while not stop.is_set():
            logging.getLogger('dj_digger.gui').info('busy')
            logging.getLogger('urllib3.connectionpool').debug('busy')
    threads = [threading.Thread(target=target) for target in (retune, retune, emit, emit)]
    for thread in threads:
        thread.start()
    closer = threading.Thread(target=close_logging)
    closer.start()
    closer.join(10)
    stop.set()
    for thread in threads:
        thread.join(10)
    assert not closer.is_alive() and not any(thread.is_alive() for thread in threads)
    assert current_log_path() is None and root.level == before


def test_the_closing_volume_save_cannot_overwrite_a_settings_save_with_stale_values(tmp_path, monkeypatch):
    import threading

    from dj_digger import config as config_module
    from dj_digger.config import AppConfig
    from dj_digger.services.runtime import ApplicationServices
    from dj_digger.state import TrackState

    class Player:
        level = .3

        def close(self):
            pass

    config = AppConfig(tmp_path / 'settings.json')
    services = ApplicationServices(state=TrackState(tmp_path / 'state.sqlite'), config=config)
    services._player = Player()
    entered, release, real = threading.Event(), threading.Event(), config_module.write_private_json
    def held_first(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            release.wait(10)
        return real(*args, **kwargs)
    monkeypatch.setattr(config_module, 'write_private_json', held_first)
    settings = threading.Thread(target=services.accounts.store_preferences, args=({'log_level': 'DEBUG', 'user_name': 'Saved'},))
    settings.start()
    assert entered.wait(10)
    closing = threading.Thread(target=services.stop)
    closing.start()
    closing.join(.2)
    release.set()
    settings.join(10)
    closing.join(10)
    saved = json.loads(config.path.read_text())
    assert (saved['log_level'], saved['user_name'], saved['volume']) == ('DEBUG', 'Saved', .3)
