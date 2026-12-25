"""Bypass and resolver module for download gates (Hypeddit, Droploud, GateRush).

Extracts direct file download URLs from gate pages without requiring manual
social media login steps.
"""

import html
import json
import logging
import re
import threading
import urllib.parse
import uuid
from collections.abc import Callable
from typing import Any

import requests
from bs4 import BeautifulSoup

from ..config import AppConfig, real_name
from ..gate_models import (
    GateAuthenticationRequired,
    GateCaptchaRequired,
    GateEffectUnknown,
    GateError,
    GateGone,
    GateManualActionRequired,
    GateProfileRequired,
    GateProtocolChanged,
    GateRejected,
    GateSocialActionsDisabled,
    GateUnavailable,
    HypedditInspection,
    HypedditManifest,
    clear_gate_write,
    gate_page_observer,
    mark_gate_write,
)
from ..http import REQUEST_HEADERS, UnsafeRedirect, follow_redirects, is_fetchable
from ..links import (
    SHOP_CATEGORIES,
    host_matches,
    host_of,
    is_hypeddit_url,
    redact_url,
    store_for_url,
)
from ..store_urls import is_free_page, is_store_url

LOGGER = logging.getLogger(__name__)


def config_or_default(config: Any | None) -> Any:
    """The caller's own config when it passed one, else the one on disk.

    Callers pass their own so that editing your name and email in Settings
    reaches the gate resolvers rather than updating a second copy nobody reads.
    """

    return AppConfig() if config is None else config


def check_gate_action(config, cancel=None, *, social=False, profile=False):
    """Re-read permission immediately before the next external action."""
    from ..models import check_cancelled
    check_cancelled(cancel)
    if social and not getattr(config, "gate_social_actions", True):
        raise GateSocialActionsDisabled("Gate social actions were disabled")
    if profile and not config.has_real_email():
        raise GateProfileRequired("The gate profile no longer has an approved email")


def _identity_for(config: Any | None) -> Any:
    """The profile a gate form gets filled in with.

    Warns when it is still the placeholder: these resolvers post a name and an
    email to somebody else's server, and the artist on the other end deserves a
    contact that exists rather than a reserved .invalid address.
    """

    config = config_or_default(config)
    if not config.has_real_email():
        LOGGER.warning(
            "The gate profile still uses a placeholder address; a gate that "
            "requires email will pause before submitting it."
        )
    return config

# What a gate or a browser may hand over as a file. A direct link with one of
# these needs no resolver; a browser download without one is kept as .mp3.
DOWNLOAD_SUFFIXES = (".mp3", ".wav", ".flac", ".aiff", ".aif", ".zip")

# A gate page that answers one of these was taken down: a reason, not a job for the browser.
GONE_STATUSES = (404, 410)
GATE_GONE = "the gate page no longer exists"


def _clean_url(raw_url: str | None) -> str | None:
    """Clean and validate an extracted download URL, rejecting preview clips."""
    if not raw_url or not isinstance(raw_url, str):
        return None
    cleaned = html.unescape(raw_url.replace("\\/", "/")).strip('"\' ')
    lower = cleaned.lower()
    if "_preview" in lower or "/preview/" in lower:
        return None
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    return None


# Steps the desktop flow reports as done without calling the provider. "sp" is
# here too: Hypeddit completes its Spotify step through its own OAuth app and
# server session, so nothing this program could do with a user's own Spotify
# login would ever reach the gate - the integration that tried was removed.
CLICK_THROUGH_STEPS = frozenset(
    {"sc", "yt", "ig", "tw", "fb", "tk", "bc", "mc", "dn", "fbmsgr", "sp"}
)
PROVIDER_OAUTH_STEPS = {"dz": "Deezer", "ap": "Apple Music", "th": "Threads"}
# A step the page offers as an alternative to the social ones: a direct
# download. Chosen first whenever a group offers it.
DIRECT_STEP = "dw"
# What each kind of step costs the user when the page lets us pick between
# alternatives. Lower wins; anything above the OAuth line needs a browser.
_EMAIL_STEP_COST = 2
_OAUTH_STEP_COST = 9
# How many unlock flows may talk to one Hypeddit host at once. A politeness
# limit, not a correctness one: every flow owns its own session. It used to be
# a global reentrant lock, which serialised all four download workers behind
# whichever one was waiting on a slow page.
HYPEDDIT_FLOWS_PER_HOST = 2
_HOST_FLOW_LIMITS: dict[str, threading.BoundedSemaphore] = {}
_HOST_FLOW_LIMITS_LOCK = threading.Lock()
# How deep a chain of gates-inside-gates is followed before calling it a cycle.
MAX_NESTED_GATES = 5



def _input_fields(soup: BeautifulSoup) -> dict[str, tuple[str, ...]]:
    found: dict[str, list[str]] = {}
    for tag in soup.find_all("input"):
        name = str(tag.get("name") or tag.get("id") or "")
        if name:
            found.setdefault(name, []).append(str(tag.get("value") or ""))
    return {name: tuple(values) for name, values in found.items()}


def _first(fields: dict[str, tuple[str, ...]], name: str, default: str = "") -> str:
    return next(iter(fields.get(name, ())), default)


def _is_hidden(tag: Any) -> bool:
    for node in (tag, *tag.parents):
        if not getattr(node, "attrs", None):
            continue
        style = str(node.get("style") or "").replace(" ", "").lower()
        if (
            node.has_attr("hidden")
            or str(node.get("aria-hidden") or "").lower() == "true"
            or "display:none" in style
            or "visibility:hidden" in style
        ):
            return True
    return False


