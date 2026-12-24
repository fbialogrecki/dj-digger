"""App side of the browser-extension channel (plan D2, section 4 point 8).

Topology: extension <-Native Messaging-> ``dj-digger-host`` <-this socket-> app.
The app owns one :class:`Listener`; each ``dj-digger-host`` relay is one
:class:`Connection`; one batch of automation is one :class:`Session` bound to
the connection it started on (a dropped connection ends the session, it never
moves to another browser).

Only byte frames plus JSON are used on the sockets. The
pickling ``send``/``recv`` would turn a leaked authkey into code execution, and
a test greps this package for them.

Callers hold ``InstanceLock`` (``dj_digger/instance.py``, taken in ``cli.main``
and the GUI), but that lock is per data directory while the socket is per
account. So ``Listener.start()`` unlinks an old socket file only when nothing
answers on it and refuses with an ``AutomationError`` when another app does.

Typical use by an adapter::

    session = listener.session()                 # newest connection with hello
    result = session.request("tab.new", {"url": url}, timeout=15)   # blocking
    rid, future = session.submit("dom.click", args)   # asyncio.wrap_future(future)
    event = session.next_event(timeout=0.1)           # sync event dispatch

Cancelling the ``Future`` (what ``asyncio.wait_for`` does to a wrapped future)
sends ``{"cmd": "cancel", "args": {"id": n}}`` for a sent request; the extension
still answers the cancelled command, see ``on_reply``.
"""

from __future__ import annotations

import getpass
import itertools
import json
import logging
import os
import queue
import re
import secrets
import select
import socket
import stat
import struct
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future, InvalidStateError
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from datetime import date
from multiprocessing import AuthenticationError
from multiprocessing import connection as mpc
from pathlib import Path
from typing import Any, Callable

from ..automation_errors import AutomationError
from ..paths import config_dir, data_dir
from ..private_json import write_private_json

LOGGER = logging.getLogger(__name__)

