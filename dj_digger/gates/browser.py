"""Bypass and resolver module for download gates (Hypeddit, Droploud, GateRush).

Extracts direct file download URLs from gate pages without requiring manual
social media login steps.
"""

import re
import threading
import time
import urllib.parse
from collections.abc import Callable, Collection, Generator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dj_digger.gate_models import (
    GateBrowserLost,
    GateBrowserOutdated,
    GateBrowserPageFailed,
    GateDownloadError,
    GateEffectUnknown,
    GateError,
    GateManualActionRequired,
    GateProfileRequired,
    GateProtocolChanged,
    GateSocialActionsDisabled,
    GateUnavailable,
    HypedditBrowserBatchResult,
)

from ..automation_errors import AutomationError
from ..config import DEFAULT_NAME
from ..diagnostics import log_safe_text
from ..http import is_fetchable
from ..links import browser_gate_site, host_of, is_hypeddit_url
from ..models import Cancelled, is_cancelled
from ..webext import page as webpage
from ..webext.link import SITE_ACCESS, ExtensionMissing
from .providers import (
    CLICK_THROUGH_STEPS,
    DIRECT_STEP,
    LOGGER,
    PROVIDER_OAUTH_STEPS,
    check_gate_action,
    config_or_default,
)

# The desktop gate's own controls, read off hypeddit.com/track/aaiohi on
# 2026-09-02. The sidebar's Download reveals a carousel of step slides, one
# current at a time; a slide's kind is its first class (sc, sp, ig, email,
# dw ...), and the slide moves left once its step is done. Everything that
# touches these degrades to the passive watcher when they are not where they
# were.
GATE_START_BUTTON = "#downloadProcess"
GATE_CURRENT_SLIDE = ".fangate-slider-content:not(.move-left):not(.upcomming-slide)"
# A follow/like/repost link the slide wants ticked before its Next appears.
# Each opens the provider's page in a popup, which is closed unread.
GATE_PENDING_ACTION = "a.undone:visible"
GATE_NEXT_BUTTON = ".button-next:visible"
# A provider login's Connect: the gate's own OAuth popup, which comes back on
# its own when the profile is signed in there.
GATE_CONNECT_BUTTON = "a.hype-btn-social:visible"
GATE_EMAIL_INPUT = "#email_address"
# Some gates also want a name on the email slide: hypeddit.com/js/unlimited/
# verify-email-ul.js refuses to move on while an empty #email_name is present
# ("Please enter your name."), checked 2026-09-02.
GATE_NAME_INPUT = "#email_name"
GATE_EMAIL_SUBMIT = ".email_to_downloads"
# A step that also wants a comment posted with it (the HTTP flow's sc/yt_comment_text).
GATE_COMMENT_INPUT = "textarea:visible"
GATE_CAPTCHA = "#gatePreviewCaptcha"
# Set by a download and dropped by the page a few seconds later; while it is
# there the unlock endpoint answers the next gate with download_status false
# (seen on every second tab of a hidden batch, 2026-09-02).
GATE_DOWNLOAD_COOKIE = "filedownloading"
HYPEDDIT_DOWNLOAD_BUTTON = "#gateDownloadButton, .hype-btn-download, #download-btn"
# Steps whose slide opens a provider login rather than a page to look at. "sp"
# is a click-through for the HTTP flow, but in the browser the gate's Spotify
# slide is a Connect button.
GATE_CONNECT_STEPS = {"sp": "Spotify", **PROVIDER_OAUTH_STEPS}
STEP_KINDS = frozenset({*CLICK_THROUGH_STEPS, *GATE_CONNECT_STEPS, "email", DIRECT_STEP})
MAX_GATE_STEPS = 12
PROVIDER_WAIT_SECONDS = 300
# How long the hidden browser gives a provider popup to come back by itself
# before the row is handed to a window with a person in front of it.
UNATTENDED_PROVIDER_SECONDS = 20
# How long a finished step gets to hand over to the next slide.
STEP_SETTLE_SECONDS = 15
# A popup back on Hypeddit has done its work; a person would close it about now.
CALLBACK_LINGER_SECONDS = 2.0
# How long a Connect gets to show its popup: the page opens it in the click,
# but it reaches the client a moment later.
POPUP_GRACE_SECONDS = 3.0
# The slide's links are clicked without a hit-target check: on the live gate
# one reported the links' own container as intercepting the pointer, although
# the link is what sits at that point. The click still lands as a mouse
# event where the link is.
_CLICK = {"timeout": 15_000, "force": True}
StatusCallback = Callable[[str], None]
# Asked before anything is shown: the deferred rows and why, True when the person wants them opened
# in a browser window (plan Z2). Without one the window opens as before (one-off and CLI callers).
AttendCallback = Callable[[dict[str, str]], bool]
BindCallback = Callable[[str, str], None]
# The gates an offscreen frame can host. Droploud (frame-ancestors 'none', X-Frame-Options DENY) and
# GateRush (SAMEORIGIN) refuse to be framed, so they always run in the hidden work window.
FRAMED_SITES = frozenset({"Hypeddit"})
# Gate sites the extension's allowlist gained after its first release. An older extension refuses to
# open them ("host is not allowlisted"), which would read as a page that did not load.
SITES_SINCE_EXTENSION = {"Droploud": (1, 5, 0), "GateRush": (1, 5, 0)}
# SoundCloud asks a fan to allow the GateRush or Droploud app on every Connect (secure.soundcloud.com/authorize).
# An extension this new presses that page's Allow once the person turned its SoundCloud approval on (an
# optional permission); it checks the page is the gate's own (tab.approveSoundCloud). Older ones leave it
# to a person.
CONSENT_SINCE_EXTENSION = (1, 5, 1)
CONSENT_HOST = "secure.soundcloud.com"
# What tab.approveSoundCloud answers before it presses anything; any other failure may come after the press.
CONSENT_REFUSALS = frozenset({"refused", "no_permission", "bad_args", "not_owned"})
CONSENT_GATE_HOSTS = {"GateRush": "gaterush.me", "Droploud": "droploud.com"}
# GateRush's gate page (gaterush.me/<slug>, /js/gate-liquid.js read 2026-12-02): one step at a time in
# #stepStage, #progress's aria-valuenow counts the finished ones, #download turns .ready at the end.
# Email: #nameInput (when the gate collects names) and #emailInput, then the step's [data-go]. SoundCloud:
# #commentInput when it wants a comment, then Connect ([data-go]), GateRush's own OAuth popup
# (/auth/soundcloud?slug=...), whose callback tells the gate and closes. Instagram/Spotify: each
# account's button opens the profile in a popup and, armed five seconds later, confirms the follow
# (a list's row button is both; a pair has [data-open] and [data-confirm]). A step the gate lets you
# skip has [data-skip], which posts nothing.
GATERUSH_STEP = "#stepStage .step:not(.leaving)"
GATERUSH_PROGRESS = "#progress"
GATERUSH_DOWNLOAD = "#download.ready"
GATERUSH_SKIP = f"{GATERUSH_STEP} [data-skip]"
GATERUSH_NAME = f"{GATERUSH_STEP} #nameInput"
GATERUSH_EMAIL = f"{GATERUSH_STEP} #emailInput"
GATERUSH_EMAIL_SUBMIT = f"{GATERUSH_STEP} button.btn-theme[data-go]"
GATERUSH_COMMENT = f"{GATERUSH_STEP} #commentInput"
GATERUSH_CONNECT = f"{GATERUSH_STEP} button.btn-soundcloud[data-go]"
GATERUSH_FOLLOW = f"{GATERUSH_STEP} :is(button.list-btn, button[data-open], button[data-confirm]):not(.done)"
# Droploud's v2 gate card (droploud.com/track/<id>, its Next.js chunks read 2026-12-24), titled
# #dltg-card-t: the email form (#dltg-email, a consent box, its submit), or a button that reveals the
# steps; SoundCloud's Connect (.ds-sc-btn, #dltg-sc-comment first when it wants a comment) opens
# api.droploud.com/api/soundcloud/connect in a popup, after which Droploud's server runs the follow and
# like itself, but a repost it cannot do is asked of the fan on soundcloud.com ("Repost the track");
# a link step (Instagram, TikTok, Spotify ...) has an Open button per link and "I've done it"
# ([data-honor-go], aria-disabled until every link opened); a follow on Droploud itself is skipped
# (.dtr-dlfollow-skip); "Download unlocked" has the Download button.
# The server sends the card before its scripts run: a click is then lost and a typed email never counted.
# Next.js adds this element in the same moment the page's own handlers and session start.
DROPLOUD_READY = "next-route-announcer"
DROPLOUD_TITLE = "#dltg-card-t"
DROPLOUD_EMAIL = "#dltg-email"
DROPLOUD_CONSENT = "label.ds-check:has(> input[name=consent]:not(:checked))"
DROPLOUD_EMAIL_SUBMIT = "form.ds-gate-pane button[type=submit]"
DROPLOUD_DOWNLOAD = "section.ds-gate-card button.ds-gate-wide.ds-solid"
# The first card's button that reveals the steps looks the same; only its title takes no focus.
DROPLOUD_REVEAL = f"section.ds-gate-card:has({DROPLOUD_TITLE}:not([tabindex])) button.ds-gate-wide.ds-solid"
DROPLOUD_CONNECT = "button.ds-sc-btn"
DROPLOUD_COMMENT = "#dltg-sc-comment"
# A link row is marked opened by its name link (target=_blank), whose click handler records it on the
# page, the link itself not being followed. Its Open button calls window.open, which the browser refuses
# for a click without a user gesture: the row then reads "Didn't open" (is-blocked), read 2026-12-03.
DROPLOUD_HONOR_OPEN = "li.ds-honor-row:not(.is-open):not(.is-done):not([data-honor-skipped]) .ds-honor-n a[target=_blank]"
DROPLOUD_HONOR_BLOCKED = "li.ds-honor-row.is-blocked:not([data-honor-skipped])"
DROPLOUD_HONOR_DONE = "button[data-honor-go]"
DROPLOUD_SKIP = "button.dtr-dlfollow-skip"
DROPLOUD_UNLOCKED = "Download unlocked"
DROPLOUD_CONNECTED = "SoundCloud connected"
DROPLOUD_REPOST = ("Repost the track", "Repost and like the track")
DROPLOUD_CREATOR = "Not on creator accounts"
# After its Connect Droploud polls its server every two seconds, thirteen times (longer when a poll is
# slow), before it settles.
DROPLOUD_SETTLE_SECONDS = 60
# ponytail: nothing on the page says that its server's first answer is in; a gate begun earlier whose answer
# takes longer than this gets its first step again.
DROPLOUD_RESUME_SECONDS = 1.0
# The step driver's own way of saying the person gave up, told apart from a
# gate step it could not finish.
CANCELLED = "cancelled"
# How long one gate's download click keeps the others from clicking theirs
# when its tab reports neither a file, a block nor a failure.
DOWNLOAD_TURN_SECONDS = 15.0
# Patched by tests that want the waits to pass without sleeping.
_now = time.monotonic
# One gate batch at a time: they share the browser extension's single work window.
_BATCH_LOCK = threading.Lock()


