"""Optional desktop entry point. Importing this module does not import Qt."""

import logging
import time
from contextlib import contextmanager
from uuid import uuid4

LOGGER = logging.getLogger(__name__)


@contextmanager
def desktop_startup(phase):
    startup, started = uuid4().hex[:8], time.monotonic()
    LOGGER.info('Desktop startup started: startup=%s phase=%s', startup, phase)
    try:
        yield
    except BaseException as exc:
        LOGGER.info('Desktop startup ended: startup=%s phase=%s outcome=failed type=%s elapsed=%.3fs',
                    startup, phase, type(exc).__name__, time.monotonic() - started)
        raise
    else:
        LOGGER.info('Desktop startup ended: startup=%s phase=%s outcome=ready elapsed=%.3fs',
                    startup, phase, time.monotonic() - started)


def _install_close_signals(timer, close):
    import signal

    # A Python signal can interrupt folder submission while it owns the same
    # executor lock that shutdown needs. Only close on a later event-loop tick.
    requested = False

    def request(*_):
        nonlocal requested
        requested = True

    def tick():
        nonlocal requested
        if requested:
            requested = False
            close()

    for name in ('SIGINT', 'SIGTERM'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), request)
    timer.timeout.connect(tick)
    timer.start(200)


def main():
    import os
    import sys
    from functools import partial
    from pathlib import Path

    from ..bundled import hold
    from ..config import saved_log_level
    from ..instance import InstanceLock
    from ..logging_setup import close_logging, configure_logging
    from ..paths import data_dir

    # Libraries sometimes write diagnostics directly when pythonw has no streams.
    for name in ('stdout', 'stderr'):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, 'w', encoding='utf-8'))
    if '--runtime-test' in sys.argv:
        from .runtime_smoke import run
        run(sys.argv[sys.argv.index('--runtime-test') + 1])
        return 0
    # The CLI takes the same lock: one process owns the data directory and the extension socket.
    try:
        lock = InstanceLock(data_dir() / 'instance.lock')
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1

    engine = bridge = install_guard = None
    try:
        configure_logging(saved_log_level())
        try:
            with desktop_startup('window'):
                from PySide6.QtCore import QLocale, QTimer, QUrl
                from PySide6.QtGui import QGuiApplication, QIcon
                from PySide6.QtQml import QQmlApplicationEngine
                from PySide6.QtQuickControls2 import QQuickStyle

                from .backend import Backend
                from .bridge import LANGUAGES, Bridge

                QQuickStyle.setStyle('Basic')
                app = QGuiApplication(sys.argv)
                app.setApplicationName('dj-digger')
                app.setOrganizationName('dj-digger')
                # Wayland uses the desktop file name to pair the window with its application icon.
                app.setDesktopFileName('dj-digger')
                app.setWindowIcon(QIcon(str(Path(__file__).parent / 'qml' / 'icons' / 'app.png')))
                install_guard = hold()
                engine = QQmlApplicationEngine()
                # CI smoke runs without browser registration, sockets or update checks.
                interactive = '--smoke-test' not in sys.argv
                bridge = Bridge(engine, backend_factory=partial(Backend, connect_browser=interactive,
                                                                 check_updates=interactive, refresh_playlists=interactive,
                                                                 watch_volumes=interactive),
                                watch_native=interactive)
                engine.rootContext().setContextProperty('desktop', bridge)
                language = QLocale.system().name()[:2]
                engine.rootContext().setContextProperty('systemLanguage', language if language in LANGUAGES else 'en')
                bridge.closed.connect(lambda: app.exit(0))
                app.setQuitOnLastWindowClosed(False)
                engine.load(QUrl.fromLocalFile(str(Path(__file__).parent / 'qml' / 'Main.qml')))
                if not (roots := engine.rootObjects()):
                    raise RuntimeError('QML did not create a window')
                window = roots[0]
                if interactive:
                    from .media_keys import MediaKeys, system_controls

                    window._media_keys = MediaKeys(window, bridge, system_controls(bridge, window))
                keepalive = QTimer()
                _install_close_signals(keepalive, window.close)
                if not interactive:
                    QTimer.singleShot(1000, window.close)
        except Exception as exc:
            if bridge is not None:
                bridge.stop_media()
                bridge.stop_volume_events()
                bridge.backend.close()
            if isinstance(exc, ImportError):
                print('Install the desktop extra: pip install "dj-digger[gui,analyze]"', file=sys.stderr)
            else:
                print(f'Desktop initialization failed ({type(exc).__name__})', file=sys.stderr)
            return 1
        result = app.exec()
    finally:
        try:
            if bridge is not None:
                bridge.stop_media()
                bridge.backend.thread.join(timeout=5)
            if engine is not None:
                import shiboken6
                shiboken6.delete(engine)
        finally:
            close_logging()
            lock.close()
            if install_guard:
                import ctypes
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(install_guard))
    if bridge.backend.pending_update:
        from .updates import launch_update
        launch_update(*bridge.backend.pending_update)
    return result
