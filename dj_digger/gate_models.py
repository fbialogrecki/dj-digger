"""Gate outcomes and inspection data, without HTTP or browser dependencies."""

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path


class GateError(RuntimeError):
    """A recognised gate could not be completed safely."""


class GateProfileRequired(GateError):
    """The gate would submit contact data that the user has not configured."""


class GateAgreementRequired(GateError):
    """The person has not seen and accepted yet what gates get: name, email, likes, follows, reposts."""


class GateSocialActionsDisabled(GateError):
    """The user declined the social steps declared by this gate."""


class GateAuthenticationRequired(GateError):
    """A provider-owned OAuth flow must be completed in a browser."""


class GateCaptchaRequired(GateError):
    """The gate presented an interactive anti-bot challenge."""


class GateManualActionRequired(GateError):
    """The gate declared a step whose semantics are not known."""


class GateProtocolChanged(GateError):
    """The provider answered, but no longer speaks the supported protocol."""


class GateRejected(GateError):
    """The provider understood the request but refused to unlock the file."""


class GateDownloadError(GateError):
    """A resolved gate file could not be transferred or validated."""


class GateUnavailable(GateError):
    """The provider or the requested gate is unavailable."""


class GateGone(GateUnavailable):
    """A read of the gate or its provider returned HTTP 404 or 410, or the provider shut down."""


class GateEffectUnknown(GateError):
    """A gate request may have submitted data before the attempt stopped."""


# Both workflows track possible writes. Only combined acquisition binds durable holds.
gate_write_possible: ContextVar[bool | None] = ContextVar("gate_write_possible", default=None)
gate_write_observer: ContextVar[Callable[[str | None], None] | None] = ContextVar(
    "gate_write_observer", default=None,
)
gate_page_observer: ContextVar[Callable[[str], None] | None] = ContextVar(
    "gate_page_observer", default=None,
)


def mark_gate_write(
    url: str | None = None, *, alias: str | None = None, guard: Callable[[], None] | None = None,
) -> None:
    if observe := gate_write_observer.get():
        observe(url)
        if alias is not None:
            observe(alias)
        if guard is not None:
            guard()
    if gate_write_possible.get() is False:
        gate_write_possible.set(True)


def clear_gate_write() -> None:
    """The gate refused what was sent and accepted nothing before it: another try repeats no effect."""
    if gate_write_possible.get():
        gate_write_possible.set(False)


class GateBrowserLost(GateError):
    """The browser link failed under a gate (browser closed, extension restarted or not
    connected): nothing a person can do at the gate; connect the browser and retry."""


class GateBrowserOutdated(GateBrowserLost):
    """The connected extension answers, but is too old for this gate's site."""


class GateBrowserPageFailed(GateError):
    """The browser could not load the gate page (a network error, a navigation it aborted):
    the gate is not known to be gone; retry."""


# Failures the HTTP flow cannot get past, but a person in the browser
# can: a provider login, a CAPTCHA, an unknown step, a changed protocol, a
# gate that refused the unlock, or social steps the user has disabled here.
BROWSER_REQUIRED_ERRORS = (
    GateAuthenticationRequired,
    GateCaptchaRequired,
    GateManualActionRequired,
    GateProtocolChanged,
    GateRejected,
    GateSocialActionsDisabled,
)


@dataclass(frozen=True)
class HypedditManifest:
    """The short-lived fields used by one desktop Hypeddit download attempt."""

    csrf: str
    file_id: str
    gvt: str
    gvf: str
    wrndk: str
    external_id: str
    steps: tuple[str, ...]
    fields: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # ``steps_select``: groups of alternatives the page lets the fan choose
    # between, e.g. ("dw",), ("sc",), ("sp","dz"). Empty when the page has none.
    step_groups: tuple[tuple[str, ...], ...] = ()
    sc_comment_required: bool = False
    yt_comment_required: bool = False
    is_skippable: str = "0"
    is_mobile: str = ""
    hypesource: str = ""
    adcode: str = ""
    # The email slide asks for a first name too (#email_name); verify-email-ul.js then posts
    # /verifyEmailAddress with the numeric fan_gate_id, and with a reCAPTCHA once its attempts are "over".
    wants_name: bool = False
    fan_gate_id: str = ""
    email_captcha: bool = False


@dataclass(frozen=True)
class HypedditInspection:
    """What one Hypeddit HTML document represents, without executing it."""

    kind: str
    shops: tuple[tuple[str, str], ...] = ()
    nested_gates: tuple[str, ...] = ()
    manifest: HypedditManifest | None = None


@dataclass(frozen=True)
class LinkPageInspection:
    """Shops and gates found behind one purchase link."""

    shops: tuple[tuple[str, str], ...] = ()
    gate_urls: tuple[str, ...] = ()
    keep_original: bool = False
    recognized: bool = False


@dataclass(frozen=True)
class HypedditBrowserBatchResult:
    """Files and typed failures produced by one shared browser window."""

    completed: tuple[tuple[str, Path], ...] = ()
    failures: tuple[tuple[str, GateError], ...] = ()
    cancelled: bool = False