class _NeedsPerson(GateManualActionRequired):
    """A step the driver cannot finish alone: a login, a CAPTCHA, an unknown page."""


class _KnownManualStep(_NeedsPerson):
    """A visible sign-in or CAPTCHA, with no lost click reply."""


@dataclass(frozen=True)
class _Slide:
    """The current step slide, with what it was when it was looked at.

    A locator resolves afresh on every use, so the kind and group
    are read once here; after the step the page's current slide is compared
    against ``group`` to see that it moved on.
    """

    locator: Any
    kind: str
    group: str


@dataclass
class _Gate:
    """One row's gate page while its steps are walked, with the checks each action on it passes."""

    context: Any
    page: Any
    key: str
    site: str | None
    watch: "_TabWatch"
    landing: str | None = None

    def bind_page(self) -> None:
        actual = str(self.page.url)
        if not _valid_gate_landing(actual, self.site):
            raise GateProtocolChanged(f"{self.site} redirected outside its canonical hosts")
        if self.watch.attended:
            self.watch.reserve(self.key, actual)  # what a person presses here is never seen
        self.landing = actual

    def check_page(self) -> None:
        if str(self.page.url) != self.landing:
            raise GateProtocolChanged("The gate page changed before a browser action")

    def check_cancelled(self) -> None:
        if is_cancelled(self.watch.cancel):
            raise GateManualActionRequired(CANCELLED)

    def guard(self, *, profile: bool = False) -> None:
        """What must hold before any action on the page."""

        self.check_page()
        self.check_cancelled()
        if self.watch.config is not None:
            check_gate_action(self.watch.config, social=True, profile=profile)

    def on_write(self) -> None:
        """Called right before an action the gate may count: from here the row never runs again."""

        self.check_cancelled()
        self.watch.reserve(self.key, self.landing)
        self.check_page()
        self.check_cancelled()
        self.watch.dispatched.add(self.key)

    def press(self, control: Any) -> None:
        self.guard()
        self.on_write()
        control.click(**_CLICK)


def _drive_gate_steps(gate: _Gate) -> Generator[None, None, bool]:
    """Walk the gate's step slides the way a fan does, then press its Download.

    Only elements on the Hypeddit page are ever clicked. A follow or like
    link opens the provider's page in a popup, which is closed unread; a
    Connect opens the provider's login popup, which is waited out. With
    ``attended`` a person is at the window, so that wait lasts
    ``PROVIDER_WAIT_SECONDS`` and is announced through ``status``; without
    one it lasts ``UNATTENDED_PROVIDER_SECONDS`` before ``_NeedsPerson``
    says who wants the person. False means the page did not look like a gate
    this knows: the caller then just watches for a download, as it always has.
    """

    page = gate.page
    gate.guard()
    if not hasattr(page, "locator"):
        return False
    start = page.locator(GATE_START_BUTTON).first
    if start.is_visible():
        gate.guard()
        start.click(timeout=15_000)  # Reveals the slides. The actual download is a separate control.
    slide = _current_slide(page)
    if slide is None:
        return False
    for _ in range(MAX_GATE_STEPS):
        gate.check_cancelled()
        gate.guard()
        kind = slide.kind
        if kind == DIRECT_STEP:
            return (yield from _click_gate_download(gate))
        if kind in GATE_CONNECT_STEPS:
            if getattr(gate.context, "offscreen", False) and kind != "sp":
                # a provider login is a popup window; offscreen, only Spotify's opens (as a background tab)
                raise _NeedsPerson("the gate wants a provider login (Connect)")
            before = list(gate.context.pages)
            connect = slide.locator.locator(GATE_CONNECT_BUTTON).first
            gate.on_write()
            connect.click(**_CLICK)
            yield from _wait_for_provider(gate, before)
        elif kind == "email":
            _share_email(gate, slide.locator)
        elif kind in CLICK_THROUGH_STEPS:
            _click_through(gate, slide.locator)
        else:
            raise _NeedsPerson(f"the gate's {kind or 'next'} step is not one this program knows")
        slide = _next_slide(gate, slide)
    raise _NeedsPerson("the gate did not reach its download button")


