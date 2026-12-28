import json
import logging
import os
import queue
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

import pytest

from dj_digger import auth, config, db, volumes
from dj_digger.models import Track

pytest.register_assert_rewrite("cdp", "qt")

FIXTURES = Path(__file__).parent / "fixtures"
# Short, because a socket path has a length limit that tmp_path can pass.
_runtime_dir = tempfile.TemporaryDirectory(prefix="djd-run-", ignore_cleanup_errors=True)


class FakeResponse:
    """A requests-shaped reply: status, headers, text, and a json() that can fail."""

    def __init__(self, status_code=200, payload=None, text="{}", headers=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = headers or {}

    def close(self):
        pass

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

class MemoryKeyring:
    """A system keyring stand-in: the real one holds the developer's own login."""

    priority = 1

    def __init__(self):
        self.items = {}

    def get_password(self, service, entry):
        return self.items.get((service, entry))

    def set_password(self, service, entry, secret):
        self.items[(service, entry)] = secret

    def delete_password(self, service, entry):
        del self.items[(service, entry)]


@pytest.fixture
def system_keyring(monkeypatch):
    """The keyring every test gets (set up by isolate_user_data), for tests that look inside."""
    return auth._keyring()


@pytest.fixture(autouse=True)
def isolate_user_data(tmp_path, monkeypatch):
    """Never let a test read or write the real crate library or status file.

    Config and auth are in here too: ``AppConfig()`` writes a default file the
    first time it cannot find one, and ``SoundCloudClient`` reads auth.json on
    construction - so without this a test run edits the developer's own settings
    and can pick up their live OAuth token.

    And the scan folders: left alone they default to ~/Music and ~/Downloads, so
    a test that scans would walk the developer's actual music collection.
    """

    # Not "music": macOS and Windows have case-insensitive filesystems, so this
    # directory and a test's own tmp_path/"Music" are the same one there, and
    # whichever ran second failed with FileExistsError. A name no test would
    # reach for by accident keeps that from happening again.
    monkeypatch.delenv("DJ_DIGGER_ACOUSTID_KEY", raising=False)
    scan_dir = tmp_path / "isolated-scan-root"
    scan_dir.mkdir()
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"scan_directories": [str(scan_dir)]}), encoding="utf-8"
    )

    # Everything that goes through paths.data_dir() / config_dir() - the store
    # browser profile, cart diagnostics - lands under tmp_path as well; a test
    # run once left eight diagnostics folders in the developer's real data dir.
    # The browser extension's socket too, or a test that needs the browser would open the developer's own.
    monkeypatch.setenv("XDG_RUNTIME_DIR", _runtime_dir.name)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    from dj_digger import paths
    from dj_digger.logging_setup import close_logging
    monkeypatch.setattr(paths, 'log_dir', lambda: tmp_path / 'logs')
    # logging_setup imports the function directly; cover every platform here.
    monkeypatch.setattr('dj_digger.logging_setup.log_dir', lambda: tmp_path / 'logs')
    monkeypatch.setattr(config, "default_config_path", lambda: config_path)
    monkeypatch.setattr(db, "default_db_path", lambda: tmp_path / "digger.db")
    # Desktop tests opt into synthetic mount snapshots instead of probing this host.
    monkeypatch.setattr(volumes, "discover_mounts", lambda anchors: (volumes.Mount(
        str(tmp_path), "fixture", system=True
    ),))
    monkeypatch.setattr(volumes, "watch_mounts", lambda stop, changed: None)
    monkeypatch.setattr(auth, "CONFIG_DIR", tmp_path / "auth")
    monkeypatch.setattr(auth, "AUTH_FILE", tmp_path / "auth" / "auth.json")
    memory = MemoryKeyring()
    monkeypatch.setattr(auth, "_keyring", lambda: memory)
    monkeypatch.setattr(auth, "_keyring_cache", None)
    monkeypatch.setattr(auth, "_migration_tried", False)
    # Each test gets its own application routes so root log capture in other tests still works.
    logger = logging.getLogger("dj_digger")
    level = logger.level
    monkeypatch.setattr(logger, "handlers", logger.handlers.copy())
    monkeypatch.setattr(logger, "propagate", logger.propagate)
    yield
    close_logging()
    logger.setLevel(level)
    for instance in list(db._DATABASES):
        instance.close()
    db._INSTANCES.clear()


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def make_symlink(link: Path, target: Path, *, target_is_directory: bool = False) -> Path:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("This Windows account cannot create symlinks")
    return link


