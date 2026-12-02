"""Private, rotating local diagnostics. No telemetry or network logging."""
import faulthandler
import logging
import os
import platform
import re
import stat
import sys
import threading
import time
from contextlib import contextmanager, suppress
from datetime import date
from logging.handlers import RotatingFileHandler
from pathlib import Path
from uuid import uuid4

from . import __version__
from .diagnostics import RedactingFormatter
from .paths import log_dir

KEEP_DAYS = 14
SEGMENT_BYTES = 2 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
DAILY_DIRECTORY = 'daily'
DAILY_LOCK = '.dj-digger-log.lock'
DAILY_NAME = re.compile(r'dj-digger-([0-9]{4}-[0-9]{2}-[0-9]{2})(?:\.([1-9][0-9]*))?\.log')


def _today():
    return date.today()


def _segment_date_index(name):
    match = DAILY_NAME.fullmatch(name)
    if match:
        try:
            return date.fromisoformat(match[1]), int(match[2] or 0)
        except ValueError:
            pass
    return None


def _check_regular(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise FileExistsError('Log destination must be a private regular file')


def _open_regular(path, flags):
    # Verify the pathname and descriptor before writing, including on Windows.
    try:
        _check_regular(path.lstat())
    except FileNotFoundError:
        pass
    fd = os.open(path, flags | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0), 0o600)
    try:
        opened = os.fstat(fd)
        named = path.lstat()
        _check_regular(named)
        _check_regular(opened)
        if not os.path.samestat(opened, named):
            raise OSError('Log destination changed')
        return fd
    except BaseException:
        os.close(fd)
        raise


def _segment_header(path, info):
    return f'# dj-digger daily v1 {path.name.lower()} {info.st_dev}:{info.st_ino}\n'.encode('ascii')


def _owns_segment(path, fd):
    info = os.fstat(fd)
    if not info.st_ino:
        return False
    header = _segment_header(path, info)
    os.lseek(fd, 0, os.SEEK_SET)
    return os.read(fd, len(header)) == header


def _open_log(path, *, raw=False, create=False, coordinated=False):
    flags = (os.O_RDWR if raw or coordinated else os.O_WRONLY) | os.O_APPEND
    if not raw or create:
        flags |= os.O_CREAT
    if create:
        flags |= os.O_EXCL
    fd = _open_regular(path, flags | getattr(os, 'O_BINARY', 0))
    try:
        if create:
            info = os.fstat(fd)
            header = _segment_header(path, info)
            if not info.st_ino or os.write(fd, header) != len(header):
                raise OSError('Could not mark the new daily log')
        elif raw or coordinated:
            # Resolve Windows short-name aliases before comparing the recorded basename.
            named = path.resolve() if coordinated and os.name == 'nt' else path
            if _owns_segment(named, fd) != raw:
                raise FileExistsError('Conflicting log ownership')
        if os.name != 'nt':
            os.fchmod(fd, 0o600)
        if raw:
            return os.fdopen(fd, 'ab', buffering=0)
        return os.fdopen(fd, 'a', encoding='utf-8')
    except BaseException:
        os.close(fd)
        raise


class DiagnosticHandler(RotatingFileHandler):
    capture_faults = False
    last_error = ''
    dropped = 0
    directory_fd = None
    root_level = None  # the root threshold to restore after DEBUG


    def __init__(self, path, *, lock_path=None, **kwargs):
        super().__init__(path, delay=True, **kwargs)
        if lock_path is not None:
            self.directory_fd = _open_regular(lock_path, os.O_RDWR | os.O_CREAT)

    @contextmanager
    def locked_directory(self):
        if self.directory_fd is None:
            yield
            return
        deadline = time.monotonic() + .25
        while True:
            try:
                _directory_lock(self.directory_fd, True)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise _LogLockBusy from exc
                time.sleep(.005)
        try:
            yield
        finally:
            _directory_lock(self.directory_fd, False)

    def failure(self, code, *, dropped=False):
        self.last_error = code
        self.dropped += int(dropped)

    def handleError(self, record):
        # The default handler error path would print the raw record to stderr.
        self.failure('write', dropped=True)

    def _open(self):
        stream = _open_log(Path(self.baseFilename), coordinated=self.directory_fd is not None)
        if self.capture_faults:
            try:
                faulthandler.enable(stream)
            except BaseException:
                stream.close()
                raise
        return stream

    def format(self, record):
        return super().format(record)[:16000]

    def filter(self, record):
        # App records arrive on 'dj_digger' (no propagation) and obey the handler level, even from
        # explicitly leveled children; dependency records arrive on the root and are kept only at DEBUG.
        app = record.name == 'dj_digger' or record.name.startswith('dj_digger.')
        return (app or self.level == logging.DEBUG) and super().filter(record)

    def emit(self, record):
        if self._closed:
            return
        try:
            with self.locked_directory():
                if self.directory_fd is not None and self.stream is not None:
                    named = Path(self.baseFilename).lstat()
                    _check_regular(named)
                    if not os.path.samestat(named, os.fstat(self.stream.fileno())):
                        raise OSError('Explicit log destination changed')
                super().emit(record)
        except _LogLockBusy:
            self.failure('lock', dropped=True)
        except OSError:
            self.failure('open', dropped=True)

    def doRollover(self):
        if self.capture_faults:
            faulthandler.disable()
        super().doRollover()

    def close(self):
        self.acquire()
        try:
            if self.capture_faults:
                faulthandler.disable()
                self.capture_faults = False
            try:
                super().close()
            except OSError:
                self.failure('write')
            finally:
                if self.directory_fd is not None:
                    os.close(self.directory_fd)
                    self.directory_fd = None
        finally:
            self.release()

    def refresh(self):
        """An explicitly named log stays at its requested path."""