def _current_slide(page: Any) -> _Slide | None:
    slides = page.locator(GATE_CURRENT_SLIDE)
    if not slides.count():
        return None
    first = slides.first
    classes = str(first.get_attribute("class") or "").split()
    kind = next((name for name in classes if name in STEP_KINDS), "")
    return _Slide(first, kind, str(first.get_attribute("data-group") or ""))


def _step_name(kind: str) -> str:
    return GATE_CONNECT_STEPS.get(kind, kind or "next")


def _next_slide(gate: _Gate, slide: _Slide) -> _Slide:
    """The slide after ``slide`` once the page has moved on, within STEP_SETTLE_SECONDS."""

    deadline = _now() + STEP_SETTLE_SECONDS
    while _now() < deadline:
        gate.check_cancelled()
        current = _current_slide(gate.page)
        if current is not None and current.group != slide.group:
            return current
        if slide.kind == "email" and gate.page.locator(GATE_CAPTCHA).first.is_visible():
            raise _KnownManualStep("the gate wants a CAPTCHA solved")
        gate.page.wait_for_timeout(250)
    raise _NeedsPerson(f"the {_step_name(slide.kind)} step did not clear")


def _click_through(gate: _Gate, slide: Any) -> None:
    """Fill the slide's comment if it has one, tick its follow/like links, closing the pages they
    open, then Next."""

    comment = slide.locator(GATE_COMMENT_INPUT)
    if comment.count():
        gate.guard()
        comment.first.fill(config_or_default(gate.watch.config).random_comment())
    actions = slide.locator(GATE_PENDING_ACTION)
    before = list(gate.context.pages)
    for _ in range(MAX_GATE_STEPS):
        if not actions.count():
            break
        gate.press(actions.first)
        _close_popups(gate, before, wait=True)
    gate.press(slide.locator(GATE_NEXT_BUTTON).first)
    _close_popups(gate, before, wait=False)


def _close_popups(gate: _Gate, before: list[Any], *, wait: bool) -> None:
    """Close the pages the gate opened since ``before``; with ``wait``, give one
    up to POPUP_GRACE_SECONDS to reach the client first."""

    started = _now()
    while True:
        popups = _popups_of(gate, before)
        for popup in popups:
            with suppress(Exception):
                popup.close()
        if popups or not wait or _now() - started >= POPUP_GRACE_SECONDS:
            return
        gate.page.wait_for_timeout(250)


def _share_email(
    gate: _Gate, slide: Any,
    form: tuple[str, str | None, str] = (GATE_EMAIL_INPUT, GATE_NAME_INPUT, GATE_EMAIL_SUBMIT),
    consent: str | None = None,
) -> None:
    """Fill the gate's email form (email, name, submit selectors) from the profile and send it."""

    email_input, name_input, submit_button = form
    config = gate.watch.config
    gate.guard()
    email, name = (_gate_email(config), _gate_name(config)) if config is not None else (None, None)
    if not email:
        raise _NeedsPerson("the gate wants an email address and the profile has none")
    if name_input and slide.locator(name_input).count():
        if not name:
            raise _NeedsPerson("the gate wants a name and the profile has none")
        slide.locator(name_input).first.fill(name)
    slide.locator(email_input).first.fill(email)
    if consent and slide.locator(consent).count():
        slide.locator(consent).first.click(**_CLICK)  # the page's own box: ticked, nothing sent yet
    submit = slide.locator(submit_button).first
    gate.guard(profile=True)
    if (email, name) != (_gate_email(config), _gate_name(config)):
        raise GateProfileRequired("The gate profile changed before submission")
    gate.on_write()
    submit.click(**_CLICK)


def _popups_of(gate: _Gate, before: list[Any]) -> list[Any]:
    return [
        popup
        for popup in gate.context.pages
        if popup not in before and popup.opener() is gate.page and not popup.is_closed()
    ]


def _wait_for_provider(
    gate: _Gate,
    before: list[Any],
    *,
    home: Callable[[str], bool] = is_hypeddit_url,
    settled: Callable[[], bool] | None = None,
    approve: Callable[[Any], str] | None = None,
) -> Generator[None, None, bool]:
    """Wait until the provider popup (or the tab itself) is back ``home`` at the gate's site, or
    until ``settled()`` says the gate page itself moved on.

    Hypeddit's callback page tells the gate through the browser's storage the
    moment it loads, so a popup that stays home afterwards has nothing left to do and is closed
    the way a person would close it. So is any popup left once the page settled.
    With ``approve`` a popup or the tab itself on SoundCloud's consent host within the first
    ``UNATTENDED_PROVIDER_SECONDS`` is handed to it ("clicked", "off" or ""), once more after a "": the
    extension refuses, having pressed nothing, a consent page still loading after five seconds.
    """

    page, site, status, attended = gate.page, gate.site, gate.watch.status, gate.watch.attended
    limit = PROVIDER_WAIT_SECONDS if attended else UNATTENDED_PROVIDER_SECONDS
    # A blocked popup sends the tab itself, once the gate's server answered; ``settled`` tells a finished step.
    grace = POPUP_GRACE_SECONDS if settled is None else STEP_SETTLE_SECONDS
    started = _now()
    deadline = started + limit
    told = ""
    where = "the provider"
    seen = False
    returned = False
    came_home: dict[int, float] = {}
    tries: dict[int, int] = {}
    outcomes: set[str] = set()
    while _now() < deadline:
        gate.check_cancelled()
        if settled is not None and home(str(page.url)) and settled():
            _close_popups(gate, before, wait=False)
            return True
        popups = _popups_of(gate, before)
        seen = seen or bool(popups)
        for popup in popups:
            if not home(str(popup.url)):
                came_home.pop(id(popup), None)
                continue
            returned = True
            if _now() - came_home.setdefault(id(popup), _now()) >= CALLBACK_LINGER_SECONDS:
                with suppress(Exception):
                    popup.close()
        popups = [popup for popup in popups if not popup.is_closed()]
        off_host = not home(str(page.url))
        if not popups and not off_host and (seen or _now() - started >= grace):
            return returned
        if approve is not None and _now() - started < UNATTENDED_PROVIDER_SECONDS:
            for target in [*popups, page] if off_host else popups:
                if tries.get(id(target), 0) > 1 or host_of(str(target.url)) != CONSENT_HOST:
                    continue
                outcomes.add(answer := approve(target))
                tries[id(target)] = 2 if answer else tries.get(id(target), 0) + 1
                if "clicked" in outcomes:  # the callback still has to come back
                    deadline = max(deadline, _now() + UNATTENDED_PROVIDER_SECONDS)
        where = host_of(str(popups[0].url if popups else page.url)) or "the provider"
        message = f"Complete {where} in the browser window, then return to {site}"
        if attended and status is not None and message != told:
            status(message)
            told = message
        page.wait_for_timeout(250)
        yield  # Let other gates advance while this provider needs the person.
    if attended:
        raise GateManualActionRequired("provider step was not completed in time")
    if "clicked" in outcomes:  # not a safe retry: it would approve again and repeat the gate's steps
        raise _NeedsPerson(f"{site} did not confirm SoundCloud after its consent was approved or may have been")
    # Only the host is known (the extension reports no path of a provider page), and the same host serves
    # the sign-in and the "allow this app" page a signed-in fan sees.
    if "off" in outcomes:
        raise _KnownManualStep(f"{where} wants you to sign in or to allow {site}; turn on SoundCloud approval "
                               f"in the dj-digger browser extension's panel or options to let it allow {site} for you")
    raise _KnownManualStep(f"{where} wants you to sign in or to allow {site}")


