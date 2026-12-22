"""Bounded ordinary AF_UNIX fixtures; no browser, provider, or mutation."""

import json
import os
import socket
import struct
import sys
import threading
from concurrent.futures import Future
from multiprocessing import connection as mpc
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

import pytest

from dj_digger import auth
from dj_digger.automation_errors import AutomationError
from dj_digger.services.runtime import ApplicationServices
from dj_digger.webext import link

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux AF_UNIX writer')
KEY = b'fixture-key' * 3
HELLO = dict(event='hello', protocol=1, instance='fixture', browser='Fixture', permissions=True, testGuard=True)
BOUND = 5.0  # seconds a slow machine may take; nothing here waits for it to pass


@pytest.fixture
def listener():
    with TemporaryDirectory(prefix='a1-') as path, link.Listener(path + '/s', KEY) as server:
        yield server


def send(peer, **frame):
    peer.send_bytes(json.dumps(frame).encode())


def recv(peer):
    assert peer.poll(BOUND), 'no frame available'
    return json.loads(peer.recv_bytes())


def opened(listener, peer):
    send(peer, **HELLO)
    conn = listener.connection(BOUND)
    assert conn.bounded_transport
    return conn


def state(listener, conn, **fields):
    with listener._cond:
        assert listener._cond.wait_for(lambda: all(conn.hello.get(k) == v for k, v in fields.items()), BOUND)


def background(fn, *args, **kwargs):
    reply = Future()

    def run():
        try:
            reply.set_result(fn(*args, **kwargs))
        except Exception as exc:
            reply.set_exception(exc)

    threading.Thread(target=run, daemon=True).start()
    return reply


def disposed(conn):
    for thread in (conn._reader, conn._writer):
        thread.join(BOUND)
        assert not thread.is_alive()
    assert conn.closed and conn._raw.closed and conn._linux_socket.fileno() == -1
    assert not conn._outbox and not conn._pending and not conn._sessions


