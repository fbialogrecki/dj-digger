"""Exercise the state-directory lock and open segments in independent processes."""

import os
import subprocess
import sys
import time
from contextlib import contextmanager

import pytest

CHILD = r"""
import logging
import sys
from datetime import date
from pathlib import Path

from dj_digger import logging_setup as setup
from dj_digger.instance import InstanceLock

root, tag, segment, total, explicit = sys.argv[1:]
root = Path(root)
setup.log_dir = lambda: root / 'logs'
day = date(2026, 1, 1)
setup._today = lambda: day
setup.SEGMENT_BYTES = int(segment)
setup.MAX_TOTAL = int(total)
lock = InstanceLock(root / tag / 'instance.lock')
setup.configure_logging('INFO', explicit or None)
logger = logging.getLogger('dj_digger')
print('ready')
try:
    for command in sys.stdin:
        action, _, value = command.strip().partition(' ')
        if action == 'day':
            day = date.fromisoformat(value)
        elif action == 'burst':
            for index in range(int(value)):
                logger.info('burst-%s-%d;', tag, index)
        elif action == 'emit':
            logger.info('%s', value)
        elif action == 'snapshot':
            path, status, _ = setup.diagnostics_snapshot()
            print(path.name if path else '', status, sep='|')
            continue
        elif action == 'dropped':
            print(setup._current_handler().dropped)
            continue
        elif action == 'hold':
            with setup._current_handler().locked_directory():
                print('held')
                sys.stdin.readline()
        print('ok')
finally:
    setup.close_logging()
    lock.close()
"""


def send(child, command):
    child.stdin.write(command + '\n')
    child.stdin.flush()


def receive(child):
    return child.stdout.readline().strip()


def exchange(child, command):
    send(child, command)
    return receive(child)


@contextmanager
def session(tmp_path, tag, *, segment=400, total=25_000, explicit=''):
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               LOCALAPPDATA=str(tmp_path / 'local'), APPDATA=str(tmp_path / 'roaming'))
    for domain in ('DATA', 'CONFIG', 'CACHE', 'STATE', 'RUNTIME'):
        env[f'XDG_{domain}_HOME'] = str(tmp_path / domain.lower())
    env['XDG_RUNTIME_DIR'] = str(tmp_path)
    with subprocess.Popen([sys.executable, '-u', '-c', CHILD, str(tmp_path), tag, str(segment), str(total), str(explicit)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=env, text=True, encoding='utf-8') as child:
        try:
            assert receive(child) == 'ready'
            yield child
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)


def log_bytes(tmp_path):
    return sum(path.stat().st_size for path in (tmp_path / 'logs' / 'daily').glob('*.log'))


def test_sessions_share_size_rotation_and_midnight(tmp_path):
    with session(tmp_path, 'a') as first, session(tmp_path, 'b') as second:
        send(first, 'burst 40')
        send(second, 'burst 40')
        assert receive(first) == receive(second) == 'ok'
        logs = tmp_path / 'logs' / 'daily'
        segments = {path: path.read_bytes() for path in logs.glob('*.log')}
        assert len(segments) > 2 and all(len(data) <= 400 for data in segments.values())
        contents = b''.join(segments.values())
        # A record that waits over the lock's 0.25 s is dropped and counted, never lost silently.
        status = {}
        for tag, child in (('a', first), ('b', second)):
            counts = [contents.count(f'burst-{tag}-{index};'.encode()) for index in range(40)]
            dropped = int(exchange(child, 'dropped'))
            assert set(counts) <= {0, 1} and counts.count(0) == dropped
            status[child] = f'File logging status: lock (dropped={dropped})' if dropped else ''

        for child, marker in ((first, 'first-new-day'), (second, 'second-new-day')):
            assert exchange(child, 'day 2026-01-02') == 'ok'
            assert exchange(child, 'snapshot') == 'dj-digger-2026-01-02.log|' + status[child]
            assert exchange(child, 'emit ' + marker) == 'ok'
        assert all(path.read_bytes() == data for path, data in segments.items())
        fresh = list(logs.glob('dj-digger-2026-01-02*.log'))
        assert len(fresh) == 1
        content = fresh[0].read_text(encoding='utf-8')
        assert content.count('first-new-day') == content.count('second-new-day') == 1