class _DownloadTurn:
    """One gate's download click in flight at a time (plan D5).

    The extension attributes a file to the tab that had just fetched it, and
    Hypeddit refuses the next gate while the previous download's cookie is
    set, so a click waits its turn. The turn is held from the click until
    that row's tabs report a file, a block or a failure, or
    ``DOWNLOAD_TURN_SECONDS`` pass.
    """

    def __init__(self) -> None:
        self.holder: str | None = None
        self.since = 0.0

    def acquire(self, gate: _Gate) -> Generator[None, None, None]:
        while self.holder not in (None, gate.key) and _now() - self.since < DOWNLOAD_TURN_SECONDS:
            gate.check_cancelled()
            gate.page.wait_for_timeout(250)
            yield  # Let the gate that holds the turn advance.
        self.holder, self.since = gate.key, _now()

    def release(self, key: str) -> None:
        if self.holder == key:
            self.holder = None


def _click_gate_download(
    gate: _Gate, selector: str = HYPEDDIT_DOWNLOAD_BUTTON, cookie: str | None = GATE_DOWNLOAD_COOKIE,
) -> Generator[None, None, bool]:
    """Press the gate's Download once it is this row's turn."""

    button = gate.page.locator(selector).first
    if not button.is_visible():
        raise _NeedsPerson("the gate's download button is not where it was")
    yield from gate.watch.turn.acquire(gate)
    try:
        gate.guard()
        if cookie:
            gate.page.context.clear_cookies(name=cookie)
        gate.page.announce_download()
        gate.press(button)
        return True
    except BaseException:
        gate.watch.turn.release(gate.key)
        raise


def _settle(gate: _Gate, moved: Callable[[], bool], seconds: float, stuck: str) -> Generator[None, None, None]:
    """Wait until ``moved()``, at most ``seconds``, letting the batch's other gates advance."""

    deadline = _now() + seconds
    while not moved():
        gate.check_cancelled()
        if _now() >= deadline:
            raise _NeedsPerson(stuck)
        gate.page.wait_for_timeout(250)
        yield


def _connect_soundcloud(
    gate: _Gate, *, button: str, comment: str, home: Callable[[str], bool], settled: Callable[[], bool],
) -> Generator[None, None, None]:
    """Fill the step's comment if it has one, press the gate's own Connect and wait its OAuth popup out,
    letting the extension allow the gate's app on SoundCloud's consent page when it may."""

    page, site, config = gate.page, gate.site, gate.watch.config

    def approve(target: Any) -> str:
        access = _soundcloud_approval()
        if access != "on":
            return access
        if target is page:
            # The tab itself went to SoundCloud, so it is off its bound gate page (and was written from by the
            # Connect already); the extension checks the way it came there.
            gate.check_cancelled()
            if config is not None:
                check_gate_action(config, social=True)
        else:
            gate.guard()
            gate.on_write()
        try:
            target.approve_soundcloud(CONSENT_GATE_HOSTS[site])
        except webpage.PageError as exc:
            # the extension's fixed reason (no URL, no account): which of its checks a live run failed
            LOGGER.info("Gate %s: SoundCloud consent not approved (%s: %s)", site, log_safe_text(exc.code)[:40],
                        log_safe_text(str(exc))[:120])
            if exc.code not in CONSENT_REFUSALS:
                return "clicked"  # a timeout or a lost reply may follow the press: never press again
            return "off" if exc.code == "no_permission" else ""
        LOGGER.info("Gate %s: SoundCloud consent approved", site)
        return "clicked"

    if page.locator(comment).count():
        gate.guard()
        page.locator(comment).first.fill(config_or_default(config).random_comment())
    before = list(gate.context.pages)
    try:
        gate.press(page.locator(button).first)
    except webpage.PageError as exc:
        if exc.code != "unconfirmed":
            raise
        # The click took the tab away before the extension could answer: never repeated, the wait tells.
    yield from _wait_for_provider(gate, before, home=home, settled=settled, approve=approve)


def _click_each(gate: _Gate, selector: str) -> None:
    """Click what ``selector`` still finds, one at a time, closing the pages the clicks open unread."""

    before = list(gate.context.pages)
    for _ in range(2 * MAX_GATE_STEPS):
        pending = gate.page.locator(selector)
        if not pending.count():
            break
        gate.press(pending.first)
        _close_popups(gate, before, wait=False)
    _close_popups(gate, before, wait=False)


def _gaterush_home(url: str) -> bool:
    """Back at GateRush: any of its pages but its sign-in's start, which is on its way to SoundCloud."""

    return browser_gate_site(url) == "GateRush" and urllib.parse.urlsplit(url).path.rstrip("/") != "/auth/soundcloud"


def _drive_gaterush_steps(gate: _Gate) -> Generator[None, None, bool]:
    """Walk a GateRush gate's steps the way a fan does, then press its Download (see GATERUSH_STEP)."""

    page = gate.page

    def done() -> bool:
        return bool(page.locator(GATERUSH_DOWNLOAD).first.is_visible())

    for _ in range(MAX_GATE_STEPS):
        gate.guard()
        if done():
            return (yield from _click_gate_download(gate, GATERUSH_DOWNLOAD, cookie=None))
        progress = page.locator(GATERUSH_PROGRESS).first
        if not progress.count():
            return False
        before = progress.get_attribute("aria-valuenow")

        def moved(before=before) -> bool:
            return done() or page.locator(GATERUSH_PROGRESS).first.get_attribute("aria-valuenow") != before

        if page.locator(GATERUSH_SKIP).count():
            gate.guard()
            page.locator(GATERUSH_SKIP).first.click(**_CLICK)  # the server does not wait for it
        elif page.locator(GATERUSH_EMAIL).count():
            _share_email(gate, page, (GATERUSH_EMAIL, GATERUSH_NAME, GATERUSH_EMAIL_SUBMIT))
        elif page.locator(GATERUSH_CONNECT).count():
            yield from _connect_soundcloud(gate, button=GATERUSH_CONNECT, comment=GATERUSH_COMMENT,
                                           home=_gaterush_home, settled=moved)
        elif page.locator(GATERUSH_FOLLOW).count():
            _click_each(gate, GATERUSH_FOLLOW)
        else:
            raise _NeedsPerson("the gate's step is not one this program knows")
        yield from _settle(gate, moved, STEP_SETTLE_SECONDS, "the gate's step did not clear")
    raise _NeedsPerson("the gate did not reach its download")


def _droploud_home(url: str) -> bool:
    return browser_gate_site(url) == "Droploud"