def _has_active_captcha(soup: BeautifulSoup) -> bool:
    """Find a rendered challenge, not a library used by a dormant modal."""

    return any(
        tag.name != "script" and not _is_hidden(tag)
        for tag in soup.select(".g-recaptcha, .h-captcha, .cf-turnstile, form [data-sitekey]")
    )


def _reply_requests_captcha(reply: dict[str, Any]) -> bool:
    """Recognise explicit challenge flags from the download flow reply."""

    flags = [reply.get(name) for name in ("captcha_required", "requires_captcha", "show_captcha")]
    return any(
        flag == 1 or (isinstance(flag, str) and flag.strip().lower() in {"1", "true", "yes"})
        for flag in flags
    )


def _page_anchors(landed: str, soup: BeautifulSoup, seen: set[str]):
    """Every absolute link on the page with its label, each address once.

    ``seen`` is shared with the caller so links it has already accounted for
    are not offered twice.
    """

    for anchor in soup.select("a[href]"):
        href = urllib.parse.urljoin(landed, str(anchor.get("href") or "").strip())
        if not href or href in seen:
            continue
        seen.add(href)
        yield href, anchor.get_text(" ", strip=True) or host_of(href)


def _page_links(
    landed: str, soup: BeautifulSoup
) -> tuple[list[tuple[str, str]], list[str]]:
    """Shops and nested /track gates a Hypeddit page links to."""

    shops: list[tuple[str, str]] = []
    nested: list[str] = []
    for href, label in _page_anchors(landed, soup, set()):
        if store_for_url(href) in SHOP_CATEGORIES:
            shops.append((href, label))
        elif is_hypeddit_url(href) and "/track/" in urllib.parse.urlparse(href).path:
            if href.rstrip("/") != landed.rstrip("/"):
                nested.append(href)
    return shops, nested


_GATE_DATA_RE = re.compile(r"var\s+jsonGateData\s*=\s*({.*?});", re.DOTALL)
_ADDITIONAL_FIELD_RE = re.compile(
    r"additional_[a-z0-9_]+_(?:user_id|type_array)\[\]", re.IGNORECASE
)
_ADDITIONAL_USER_ID_RE = re.compile(r"additional_([a-z0-9_]+)_user_id\[\]", re.IGNORECASE)


def _step_names(raw: str, separator: str) -> tuple[str, ...]:
    return tuple(step.strip().lower() for step in raw.split(separator) if step.strip())


def _csrf_token(soup: BeautifulSoup) -> str:
    tag = soup.find("meta", attrs={"name": "csrf-token"})
    return str(tag.get("content") or "") if tag else ""


def _external_id(text: str) -> str:
    gate_data = _GATE_DATA_RE.search(text)
    try:
        parsed = json.loads(gate_data.group(1)) if gate_data else None
    except ValueError:
        return ""
    return str(parsed.get("externID") or "") if isinstance(parsed, dict) else ""


def _additional_fields(
    fields: dict[str, tuple[str, ...]], soup: BeautifulSoup
) -> dict[str, tuple[str, ...]]:
    """The additional_* profile fields, with each user id's profile type filled in."""

    additional: dict[str, tuple[str, ...]] = {
        name: values
        for name, values in fields.items()
        if _ADDITIONAL_FIELD_RE.fullmatch(name)
    }
    for tag in soup.find_all("input"):
        name = str(tag.get("name") or "")
        match = _ADDITIONAL_USER_ID_RE.fullmatch(name)
        profile_type = str(tag.get("data-profile_type") or "")
        if match and profile_type:
            key = f"additional_{match.group(1)}_type_array[]"
            additional[key] = (*additional.get(key, ()), profile_type)
    return additional


def _parse_manifest(text: str, soup: BeautifulSoup) -> HypedditManifest | None:
    """The desktop download form's short-lived fields, when the page has one."""

    fields = _input_fields(soup)
    raw_steps = _first(fields, "nwSteps")
    download_file_id = _first(fields, "current_download_file_listner")
    # Smartlinks also carry fan_gate_id for click telemetry. It is not evidence
    # of a download form: ky9i8z has one beside its Beatport/Bandcamp buttons and
    # points at a separate /track gate. An explicit step list or download-file
    # field is what distinguishes an actual desktop gate manifest.
    if not raw_steps and not download_file_id:
        return None

    # The groups of alternatives the page lets the fan pick from.
    choices = (_step_names(raw, "|") for raw in _first(fields, "steps_select").split(","))
    script = soup.find("script", id="gate_ul_preview_js")
    hypesource = str(script.get("data-hypesource") or "") if script else ""
    adcode = str(script.get("data-adcode") or "") if script else ""
    captchalog = soup.find("script", id="captchalog")
    return HypedditManifest(
        csrf=_csrf_token(soup),
        file_id=(
            download_file_id
            or _first(fields, "fangate_id")
            or _first(fields, "fan_gate_id")
        ),
        gvt=_first(fields, "gvt"),
        gvf=_first(fields, "gvf", "0"),
        wrndk=_first(fields, "wrndk"),
        external_id=_external_id(text),
        steps=_step_names(raw_steps, ","),
        fields=_additional_fields(fields, soup),
        step_groups=tuple(filter(None, choices)),
        sc_comment_required=_first(fields, "comment_sc") == "1",
        yt_comment_required=_first(fields, "comment_yt") == "1",
        is_skippable=_first(fields, "is_skippable", "0"),
        is_mobile=_first(fields, "is_mobile"),
        hypesource=hypesource or _first(fields, "hypesource"),
        adcode=adcode or _first(fields, "adcode"),
        wants_name="email_name" in fields,
        fan_gate_id=_first(fields, "fan_gate_id"),
        email_captcha=bool(captchalog) and captchalog.get("data-attempts") == "over",
    )