def test_sessions_prune_with_shared_budget_and_protect_held_segments(tmp_path):
    with session(tmp_path, 'a', segment=500, total=1500) as first, session(tmp_path, 'b', segment=500, total=1500) as second:
        assert exchange(first, 'emit still active') == 'ok'
        old = tmp_path / 'logs' / 'daily' / 'dj-digger-2026-01-01.log'
        assert exchange(second, 'day 2026-01-21') == 'ok'
        assert exchange(second, 'burst 40') == 'ok'
        assert old.exists() and log_bytes(tmp_path) <= 1500
        assert exchange(first, 'emit old writer remains visible') == 'ok'
        assert 'old writer remains visible' in old.read_text(encoding='utf-8')
        first.kill()
        first.wait(timeout=5)
        assert exchange(second, 'burst 40') == 'ok'
        assert not old.exists() and log_bytes(tmp_path) <= 1500
        assert any('burst-b-39;' in p.read_text(encoding='utf-8') for p in old.parent.glob('*.log'))


def test_session_recovers_after_directory_lock_holder_dies(tmp_path):
    with session(tmp_path, 'a') as holder, session(tmp_path, 'b') as writer:
        assert exchange(holder, 'hold') == 'held'
        started = time.monotonic()
        assert exchange(writer, 'emit dropped marker') == 'ok'
        assert time.monotonic() - started < 2
        assert exchange(writer, 'snapshot') == 'dj-digger-2026-01-01.log|File logging status: lock (dropped=1)'
        holder.kill()
        holder.wait(timeout=5)
        assert exchange(writer, 'emit recovered marker') == 'ok'
        content = (tmp_path / 'logs' / 'daily' / 'dj-digger-2026-01-01.log').read_text(encoding='utf-8')
        assert 'dropped marker' not in content and content.count('recovered marker') == 1


@pytest.mark.parametrize(('day', 'inside'), [('2025-12-01', False), ('2025-12-01', True), ('2026-01-01', True)])
def test_default_retention_never_claims_an_explicit_dated_log(tmp_path, day, inside):
    directory = tmp_path / 'logs'
    if inside:
        directory /= 'daily'
    directory.mkdir(parents=True)
    explicit = directory / f'dj-digger-{day}.log'
    backup = explicit.with_name(explicit.name + '.1')
    backup.write_text('explicit backup', encoding='utf-8')
    neighbor = directory / 'dj-digger-2025-12-02.log'
    neighbor.write_text('untouched neighbor', encoding='utf-8')
    with session(tmp_path, 'explicit', explicit=explicit) as writer:
        assert exchange(writer, 'emit explicit before') == 'ok'
        before = explicit.read_bytes()
        with session(tmp_path, 'default') as daily:
            default_name = 'dj-digger-2026-01-01.1.log' if day == '2026-01-01' else 'dj-digger-2026-01-01.log'
            assert exchange(daily, 'snapshot') == default_name + '|'
            assert exchange(daily, 'emit default only') == 'ok'
            assert explicit.read_bytes() == before
            assert exchange(writer, 'emit explicit after') == 'ok'
            assert exchange(writer, 'snapshot') == f'{explicit.name}|'
            writer.stdin.close()
            writer.wait(timeout=5)
            assert writer.returncode == 0
            after = explicit.read_bytes()
            assert b'explicit after' in after and b'default only' not in after
            assert exchange(daily, 'day 2026-02-01') == 'ok'
            assert exchange(daily, 'emit prune expired') == 'ok'
            assert explicit.read_bytes() == after
            assert backup.read_text(encoding='utf-8') == 'explicit backup' and neighbor.read_text(encoding='utf-8') == 'untouched neighbor'


def test_explicit_open_leaves_an_active_owned_segment_with_its_writer(tmp_path):
    path = tmp_path / 'logs' / 'daily' / 'dj-digger-2026-01-01.log'
    with session(tmp_path, 'default') as daily:
        before = path.read_bytes()
        with session(tmp_path, 'explicit', explicit=path) as explicit:
            assert exchange(explicit, 'snapshot') == '|File logging unavailable'
            assert exchange(explicit, 'emit must not enter default log') == 'ok'
        assert path.read_bytes() == before and not path.with_name(path.name + '.1').exists()
        assert exchange(daily, 'emit original continues') == 'ok'
        assert b'original continues' in path.read_bytes()


def test_explicit_open_under_daily_lock_contention_does_not_create_a_target(tmp_path):
    path = tmp_path / 'logs' / 'daily' / 'dj-digger-2026-01-01.1.log'
    with session(tmp_path, 'default') as daily:
        assert exchange(daily, 'hold') == 'held'
        with session(tmp_path, 'explicit', explicit=path) as explicit:
            assert exchange(explicit, 'snapshot') == '|File logging unavailable'
            assert not path.exists()
        send(daily, 'release')
        assert receive(daily) == 'ok'
        with session(tmp_path, 'retry', explicit=path) as explicit:
            assert exchange(explicit, 'snapshot') == path.name + '|'
            assert path.is_file()