def _drive_droploud_steps(gate: _Gate) -> Generator[None, None, bool]:
    """Walk a Droploud gate card by card the way a fan does, then press its Download (see DROPLOUD_TITLE)."""

    page = gate.page

    def read() -> tuple:
        title = page.locator(DROPLOUD_TITLE)
        text = str(title.first.inner_text(timeout=2_000)).strip() if title.count() else ""
        return (text, *(page.locator(part).count() for part in (DROPLOUD_EMAIL, DROPLOUD_CONNECT, DROPLOUD_HONOR_OPEN)))

    def card() -> tuple:
        """The card shown now; read twice, so never half of one card and half of the next."""
        seen = read()
        while (again := read()) != seen:
            seen = again
        return seen

    shown: list[tuple] = []

    def moved() -> bool:
        """On a card not seen yet: back from SoundCloud the page starts at its first card again, until its
        server says what is done."""
        try:
            now = card()
        except webpage.PageError:
            return False  # the tab is just leaving for SoundCloud or coming back
        return bool(now[0]) and now not in shown

    with suppress(_NeedsPerson):  # without the sign the page had its time to start anyway
        yield from _settle(gate, lambda: bool(page.locator(DROPLOUD_READY).count()), STEP_SETTLE_SECONDS,
                           "the gate's next step did not clear")
        first = card()  # a gate begun earlier skips ahead once its server answers
        yield from _settle(gate, lambda: card() != first, DROPLOUD_RESUME_SECONDS,
                           "the gate's next step did not clear")
    for _ in range(MAX_GATE_STEPS):
        gate.guard()
        before = card()
        shown.append(before)
        title, email, connect, links = before
        seconds = STEP_SETTLE_SECONDS

        if title == DROPLOUD_UNLOCKED:
            return (yield from _click_gate_download(gate, DROPLOUD_DOWNLOAD, cookie=None))
        if title in DROPLOUD_REPOST:
            raise _KnownManualStep("Droploud wants the track reposted on SoundCloud by hand")
        if title == DROPLOUD_CREATOR:
            raise _KnownManualStep("Droploud gives no downloads to creator accounts")
        if email:  # also the gate's first card when it has an email step
            _share_email(gate, page, (DROPLOUD_EMAIL, None, DROPLOUD_EMAIL_SUBMIT), DROPLOUD_CONSENT)
        elif connect:
            yield from _connect_soundcloud(gate, button=DROPLOUD_CONNECT, comment=DROPLOUD_COMMENT,
                                           home=_droploud_home, settled=moved)
            seconds = DROPLOUD_SETTLE_SECONDS
        elif links or page.locator(DROPLOUD_HONOR_DONE).count():
            _click_each(gate, DROPLOUD_HONOR_OPEN)
            if page.locator(DROPLOUD_HONOR_BLOCKED).count():
                raise _NeedsPerson("the gate's link did not open")
            opened = card()  # the opened links changed the card already; only the next step counts
            gate.press(page.locator(DROPLOUD_HONOR_DONE).first)
            yield from _settle(gate, lambda opened=opened: card() != opened, seconds,
                               f"the gate's {title or 'next'} step did not clear")
            continue
        elif page.locator(DROPLOUD_SKIP).count():
            gate.press(page.locator(DROPLOUD_SKIP).first)
        elif page.locator(DROPLOUD_REVEAL).count():
            gate.guard()
            page.locator(DROPLOUD_REVEAL).first.click(**_CLICK)  # reveals the steps; sends nothing
        elif title == DROPLOUD_CONNECTED:
            seconds = DROPLOUD_SETTLE_SECONDS  # the server is still running the SoundCloud actions
        elif card() != before:
            continue  # it changed while the driver looked for its controls
        else:
            raise _NeedsPerson("the gate's step is not one this program knows")
        yield from _settle(gate, moved, seconds, f"the gate's {title or 'next'} step did not clear")
        if connect:
            gate.bind_page()  # Droploud takes the tab itself through SoundCloud when its popup is blocked
    raise _NeedsPerson("the gate did not reach its download")


_STEP_DRIVERS = {"Hypeddit": _drive_gate_steps, "GateRush": _drive_gaterush_steps, "Droploud": _drive_droploud_steps}


def _gate_email(config: Any | None) -> str | None:
    """The address the gate's email slide gets, or None while it is the placeholder."""

    config = config_or_default(config)
    return str(config.user_email) if config.has_real_email() else None


def _gate_name(config: Any | None) -> str | None:
    """The name the gate's email slide gets, or None while it is the placeholder."""

    name = str(config_or_default(config).user_name).strip()
    return name if name and name != DEFAULT_NAME else None


def _valid_gate_landing(url: str, site: str | None) -> bool:
    if site is None or not is_fetchable(url) or browser_gate_site(url) != site:
        return False
    parts = urllib.parse.urlsplit(url)
    try:
        return parts.port in (None, 443 if parts.scheme == "https" else 80)
    except ValueError:
        return False


def _screen_batch(
    items: list[tuple[Any, str]], cancel: Any
) -> tuple[dict[str, tuple[Any, str]], dict[str, GateError], bool]:
    """Rows worth opening, rows refused before any browser starts, and whether
    the whole batch was cancelled before it began."""

    keyed = {track.key: (track, url) for track, url in items}
    if is_cancelled(cancel):
        return {}, {}, True
    failures = {
        key: GateProtocolChanged("Refusing an unsafe gate browser URL")
        for key, (_track, url) in keyed.items()
        if not _valid_gate_landing(url, browser_gate_site(url))
    }
    pending = {key: value for key, value in keyed.items() if key not in failures}
    return pending, failures, False