def _classify(
    text: str,
    soup: BeautifulSoup,
    manifest: HypedditManifest | None,
    links: bool,
) -> str:
    """What kind of Hypeddit document this is: challenge, gate, hybrid, hub or unknown."""

    if _has_active_captcha(soup):
        return "challenge"
    if manifest:
        return "hybrid" if links else "gate"
    if links or re.search(r"\bisSmartLink\s*=\s*['\"]1['\"]", text, re.IGNORECASE):
        return "hub"
    return "unknown"


def _inspect_hypeddit(url: str, text: str, soup: BeautifulSoup) -> HypedditInspection:
    shops, nested = _page_links(url, soup)
    manifest = _parse_manifest(text, soup)
    return HypedditInspection(
        kind=_classify(text, soup, manifest, bool(shops or nested)),
        shops=tuple(shops),
        nested_gates=tuple(nested),
        # Hypeddit pages contain unrelated recommendations and preview assets.
        # Only /gate/download/ul is scoped to the current fan_gate_id, so the
        # landing document is never trusted as a file source.
        manifest=manifest,
    )


def inspect_hypeddit_html(url: str, text: str) -> HypedditInspection:
    """Classify a Hypeddit document and parse its short-lived desktop manifest."""

    text = text or ""
    return _inspect_hypeddit(url, text, BeautifulSoup(text, "html.parser"))


def resolve_hypeddit_download_url(
    url: str,
    session: requests.Session,
    timeout: float = 10.0,
    config: Any | None = None,
    _visited: frozenset[str] = frozenset(),
    cancel=None,
) -> str | None:
    """Resolve the current desktop Hypeddit flow without faking provider writes."""

    if not is_hypeddit_url(url) or not is_fetchable(url):
        return None
    canonical = url.rstrip("/")
    if canonical in _visited or len(_visited) >= MAX_NESTED_GATES:
        raise GateProtocolChanged("Hypeddit nested-gate cycle or redirect limit reached")
    visited = _visited | {canonical}
    config = _identity_for(config)

    # The page fetch and the unlock POST run under the host's limit; a nested
    # gate is followed after it is released, so recursion cannot deadlock.
    with _host_flow_limit(url):
        inspection = _fetch_hypeddit_inspection(url, session, timeout)
        if inspection.manifest is not None:
            return _unlock_hypeddit(inspection.manifest, url, session, timeout, config, cancel)
    if inspection.kind == "challenge":
        raise GateCaptchaRequired("Hypeddit CAPTCHA requires browser completion")
    for nested in inspection.nested_gates:
        if observe := gate_page_observer.get():
            observe(nested)
        try:
            resolved = resolve_hypeddit_download_url(
                nested,
                session,
                timeout=timeout,
                config=config,
                _visited=visited,
                cancel=cancel,
            )
        except GateGone as exc:
            raise GateUnavailable("a nested Hypeddit gate is unavailable") from exc
        if resolved:
            return resolved
    if inspection.kind == "hub":
        return None
    raise GateProtocolChanged("Hypeddit page has no supported download manifest")


def _host_flow_limit(url: str) -> threading.BoundedSemaphore:
    with _HOST_FLOW_LIMITS_LOCK:
        return _HOST_FLOW_LIMITS.setdefault(
            host_of(url), threading.BoundedSemaphore(HYPEDDIT_FLOWS_PER_HOST)
        )


def _fetch_hypeddit_inspection(
    url: str, session: requests.Session, timeout: float
) -> HypedditInspection:
    inspection = inspect_hypeddit_html(
        *_fetch_gate_page(url, session, timeout, "Hypeddit", is_hypeddit_url)
    )
    if inspection.kind == "challenge" and inspection.manifest is not None:
        raise GateCaptchaRequired("Hypeddit CAPTCHA requires browser completion")
    return inspection


def _unlock_hypeddit(
    manifest: HypedditManifest,
    url: str,
    session: requests.Session,
    timeout: float,
    config: Any,
    cancel=None,
) -> str:
    headers = {**REQUEST_HEADERS, "Referer": url}
    if not manifest.file_id or not manifest.steps:
        raise GateProtocolChanged("Hypeddit gate manifest is incomplete")
    steps = _select_steps(manifest, config)
    if "email" in steps and not config.has_real_email():
        raise GateProfileRequired(
            "Hypeddit requires a real email; set it in Settings before downloading"
        )

    if _verifies_email(manifest, steps, config) and manifest.email_captcha:
        raise GateCaptchaRequired("Hypeddit wants a CAPTCHA before it takes the email")

    social_steps = [step for step in steps if step not in {"email", DIRECT_STEP}]
    social = bool(getattr(config, "gate_social_actions", True))
    if social_steps and not social:
        raise GateSocialActionsDisabled(
            "This Hypeddit gate requires social steps, but they are disabled"
        )

    _refuse_browser_steps(social_steps)
    return _post_download(
        session, manifest, config, steps, social_steps, social, headers, url, timeout, cancel
    )


def _verifies_email(manifest: HypedditManifest, steps: list[str], config: Any) -> bool:
    """A gate whose email slide asks for a name checks email and name first; without a real
    name nothing is sent, the unlock is refused and the browser pass leaves the name to a person."""
    return manifest.wants_name and "email" in steps and bool(real_name(getattr(config, "user_name", "")))


