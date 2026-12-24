"""What the app remembers about you, in ~/.config/dj-digger/config.json.

Your name and email, which the gate resolvers submit on your behalf; the
comments they leave; where to look for music you already own; and which browser
opens links.
"""

import json
import logging
import random
import re
import sys
from pathlib import Path

from .decks import DECK_NAMES, DEFAULT_DECKS
from .paths import config_dir
from .private_json import write_private_json
from .volumes import valid_binding

LOGGER = logging.getLogger(__name__)

DEFAULT_BPM_RANGE = (60.0, 200.0)
DEFAULT_NAME = "Music Listener"
# ``gates`` submits this address to third-party download gates automatically, so
# the default must not be deliverable to anybody. RFC 2606 reserves .invalid for
# exactly this. The previous default was a real-looking address at a real
# provider, which meant every unconfigured install was signing a stranger up for
# artist mailing lists - so it is retired rather than merely changed.
DEFAULT_EMAIL = "dj-digger@example.invalid"
RETIRED_EMAILS = frozenset({"music.listener@yahoo.com"})
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DEFAULT_COMMENTS = ["Love it!", "Amazing track!", "Dope tune!", "Fire!", "Banger!", "Great tune!"]

# The attributes save() persists; load() coerces each one on the way back in.
PERSISTED_FIELDS = (
    "user_name",
    "user_email",
    "custom_comments",
    "scan_directories",
    "browser",
    "download_directory",
    "gate_social_actions",
    "pinned_directories",
    "pinned_volumes",
    "hidden_directories",
    "volume",
    "mutual_pause",
    "soundcloud_badges",
    "analysis_bpm_min",
    "analysis_bpm_max",
    "export_decks",
    "export_folder",
    "default_artwork",
    "artwork_crop",
    "nyp_price",
    "cart_version",
    "store_search",
    "unshare",
    "onboarded",
    "gates_agreed",
    "prefer",
    "playlist_sync",
    "check_updates",
    "last_update_check",
    "available_update_version",
    "log_level",
)
# What a Bandcamp "name your price" item goes into the cart at: its minimum, or the price the
# artist suggests (owner's decision 2026-10-07: minimum unless changed in Settings).
NYP_PRICES = ("minimum", "suggested")
STORE_SEARCH_MODES = UNSHARE_MODES = ("ask", "always", "never")
CART_VERSIONS = ("extended", "original")
# Which way a track goes first when it is both free and in a store: its free download, or the store.
PREFER_MODES = ("free", "buy")
# The CLI's --log-level choices and the desktop's saved Diagnostics level.
LOG_LEVELS = ["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"]
PLAYLIST_SYNC_MODES = {"ask": "Ask every time", "auto": "Sync automatically", "off": "Keep additions in DJ Digger only"}


def valid_bpm_range(low, high) -> bool:
    """Only finite, strictly ordered numeric bounds, including fractional tempos."""
    return (type(low) in (int, float) and type(high) in (int, float)
            and 0 < low < high <= sys.float_info.max)


def real_name(value: str) -> str:
    """The name a gate may submit: empty while it is still the placeholder."""
    name = str(value or "").strip()
    return "" if name == DEFAULT_NAME else name


def is_real_email(value: str) -> bool:
    email = value.strip()
    return bool(EMAIL_RE.fullmatch(email)) and not email.lower().endswith(".invalid")


def default_config_path() -> Path:
    return config_dir() / "config.json"


def saved_log_level(path: Path | None = None) -> str:
    """The desktop's saved level, read without creating config.json so first run stays first run."""
    try:
        value = json.loads(Path(path or default_config_path()).read_text(encoding="utf-8")).get("log_level")
    except (OSError, ValueError, AttributeError):
        return "INFO"
    return value if value in LOG_LEVELS else "INFO"