class _TabWatch:
    """Binds each tab's download event back to the row that opened the tab.

    A provider popup belongs to the tab that opened it, so its download is
    that tab's too; a tab nobody here opened is not watched at all. Ownership
    comes only from the page an event arrived on: the extension reports just the
    downloads it attributed to one of this batch's tabs, and nothing here guesses
    for the rest. A row the hidden browser could not finish is ``deferred`` with
    the reason, settled for that pass and opened again in front of a person.
    """

    def __init__(
        self,
        pending: dict[str, tuple[Any, str]],
        directory: Path,
        cancel: Any,
        failures: dict[str, GateError],
        config=None,
        *,
        social: bool = True,
        status: StatusCallback | None = None,
        bind: BindCallback | None = None,
        progress: Callable[[int], None] | None = None,
    ) -> None:
        self.progress = progress
        self.social = social
        self.status = status
        self.config = config
        self.bind = bind
        self.pending = pending
        self.scope = set(pending)  # the rows of the running pass (offscreen: one gate at a time)
        self.directory = directory
        self.cancel = cancel
        self.failures = failures
        self.completed: dict[str, Path] = {}
        self.deferred: dict[str, str] = {}
        self.unsure: set[str] = set()  # deferred by an error rather than by a step that wants a person
        self.dispatched: set[str] = set()
        self.reserved: set[tuple[str, str | None]] = set()
        self.tabs: dict[str, Any] = {}  # each row's own tab; its popups are only owned
        self.turn = _DownloadTurn()
        # Set by each pass: whether it runs offscreen and who is at the window.
        self.offscreen = False
        self.attended = False
        self._watched: set[int] = set()
        self._owners: dict[int, str] = {}

    def reserve(self, key: str, url: str | None) -> None:
        """With ``bind``, hold this gate address before anything can be sent to it."""

        if self.bind is None:
            return
        # Where it landed goes first: a refusal there must come before the link itself counts as used.
        for address in dict.fromkeys((url, self.pending[key][1])):
            if (key, address) in self.reserved:
                continue
            try:
                self.bind(key, address)
            except Cancelled:
                raise
            except Exception:
                raise GateUnavailable("The browser gate address is held or could not be reserved") from None
            self.reserved.add((key, address))

    def settled(self, key: str) -> bool:
        return key in self.completed or key in self.failures or key in self.deferred

    def done(self) -> bool:
        return all(self.settled(key) for key in self.scope)

    def label(self, key: str) -> str:
        track, _url = self.pending[key]
        return str(getattr(track, "label", None) or key)

    def unconfirmed(self, key: str, reason: str) -> None:
        self.deferred.pop(key, None)
        self.unsure.discard(key)
        if key not in self.completed:
            self.failures.setdefault(key, GateEffectUnknown(f"{reason}; a gate action may already have been sent"))

    def take_deferred(self) -> dict[str, str]:
        if self.bind is not None:
            for key in self.dispatched & self.deferred.keys():
                self.unconfirmed(key, self.deferred[key])
        reasons, self.deferred = self.deferred, {}
        return reasons

    def save(self, key: str, download: Any) -> None:
        self.turn.release(key)
        if self.settled(key) or is_cancelled(self.cancel):
            return
        from .. import files

        track, _url = self.pending[key]
        try:
            self.completed[key] = files.save_browser_download(
                download, track, self.directory, self.cancel
            )
        except Cancelled:
            return
        except Exception as exc:
            self.failures[key] = GateDownloadError(str(exc))
            self.failures[key].__cause__ = exc  # tells a full disk from a bad file (services/downloads.py)
        else:
            if self.progress:
                self.progress(len(self.completed))

    def blocked(self, key: str, item: Any) -> None:
        """The browser would not take the download by itself (a "where to save"
        dialog or an unsafe-file warning); it is never accepted automatically.
        Hidden, the row waits for the window; at the window it is reported."""

        self.turn.release(key)
        if self.settled(key) or is_cancelled(self.cancel):
            return
        reason = str(item.get("reason") or "") if isinstance(item, dict) else ""
        why = (
            "the browser is asking where to save the download"
            if reason == "save_as_dialog"
            else "the browser flagged the download as unsafe"
        )
        if self.bind is not None:
            self.unconfirmed(key, f"{why}; nothing was kept")
            return
        if not self.attended:
            self.deferred[key] = why
            return
        if self.status is not None:
            self.status(f"{self.label(key)}: {why}; nothing was kept")
        self.failures[key] = GateManualActionRequired(f"{why}; nothing was kept")

    def download_failed(self, key: str, item: Any) -> None:
        self.turn.release(key)
        if self.settled(key) or is_cancelled(self.cancel):
            return
        error = str(item.get("error") or "") if isinstance(item, dict) else ""
        if not re.fullmatch(r"[A-Z_]{1,60}", error):
            error = "interrupted"
        self.failures[key] = GateDownloadError(
            f"the browser could not finish the download: {error}"
        )

    def watch(self, page: Any, key: str) -> None:
        marker = id(page)
        if marker in self._watched:
            return
        self._watched.add(marker)
        self._owners[marker] = key
        page.on("download", lambda download, owner=key: self.save(owner, download))
        page.on("download_blocked", lambda item, owner=key: self.blocked(owner, item))
        page.on("download_failed", lambda item, owner=key: self.download_failed(owner, item))
        page.on("popup", lambda popup, owner=key: self.watch(popup, owner))

    def watch_popup(self, page: Any) -> None:
        if (key := self._owners.get(id(page.opener()))) is not None:
            self.watch(page, key)

    def open_tabs(self, context: Any) -> list[Any]:
        return [page for page in context.pages if id(page) in self._owners and not page.is_closed()]

    def fail_unsettled(self, reason: str, waiting: Collection[str] = ()) -> None:
        for key in self.scope:
            if not self.settled(key) and key not in waiting:
                if key in self.dispatched:
                    self.unconfirmed(key, reason)
                else:
                    self.failures[key] = GateManualActionRequired(reason)

    def fail_deferred(self, reason: str) -> None:
        for key in self.deferred:
            self.failures.setdefault(key, GateManualActionRequired(reason))
        self.deferred.clear()

    def result(self, cancelled: bool) -> HypedditBrowserBatchResult:
        return HypedditBrowserBatchResult(
            completed=tuple(self.completed.items()),
            failures=tuple(self.failures.items()),
            cancelled=cancelled,
        )


def _open_gate_tabs(
    context: Any, pending: dict[str, tuple[Any, str]], watch: _TabWatch
) -> list[tuple[str, Any]]:
    """One watched tab per row, every one created before the first navigation.

    A slow page therefore cannot serialize the user's whole queue into one
    short-lived window per track. A row that already has its tab (the visible
    pass after a hidden one) is pointed at its gate again in place. Navigation
    stops early when the batch is cancelled; ``_await_downloads`` then records
    the cancellation.
    """

    spare = [page for page in context.pages if id(page) not in watch._owners]
    pages: list[tuple[str, Any]] = []
    for key in pending:
        page = watch.tabs.get(key)
        if page is None or page.is_closed():
            page = spare.pop(0) if spare else context.new_page()
            watch.watch(page, key)
            watch.tabs[key] = page
        pages.append((key, page))

    for key, page in pages:
        if is_cancelled(watch.cancel):
            break
        _goto_gate(page, key, watch)
    return pages


def _goto_gate(page: Any, key: str, watch: _TabWatch) -> None:
    _track, url = watch.pending[key]
    site = browser_gate_site(url)
    if url.startswith("http://"):  # the extension opens https only; the gate sites redirect there anyway
        url = "https://" + url.removeprefix("http://")
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        if not _valid_gate_landing(str(page.url), site):
            watch.failures[key] = GateProtocolChanged(f"{site} redirected outside its canonical hosts")
    except Exception as exc:
        LOGGER.info("Gate %s page did not open: %s %s", site, type(exc).__name__, log_safe_text(exc)[:200])
        if watch.offscreen:  # nothing was seen of the page: a real window gets to try
            watch.deferred[key] = "the hidden browser could not open the gate"
        else:
            watch.failures[key] = GateBrowserPageFailed(f"{site} did not load in the browser")


def _close_settled_tabs(context: Any, watch: _TabWatch) -> None:
    """Between the hidden and the visible pass: close the tabs of rows that are
    settled, and every popup, so the window shows only what still needs a person."""

    for page in list(context.pages):
        key = watch._owners.get(id(page))
        if key is None or page.is_closed():
            continue
        if watch.settled(key) or page is not watch.tabs.get(key):
            with suppress(Exception):
                page.close()