def _gate_post(session: requests.Session, url: str, **kwargs: Any) -> requests.Response:
    """A lost reply cannot authorize a second submission, even through the browser."""
    try:
        reply = session.post(url, allow_redirects=False, **kwargs)
    except requests.RequestException:
        raise GateEffectUnknown("Gate submission was not confirmed") from None
    status = reply.status_code
    if status == 200 or (400 <= status < 500 and status != 408):
        return reply  # A client refusal is handled by the provider.
    raise GateEffectUnknown(f"Gate submission was not confirmed (HTTP {status})")


def _http_refusal(what: str, status: int) -> GateError:
    """What an HTTP error in answer to a submission says. It is a refusal only in the gate's own words:
    401, 403 or 419 may be a lost cookie or a bot check, so the browser gets its turn."""

    if status in GONE_STATUSES:
        return GateGone(GATE_GONE)
    message = f"{what} (HTTP {status})"
    # Too busy (services/acquire.py): neither a refusal nor worth asking again at once in the browser.
    return GateRejected(message) if status == 429 or status >= 500 else GateProtocolChanged(message)


def _hypeddit_reply(reply: requests.Response, what: str, *, email_kept: bool) -> Any:
    """The JSON body of a Hypeddit answer to a submission, a CAPTCHA demand raised. ``email_kept``:
    the gate may keep the address even though it refused."""

    if reply.status_code != 200:
        if not email_kept:
            clear_gate_write()
        raise _http_refusal(f"Hypeddit {what} was not accepted", reply.status_code)
    try:
        result = reply.json()
    except ValueError as exc:
        raise GateEffectUnknown(f"Hypeddit returned an unreadable {what} reply") from exc
    if isinstance(result, dict) and _reply_requests_captcha(result):
        raise GateCaptchaRequired("Hypeddit CAPTCHA requires browser completion")
    return result


def _verify_email(
    session: requests.Session,
    manifest: HypedditManifest,
    config: Any,
    headers: dict[str, str],
    url: str,
    timeout: float,
    social: bool,
    cancel=None,
) -> None:
    """The email slide's own /verifyEmailAddress, as verify-email-ul.js posts it."""

    email, name = config.user_email, real_name(config.user_name)

    def guard():
        check_gate_action(config, cancel, social=social, profile=True)
        if (config.user_email, real_name(config.user_name)) != (email, name):
            raise GateProfileRequired("The gate profile changed before submission")

    guard()
    mark_gate_write(url, guard=guard)
    reply = _gate_post(
        session, "https://hypeddit.com/verifyEmailAddress",
        data={
            "validateEmailAddress": email,
            "fan_gate_id": manifest.fan_gate_id,
            "email_name": name,
            "adcode": manifest.adcode,
            "hypesource": manifest.hypesource,
        },
        headers=headers,
        timeout=timeout,
    )
    result = _hypeddit_reply(reply, "email check", email_kept=False)
    status = result.get("status") if isinstance(result, dict) else None
    if status == "F":
        clear_gate_write()
        raise GateRejected("Hypeddit did not accept the email")
    if status != "T":
        raise GateEffectUnknown("Gate submission was not confirmed")


def _step_cost(step: str, config: Any) -> int:
    if step in CLICK_THROUGH_STEPS:
        return 1
    if step == "email":
        return _EMAIL_STEP_COST if config.has_real_email() else _OAUTH_STEP_COST
    if step in PROVIDER_OAUTH_STEPS:
        return _OAUTH_STEP_COST
    return 0 if step == DIRECT_STEP else _OAUTH_STEP_COST + 1


def _select_steps(manifest: HypedditManifest, config: Any) -> list[str]:
    """The steps this attempt will report, picking the cheapest of each alternative.

    A page with ``steps_select`` lets the fan choose within each group - a
    direct download over a follow, a follow over a provider login. The groups
    can name steps the gate no longer has: only declared ones (and the direct
    download) count. Without groups the declared step list stands as it is.
    """

    declared = {*manifest.steps, DIRECT_STEP}
    groups = [kept for group in manifest.step_groups if (kept := [step for step in group if step in declared])]
    if not groups:
        return list(manifest.steps)
    chosen: list[str] = []
    for group in groups:
        best = min(group, key=lambda step: (_step_cost(step, config), group.index(step)))
        if best not in chosen:
            chosen.append(best)
    return chosen


def _refuse_browser_steps(social_steps: list[str]) -> None:
    """Every social step must be one that can be reported as skipped without faking provider writes."""

    for step in social_steps:
        if step in CLICK_THROUGH_STEPS:
            continue
        if step in PROVIDER_OAUTH_STEPS:
            raise GateAuthenticationRequired(
                f"Hypeddit requires {PROVIDER_OAUTH_STEPS[step]} authentication in a browser"
            )
        raise GateManualActionRequired(f"Hypeddit step {step!r} requires browser completion")


