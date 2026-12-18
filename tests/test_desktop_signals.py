import signal
from threading import Lock
from unittest.mock import Mock

import pytest

from dj_digger.gui import _install_close_signals


@pytest.mark.parametrize('signum', [signal.SIGINT, signal.SIGTERM])
def test_close_waits_for_interrupted_folder_submission(monkeypatch, signum):
    handlers = {}
    monkeypatch.setattr(signal, 'signal', handlers.__setitem__)
    timer = Mock()
    submission_lock = Lock()
    calls = []

    def close():
        # ThreadPoolExecutor.shutdown would wait forever on this lock.
        assert not submission_lock.locked()
        calls.append('close')

    _install_close_signals(timer, close)
    tick, = timer.timeout.connect.call_args.args
    timer.start.assert_called_once_with(200)
    tick()
    with submission_lock:
        handlers[signum](signum, None)
        handlers[signum](signum, None)
    assert not calls
    tick()
    tick()
    assert calls == ['close']