def _drive_tab(
    context: Any,
    key: str,
    page: Any,
    watch: _TabWatch,
) -> Generator[None, None, bool]:
    """Drive one tab's steps. True when the batch was cancelled meanwhile.

    An unconfirmed dispatch ends the row. A safe deferral can try again
    before a person, with a fresh landing check.
    """

    _track, url = watch.pending[key]
    site = browser_gate_site(url)
    gate = _Gate(context, page, key, site, watch)
    try:
        if site == "Hypeddit" and _on_hot_or_not(page):
            # The first visit after a download sometimes goes to the poll instead.
            if is_cancelled(watch.cancel):
                return True
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            if watch.settled(key):
                return False
            if _on_hot_or_not(page):
                raise _NeedsPerson("Hypeddit returned to its poll instead of the gate")
        gate.bind_page()
        # Without social steps the driver never starts: the page is only watched for a download.
        if not (watch.social and (yield from _STEP_DRIVERS[site](gate))) and not watch.attended:
            raise _NeedsPerson("the gate page has no step controls this program knows")
    except (GateSocialActionsDisabled, GateProfileRequired) as exc:
        if key not in watch.completed:
            watch.failures.setdefault(key, exc)
    except Exception as exc:
        watch.turn.release(key)
        if isinstance(exc, Cancelled) or is_cancelled(watch.cancel) or (
            isinstance(exc, GateManualActionRequired) and str(exc) == CANCELLED
        ):
            return True
        reason = str(exc) if isinstance(exc, _NeedsPerson) else "The browser did not confirm the gate step"
        if not isinstance(exc, _NeedsPerson):  # what the generic reason stands for, for the log alone
            LOGGER.info("Gate %s step stopped: %s %s", site, type(exc).__name__, log_safe_text(exc)[:200])
        if key in watch.dispatched and (watch.bind is not None or not isinstance(exc, _KnownManualStep)):
            watch.unconfirmed(key, reason)
        elif isinstance(exc, (GateProtocolChanged, GateUnavailable)):
            watch.failures[key] = exc
        elif watch.attended:
            if watch.status is not None:
                watch.status(f"{watch.label(key)}: {reason}; finish it in the browser window")
        else:
            watch.deferred[key] = reason
            if not isinstance(exc, _NeedsPerson):
                watch.unsure.add(key)  # a slow page or a missed control, not a login: worth one more go
    return False


def _on_hot_or_not(page: Any) -> bool:
    url = str(page.url)
    return is_hypeddit_url(url) and urllib.parse.urlsplit(url).path.startswith("/hot-or-not/")


_TAB_CLOSED = "browser tab closed before the download finished"


def _drive_tabs(
    context: Any,
    pages: list[tuple[str, Any]],
    watch: _TabWatch,
) -> bool:
    """Round-robin every unsettled tab's driver until each is done. True if cancelled."""

    # The adapter dispatches events on its owning thread. Suspended drivers retain their
    # current step and popup so round-robin polling never repeats a Connect.
    drivers = {key: _drive_tab(context, key, page, watch)
               for key, page in pages if not watch.settled(key)}
    while drivers:
        for key, driver in list(drivers.items()):
            if is_cancelled(watch.cancel):
                return True
            if watch.settled(key):
                del drivers[key]
                continue
            try:
                next(driver)
            except StopIteration as finished:
                del drivers[key]
                if finished.value:
                    return True
    return False


def _settle_wait(context: Any, watch: _TabWatch, time_limit: float | None) -> str | None:
    """Wait for every row to settle; why the rest failed, or None if cancelled."""

    deadline = None if time_limit is None else _now() + time_limit
    while not watch.done():
        if is_cancelled(watch.cancel):
            return None
        if deadline is not None and _now() >= deadline:
            return "the browser download did not finish in time"
        try:
            open_pages = watch.open_tabs(context)
        except Exception:
            break
        watch.fail_unsettled(_TAB_CLOSED, {watch._owners[id(page)] for page in open_pages})
        if not open_pages or watch.done():
            break
        try:
            open_pages[0].wait_for_timeout(250)
        except Exception:
            # A closed tab rejects its wait even while other gates remain open.
            # Recheck ownership so a surviving popup can still finish its track.
            if open_pages[0].is_closed():
                continue
            break
    return _TAB_CLOSED


def _await_downloads(
    context: Any,
    pages: list[tuple[str, Any]],
    watch: _TabWatch,
    *,
    time_limit: float | None,
) -> bool:
    """Drive each tab's steps, then wait for every row to settle. True if cancelled.

    The wait ends when every row has a file or a failure, when the person
    closes the last watched tab, when the batch is cancelled, or - with a
    ``time_limit`` in seconds, counted from the end of the driving - when it
    runs out.
    """

    if _drive_tabs(context, pages, watch):
        return True
    reason = _settle_wait(context, watch, time_limit)
    if reason is None:
        return True
    watch.fail_unsettled(reason)
    return False


def _browser_pass(
    context: Any,
    watch: _TabWatch,
    rows: dict[str, tuple[Any, str]],
    *,
    hidden: bool,
    time_limit: float | None,
) -> bool:
    """See ``rows`` through in the batch's one work window, hidden or shown.

    True when the batch was cancelled. A hidden pass always has a time limit:
    nobody can close its tabs. Browser failures propagate to the batch, a lost link
    included: what the pass then deferred or failed was the link, not the gate.
    """

    watch.attended, watch.scope = not hidden, set(rows)
    watch.offscreen = bool(getattr(context, "offscreen", False))
    watch.turn.holder = None
    before = set(watch.failures)
    pages = _open_gate_tabs(context, rows, watch)
    cancelled = _await_downloads(
        context, pages, watch,
        time_limit=PROVIDER_WAIT_SECONDS if hidden else time_limit,
    )
    lost = getattr(context, "lost", None)
    if lost is not None and not cancelled:
        for key in rows:
            watch.deferred.pop(key, None)
            if key not in before:
                watch.failures.pop(key, None)
        raise lost
    return cancelled


def _window_batch(
    context: Any,
    watch: _TabWatch,
    pending: dict[str, tuple[Any, str]],
    *,
    time_limit: float | None,
    attend: AttendCallback | None = None,
) -> bool:
    """The whole batch in one hidden work window, then the same window shown for what it deferred
    (plan W3). True when cancelled."""

    cancelled = _browser_pass(
        context, watch, pending,
        hidden=True, time_limit=None,
    )
    if not watch.deferred or cancelled:
        return cancelled
    reasons = watch.take_deferred()
    if not _attended(watch, reasons, attend):
        return is_cancelled(watch.cancel)
    _close_settled_tabs(context, watch)
    context.show()
    return _browser_pass(
        context, watch, {key: pending[key] for key in reasons},
        hidden=False, time_limit=time_limit,
    )


def _browser_batch(
    watch: _TabWatch,
    pending: dict[str, tuple[Any, str]],
    *,
    time_limit: float | None,
    attend: AttendCallback | None = None,
) -> bool:
    """Run the hidden pass and, for what it deferred, the visible one. True when cancelled.

    The hidden pass runs offscreen where the browser can (Chromium: no window at all), else in a
    hidden work window. What it deferred is carried on in a window the person can see: the same
    window, shown (plan W3), or - after the offscreen pass, which cannot be shown - a new one whose
    tabs open the deferred rows' gates again.
    """

    try:
        pending = _without_sites_the_extension_lacks(watch, pending)
        framed = {key: row for key, row in pending.items() if browser_gate_site(row[1]) in FRAMED_SITES}
        if _framed_batch(watch, framed, pending, time_limit=time_limit, attend=attend):
            return True
        # The gates that refuse frames, in one hidden work window, shown for what it deferred (unless
        # Firefox's window pass above already took them).
        windowed = {key: row for key, row in pending.items() if key not in framed and not watch.settled(key)}
        if not windowed or is_cancelled(watch.cancel):
            return is_cancelled(watch.cancel)
        with webpage.session(visible=False) as context:
            context.on("page", watch.watch_popup)
            return _window_batch(
                context, watch, windowed,
                time_limit=time_limit, attend=attend,
            )
    except ExtensionMissing as exc:
        LOGGER.warning("Gate batch: no browser extension connected: %s", log_safe_text(exc))
        error = GateBrowserLost(
            str(exc) if str(exc) == SITE_ACCESS
            else f"{exc}. Connect the dj-digger browser extension in your browser, then try again"
        )
    except AutomationError as exc:
        LOGGER.warning("Gate batch: the browser link failed: %s", log_safe_text(exc))
        error = GateBrowserLost(str(exc))
    # The window is gone: nothing unfinished (deferred rows included) can continue.
    watch.deferred.clear()
    for key in pending:
        if key not in watch.completed and key not in watch.failures:
            if key in watch.dispatched:
                watch.unconfirmed(key, "The browser lost its connection after a gate action")
            else:
                watch.failures[key] = error
    return False


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text)[:3])