def _unlock_payload(
    manifest: HypedditManifest, config: Any, skipped: list[str], *, email: bool
) -> dict[str, Any]:
    """The /gate/download/ul form, exactly as the desktop web flow sends it."""

    sc = manifest.sc_comment_required and "sc" in skipped
    yt = manifest.yt_comment_required and "yt" in skipped
    comment = config.random_comment() if sc or yt else ""
    # The fixed values below ("time": 0, "page": "nonsingle" - not a typo,
    # "download_visit": "true") mirror what the desktop web flow sends verbatim;
    # the endpoint rejects requests that deviate from them.
    return {
        "file": urllib.parse.quote(manifest.file_id, safe=""),
        "download_visit": "true",
        "profile_downloads": "true",
        "time": 0,
        "sc_comment_text": comment if sc else "",
        "yt_comment_text": comment if yt else "",
        "page": "nonsingle",
        "is_skippable": manifest.is_skippable,
        "steps": ",".join(manifest.steps),
        "email": config.user_email if email else "",
        "download_action": "DOWNLOAD",
        "skip_gate_steps[]": skipped,
        "wrndk": manifest.wrndk,
        "is_mobile": manifest.is_mobile,
        "external_id": manifest.external_id,
        "hypesource": manifest.hypesource,
        "adcode": manifest.adcode,
        "lifetime_fan_spotify": "0",
        "lifetime_fan_deezer": "0",
        "lifetime_fan_apple": "0",
        "gvf": manifest.gvf,
        **{name: list(values) for name, values in manifest.fields.items()},
    }


def _ping_telemetry(
    session: requests.Session,
    manifest: HypedditManifest,
    headers: dict[str, str],
    url: str,
    timeout: float,
) -> None:
    """The page's own visit ping. Best effort: it never blocks the download."""

    if not manifest.gvt:
        return
    try:
        session.post(
            "https://hypeddit.com/gate/ge", allow_redirects=False,
            data={"vt": manifest.gvt, "uid": manifest.file_id},
            headers=headers,
            timeout=timeout,
        )
    except requests.RequestException:
        LOGGER.debug("Hypeddit telemetry failed for %s", redact_url(url))


def _post_download(
    session: requests.Session,
    manifest: HypedditManifest,
    config: Any,
    steps: list[str],
    skipped: list[str],
    social: bool,
    headers: dict[str, str],
    url: str,
    timeout: float,
    cancel=None,
) -> str:
    """The wire protocol: telemetry ping, then the /gate/download/ul unlock.

    ``skipped`` mirrors the page's own skipper buttons: those steps go into
    ``skip_gate_steps[]``. The page sends ``is_skippable=1`` alongside when a
    fan skips, so a refusal of the first attempt (which carries the manifest's
    own value, as always) is retried exactly once that way before it counts
    as a rejection. Neither attempt writes anything at a provider.
    """

    ajax_headers = {
        **headers,
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    }
    if manifest.csrf:
        ajax_headers["X-CSRF-TOKEN"] = manifest.csrf

    email = "email" in steps

    def check():
        check_gate_action(config, cancel, social=social, profile=email)

    def dispatch(*, retry=False):
        check()
        payload = _unlock_payload(manifest, config, skipped, email=email)
        if retry:
            payload["is_skippable"] = "1"

        def guard():
            check()
            if email and payload["email"] != config.user_email:
                raise GateProfileRequired("The gate profile changed before submission")

        return _post_unlock(
            session, payload, ajax_headers, timeout, gate_url=url, guard=guard,
            alias="https://hypeddit.com/gate/download/id/" + urllib.parse.quote(manifest.file_id, safe=""),
        )

    check()
    _ping_telemetry(session, manifest, ajax_headers, url, timeout)
    if _verifies_email(manifest, steps, config):
        _verify_email(session, manifest, config, ajax_headers, url, timeout, social, cancel)
    result = dispatch()
    if not result["download_status"] and skipped and manifest.is_skippable != "1":
        LOGGER.debug("Hypeddit refused %s; retrying as a skipped gate", redact_url(url))
        result = dispatch(retry=True)
    if not result["download_status"]:
        if not email:
            clear_gate_write()
        raise GateRejected("Hypeddit did not unlock the download")
    cleaned = _clean_url(result.get("URL") or result.get("url"))
    if not cleaned or not is_fetchable(cleaned):
        raise GateProtocolChanged("Hypeddit returned an unsafe download URL")
    return cleaned


def _post_unlock(
    session: requests.Session, payload: dict[str, Any], headers: dict[str, str], timeout: float,
    *, gate_url: str | None = None, alias: str | None = None, guard: Callable[[], None] | None = None,
) -> dict[str, Any]:
    mark_gate_write(gate_url, alias=alias, guard=guard)
    download = _gate_post(
        session, "https://hypeddit.com/gate/download/ul",
        data=payload,
        headers=headers,
        timeout=timeout,
    )
    result = _hypeddit_reply(download, "download", email_kept=bool(payload.get("email")))
    if not isinstance(result, dict) or type(result.get("download_status")) is not bool:
        raise GateEffectUnknown("Hypeddit did not confirm the unlock result")
    return result


def gate_page_gone(url: str, session: requests.Session, timeout: float = 10.0) -> bool:
    """True when the gate's page answers 404 or 410: the gate was taken down.

    One GET with every redirect checked before it is followed; anything else -
    an error, an unsafe hop, a page - is not proof that the gate is gone.
    """
    if not is_fetchable(url):
        return False
    try:
        response, landed = follow_redirects(
            session, url, timeout=timeout, headers=REQUEST_HEADERS, stream=True
        )
    except (UnsafeRedirect, requests.RequestException):
        return False
    response.close()
    return host_of(landed) == host_of(url) and response.status_code in GONE_STATUSES