class _LogLockBusy(OSError):
    pass


class _LogBudgetFull(OSError):
    pass


def _directory_lock(fd, acquire):
    if os.name == 'nt':
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if acquire else fcntl.LOCK_UN)


def _restore_staged(name, staging_fd, directory_fd):
    # Only an atomic no-replace rename may put an unowned entry back.
    if sys.platform == 'linux':
        entrypoint, flag = 'renameat2', 1  # RENAME_NOREPLACE
    elif sys.platform == 'darwin':
        entrypoint, flag = 'renameatx_np', 4  # RENAME_EXCL
    else:
        return
    import ctypes
    rename = getattr(ctypes.CDLL(None), entrypoint, None)
    if rename is not None:
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        entry = os.fsencode(name)
        rename(staging_fd, entry, directory_fd, entry, flag)


def _prune_staged_segment(path, fd):
    if not hasattr(os, 'O_DIRECTORY') or not hasattr(os, 'O_NOFOLLOW'):
        return False
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory_fd = os.open(path.parent, flags)
    try:
        staging = f'.retention-{uuid4().hex}'
        os.mkdir(staging, mode=0o700, dir_fd=directory_fd)
        try:
            staging_fd = os.open(staging, flags, dir_fd=directory_fd)
            try:
                name = path.name
                os.rename(name, name, src_dir_fd=directory_fd, dst_dir_fd=staging_fd)
                with suppress(OSError):
                    moved = os.stat(name, dir_fd=staging_fd, follow_symlinks=False)
                    _check_regular(moved)
                    if os.path.samestat(moved, os.fstat(fd)) and _owns_segment(path, fd):
                        os.unlink(name, dir_fd=staging_fd)
                        return True
                _restore_staged(name, staging_fd, directory_fd)
                return False
            finally:
                os.close(staging_fd)
        finally:
            # A failed restoration leaves the entry intact for recovery.
            with suppress(OSError):
                os.rmdir(staging, dir_fd=directory_fd)
    finally:
        os.close(directory_fd)