def _soundcloud_approval() -> str:
    """"on" when the connected extension may press Allow on SoundCloud's consent page, "off" when its
    SoundCloud approval is not turned on, "" when it is too old for that or gone. Read before each
    use: the person may turn it on while a batch runs."""

    try:
        if _version(webpage.extension_version()) < CONSENT_SINCE_EXTENSION:
            return ""
        return "on" if webpage.soundcloud_consent() else "off"
    except AutomationError:
        return ""


def _without_sites_the_extension_lacks(
    watch: _TabWatch, pending: dict[str, tuple[Any, str]],
) -> dict[str, tuple[Any, str]]:
    """``pending`` less the rows whose gate site the connected extension is too old to open; those
    fail at once, saying which version to update to, and nothing is opened for them."""

    needed = {key: SITES_SINCE_EXTENSION[site] for key, (_track, url) in pending.items()
              if (site := browser_gate_site(url)) in SITES_SINCE_EXTENSION}
    if not needed:
        return pending
    version = webpage.extension_version()
    old = {key for key, since in needed.items() if _version(version) < since}
    if old:
        LOGGER.warning("Gate batch: browser extension %s is too old for %d gate(s): %s",
                       log_safe_text(version)[:20] or "unknown", len(old),
                       ", ".join(sorted({str(browser_gate_site(pending[key][1])) for key in old})))
    for key in old:
        site = browser_gate_site(pending[key][1])
        watch.failures[key] = GateBrowserOutdated(
            f"Update the dj-digger browser extension to {'.'.join(map(str, needed[key]))} or newer: "
            f"version {log_safe_text(version)[:20] or 'unknown'} cannot open {site} gates"
        )
    return {key: row for key, row in pending.items() if key not in old}


def _framed_batch(
    watch: _TabWatch,
    framed: dict[str, tuple[Any, str]],
    pending: dict[str, tuple[Any, str]],
    *,
    time_limit: float | None,
    attend: AttendCallback | None = None,
) -> bool:
    """The gates offscreen frames can host, one offscreen document each; True when cancelled.

    Without offscreen documents (Firefox) the whole batch, ``pending``, runs in one work window.
    """

    reasons: dict[str, str] = {}
    # ponytail: one offscreen document per gate, so the gates go one after another. A page may
    # start one download by itself; Chrome's download request limiter holds the next for a
    # prompt that nobody sees in an offscreen document (all its frames are one page to it).
    for key in framed:
        for retry in (True, False):
            with webpage.session(visible=False, offscreen=True) as context:
                context.on("page", watch.watch_popup)
                if not getattr(context, "offscreen", False):  # Firefox: no offscreen documents
                    return _window_batch(
                        context, watch, pending,
                        time_limit=time_limit, attend=attend,
                    )
                if _browser_pass(
                    context, watch, {key: pending[key]},
                    hidden=True, time_limit=None,
                ):
                    return True
            # An error (a timeout on a slow page) gets a second offscreen go before a person is
            # asked; a login or a CAPTCHA does not.
            if not (retry and key in watch.unsure and key not in watch.dispatched):
                break
            watch.unsure.discard(key)
            del watch.deferred[key]
        reasons.update(watch.take_deferred())
    if not _attended(watch, reasons, attend):
        return is_cancelled(watch.cancel)
    with webpage.session(visible=True) as shown:  # the offscreen ones are closed, their tabs gone
        shown.on("page", watch.watch_popup)
        return _browser_pass(
            shown, watch, {key: pending[key] for key in reasons},
            hidden=False, time_limit=time_limit,
        )


def _attended(watch: _TabWatch, reasons: dict[str, str], attend: AttendCallback | None) -> bool:
    """Whether the deferred rows go on in a window, which is then announced; the ones the person
    skips fail with their reason."""

    if not reasons:
        return False
    count, what = len(reasons), "; ".join(sorted(set(reasons.values())))
    LOGGER.info("Gate batch: %d gate(s) need a person: %s", count, log_safe_text(what))
    if attend is not None and not attend(dict(reasons)):
        for key, reason in reasons.items():
            watch.failures.setdefault(
                key, GateManualActionRequired(f"{reason}; open the gate in the browser to finish it"))
        return False
    if is_cancelled(watch.cancel):
        return False
    for key in list(reasons):
        try:
            watch.reserve(key, watch.pending[key][1])
        except GateUnavailable as exc:
            watch.failures.setdefault(key, exc)
            del reasons[key]
    if not reasons:
        return False
    if watch.status is not None:
        watch.status(f"Opening the browser window for {count} gate{'s' if count != 1 else ''}: {what}")
    return True


def download_hypeddit_batch_in_browser(
    items: list[tuple[Any, str]],
    directory: Path,
    cancel: Any,
    *,
    social: bool = True,
    status: StatusCallback | None = None,
    config: Any | None = None,
    time_limit: float | None = None,
    attend: AttendCallback | None = None,
    bind: BindCallback | None = None,
    progress: Callable[[int], None] | None = None,
) -> HypedditBrowserBatchResult:
    """Finish every manual Hypeddit, Droploud or GateRush gate through the browser extension, hidden first.

    Each gate opens hidden and has its steps walked once. A safe deferral
    may open in a visible window. With ``bind``, the address must be reserved
    before the first control that can send data and before a window is shown,
    and a potentially submitted row never goes to a second pass. Without a ``time_limit`` (seconds)
    that window stays as long as a tab stays open. With ``attend`` nothing is
    shown until it answers True for those rows; when it answers False they fail
    with their reason instead (plan Z2).
    """

    pending, failures, cancelled = _screen_batch(items, cancel)
    if not pending:
        return HypedditBrowserBatchResult(
            failures=tuple(failures.items()), cancelled=cancelled
        )

    watch = _TabWatch(pending, directory, cancel, failures, config_or_default(config),
                      social=social, status=status, bind=bind, progress=progress)
    if not _BATCH_LOCK.acquire(blocking=False):
        error = GateUnavailable("Another browser gate batch is already running")
        watch.failures.update({key: error for key in pending})
        return watch.result(cancelled=False)
    try:
        cancelled = _browser_batch(watch, pending, time_limit=time_limit, attend=attend)
        if cancelled:
            watch.deferred.clear()
        else:
            watch.fail_deferred("browser tab closed before the download finished")
    finally:
        _BATCH_LOCK.release()

    return watch.result(cancelled)