DROPLOUD_RE = re.compile(
    r"https?://(?:www\.)?droploud\.com/(?:track|gate)/([a-f0-9\-]{36}|[a-zA-Z0-9_\-]+)", re.I
)
DROPLOUD_API = "https://api.droploud.com/api"
# A Droploud track page (Next.js, read 2026-12-02) carries its gate in the RSC payload pushed to
# self.__next_f: {"gateData": {"steps": [{"id", "type", ...}], ...}, "trackId": <uuid>, "v2": true}.
_NEXT_FLIGHT_RE = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _fetch_gate_page(
    url: str, session: requests.Session, timeout: float, site: str,
    canonical: Callable[[str], bool] | None = None,
) -> tuple[str, str]:
    """The gate's landed URL and page, every redirect checked and the landing kept on the
    gate's site: a ``canonical`` address when that is given, else the host asked for."""

    try:
        response, landed = follow_redirects(
            session, url, headers={**REQUEST_HEADERS, "Referer": url}, timeout=timeout
        )
    except UnsafeRedirect as exc:
        raise GateProtocolChanged(str(exc)) from exc
    except requests.RequestException as exc:
        raise GateUnavailable(f"{site} page could not be reached") from exc
    if not (canonical(landed) if canonical else host_of(landed) == host_of(url)):
        raise GateProtocolChanged(
            f"{site} redirected outside its {'canonical hosts' if canonical else 'own site'}"
        )
    if response.status_code in GONE_STATUSES:
        raise GateGone(GATE_GONE)
    if response.status_code != 200:
        raise GateUnavailable(f"{site} page returned HTTP {response.status_code}")
    if observe := gate_page_observer.get():
        observe(landed)
    return landed, response.text


def _droploud_gate(text: str) -> tuple[str, list[dict]]:
    try:
        flight = "".join(json.loads(m.group(1)) for m in _NEXT_FLIGHT_RE.finditer(text))
        start = flight.index('{"gateData":')
        found, _end = json.JSONDecoder().raw_decode(flight, start)
        track_id, steps = found["trackId"], found["gateData"]["steps"]
    except (ValueError, KeyError, TypeError) as exc:
        raise GateProtocolChanged("Droploud page has no gate data") from exc
    if not (isinstance(track_id, str) and _UUID_RE.fullmatch(track_id) and isinstance(steps, list)
            and all(isinstance(step, dict) for step in steps)):
        raise GateProtocolChanged("Droploud gate data is not what it was")
    return track_id, steps


def _droploud_refusal(reply: requests.Response) -> GateError:
    """Droploud answers 403 with ``{"error": "... step not completed"}`` when it does not unlock."""

    what = "Droploud did not unlock the download"
    try:
        body = reply.json()
    except ValueError:
        body = None
    if reply.status_code == 403 and isinstance(body, dict) and "not completed" in str(body.get("error")):
        return GateRejected(f"{what} (HTTP 403)")
    return _http_refusal(what, reply.status_code)


def resolve_droploud_download_url(
    url: str, session: requests.Session, timeout: float = 10.0, config: Any | None = None, cancel=None
) -> str | None:
    """A Droploud gate with only an email step, over HTTP; any other step is the browser's.

    Droploud's server checks its SoundCloud (and Spotify) steps through an account the fan
    connected in its own OAuth popup (live 2026-12-02: the download answers 403 "SoundCloud
    follow step not completed" after the step itself was posted), so such a gate goes to the
    browser extension before anything is sent.
    """
    if not DROPLOUD_RE.search(url):
        return None
    _landed, text = _fetch_gate_page(url, session, timeout, "Droploud")
    track_id, steps = _droploud_gate(text)
    kinds = [str(step.get("type") or "") for step in steps]
    if any(kind.startswith(("soundcloud_", "spotify_")) for kind in kinds):
        raise GateAuthenticationRequired(
            "Droploud checks its SoundCloud steps through a SoundCloud account connected in the browser"
        )
    if other := next((kind for kind in kinds if kind != "email"), None):
        raise GateManualActionRequired(f"Droploud step {other!r} requires browser completion")
    config = _identity_for(config)
    if kinds and not config.has_real_email():
        raise GateProfileRequired("Droploud requires a real email; set it in Settings before downloading")

    email = config.user_email

    def guard():
        check_gate_action(config, cancel, profile=bool(kinds))
        if kinds and config.user_email != email:
            raise GateProfileRequired("The gate profile changed before submission")

    session_id = str(uuid.uuid4())  # the page's own is a random UUID kept in sessionStorage
    headers = {**REQUEST_HEADERS, "Accept": "application/json", "Origin": "https://droploud.com", "Referer": url}
    api = f"{DROPLOUD_API}/gate/{track_id}"
    if kinds:
        guard()
        mark_gate_write(url, guard=guard)
        reply = _gate_post(
            session, f"{api}/step", json={"session_id": session_id, "step": "email", "value": email, "consent": True},
            headers=headers, timeout=timeout,
        )
        if reply.status_code != 200:
            clear_gate_write()
            raise _http_refusal("Droploud did not take the email step", reply.status_code)
    guard()
    mark_gate_write(url, guard=guard)
    reply = _gate_post(session, f"{api}/download", json={"session_id": session_id}, headers=headers, timeout=timeout)
    if reply.status_code != 200:
        if not kinds:
            clear_gate_write()
        raise _droploud_refusal(reply)
    try:
        body = reply.json()
    except ValueError as exc:
        raise GateEffectUnknown("Droploud returned an unreadable download reply") from exc
    cleaned = _clean_url(body.get("download_url")) if isinstance(body, dict) else None
    if not cleaned or not is_fetchable(cleaned):
        raise GateProtocolChanged("Droploud returned an unsafe download URL")
    return cleaned