def _prune_windows_segment(path):
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    open_handle = kernel.CreateFileW
    open_handle.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    open_handle.restype = wintypes.HANDLE
    # GENERIC_READ | DELETE, exclusive sharing, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT.
    handle = open_handle(str(path), 0x80010000, 0, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        return False
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        kernel.CloseHandle(handle)
        raise
    try:
        info = os.fstat(fd)
        _check_regular(info)
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or not _owns_segment(path, fd):
            return False
        dispose = kernel.SetFileInformationByHandle
        dispose.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        dispose.restype = wintypes.BOOL
        delete_file = ctypes.c_ubyte(1)  # FILE_DISPOSITION_INFO.DeleteFile is a BOOLEAN.
        return bool(dispose(handle, 4, ctypes.byref(delete_file), ctypes.sizeof(delete_file)))
    finally:
        os.close(fd)


def _remove_inactive(path):
    try:
        if os.name == 'nt':
            return _prune_windows_segment(path)
        import fcntl
        fd = _open_regular(path, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if _owns_segment(path, fd) and os.path.samestat(os.fstat(fd), path.lstat()):
                return _prune_staged_segment(path, fd)
        finally:
            os.close(fd)
    except (OSError, ImportError, NotImplementedError):
        pass
    return False


class DailyDiagnosticHandler(DiagnosticHandler):
    day = None

    def __init__(self, directory):
        self.directory = directory.absolute()
        super().__init__(directory / 'dj-digger.log', lock_path=self.directory / DAILY_LOCK)
        self.baseFilename = None

    def _segments(self):
        with os.scandir(self.directory) as entries:
            segments = []
            for entry in entries:
                dated = _segment_date_index(entry.name)
                if dated is None:
                    continue
                try:
                    path = Path(entry.path)
                    fd = _open_regular(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
                    try:
                        if _owns_segment(path, fd):
                            segments.append((*dated, path, os.fstat(fd).st_size))
                    finally:
                        os.close(fd)
                except OSError:
                    continue
        return sorted(segments)

    def _prune(self, day, needed, segments):
        total = sum(segment[3] for segment in segments)
        kept = []
        for segment in segments:
            segment_day, _, path, size = segment
            if ((day - segment_day).days >= KEEP_DAYS or total + needed > MAX_TOTAL) and _remove_inactive(path):
                total -= size
            else:
                kept.append(segment)
        if total + needed > MAX_TOTAL:
            raise _LogBudgetFull
        return kept

    def _switch(self, day, size, segments):
        segments = self._prune(day, 0, segments)
        latest = next((segment for segment in reversed(segments) if segment[0] == day), None)
        if latest is not None:
            _, _, path, used = latest
            if used + size <= SEGMENT_BYTES:
                segments = self._prune(day, size, segments)
                if latest in segments:
                    try:
                        stream = _open_log(path, raw=True)
                    except (FileExistsError, FileNotFoundError):
                        pass
                    else:
                        self._bind_segment(day, path, stream)
                        return

        self._prune(day, SEGMENT_BYTES, segments)
        first = latest[1] + 1 if latest else 0
        for index in range(first, first + len(os.listdir(self.directory)) + 4):
            suffix = f'.{index}' if index else ''
            path = self.directory / f'dj-digger-{day.isoformat()}{suffix}.log'
            try:
                stream = _open_log(path, raw=True, create=True)
            except FileExistsError:
                continue
            if os.fstat(stream.fileno()).st_size + size > SEGMENT_BYTES:
                stream.close()
                raise _LogBudgetFull
            self._bind_segment(day, path, stream)
            return
        raise OSError('No available log segment')

    def _bind_segment(self, day, path, stream):
        try:
            if os.name != 'nt':
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            faulthandler.enable(stream)
        except BaseException:
            stream.close()
            raise
        old = self.stream
        self.day, self.baseFilename, self.stream = day, str(path), stream
        self.capture_faults = True
        if old is not None:
            old.close()

    def _select(self, day, size):
        segments = self._segments()
        info = os.fstat(self.stream.fileno()) if self.stream is not None else None
        fits = False
        if info is not None and info.st_nlink == 1 and info.st_size + size <= SEGMENT_BYTES:
            try:
                path = Path(self.baseFilename)
                fits = (os.path.samestat(info, path.lstat())
                        and _owns_segment(path, self.stream.fileno()))
            except FileNotFoundError:
                pass
        if fits and day == self.day:
            self._prune(day, size, segments)
            return
        try:
            self._switch(day, size, segments)
        except _LogBudgetFull:
            raise
        except OSError:
            if not fits:
                raise
            self._prune(day, size, self._segments())
            self.failure('open')

    def _day(self):
        today = _today()
        return max(today, self.day) if self.day is not None else today

    def refresh(self):
        if self.stream is None or self._day() > self.day:
            try:
                with self.locked_directory():
                    self._select(self._day(), 0)
            except _LogLockBusy:
                self.failure('lock')
            except _LogBudgetFull:
                self.failure('budget')
            except OSError:
                self.failure('open')

    def emit(self, record):
        if self._closed:
            return
        phase = 'open'
        try:
            message = (self.format(record) + '\n').encode('utf-8', errors='backslashreplace')
            size = len(message)
            if size > SEGMENT_BYTES:
                self.failure('budget', dropped=True)
                return
            with self.locked_directory():
                self._select(self._day(), size)
                phase = 'write'
                if self.stream.write(message) != size:
                    raise OSError('Short log write')
        except _LogLockBusy:
            self.failure('lock', dropped=True)
        except _LogBudgetFull:
            self.failure('budget', dropped=True)
        except OSError:
            self.failure(phase, dropped=True)
        except Exception:
            self.handleError(record)

def _current_handler():
    for logger in (logging.getLogger('dj_digger'), logging.getLogger()):
        for handler in logger.handlers:
            if isinstance(handler, DiagnosticHandler):
                return handler
    return None


# Guards which loggers carry the handler and the levels; held only around logger calls, never inside a handler lock.
_ROUTES = threading.Lock()
_APP_NULL_HANDLER = logging.NullHandler()


def close_logging():
    with _ROUTES:
        handler = _current_handler()
        if handler is None:
            return
        ours, root = logging.getLogger('dj_digger'), logging.getLogger()
        ours.info('Stopping dj-digger; uptime=%.3fs', time.monotonic() - handler.started)
        ours.removeHandler(handler)
        root.removeHandler(handler)
        if handler.root_level is not None:
            root.setLevel(handler.root_level)
            handler.root_level = None
    handler.close()


def _apply_level(handler, level):
    # Caller holds _ROUTES.
    root = logging.getLogger()
    handler.setLevel(level)
    logging.getLogger('dj_digger').setLevel(level)
    if level == logging.DEBUG:
        if handler.root_level is None:
            handler.root_level = root.level
        root.setLevel(level)
    elif handler.root_level is not None:
        root.setLevel(handler.root_level)
        handler.root_level = None


def set_log_level(level_name: str) -> None:
    """Retune the open run in place: same handler, run ID and file."""
    with _ROUTES:
        if (handler := _current_handler()) is not None:
            _apply_level(handler, getattr(logging, level_name))


def current_log_path() -> Path | None:
    handler = _current_handler()
    path = handler.baseFilename if handler is not None else None
    return Path(path) if path else None


def diagnostics_snapshot() -> tuple[Path | None, str, str]:
    handler = _current_handler()
    if handler is None:
        return None, 'File logging unavailable', ''
    handler.acquire()
    try:
        path, tail = None, ''
        if not handler._closed:
            handler.refresh()
        if handler.baseFilename and handler.stream is not None:
            path = Path(handler.baseFilename)
            try:
                with os.fdopen(_open_regular(path, os.O_RDONLY), 'rb') as source:
                    info = os.fstat(source.fileno())
                    if not os.path.samestat(info, os.fstat(handler.stream.fileno())):
                        raise OSError('Log destination changed')
                    start = 0
                    if isinstance(handler, DailyDiagnosticHandler):
                        if not _owns_segment(path, source.fileno()):
                            raise OSError('Log ownership changed')
                        start = len(_segment_header(path, info))
                    source.seek(0, os.SEEK_END)
                    source.seek(max(start, source.tell() - 65536))
                    tail = source.read(65536).decode('utf-8', errors='replace')
            except OSError:
                handler.failure('open')
        status = f'File logging status: {handler.last_error} (dropped={handler.dropped})' if handler.last_error else ''
        return path, status, tail
    finally:
        handler.release()


def configure_logging(level_name: str, log_path: str | None = None) -> Path | None:
    # CookieJar's debug messages interpolate raw cookies without a header name.
    logging.getLogger('http.cookiejar').disabled = True
    ours, root = logging.getLogger('dj_digger'), logging.getLogger()
    with _ROUTES:
        # Keep app records away from root and lastResort even without a file handler.
        ours.addHandler(_APP_NULL_HANDLER)
        ours.propagate = False
    close_logging()
    level = getattr(logging, level_name.upper(), logging.INFO)
    if not root.handlers:
        root.addHandler(logging.NullHandler())
    handler = None
    try:
        destination = Path(log_path).expanduser() if log_path else None
        if destination is None:
            directory = log_dir() / DAILY_DIRECTORY
            if any(path.is_symlink() or path.is_junction() for path in (directory.parent, directory)):
                raise OSError('Log directory is a symlink')
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            handler = DailyDiagnosticHandler(directory)
            handler.refresh()
        else:
            lock_path = _explicit_lock_path(destination)
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            handler = DiagnosticHandler(destination, lock_path=lock_path,
                                        maxBytes=2 * 1024 * 1024, backupCount=4, encoding='utf-8')
            with handler.locked_directory():
                handler.stream = handler._open()
                faulthandler.enable(handler.stream)
                handler.capture_faults = True
    except (OSError, RuntimeError, ValueError):
        if handler is not None:
            handler.close()
        print('WARNING: File logging unavailable: open', file=sys.stderr)
        return None
    handler.started = time.monotonic()
    handler.setFormatter(RedactingFormatter(
        f'%(asctime)s run={uuid4().hex[:8]} %(levelname)s %(name)s: %(message)s'))
    with _ROUTES:
        _apply_level(handler, level)
        ours.addHandler(handler)
        root.addHandler(handler)
    ours.info('Starting dj-digger %s; Python %s; %s', __version__, platform.python_version(), platform.system())
    if handler.stream is None:
        print(f'WARNING: File logging unavailable: {handler.last_error}', file=sys.stderr)
    return current_log_path()


def _explicit_lock_path(destination):
    name = destination.name.lower()
    if os.name == 'nt':
        name = destination.resolve().name.lower().rstrip(' .')
    if name != DAILY_LOCK and _segment_date_index(name) is None:
        return None
    managed = (log_dir() / DAILY_DIRECTORY).resolve()
    parent = destination.parent.resolve()
    same_directory = parent == managed
    if not same_directory:
        try:
            same_directory = parent.samefile(managed)
        except FileNotFoundError:
            # macOS also permits case aliases before the directory has been created.
            same_directory = sys.platform == 'darwin' and str(parent).casefold() == str(managed).casefold()
    if not same_directory:
        return None
    if name == DAILY_LOCK:
        raise FileExistsError('Explicit target is the daily coordination file')
    return parent / DAILY_LOCK