def read_to_eof(peer):
    # Inspect any incomplete prefix separately. A bounded read from the test
    # peer's duplicate can't change the application's descriptor flags.
    wire = bytearray()
    with socket.fromfd(peer.fileno(), socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(BOUND)
        try:
            while chunk := sock.recv(65536):
                wire.extend(chunk)
        finally:
            sock.setblocking(True)
    return bytes(wire)


@pytest.mark.parametrize('finish', ['drain', 'close', 'timeout'])
def test_backpressure_does_not_hold_reader_or_require_peer_to_read(listener, monkeypatch, finish):
    if finish == 'timeout':
        monkeypatch.setattr(link, 'SEND_TIMEOUT', 0.6)
    with mpc.Client(listener.address, authkey=KEY) as peer:
        conn = opened(listener, peer)
        conn._linux_socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        blocked = threading.Event()
        original = conn._send_nowait

        def observe(data):
            try:
                return original(data)
            except BlockingIOError:
                blocked.set()  # actual kernel backpressure, no blocked monkeypatch
                raise

        monkeypatch.setattr(conn, '_send_nowait', observe)
        session = conn.session()
        followup = Future()

        def on_reply(frame):
            assert reply.result(0) == frame['result']  # existing settle-before-callback contract
            followup.set_result(session.submit('from.callback'))

        rid, reply = session.submit('answer.me', on_reply=on_reply)
        outstanding_id, outstanding = session.submit('unanswered')
        assert [recv(peer)['id'], recv(peer)['id']] == [rid, outstanding_id]
        # Exactly the existing limit, including the JSON envelope but not its wire header.
        expected: dict[str, Any] = dict(id=rid + 2, cmd='bulk.fixture', args=dict(text=''))
        overhead = len(json.dumps(expected, separators=(',', ':')).encode())
        expected['args']['text'] = 'm' * (link.MAX_TO_BROWSER - overhead)
        with pytest.raises(AutomationError, match='too large'):
            conn._send_frame({**expected, 'args': {'text': expected['args']['text'] + 'm'}})
        bulk = background(session.submit, expected['cmd'], expected['args'])
        assert blocked.wait(BOUND)
        assert os.get_blocking(conn._raw.fileno()) and conn._linux_socket.getblocking()

        # No peer reads from here until both reply and state have processed.
        player = dict(cmd='player.state', args=dict(title='fixture'))
        with listener._cond:
            listener._player = player
        listener.on_desktop_request = lambda request, respond: respond('opened')
        request = '12345678-1234-1234-1234-123456789abc'
        send(peer, **HELLO)
        send(peer, event='activate.request', request=request)
        send(peer, event='permissions', granted=False)
        send(peer, id=rid, ok=True, result='reader progressed')
        state(listener, conn, permissions=False)
        assert reply.result(BOUND) == 'reader progressed'
        follow_id, follow_future = followup.result(BOUND)
        assert not bulk.done() and not follow_future.done()

        if finish != 'drain':
            if finish == 'close':
                background(listener.close).result(BOUND)
            for future in (bulk, outstanding, follow_future):
                with pytest.raises(AutomationError, match=link.RESTARTED):
                    future.result(BOUND)
            with pytest.raises(AutomationError, match=link.RESTARTED):
                session.next_event(BOUND)
            disposed(conn)  # peer still connected and has not read
            prefix = read_to_eof(peer)
            assert 4 < len(prefix) < link.MAX_TO_BROWSER + 4
            assert prefix == struct.pack('!i', link.MAX_TO_BROWSER) + json.dumps(
                expected, separators=(',', ':')).encode()[:len(prefix) - 4]
            return

        assert recv(peer) == expected
        assert recv(peer) == player
        assert recv(peer) == dict(event='activate.result', request=request, code='opened')
        assert recv(peer) == dict(id=follow_id, cmd='from.callback', args={})
        bulk_id, bulk_reply = bulk.result(BOUND)
        assert bulk_id == expected['id']
        for request_id in (bulk_id, follow_id, outstanding_id):
            send(peer, id=request_id, ok=True, result=request_id)
        assert [f.result(BOUND) for f in (bulk_reply, follow_future, outstanding)] == [bulk_id, follow_id, outstanding_id]
        assert not peer.poll(0)


@pytest.mark.parametrize('change', ['none', 'cancel', 'permissions', 'capability', 'instance', 'session'])
def test_guarded_first_byte_rechecks_after_wait(listener, monkeypatch, change):
    with mpc.Client(listener.address, authkey=KEY) as peer:
        conn = opened(listener, peer)
        session = conn.session()
        entered, paused, release, cancel = (threading.Event() for _ in range(4))
        emit, writer = conn._emit, conn._send_nowait
        attempts = 0

        def no_space_once(data):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                entered.set()
                raise BlockingIOError()
            return writer(data)

        def after_wait(job, data):
            if entered.is_set() and not release.is_set():
                paused.set()
                assert release.wait(BOUND)
            return emit(job, data)

        monkeypatch.setattr(conn, '_send_nowait', no_space_once)
        monkeypatch.setattr(conn, '_emit', after_wait)
        outgoing = background(session.submit, 'guarded.fixture', required_hello={
            'protocol': 1, 'instance': 'fixture', 'permissions': True, 'testGuard': True}, cancel_before_send=cancel)
        try:
            assert entered.wait(BOUND) and paused.wait(BOUND)
            if change == 'cancel':
                cancel.set()
            elif change == 'permissions':
                for granted in (False, True):
                    send(peer, event='permissions', granted=granted)
                    state(listener, conn, permissions=granted)
            elif change in ('capability', 'instance'):
                key, value = ('testGuard', False) if change == 'capability' else ('instance', 'replacement')
                send(peer, **{**HELLO, key: value})
                state(listener, conn, **{key: value})
                send(peer, **HELLO)
                state(listener, conn, **{key: HELLO[key]})
            elif change == 'session':
                session.close()
            assert not peer.poll(0) and attempts == 1
        finally:
            release.set()

        if change == 'none':
            rid, reply = outgoing.result(BOUND)
            assert recv(peer) == dict(id=rid, cmd='guarded.fixture', args={})
            send(peer, id=rid, ok=True, result='confirmed')
            assert reply.result(BOUND) == 'confirmed'
            assert not peer.poll(0)
            return

        error = {'cancel': link.DispatchCancelled, 'permissions': link.ExtensionMissing,
                 'capability': link.ExtensionMissing}.get(change, AutomationError)
        with pytest.raises(error):
            outgoing.result(BOUND)
        assert not conn._pending and not peer.poll(0) and attempts == 1
        ordinary_id, ordinary_reply = conn.submit('ordinary.after.refusal')
        assert recv(peer) == dict(id=ordinary_id, cmd='ordinary.after.refusal', args={})
        send(peer, id=ordinary_id, ok=True, result=ordinary_id)
        assert ordinary_reply.result(BOUND) == ordinary_id and not peer.poll(0)


def test_partial_guarded_frame_never_gets_a_tail_or_cancel(listener, monkeypatch):
    with mpc.Client(listener.address, authkey=KEY) as peer:
        conn = opened(listener, peer)
        session = conn.session()
        blocked = threading.Event()
        partial = []
        original = conn._send_nowait

        def partial_once(data):
            if not partial:
                count = original(data[:7])
                partial.append(bytes(data[:count]))
                return count
            blocked.set()
            raise BlockingIOError()

        monkeypatch.setattr(conn, '_send_nowait', partial_once)
        job = background(session.submit, 'guarded.fixture', required_hello={'permissions': True})
        assert blocked.wait(BOUND)
        send(peer, event='permissions', granted=False)
        state(listener, conn, permissions=False)
        with pytest.raises(AutomationError, match=link.RESTARTED) as failure:
            job.result(BOUND)
        assert type(failure.value) is AutomationError  # not a certified zero-byte refusal
        disposed(conn)
        payload = b'{"id":1,"cmd":"guarded.fixture","args":{}}'
        assert read_to_eof(peer) == partial[0] == struct.pack('!i', len(payload)) + payload[:3]


def test_outbox_overload_is_terminal_without_peer_progress(listener, monkeypatch):
    monkeypatch.setattr(link, 'OUTBOX_LIMIT', 2)
    with mpc.Client(listener.address, authkey=KEY) as peer:
        conn = opened(listener, peer)
        waiting = threading.Event()

        def full(_):
            waiting.set()
            raise BlockingIOError()

        monkeypatch.setattr(conn, '_send_nowait', full)
        active = background(conn.submit, 'ordinary')
        assert waiting.wait(BOUND)
        for i in range(3):
            conn._send_quietly(dict(cmd='player.state', args=dict(position=i)))
        with pytest.raises(AutomationError, match=link.RESTARTED):
            active.result(BOUND)
        disposed(conn)
        assert read_to_eof(peer) == b''


def test_listener_shutdown_also_wakes_authentication_reader(listener):
    with mpc.Client(listener.address) as peer:
        assert peer.poll(BOUND)  # the real server challenge, still awaiting an answer
        with listener._cond:
            conn, = listener._conns
        assert listener.connections() == []
        background(listener.close).result(BOUND)
        disposed(conn)


def test_close_and_reader_progress_even_while_credentials_are_busy(listener):
    with mpc.Client(listener.address, authkey=KEY) as peer:
        conn = opened(listener, peer)
        services = ApplicationServices()
        client = services._client = SimpleNamespace(credential_dispatch_identity=lambda: ('fixture',))
        guard = services.pin_soundcloud_dispatch(client)
        busy = threading.Event()

        def observe():
            busy.set()
            return guard()

        with auth.credential_guard():
            request = background(conn.submit, 'guarded.fixture', dispatch_guard=observe)
            assert busy.wait(BOUND)
            send(peer, event='permissions', granted=False)
            state(listener, conn, permissions=False)
            background(conn.close).result(BOUND)
            with pytest.raises(AutomationError, match=link.RESTARTED):
                request.result(BOUND)
            disposed(conn)
        assert read_to_eof(peer) == b''


def test_writer_handle_keeps_reader_blocking_with_a_process_default_timeout(listener):
    # Guard only the fresh wrapper setup, before any application threads use it.
    first, peer = socket.socketpair()
    with peer, mpc.Connection(first.detach()) as raw:
        previous = socket.getdefaulttimeout()
        try:
            socket.setdefaulttimeout(0.1)
            conn = link.Connection(listener, raw, KEY, family='AF_UNIX')
        finally:
            socket.setdefaulttimeout(previous)
        writer = conn._linux_socket
        assert writer is not None
        with writer:
            assert writer.gettimeout() is None
            assert os.get_blocking(raw.fileno()) and os.get_blocking(writer.fileno())
            assert not os.get_inheritable(writer.fileno())


def test_non_linux_keeps_legacy_transport_and_refuses_new_guard(listener, monkeypatch):
    # Select the legacy branch on the local family; this isn't native AF_PIPE QA.
    monkeypatch.setattr(link, 'sys', SimpleNamespace(platform='darwin'))
    with mpc.Client(listener.address, authkey=KEY) as peer:
        send(peer, **HELLO)
        conn = listener.connection(BOUND)
        assert not conn.bounded_transport and conn._writer is None
        with pytest.raises(link.ExtensionMissing, match='bounded browser transport'):
            conn.submit('guarded.fixture', hello_epoch=1)
        rid, reply = conn.submit('ordinary')
        assert recv(peer) == dict(id=rid, cmd='ordinary', args={})
        send(peer, id=rid, ok=True, result='legacy')
        assert reply.result(BOUND) == 'legacy'