GATERUSH_RE = re.compile(r"https?://(?:www\.)?gaterush\.me/([a-zA-Z0-9_-]+)", re.I)
# The steps of a GateRush gate (gaterush.me/<slug>, read 2026-12-02): window.__GATE__ = {slug, ...,
# steps: [{id: "email"|"soundcloud"|"instagram"|"spotify", allowSkip, data}]}. A step that allows
# skipping is one the server does not wait for; gate-liquid.js posts the others:
# email -> /save-email (name too when data.collectName), instagram/spotify -> /gate-step {stepId}.
_GATERUSH_STEPS_RE = re.compile(r"window\.__GATE__\s*=\s*\{.*?\bsteps:\s*", re.S)
GATERUSH_CLICK_THROUGH = frozenset({"instagram", "spotify"})


def _gaterush_steps(text: str) -> list[dict]:
    match = _GATERUSH_STEPS_RE.search(text)
    try:
        steps, _end = json.JSONDecoder().raw_decode(text, match.end()) if match else (None, 0)
    except ValueError:
        steps = None
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        raise GateProtocolChanged("GateRush page has no gate steps")
    return steps


def resolve_gaterush_download_url(
    url: str, session: requests.Session, timeout: float = 10.0, config: Any | None = None, cancel=None
) -> str | None:
    """A GateRush gate whose required steps HTTP can post; a SoundCloud step is the browser's.

    GateRush records its SoundCloud step only in the callback of its own OAuth popup
    (/auth/soundcloud): /gate-step answers 400 for it and /download 403 (seen 2026-12-02), so a
    gate that requires one goes to the browser extension before anything is sent.
    """
    match = GATERUSH_RE.search(url)
    if not match:
        return None
    slug = match.group(1)
    _landed, text = _fetch_gate_page(url, session, timeout, "GateRush")
    required = [step for step in _gaterush_steps(text) if not step.get("allowSkip")]
    ids = [str(step.get("id") or "") for step in required]
    if "soundcloud" in ids:
        raise GateAuthenticationRequired(
            "GateRush checks its SoundCloud step through a SoundCloud account connected in the browser"
        )
    if other := next((step for step in ids if step != "email" and step not in GATERUSH_CLICK_THROUGH), None):
        raise GateManualActionRequired(f"GateRush step {other!r} requires browser completion")
    config = _identity_for(config)
    email_step = next((step for step in required if step.get("id") == "email"), None)
    wants_name = bool(email_step and (email_step.get("data") or {}).get("collectName"))
    if email_step and not config.has_real_email():
        raise GateProfileRequired("GateRush requires a real email; set it in Settings before downloading")
    if wants_name and not real_name(getattr(config, "user_name", "")):
        raise GateManualActionRequired("the gate wants a name and the profile has none")
    social = [step for step in ids if step in GATERUSH_CLICK_THROUGH]
    if social and not getattr(config, "gate_social_actions", True):
        raise GateSocialActionsDisabled("This GateRush gate requires social steps, but they are disabled")

    csrf = _csrf_token(BeautifulSoup(text, "html.parser"))
    headers = {**REQUEST_HEADERS, "Referer": url}
    form_headers = {**headers, "X-CSRF-Token": csrf, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"}
    email, name = config.user_email, real_name(getattr(config, "user_name", ""))

    def profile_guard():
        check_gate_action(config, cancel, profile=True)
        if (config.user_email, real_name(getattr(config, "user_name", ""))) != (email, name):
            raise GateProfileRequired("The gate profile changed before submission")

    def post(path, data, guard):
        guard()
        mark_gate_write(url, guard=guard)
        reply = _gate_post(session, f"https://gaterush.me/{path}/{slug}", data=data, headers=form_headers, timeout=timeout)
        if reply.status_code != 200:
            if step == ids[0]:
                clear_gate_write()
            raise _http_refusal("GateRush did not take a step", reply.status_code)

    try:
        for step in ids:
            if step == "email":
                post("save-email", {**({"name": name} if wants_name else {}), "email": email, "_csrf": csrf},
                     profile_guard)
            else:
                post("gate-step", {"stepId": step, "_csrf": csrf},
                     lambda: check_gate_action(config, cancel, social=True))
        check_gate_action(config, cancel)
        download = session.get(
            f"https://gaterush.me/download/{slug}", headers=headers, allow_redirects=False, timeout=timeout
        )
    except requests.RequestException as exc:
        raise GateUnavailable("GateRush download request failed") from exc
    if download.status_code in (301, 302, 303, 307, 308):
        target = _clean_url(urllib.parse.urljoin(url, download.headers.get("Location") or ""))
        if not target or not is_fetchable(target):
            raise GateProtocolChanged("GateRush returned an unsafe download URL")
        return target
    if download.status_code == 200:
        return f"https://gaterush.me/download/{slug}"
    raise _http_refusal("GateRush did not unlock the download", download.status_code)


def resolve_mediafire_download_url(
    url: str, session: requests.Session, timeout: float = 10.0, config: Any | None = None, cancel=None
) -> str | None:
    """Extract direct download link from MediaFire page."""
    try:
        resp = session.get(url, headers=REQUEST_HEADERS, timeout=timeout)
        if resp.status_code == 200 and (
            match := re.search(r'href=["\'](https?://download\d+\.mediafire\.com/[^"\']+)["\']', resp.text)
            or re.search(r'id=["\']downloadButton["\'][^>]*href=["\']([^"\']+)["\']', resp.text)
        ):
            return match.group(1)
    except requests.RequestException:
        pass
    return url


def resolve_dropbox_download_url(
    url: str, session: Any = None, timeout: float = 10.0, config: Any | None = None, cancel=None
) -> str:
    """Convert Dropbox link to direct download link."""
    return url.replace("www.dropbox.com", "dl.dropboxusercontent.com").replace("dl=0", "dl=1")


def resolve_google_drive_download_url(
    url: str, session: Any = None, timeout: float = 10.0, config: Any | None = None, cancel=None
) -> str:
    """Convert Google Drive view link to direct download link."""
    if m := re.search(r'/d/([a-zA-Z0-9_-]+)', url) or re.search(r'id=([a-zA-Z0-9_-]+)', url):
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
    return url


# The formats of a free Bandcamp track, the best for a DJ first.
BANDCAMP_FORMATS = ("aiff-lossless", "wav", "flac", "mp3-320")


def resolve_bandcamp_download_url(
    url: str, session: requests.Session, timeout: float = 10.0, config: Any | None = None, cancel=None
) -> str:
    """The file behind the page Bandcamp opens for a track it gives away.

    The page asks the file's own address with ``statdownload`` first. The first answer is always "expired" with a
    fresh address to ask again, the second is where the file lies (live 2026-12-25). Nothing is sent about the user.
    """
    _landed, text = _fetch_gate_page(url, session, timeout, "Bandcamp")
    try:
        data = BeautifulSoup(text, "html.parser").select_one("#pagedata")
        files = json.loads(data["data-blob"])["download_items"][0]["downloads"]
        address = next(files[kind]["url"] for kind in BANDCAMP_FORMATS if kind in files)
        for _try in range(2):
            check_gate_action(config, cancel)
            if not is_store_url(address, "bandcamp") or "/download/" not in address:
                break
            response, _landed = follow_redirects(
                session, f"{address.replace('/download/', '/statdownload/', 1)}&.vrs=1",
                headers=REQUEST_HEADERS, timeout=timeout)
            answer, _end = json.JSONDecoder().raw_decode(response.text, response.text.index('{"'))
            found = answer.get("download_url") or ""
            if answer.get("result") == "ok" and is_fetchable(found) and host_matches(host_of(found), "bcbits.com"):
                return found
            address = answer.get("retry_url") or ""
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, StopIteration) as exc:
        raise GateProtocolChanged("Bandcamp's download page has changed") from exc
    except requests.RequestException as exc:
        raise GateUnavailable("Bandcamp's download page could not be reached") from exc
    raise GateProtocolChanged("Bandcamp did not hand over the free file")