PROTOCOL = 1
HELLO_TIMEOUT = 3.0
DEFAULT_TIMEOUT = 15.0
MAX_TO_BROWSER = 1024 * 1024  # Native Messaging host -> browser limit
MAX_FROM_BROWSER = 64 * 1024 * 1024 + 4096  # browser -> host limit, plus slack
OUTBOX_LIMIT = 32  # queued frames per Linux connection, plus one active frame
SEND_TIMEOUT = 2.0  # Linux enqueue through final byte; response timeout is separate
SEND_PAUSE = 0.02  # recheck state even if the peer never reads again
RESTARTED = "browser extension restarted"
SITE_ACCESS = "Allow dj-digger site access in the browser's extension settings"
SOCKET_PATH_LIMIT = 100  # sun_path is 104 bytes on macOS, 108 on Linux
PIPE_PREFIX = "\\\\.\\pipe\\"
SOCKET_NAME = "webext.sock"
ANOTHER_APP = "another dj-digger is already connected to the browser extension"
PLAYER_OPS = ("prev", "toggle", "next", "cancel")
MAX_IMPORT_URL = 512  # a SoundCloud set, track or profile link from the panel, menu or page button
MAX_ARTWORK = 48 * 1024  # the panel's cover, a data: URL; a larger one is left out
MAX_LIBRARY_URLS = 50  # one "On disk" question
LIBRARY_URL = re.compile(r"https://soundcloud\.com/[A-Za-z0-9_-]{1,255}/[A-Za-z0-9_-]{1,255}")
IMPORT_REQUEST_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def _is_token(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def player_command(frame: dict) -> dict | None:
    """The extension's command with only the arguments its op takes, checked; None for anything else.

    ``prev``/``toggle``/``next`` take none, ``cancel`` an optional operationId,
    ``seek`` a ``fraction`` in [0, 1] and optional ``playbackId``, ``gates`` a
    ``choice`` of ``open``/``skip`` and ``import`` a ``url`` string of at most ``MAX_IMPORT_URL``
    characters (the desktop checks what it points at, ``backend.import_target``). The desktop
    rechecks ``pause`` against its start and ``skip-track`` against its live queue token."""

    op = frame.get("op")
    if "playbackId" in frame and op != "seek":
        return None
    if op == "cancel" and "operationId" in frame:
        return {"op": op, "operationId": frame["operationId"]} if _is_token(frame["operationId"]) else None
    if op in PLAYER_OPS:
        return {"op": op}
    if op == "pause" and type(frame.get("startedAt")) is int and 0 < frame["startedAt"] < 2**53:
        return {"op": op, "startedAt": frame["startedAt"]}
    if op == "skip-track" and _is_token(frame.get("token")):
        return {"op": op, "token": frame["token"]}
    if op == "seek" and type(frame.get("fraction")) in (int, float) and 0 <= frame["fraction"] <= 1:
        command = {"op": op, "fraction": float(frame["fraction"])}
        if "playbackId" in frame:
            if not _is_token(frame["playbackId"]):
                return None
            command["playbackId"] = frame["playbackId"]
        return command
    if op == "gates" and frame.get("choice") in ("open", "skip"):
        return {"op": op, "choice": frame["choice"]}
    if op == "import" and isinstance(frame.get("url"), str) and len(frame["url"]) <= MAX_IMPORT_URL:
        return {"op": op, "url": frame["url"]}
    return None


def desktop_request_id(frame: dict) -> str | None:
    request = frame.get("request")
    return request if isinstance(request, str) and IMPORT_REQUEST_ID.fullmatch(request) else None


def import_request(frame: dict) -> dict | None:
    request, url, clicked = desktop_request_id(frame), frame.get("url"), frame.get("date")
    if (request is None or not isinstance(url, str) or not 0 < len(url) <= MAX_IMPORT_URL
            or not isinstance(clicked, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", clicked)):
        return None
    try:
        date.fromisoformat(clicked)
    except ValueError:
        return None
    return {"request": request, "url": url, "date": clicked}


def library_request(frame: dict) -> dict | None:
    """The "On disk" badges' question: its id and 1..MAX_LIBRARY_URLS canonical SoundCloud track links."""
    request, urls = desktop_request_id(frame), frame.get("urls")
    if (request is None or not isinstance(urls, list) or not 0 < len(urls) <= MAX_LIBRARY_URLS
            or not all(isinstance(url, str) and LIBRARY_URL.fullmatch(url) for url in urls)):
        return None
    return {"request": request, "urls": urls}


class ExtensionMissing(AutomationError):
    """No extension connected, or none said hello in time (or protocol mismatch)."""


class DispatchCancelled(AutomationError):
    """Cancellation was observed at admission; no command bytes were written."""


class ExtensionError(AutomationError):
    """The extension answered ``ok: false``; ``code`` is its error code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def socket_address() -> str:
    """Where the app listens and the host connects. Pure: creates nothing."""

    if os.name == "nt":
        user = re.sub(r"[^\w.-]", "_", getpass.getuser())
        return f"{PIPE_PREFIX}dj-digger-{user}"
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    directory = Path(runtime) / "dj-digger" if runtime else data_dir() / "run"
    address = str(directory / SOCKET_NAME)
    if len(os.fsencode(address)) >= SOCKET_PATH_LIMIT:
        address = f"/tmp/dj-digger-{os.getuid()}/{SOCKET_NAME}"
    return address


def load_authkey(create: bool = False) -> bytes | None:
    """The shared secret in ``config_dir()/webext.json`` (0600).

    Only the app (``create=True``) generates it; the host merely reads it and
    keeps retrying while it is missing.
    """

    path = config_dir() / "webext.json"
    with suppress(OSError, ValueError, AttributeError):
        key = json.loads(path.read_text(encoding="utf-8")).get("authkey")
        if isinstance(key, str) and len(key) == 64:
            return bytes.fromhex(key)
    if not create:
        return None
    key = secrets.token_hex(32)
    write_private_json(path, {"authkey": key})
    return bytes.fromhex(key)


def _prepare_directory(address: str) -> None:
    """Own, private (0700) socket directory; refuse one somebody else made."""

    directory = Path(address).parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise AutomationError("Refusing a socket directory that is not owned by this user")
    os.chmod(directory, 0o700)
    try:
        if not stat.S_ISSOCK(os.lstat(address).st_mode):
            return
    except FileNotFoundError:
        return
    # Another app (a second data directory, a test fixture) may be listening: only a socket
    # that refuses connections is a crash leftover. Anything else, a busy listener included, stays.
    with socket.socket(socket.AF_UNIX) as probe:
        try:
            probe.settimeout(1.0)
            probe.connect(address)
        except (ConnectionRefusedError, FileNotFoundError):
            os.unlink(address)
            return
        except OSError:
            pass
    raise AutomationError(ANOTHER_APP)


def _settle(future: Future, *, result: Any = None, error: BaseException | None = None) -> None:
    with suppress(InvalidStateError):  # cancelled while the answer was in flight
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)


def _guarded(message: str, callback: Callable, *args: Any) -> bool:
    """Run somebody's callback; a bug in it is logged and never kills the calling thread."""

    try:
        callback(*args)
    except Exception:
        LOGGER.exception(message)
        return False
    return True


class Session:
    """One batch of automation on one connection, with its own event queue.

    ``next_event`` yields frames like ``{"event": "tab.created", ...}``.
    ``on_event``, if set, receives them instead of the queue (called on the
    connection's reader thread; use ``loop.call_soon_threadsafe``). When the
    session ends, the terminating ``AutomationError`` is delivered the same way
    and every later call raises it.
    """

    def __init__(self, connection: Connection):
        self.connection = connection
        self.error: AutomationError | None = None
        self.on_event: Callable[[Any], None] | None = None
        self._events: queue.Queue = queue.Queue()

    def _deliver(self, item: Any) -> None:
        if self.on_event is not None:
            self.on_event(item)
        else:
            self._events.put(item)

    def _end(self, error: AutomationError) -> None:
        if self.error is None:
            self.error = error
            self._deliver(error)

    def submit(self, cmd: str, args: dict | None = None,
               on_reply: Callable[[dict], None] | None = None, **guards: Any) -> tuple[int, Future]:
        if self.error is not None:
            raise self.error
        return self.connection.submit(cmd, args, on_reply, _session=self, **guards)

    def request(self, cmd: str, args: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> Any:
        if self.error is not None:
            raise self.error
        return self.connection.request(cmd, args, timeout, _session=self)

    def next_event(self, timeout: float | None = None) -> dict | None:
        """Next event, ``None`` on timeout (``0`` polls); raises once the session ended."""

        try:
            item = self._events.get_nowait() if timeout == 0 else self._events.get(timeout=timeout)
        except queue.Empty:
            return None
        if isinstance(item, Exception):
            self._events.put(item)
            raise item
        return item

    def close(self) -> None:
        self.connection._drop_session(self)

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


@dataclass
class _Outgoing:
    wire: bytes
    deadline: float
    instance_epoch: int
    sent: Future
    request: tuple[int, Future, Callable | None] | None
    session: Session | None
    hello_epoch: int | None
    required_hello: dict | None
    cancel: threading.Event | None
    dispatch_guard: Callable | None
    check_view: Callable | None


class Connection:
    """One ``dj-digger-host`` relay, i.e. one browser with the extension."""

    def __init__(self, listener: Listener, raw: mpc.Connection, authkey: bytes, *, family: str):
        self.id = next(listener._ids)
        self.hello: dict | None = None
        self.instance: str | None = None
        self.last_active = time.perf_counter()  # orders relays; monotonic ticks 15 ms on Windows
        self.closed = False
        self._listener = listener
        self._raw = raw
        self._authkey = authkey
        self._send_lock = threading.Lock()
        # Linux takes credentials -> state -> pending/session bookkeeping. The
        # legacy writer takes send -> state; it never uses the Linux outbox.
        self._state_lock = threading.Lock()
        self._lock = threading.Lock()
        self._request_ids = itertools.count(1)
        self._pending: dict[int, tuple[Future, Callable | None]] = {}
        self._sessions: list[Session] = []
        self._hello_epoch = self._instance_epoch = 0
        self._linux_socket = None
        self._reader = self._writer = None
        if sys.platform == "linux" and family == "AF_UNIX":
            # Normalize the Python socket's timeout *before* sharing the fd.
            # fromfd() would apply a process-wide default timeout to the
            # shared open file description, changing the reader's O_NONBLOCK.
            writer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                writer.setblocking(True)
                os.dup2(raw.fileno(), writer.fileno(), inheritable=False)
            except BaseException:
                writer.close()
                raise
            self._linux_socket = writer
            self._outbox: deque[_Outgoing] = deque()
            self._active_send: _Outgoing | None = None
            self._outbox_ready = threading.Condition(self._state_lock)
            self._stopped = threading.Event()

    # -- public ---------------------------------------------------------

    @property
    def compatible(self) -> bool:
        return self.hello is not None and self.hello.get("protocol") == PROTOCOL

    @property
    def bounded_transport(self) -> bool:
        return self._linux_socket is not None

    def hello_snapshot(self) -> tuple[dict | None, int]:
        with self._state_lock:
            return (None if self.closed else self.hello), self._hello_epoch

    def session(self) -> Session:
        with (self._state_lock if self.bounded_transport else nullcontext()), self._lock:
            if self.closed:
                raise AutomationError(RESTARTED)
            session = Session(self)
            self._sessions.append(session)
        return session

    def submit(self, cmd: str, args: dict | None = None,
               on_reply: Callable[[dict], None] | None = None, *,
               required_hello: dict[str, object] | None = None,
               cancel_before_send: threading.Event | None = None,
               hello_epoch: int | None = None, dispatch_guard=None, check_view=None,
               _session: Session | None = None) -> tuple[int, Future]:
        """Send a command; return ``(id, future)``.

        ``on_reply(frame)`` runs on the reader thread for the answer even when
        the future was cancelled meanwhile, so an adapter can keep a tab busy
        until the extension has really finished the cancelled command.
        Linux waits for bounded emission except on the reader, which only queues.
        Guarded Linux writes recheck admission on each nonwaiting attempt.
        """

        request_id = next(self._request_ids)
        future: Future = Future()
        frame = {"id": request_id, "cmd": cmd, "args": args or {}}
        if self.bounded_transport:
            future.add_done_callback(lambda f: f.cancelled() and self.cancel(request_id))
            self._send_frame(frame, required_hello=required_hello, cancel_before_send=cancel_before_send,
                             request=(request_id, future, on_reply), session=_session, hello_epoch=hello_epoch,
                             dispatch_guard=dispatch_guard, check_view=check_view)
            return request_id, future
        if hello_epoch is not None or dispatch_guard is not None or check_view is not None:
            raise ExtensionMissing("bounded browser transport is unavailable")
        with self._lock:
            if self.closed:
                raise AutomationError(RESTARTED)
            self._pending[request_id] = (future, on_reply)
        try:
            self._send_frame(frame, required_hello=required_hello, cancel_before_send=cancel_before_send)
        except BaseException:
            with self._lock:
                self._pending.pop(request_id, None)
            raise
        future.add_done_callback(lambda f: f.cancelled() and self.cancel(request_id))
        return request_id, future

    def request(self, cmd: str, args: dict | None = None, timeout: float = DEFAULT_TIMEOUT,
                *, _session: Session | None = None) -> Any:
        """Blocking call. On timeout the command is cancelled in the extension."""

        _, future = self.submit(cmd, args, _session=_session)
        try:
            return future.result(timeout)
        except TimeoutError:
            future.cancel()
            raise AutomationError(f"browser extension did not answer {cmd} in time") from None

    def cancel(self, request_id: int) -> None:
        with suppress(AutomationError):  # connection already gone; nothing left to cancel
            frame = {"cmd": "cancel", "args": {"id": request_id}}
            if self.bounded_transport:
                with self._state_lock, self._lock:
                    if request_id not in self._pending:
                        return  # the frame has not been sent, or the reply already arrived
                    epoch = self._instance_epoch
                self._send_frame(frame, wait=False, instance_epoch=epoch)
            else:
                self._send_frame(frame)

    def close(self) -> None:
        if self.bounded_transport:
            self._close_linux()
            return
        with suppress(OSError):
            self._raw.close()
        self._shutdown()  # do not wait for the reader: close() may not wake its recv

    # -- internals ------------------------------------------------------

    def _send_frame(self, frame: dict, *, required_hello: dict[str, object] | None = None,
                    cancel_before_send: threading.Event | None = None, wait: bool = True,
                    request=None, session=None, hello_epoch=None, dispatch_guard=None, check_view=None,
                    instance_epoch=None) -> None:
        data = json.dumps(frame, separators=(",", ":")).encode("utf-8")
        if len(data) > MAX_TO_BROWSER:
            raise AutomationError("browser extension command is too large")
        if self.bounded_transport:
            sent = self._enqueue_linux(data, required_hello, cancel_before_send, request, session,
                                       hello_epoch, dispatch_guard, check_view, instance_epoch)
            if wait and threading.current_thread() not in (self._reader, self._writer):
                sent.result()
            return
        try:
            with self._send_lock, (nullcontext() if required_hello is None else self._state_lock):
                if required_hello is not None:
                    self._check_hello(required_hello)
                if cancel_before_send is not None and cancel_before_send.is_set():
                    raise DispatchCancelled("cancelled before the command was sent")
                self._raw.send_bytes(data)
        except (OSError, ValueError) as exc:
            raise AutomationError(RESTARTED) from exc

    def _check_hello(self, required: dict, epoch: int | None = None) -> None:
        hello = self.hello or {}
        if (self.closed or not self.compatible or (epoch is not None and epoch != self._hello_epoch)
                or any(key not in hello or type(hello[key]) is not type(value) or hello[key] != value
                       for key, value in required.items())):
            raise ExtensionMissing("browser connection changed before the command was sent")

    def _enqueue_linux(self, data, required, cancel, request, session, epoch, guard, check_view, instance_epoch):
        wire = struct.pack("!i", len(data)) + data  # multiprocessing Unix byte framing (<= 1 MiB)
        if required is not None or epoch is not None:
            required = dict(required or {})
        with self._outbox_ready:
            if self.closed or (instance_epoch is not None and instance_epoch != self._instance_epoch):
                raise AutomationError(RESTARTED)
            if required is not None:
                self._check_hello(required, epoch)
                epoch = self._hello_epoch
            if len(self._outbox) < OUTBOX_LIMIT:
                job = _Outgoing(wire, time.monotonic() + SEND_TIMEOUT, self._instance_epoch, Future(), request,
                                session, epoch, required, cancel, guard, check_view)
                self._outbox.append(job)
                self._outbox_ready.notify()
                return job.sent
            closing = self._begin_close_linux()
        self._finish_close_linux(*closing)  # overload is terminal, also on the reader
        raise AutomationError(RESTARTED)

    def _write_linux(self) -> None:
        sock = self._linux_socket
        assert sock is not None
        try:
            writable = select.poll()
            writable.register(sock, select.POLLOUT)
            while True:
                with self._outbox_ready:
                    self._outbox_ready.wait_for(lambda: self.closed or self._outbox)
                    if self.closed:
                        break
                    job = self._active_send = self._outbox.popleft()
                self._write_job(job, writable)
                del job
        finally:
            self.close()
            self._stopped.wait()  # do not dispose the fd before close's shutdown
            sock.close()

    def _write_job(self, job: _Outgoing, writable) -> None:
        view = memoryview(job.wire)
        offset = 0
        failure = None
        fatal = False
        try:
            while offset < len(view):
                remaining = job.deadline - time.monotonic()
                if self.closed:
                    raise AutomationError(RESTARTED)
                if remaining <= 0:
                    fatal = True
                    raise AutomationError(RESTARTED)
                if offset == 0 and job.cancel is not None and job.cancel.is_set():
                    raise DispatchCancelled("cancelled before the command was sent")
                count = self._emit(job, view[offset:])
                if count:
                    offset += count
                elif count == 0:
                    # Check invalidation even if the socket never becomes writable.
                    writable.poll(int(min(SEND_PAUSE, remaining) * 1000) + 1)
                else:
                    self._stopped.wait(min(SEND_PAUSE, remaining))  # credentials busy
        except Exception as exc:
            failure = exc
            if fatal or offset or isinstance(exc, OSError):
                # Never put another frame (including cancel) behind a partial one.
                failure = AutomationError(RESTARTED)
                self.close()
        with self._state_lock:
            if self._active_send is job:
                self._active_send = None
        self._settle_send(job, failure)

    @staticmethod
    def _settle_send(job: _Outgoing, error: BaseException | None) -> None:
        _settle(job.sent, error=error)
        if error is not None and job.request is not None:
            _settle(job.request[1], error=error)

    def _emit(self, job: _Outgoing, data: memoryview) -> int | None:
        with (job.dispatch_guard() if job.dispatch_guard else nullcontext(True)) as ready:
            if not ready:
                return None
            with self._state_lock, self._lock:
                if self.closed or (job.session is not None and job.session not in self._sessions):
                    raise AutomationError(RESTARTED)
                if job.required_hello is not None:
                    self._check_hello(job.required_hello, job.hello_epoch)
                if job.instance_epoch != self._instance_epoch:
                    raise AutomationError(RESTARTED)
                if job.check_view is not None:
                    job.check_view()
                if ((job.cancel is not None and job.cancel.is_set())
                        or (job.request is not None and job.request[1].cancelled())):
                    raise DispatchCancelled("cancelled before the command was sent")
                if time.monotonic() >= job.deadline:
                    return None  # timeout is handled by the writer outside the locks
                try:
                    count = self._send_nowait(data)
                except BlockingIOError:
                    return 0
                if count == 0:
                    raise OSError("browser socket closed during send")
                if count == len(data):
                    self._active_send = None
                    if job.request is not None:
                        rid, future, callback = job.request
                        self._pending[rid] = (future, callback)  # eligible only after the whole frame
                return count

    def _send_nowait(self, data: memoryview) -> int:
        sock = self._linux_socket
        assert sock is not None
        return socket.socket.send(sock, data, socket.MSG_DONTWAIT | socket.MSG_NOSIGNAL)

    def _drop_session(self, session: Session) -> None:
        with self._lock:
            if session in self._sessions:
                self._sessions.remove(session)

    def _detach_sessions(self):  # _lock held
        sessions, self._sessions = self._sessions, []
        pending, self._pending = self._pending, {}
        return sessions, pending

    @staticmethod
    def _settle_sessions(sessions, pending) -> None:
        for session in sessions:
            _guarded("webext session callback failed during close", session._end, AutomationError(RESTARTED))
        for future, _ in pending.values():
            _settle(future, error=AutomationError(RESTARTED))

    def _shutdown(self) -> None:
        with self._state_lock, self._lock:
            already, self.closed = self.closed, True
            detached = self._detach_sessions()
        if not already:
            self._listener._forget(self)
        self._settle_sessions(*detached)

    def _begin_close_linux(self):  # _state_lock held; the caller owns shutdown
        with self._lock:
            self.closed = True
            detached = self._detach_sessions()
        queued, self._outbox = self._outbox, deque()
        if self._active_send is not None:
            queued.appendleft(self._active_send)
            self._active_send = None
        self._outbox_ready.notify_all()
        return queued, detached

    def _finish_close_linux(self, queued, detached) -> None:
        sock = self._linux_socket
        assert sock is not None
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        finally:
            self._stopped.set()
        self._listener._forget(self)
        for job in queued:
            self._settle_send(job, AutomationError(RESTARTED))
        self._settle_sessions(*detached)

    def _close_linux(self) -> None:
        with self._outbox_ready:
            if self.closed:
                return
            closing = self._begin_close_linux()
        self._finish_close_linux(*closing)

    def start(self) -> None:
        self._reader = threading.Thread(target=self._run, name=f"webext-conn-{self.id}", daemon=True)
        if self.bounded_transport:
            self._listener._adopt(self)  # include authenticating connections in listener shutdown
            self._writer = threading.Thread(target=self._write_linux, name=f"webext-write-{self.id}", daemon=True)
        try:
            if self._writer is not None:
                self._writer.start()
            self._reader.start()
        except RuntimeError:
            self.close()
            sock = self._linux_socket
            if sock is not None:
                self._raw.close()
                if self._writer is None or self._writer.ident is None:
                    sock.close()
            raise

    def _run(self) -> None:
        try:
            # The handshake runs here, not in Listener.accept(), so a client that
            # connects and goes silent only parks its own thread. These two are
            # what accept()/Client() call; they exchange HMAC challenges.
            try:
                mpc.deliver_challenge(self._raw, self._authkey)
                mpc.answer_challenge(self._raw, self._authkey)
            except (AuthenticationError, EOFError, OSError):
                LOGGER.debug("webext connection %s failed authentication", self.id)
                return
            if not self.bounded_transport:
                self._listener._adopt(self)
            while not self.closed:
                self._handle(self._raw.recv_bytes(MAX_FROM_BROWSER))
        except (EOFError, OSError):
            pass
        finally:
            self.close()
            if self.bounded_transport:
                self._raw.close()

    def _handle(self, data: bytes) -> None:
        if self.closed:
            return
        try:
            frame = json.loads(data)
        except ValueError:
            return
        if not isinstance(frame, dict):
            return
        self.last_active = time.perf_counter()
        event = frame.get("event")
        if "id" in frame:
            with self._lock:
                entry = self._pending.pop(frame["id"], None) if type(frame["id"]) is int else None
            if entry is not None:
                self._reply(frame, *entry)
        elif event == "hello":
            self._hello(frame)
        elif event == "permissions":
            with self._state_lock, self._listener._cond:
                if self.closed or self.hello is None:
                    return
                if isinstance(frame.get("soundcloudConsent"), bool):
                    # what tab.approveSoundCloud may do, read before each use; no session depends on it
                    self.hello = {**self.hello, "soundcloudConsent": frame["soundcloudConsent"]}
                if isinstance(frame.get("granted"), bool) and self.hello.get("permissions") is not frame["granted"]:
                    self._hello_epoch += 1
                    self.hello = {**self.hello, "permissions": frame["granted"]}
                    self._listener._cond.notify_all()
        elif event == "player.command":
            if self.compatible:
                self._listener._player_command(frame)
        elif event == "playlist.changed":
            url, callback = frame.get("url"), self._listener.on_playlist_changed
            if (self.compatible and callback is not None and isinstance(url, str)
                    and re.fullmatch(r"https://soundcloud\.com/[\w-]+/sets/[\w-]+", url, re.ASCII)):
                _guarded("webext playlist hint failed", callback, url)
        elif event == "library.request":
            request, callback, epoch = library_request(frame), self._listener.on_library_request, self._instance_epoch
            if self.compatible and request is not None and callback is not None:
                def answer(on_disk):
                    self._send_quietly({"event": "library.result", "request": request["request"], "onDisk": on_disk},
                                       instance_epoch=epoch)
                _guarded("webext library callback failed", callback, request["urls"], answer)
        elif event in ("import.request", "activate.request"):
            op = event.removesuffix(".request")
            request = import_request(frame) if op == "import" else {"request": desktop_request_id(frame)}
            callback = self._listener.on_desktop_request
            epoch = self._instance_epoch
            if self.compatible and request and request["request"] and callback is not None:
                def reply(code):
                    self._send_quietly({"event": op + ".result", "request": request["request"], "code": code},
                                       instance_epoch=epoch)
                if not _guarded("webext desktop callback failed", callback, dict(request, op=op), reply):
                    reply("unavailable")
        elif "event" in frame:
            with self._lock:
                sessions = list(self._sessions)
            # ponytail: every event goes to every session of this connection (several run at
            # once); adapters filter by tabId / windowId. Per-session routing if that gets costly.
            for session in sessions:
                session._deliver(frame)

    def _reply(self, frame: dict, future: Future, on_reply: Callable | None) -> None:
        if frame.get("ok") is True:
            _settle(future, result=frame.get("result"))
        elif frame.get("ok") is False:
            error = frame.get("error")
            error = error if isinstance(error, dict) else {}
            _settle(future, error=ExtensionError(str(error.get("code", "error")),
                                                 str(error.get("message", "browser extension error"))))
        else:
            _settle(future, error=AutomationError("invalid browser extension response"))
        if on_reply is not None:
            _guarded("webext on_reply callback failed", on_reply, frame)

    def _hello(self, frame: dict) -> None:
        instance = frame.get("instance")
        detached = None
        with self._state_lock, self._listener._cond:
            if self.closed:
                return
            if self.hello is not None and instance != self.instance:
                self._instance_epoch += 1
                with self._lock:
                    detached = self._detach_sessions()
            self._hello_epoch += 1  # a fresh hello supersedes all previous guarded pins
            self.hello, self.instance = frame, instance
            self._listener._cond.notify_all()
            player = self._listener._player if self.compatible else None
        if detached is not None:
            self._settle_sessions(*detached)
        if player is not None:
            self._send_quietly(player)

    def _send_quietly(self, frame: dict, *, instance_epoch: int | None = None) -> None:
        with suppress(AutomationError):  # the reader thread sees the dead connection
            self._send_frame(frame, wait=False, instance_epoch=instance_epoch)


class Listener:
    """Accepts relays on the private socket. ``start()`` is explicit and idempotent."""

    def __init__(self, address: str | None = None, authkey: bytes | None = None):
        self.address = address or socket_address()
        self._authkey = authkey
        self._listener: mpc.Listener | None = None
        self._thread: threading.Thread | None = None
        self._closing = False
        self._conns: list[Connection] = []
        self._cond = threading.Condition()
        self._ids = itertools.count(1)
        # The desktop's player for the extension's toolbar panel: the last ``player.state`` frame,
        # replayed to every browser that says hello, and the callback for its checked commands
        # (player_command). The CLI sets neither, so the panel's buttons do nothing there.
        self._player: dict | None = None
        self.on_player_command: Callable[[dict], None] | None = None
        self.on_desktop_request: Callable[[dict, Callable[[str], None]], None] | None = None
        # A SoundCloud page saw the user change one of their own playlists (a pull hint, never a write).
        self.on_playlist_changed: Callable[[str], None] | None = None
        # Which of the tracks on a SoundCloud page have a file here (the "On disk" badges).
        self.on_library_request: Callable[[list[str], Callable[[list[bool]], None]], None] | None = None
        self._import_instance = secrets.token_hex(16)

    def start(self) -> None:
        if self._listener is not None:
            return
        if self._authkey is None:
            self._authkey = load_authkey(create=True)
        family = "AF_PIPE" if self.address.startswith(PIPE_PREFIX) else "AF_UNIX"
        if family == "AF_UNIX":
            _prepare_directory(self.address)
        self._closing = False
        # No authkey here: Connection._run does the (mutual) handshake itself.
        try:
            self._listener = mpc.Listener(self.address, family)
        except PermissionError as exc:
            if family != "AF_PIPE":
                raise
            # ponytail: multiprocessing creates the first pipe instance with FILE_FLAG_FIRST_PIPE_INSTANCE,
            # so a second server of that name is denied; not testable on Linux beyond this mapping
            raise AutomationError(ANOTHER_APP) from exc
        if family == "AF_UNIX":
            with suppress(OSError):
                os.chmod(self.address, 0o600)
        self._thread = threading.Thread(target=self._accept_loop, args=(family,), name="webext-accept", daemon=True)
        self._thread.start()

    def close(self) -> None:
        listener, self._listener = self._listener, None
        if listener is None:
            return
        self._closing = True
        with suppress(OSError):  # closing a listening socket does not wake accept() on Linux
            if sys.platform == "linux" and not self.address.startswith(PIPE_PREFIX):
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as wake:
                    wake.setblocking(False)
                    wake.connect(self.address)  # a full backlog already wakes accept
            else:
                mpc.Client(self.address).close()
        if self._thread is not None:
            self._thread.join(2)
        listener.close()
        with self._cond:
            conns = list(self._conns)
        for conn in conns:
            conn.close()

    def __enter__(self) -> Listener:
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def connections(self) -> list[Connection]:
        """Connections that said hello (any protocol)."""

        with self._cond:
            return [c for c in self._conns if c.hello is not None]

    def connection(self, timeout: float = HELLO_TIMEOUT) -> Connection:
        """Most recently active compatible connection, for NEW sessions.

        Waits up to ``timeout`` for a hello; raises :class:`ExtensionMissing`, also when that
        browser has not granted the extension its site access (``SITE_ACCESS``).
        """

        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                ready = [c for c in self._conns if c.hello is not None]
                usable = [c for c in ready if c.compatible]
                if usable:
                    best = max(usable, key=lambda c: c.last_active)
                    if best.hello.get("permissions") is False:
                        raise ExtensionMissing(SITE_ACCESS)
                    return best
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ExtensionMissing(
                        "Reload or update the dj-digger browser extension (protocol mismatch)"
                        if ready else "The dj-digger browser extension is not connected"
                    )
                self._cond.wait(remaining)

    def session(self, timeout: float = HELLO_TIMEOUT) -> Session:
        return self.connection(timeout).session()

    def publish_player(self, state: dict) -> None:
        """Send the player's state to every compatible browser, not to a session.

        ``{"cmd": "player.state", "args": state}`` carries no id and gets no reply, like
        ``cancel``; a browser that says hello later gets the last one. An artwork above
        ``MAX_ARTWORK`` is left out, so the frame stays far below the 1 MB relay limit.
        """

        for name in ("artwork", "defaultArtwork"):
            if len(str(state.get(name, ""))) > MAX_ARTWORK:
                state = {**state, name: ""}
        frame = {"cmd": "player.state", "args": state}
        if self.on_desktop_request is not None:
            frame["importInstance"] = self._import_instance
        with self._cond:
            self._player = frame
            conns = [c for c in self._conns if c.compatible]
        for conn in conns:
            conn._send_quietly(frame)

    # -- internals ------------------------------------------------------

    def _accept_loop(self, family: str) -> None:
        authkey = self._authkey
        assert authkey is not None
        while not self._closing:
            listener = self._listener
            try:
                raw = listener.accept() if listener is not None else None
            except (OSError, EOFError):
                if self._closing:
                    return
                time.sleep(0.1)
                continue
            if raw is None or self._closing:
                if raw is not None:
                    raw.close()
                return
            try:
                conn = Connection(self, raw, authkey, family=family)
            except OSError:
                raw.close()
                LOGGER.warning("Could not acquire the webext socket for writing")
                continue
            try:
                conn.start()
            except RuntimeError:
                LOGGER.warning("Could not start a webext connection thread")

    def _player_command(self, frame: dict) -> None:
        """``{"event": "player.command", op, ...}`` from the toolbar panel or the context menu; on
        the reader thread. Only a checked command (``player_command``) reaches the callback."""

        callback = self.on_player_command
        command = player_command(frame)
        if callback is None or command is None:
            LOGGER.debug("webext player command ignored")  # never its content: it is untrusted
            return
        _guarded("webext player command failed", callback, command)

    def _adopt(self, conn: Connection) -> None:
        with self._cond:
            self._conns.append(conn)
            self._cond.notify_all()

    def _forget(self, conn: Connection) -> None:
        with self._cond:
            if conn in self._conns:
                self._conns.remove(conn)
            self._cond.notify_all()
