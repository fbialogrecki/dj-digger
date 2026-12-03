"""Account and preference I/O used by both interactive front ends."""

from copy import copy
from dataclasses import dataclass, field
from threading import Event, Lock

from .. import auth, browser
from ..config import DEFAULT_EMAIL, DEFAULT_NAME
from ..diagnostics import log_safe_text
from ..logging_setup import set_log_level
from ..webext.link import ExtensionMissing


@dataclass(frozen=True)
class AuthenticationResult:
    token: str | None = field(default=None, repr=False)
    error: str = ""
    username: str = ""


class AccountService:
    def __init__(self, config, client_id, worker_scope):
        self.config = config
        self._preferences_lock = Lock()
        self._auth_settled = Event()
        self._auth_settled.set()
        self.client_id = client_id
        self.worker_scope = worker_scope

    def begin_authentication(self):
        self._auth_settled.clear()

    def authenticate(self, method, token, cancel, status):
        try:
            with self.worker_scope():
                try:
                    if method == "browser":
                        result = auth.login_with_browser(self.client_id(), cancel=cancel, status=status)
                    else:
                        result = auth.verify_and_save(token, self.client_id())
                    return AuthenticationResult(token=result[0], username=result[1])
                except auth.SoundCloudAuthCancelled:
                    return AuthenticationResult()
                except auth.SoundCloudAuthError as exc:
                    if isinstance(exc.__cause__, ExtensionMissing):
                        raise exc.__cause__  # the desktop offers to connect the browser
                    return AuthenticationResult(error=log_safe_text(exc))
        finally:
            self._auth_settled.set()

    def save_preferences(self, values):
        with self.worker_scope():
            return self.store_preferences(values)

    def store_preferences(self, values):
        """The one serialized config writer; also used while the services close."""
        return self.change_preferences(lambda config: values)

    def change_preferences(self, change):
        """Compute read-modify-write changes inside the same preference lock."""
        with self._preferences_lock:
            pending = copy(self.config)
            values = change(pending)
            if 'user_email' in values and not str(values['user_email']).strip():
                values = {**values, 'user_email': DEFAULT_EMAIL}
            if 'user_name' in values:
                values = {**values, 'user_name': str(values['user_name']).strip() or DEFAULT_NAME}
            if 'pinned_directories' in values:
                bindings = values.get('pinned_volumes', pending.pinned_volumes)
                values = {**values, 'pinned_volumes': {
                    key: bindings[key] for key in values['pinned_directories'] if key in bindings
                }}
            if not values:
                return True
            vars(pending).update(values)
            if not pending.save():
                return False  # nothing changes in memory or in the running log
            vars(self.config).update(values)
            if 'log_level' in values:
                # Only the desktop saves this; applied under the same lock so the last save wins.
                set_log_level(self.config.log_level)
        return True

    def browser_choices(self):
        return browser.available_browsers(), browser.resolve_choice(self.config.browser)