# One table drives host routing. Every resolver takes the same
# (url, session, timeout, config, cancel) and ignores what it has no use for - the
# dropbox/gdrive ones are pure URL rewrites. The exact host spellings matter:
# www. variants are listed deliberately, and hosts without one
# (drive.google.com) must NOT gain one via normalisation.
_RESOLVERS: dict[str, Callable[..., str | None]] = {
    "hypeddit.com": resolve_hypeddit_download_url,
    "www.hypeddit.com": resolve_hypeddit_download_url,
    "hypd.it": resolve_hypeddit_download_url,
    "www.hypd.it": resolve_hypeddit_download_url,
    "droploud.com": resolve_droploud_download_url,
    "www.droploud.com": resolve_droploud_download_url,
    "gaterush.me": resolve_gaterush_download_url,
    "www.gaterush.me": resolve_gaterush_download_url,
    "mediafire.com": resolve_mediafire_download_url,
    "www.mediafire.com": resolve_mediafire_download_url,
    "dropbox.com": resolve_dropbox_download_url,
    "www.dropbox.com": resolve_dropbox_download_url,
    "dl.dropboxusercontent.com": resolve_dropbox_download_url,
    "drive.google.com": resolve_google_drive_download_url,
    "docs.google.com": resolve_google_drive_download_url,
    "bandcamp.com": resolve_bandcamp_download_url,
}

# Every host the routing knows how to unwrap. Derived from the table so a
# caller picking a candidate link can never drift from the routing itself.
RESOLVABLE_HOSTS = tuple(_RESOLVERS)


def _resolver_for(url: str) -> Callable[..., str | None] | None:
    try:
        parsed = urllib.parse.urlparse(url or "")
        host = (parsed.hostname or "").lower()
    except ValueError:
        return None
    # A Google form is a page to fill in, never a file. Bandcamp hands one over only on its download page.
    if host == "docs.google.com" and parsed.path.startswith("/forms/") or host == "bandcamp.com" and not is_free_page(url):
        return None
    return _RESOLVERS.get(host)


def can_resolve(url: str) -> bool:
    """True when ``resolve_gate_download_url`` has a resolver for this link."""

    return _resolver_for(url) is not None


def resolve_gate_download_url(
    url: str, session: requests.Session, timeout: float = 10.0, config: Any | None = None, cancel=None
) -> str | None:
    """Inspect and resolve direct download URL from supported gate providers and cloud storage."""
    # Was ``startswith("http")``, which also accepted ``httpfoo://``. is_fetchable
    # parses the URL instead of guessing at its prefix, and refuses an address on
    # the user's own network - every resolver below posts to whatever it is given.
    if not is_fetchable(url):
        return None

    if resolver := _resolver_for(url):
        return resolver(url, session, timeout, config, cancel=cancel)

    # Direct audio file links (S3, R2, CDN, raw audio files). urlparse strips
    # the query and fragment, so "...mp3?sig=..." still matches. Deliberately
    # not part of RESOLVABLE_HOSTS - this is a shape check, not a host route.
    if urllib.parse.urlparse(url).path.lower().endswith(DOWNLOAD_SUFFIXES):
        return url

    return None