@pytest.fixture
def track_payloads() -> list[dict[str, Any]]:
    """Four real tracks, trimmed, covering every categorisation branch."""

    return load_fixture("tracks.json")


@pytest.fixture
def tracks(track_payloads: list[dict[str, Any]]) -> list[Track]:
    return [Track.from_api(payload) for payload in track_payloads]


@pytest.fixture
def tracks_by_id(tracks: list[Track]) -> dict[int, Track]:
    return {track.id: track for track in tracks if track.id}


@pytest.fixture
def playlist_payload() -> dict[str, Any]:
    """A real /resolve reply: full envelope, id-only track stubs."""

    return load_fixture("playlist_resolve.json")


@pytest.fixture(autouse=True)
def offline_requests_only(request, monkeypatch):
    """An omitted fake must fail locally instead of reaching a provider."""
    if any(request.node.get_closest_marker(name) for name in ("live", "shop_live", "hypeddit_live")):
        return
    import requests
    def blocked(*args, **kwargs):
        raise AssertionError("Offline test attempted an unfaked HTTP request")
    monkeypatch.setattr(requests.Session, "send", blocked)


@pytest.fixture(scope='module')
def app():
    pytest.importorskip("PySide6")
    import qt  # noqa: F401  (picks the offscreen platform first)
    from PySide6.QtGui import QFontDatabase, QGuiApplication
    from PySide6.QtQuickControls2 import QQuickStyle
    if QQuickStyle.name() != 'Basic':  # set once, before any module loads QML into the shared application
        QQuickStyle.setStyle('Basic')
    application = QGuiApplication.instance() or QGuiApplication([])
    if sys.platform == 'win32' and application.platformName() == 'offscreen' and not QFontDatabase.families():
        # Without a font the offscreen plugin measures every glyph as a full-width square.
        font = Path(os.environ['WINDIR']) / 'Fonts/segoeui.ttf'
        assert QFontDatabase.addApplicationFont(str(font)) >= 0
    return application


@pytest.fixture
def backend(tmp_path, monkeypatch):
    from qt import wait_event

    from dj_digger.config import AppConfig
    from dj_digger.gui.backend import Backend
    from dj_digger.services.runtime import ApplicationServices
    from dj_digger.state import TrackState
    for name in ('XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'):
        monkeypatch.setenv(name, str(tmp_path / name))
    events = queue.Queue()
    def factory():
        return ApplicationServices(state=TrackState(tmp_path / 'test.sqlite'), config=AppConfig(tmp_path / 'config.json'))
    backend = Backend(lambda kind, value: events.put((kind, value)), factory)
    backend.submit('start')
    wait_event(events, 'ready')
    yield backend, events
    if backend.thread.is_alive():
        backend.close()
        backend.thread.join(timeout=10)
    assert not backend.thread.is_alive()


@pytest.fixture
def extension(backend, tmp_path, monkeypatch):
    """The Connect-browser dialog without touching the real HOME: a fake registration."""
    from qt import FakeLink

    from dj_digger.webext import register
    folder = tmp_path / 'browser-extension'
    monkeypatch.setattr(register, 'register', lambda: register.Registration(extension_dir=folder, notes=['No browser']))
    removed = []
    monkeypatch.setattr(register, 'unregister', lambda: removed.append(1) or ['manifest.json'])
    worker, events = backend
    worker.services.browser_link = FakeLink()
    return worker, events, folder, removed


@pytest.fixture
def address():
    """The browser link's own socket or pipe."""
    if os.name == "nt":
        yield rf"\\.\pipe\dj-digger-test-{uuid.uuid4().hex}"
        return
    # short path: sun_path is only 104 bytes on macOS, pytest's tmp_path can exceed it
    with tempfile.TemporaryDirectory(prefix="djw", dir="/tmp") as directory:
        yield os.path.join(directory, "webext.sock")