class AppConfig:
    """User profile and preferences, persisted as JSON."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else default_config_path()
        self.user_name: str = DEFAULT_NAME
        self.user_email: str = DEFAULT_EMAIL
        self.custom_comments: list[str] = list(DEFAULT_COMMENTS)
        self.scan_directories: list[str] = [
            str(Path.home() / "Music"),
            str(Path.home() / "Downloads"),
        ]
        # Where `d` and `D` put the files they fetch. It was ~/Downloads written
        # into two places in the download code, which is not where anybody with a
        # sorted collection wants their records to land.
        self.download_directory: str = str(Path.home() / "Downloads")
        # Empty means the system default. Anything else is checked against what
        # the machine reports before it is used - see browser.resolve_choice.
        self.browser: str = ""
        # Whether a gate may record a repost, a follow and a comment against your
        # SoundCloud account in exchange for the file. Every version up to 0.8
        # did this and said so nowhere: `is_repost` and `is_subscribe` were
        # hard-coded into the Hypeddit step calls, and only the comment text was
        # ever visible in Settings. On by default, because turning it off is what
        # changes behaviour - but now it is a sentence on the first-run screen
        # rather than a line in somebody else's source.
        self.gate_social_actions: bool = True
        self.pinned_directories: list[str] = []
        self.pinned_volumes: dict[str, dict | None] = {}
        # Folders the desktop's folder tree leaves out, chosen from its context menu.
        self.hidden_directories: list[str] = []
        # Playback level shared by every player; mute is not kept.
        self.volume: float = 0.8
        self.mutual_pause = True
        # The browser extension may ask which tracks on a SoundCloud page have a file here.
        self.soundcloud_badges = True
        self.analysis_bpm_min, self.analysis_bpm_max = DEFAULT_BPM_RANGE
        # Decks the last audio export was for, in deck order; the export format follows from them.
        self.export_decks: list[str] = list(DEFAULT_DECKS)
        self.export_folder: str = ""  # where the last audio copies went
        # A picture for the record label of tracks without artwork; empty for a blank label.
        self.default_artwork: str = ""
        self.artwork_crop = 0.5
        self.nyp_price: str = NYP_PRICES[0]
        self.store_search = "ask"
        self.unshare = "ask"
        self.cart_version: str = CART_VERSIONS[0]
        # True when there was no config file to read, i.e. this is the first
        # launch. The desktop uses it to ask for the settings before anything needs
        # them - gates submit the name and email without asking again.
        self.first_run: bool = False
        self.playlist_sync = ""  # No choice yet: prompt before the first SoundCloud addition.
        self.check_updates = True
        self.last_update_check = 0
        self.available_update_version = ""
        self.log_level = "INFO"  # desktop file-log level; the CLI uses --log-level
        # The desktop's Welcome steps were finished or skipped; they are not shown again.
        self.onboarded: bool = False
        # Once in a lifetime, before the first gate: the person saw what gates get and agreed.
        self.gates_agreed: bool = False
        # Which way a track both free and in a store goes first.
        self.prefer: str = PREFER_MODES[0]
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.user_name = str(raw.get("user_name") or DEFAULT_NAME).strip()
                self.user_email = str(raw.get("user_email") or DEFAULT_EMAIL).strip()
                if self.user_email.lower() in RETIRED_EMAILS:
                    # Saved by an older version that shipped a stranger's address
                    # as the default. Nobody chose it, so it does not survive.
                    self.user_email = DEFAULT_EMAIL
                comments = raw.get("custom_comments")
                if isinstance(comments, list) and comments:
                    cleaned = [str(c).strip() for c in comments if str(c).strip()]
                    if cleaned:
                        self.custom_comments = cleaned
                scan_dirs = raw.get("scan_directories")
                if isinstance(scan_dirs, list) and scan_dirs:
                    self.scan_directories = [str(d).strip() for d in scan_dirs if str(d).strip()]
                self.browser = str(raw.get("browser") or "").strip()
                download_dir = str(raw.get("download_directory") or "").strip()
                if download_dir:
                    self.download_directory = download_dir
                self.gate_social_actions = raw.get("gate_social_actions", True) is True
                self.pinned_directories = [str(value) for value in raw.get('pinned_directories', []) if isinstance(value, str)] if isinstance(raw.get('pinned_directories'), list) else []
                bindings = raw.get('pinned_volumes', {})
                if isinstance(bindings, dict):
                    self.pinned_volumes = {
                        key: {field: bindings[key][field] for field in ('volume', 'path')}
                        if valid_binding(bindings[key]) else None
                        for key in self.pinned_directories if key in bindings
                    }
                else:
                    # A corrupt binding table cannot tell us which paths were device pins.
                    self.pinned_volumes = dict.fromkeys(self.pinned_directories)
                self.hidden_directories = [str(value) for value in raw.get('hidden_directories', []) if isinstance(value, str)] if isinstance(raw.get('hidden_directories'), list) else []
                if isinstance(raw.get("volume"), (int, float)) and not isinstance(raw.get("volume"), bool):
                    self.volume = float(max(0.0, min(1.0, raw["volume"])))
                self.mutual_pause = raw.get("mutual_pause", True) is True
                self.soundcloud_badges = raw.get("soundcloud_badges", True) is True
                low, high = raw.get("analysis_bpm_min"), raw.get("analysis_bpm_max")
                if valid_bpm_range(low, high):
                    self.analysis_bpm_min, self.analysis_bpm_max = low, high
                decks = raw.get("export_decks")
                if isinstance(decks, list):
                    self.export_decks = [name for name in DECK_NAMES if name in {str(d) for d in decks}] or list(DEFAULT_DECKS)
                self.export_folder = str(raw.get("export_folder") or "").strip()
                self.default_artwork = str(raw.get("default_artwork") or "").strip()
                crop = raw.get("artwork_crop")
                if type(crop) in (float, int) and 0 <= crop <= 1:
                    self.artwork_crop = crop
                # An unknown choice keeps the default set in __init__.
                for name, choices in (("nyp_price", NYP_PRICES), ("store_search", STORE_SEARCH_MODES),
                                      ("unshare", UNSHARE_MODES), ("cart_version", CART_VERSIONS),
                                      ("prefer", PREFER_MODES),
                                      ("playlist_sync", list(PLAYLIST_SYNC_MODES)), ("log_level", LOG_LEVELS)):
                    if raw.get(name) in choices:
                        setattr(self, name, raw[name])
                self.check_updates = raw.get("check_updates") is not False
                if type(raw.get("last_update_check")) is int:
                    self.last_update_check = raw["last_update_check"]
                if isinstance(raw.get("available_update_version"), str):
                    self.available_update_version = raw["available_update_version"]
                self.onboarded = raw.get("onboarded") is True
                self.gates_agreed = raw.get("gates_agreed") is True
        except FileNotFoundError:
            self.first_run = True
            self.save()
        except (OSError, ValueError) as exc:
            LOGGER.warning("Could not load config from %s: %s", self.path, exc)

    def save(self) -> bool:
        if type(self.gate_social_actions) is not bool or type(self.mutual_pause) is not bool \
                or type(self.soundcloud_badges) is not bool:
            return False
        if (self.store_search not in STORE_SEARCH_MODES or self.unshare not in UNSHARE_MODES
                or self.prefer not in PREFER_MODES or type(self.gates_agreed) is not bool):
            return False
        if not valid_bpm_range(self.analysis_bpm_min, self.analysis_bpm_max):
            return False
        payload = {name: getattr(self, name) for name in PERSISTED_FIELDS}
        try:
            # The 0600 write is deliberate: the profile email lives here.
            write_private_json(self.path, payload, ensure_ascii=False)
        except OSError as exc:
            LOGGER.warning("Could not save config to %s: %s", self.path, exc)
            return False
        return True

    def random_comment(self) -> str:
        pool = self.custom_comments or DEFAULT_COMMENTS
        return random.choice(pool)

    def has_real_email(self) -> bool:
        """False while the profile still carries the unroutable placeholder."""

        return is_real_email(self.user_email)
