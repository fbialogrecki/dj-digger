"""Persist completed file effects independently of the lifetime of the view."""

import logging
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import requests

from .. import gate_models, media
from .. import links as links_module
from .. import soundcloud_errors as soundcloud
from ..diagnostics import log_safe_text
from ..gates.providers import can_resolve
from ..models import Cancelled, LinkRecord, Track, check_cancelled
from ..store_urls import is_free_page
from ..webext.handoff import handoff_key
from . import collection
from .acquire_holds import gate_target

LOGGER = logging.getLogger(__name__)

# Smart links (lnk.to, bfan.link, distrokid ...) list shops and streaming; none hands over a file.
NO_DOWNLOAD_CATEGORIES = frozenset(
    {"beatport", "bandcamp", "traxsource", "junodownload", "apple", "shop", "streaming", "smartlink"}
)


def find_gate_url(records: list[LinkRecord]) -> str | None:
    candidates = [
        record
        for record in records
        if record.link_url
        and "soundcloud.com" not in record.link_url
        and record.link_text != links_module.NO_STORE_LINK
    ]
    wanted = (
        lambda record: record.category == "gate",
        lambda record: can_resolve(record.link_url),
        lambda record: record.category not in NO_DOWNLOAD_CATEGORIES,
    )
    return next((record.link_url for test in wanted for record in candidates if test(record)), None)


def acquisition_download_link(track: Track, records: list[LinkRecord]) -> str | None:
    """Keep unexpanded purchase links in the download phase, even beside a store; never a smart link."""

    if track.provider != "soundcloud":
        return None
    return find_gate_url(records) or next(
        (url for url in links_module.hub_links(track) if links_module.store_for_url(url) != "smartlink"),
        None,
    )


@dataclass(frozen=True)
class FileResult:
    key: str
    path: Path
    recorded: bool


class PublishedFileUnrecorded(RuntimeError):
    """The transfer is complete; retry only recording, never the transfer."""

    def __init__(self, result: FileResult):
        self.result = result
        super().__init__(f"File saved to {result.path}; library update failed")


class DownloadService:
    def __init__(self, state, metadata=None):
        self.state = state
        self.metadata = metadata

    def record(self, key: str, path: str | Path, *, source="SoundCloud", product=None) -> FileResult:
        # Once publication has succeeded, cancellation cannot undo its effect.
        path = Path(path)
        try:
            try:
                signature = media.signature(path)
            except (OSError, media.MediaError):
                signature = None
            safe_key = key if re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", key) else None
            self.state.set_local_file(key, path, download=(safe_key, source, product, signature))
        except Exception:
            raise PublishedFileUnrecorded(FileResult(key, path, False)) from None
        return FileResult(key, path, True)

    def fetch(self, client, track, directory, **options) -> Path:
        resolved = []
        path = client.download_track(track, directory, on_resolved=resolved.append, **options)
        # A direct artist file can win even when a gate URL was supplied.
        gate = options.get("gate_url") if resolved and resolved[0] else None
        source = "SoundCloud"
        product = "soundcloud:" + track.key if track.key.isdecimal() else None
        if gate:
            source = links_module.browser_gate_site(gate) or ("Bandcamp" if is_free_page(gate) else "Gate")
            product = track.key if re.fullmatch(r"bandcamp:[0-9]+", track.key) else None
        self.record(track.key, path, source=source, product=product)
        return path

    def finish_gates(self, items, directory, cancel, *, config, status=None, attend=None, bind=None, progress=None):
        from ..gates.browser import download_hypeddit_batch_in_browser

        items = list(items)
        sources = {track.key: links_module.browser_gate_site(url) or "Gate" for track, url in items}
        result = download_hypeddit_batch_in_browser(
            items,
            directory,
            cancel,
            social=config.gate_social_actions,
            config=config,
            status=status,
            attend=attend,
            bind=bind,
            progress=progress,
        )
        completed, failures = [], list(result.failures)
        # Settle every published file even if one library write fails.
        for key, path in result.completed:
            try:
                completed.append(self.record(key, path, source=sources.get(key, "Gate")))
            except PublishedFileUnrecorded as exc:
                failures.append((key, exc))
        return FileBatchResult(tuple(completed), tuple(failures), result.cancelled)


@dataclass(frozen=True)
class FileBatchResult:
    completed: tuple[FileResult, ...] = ()
    failures: tuple[tuple[str, Exception], ...] = ()
    cancelled: bool = False


# How many gates one batch hands to the browser extension. Each open tab waits
# up to five minutes for its download; a playlist of refused gates must not
# become fifty tabs. The combined run comes with the next batch when one ends.
BROWSER_BATCH_MAX = 8

# Classification and summary order in one place; a subclass goes before its base.
FAILURE_GROUPS = (
    ("agreement", (gate_models.GateAgreementRequired,)),
    ("profile", (gate_models.GateProfileRequired,)),
    ("login", (soundcloud.SoundCloudLoginRequired,)),
    ("auth", (gate_models.GateAuthenticationRequired,)),
    ("captcha", (gate_models.GateCaptchaRequired,)),
    ("consent", (gate_models.GateSocialActionsDisabled,)),
    ("manual", (gate_models.GateManualActionRequired,)),
    ("gone", (gate_models.GateGone,)),
    ("protocol", (gate_models.GateProtocolChanged, gate_models.GateUnavailable)),
    ("gate_effect_unknown", (gate_models.GateEffectUnknown,)),
    ("outdated", (gate_models.GateBrowserOutdated,)),
    ("browser", (gate_models.GateBrowserLost,)),
    ("navigation", (gate_models.GateBrowserPageFailed,)),
    ("rejected", (gate_models.GateRejected,)),
    ("download", (gate_models.GateDownloadError, soundcloud.SoundCloudError)),
)


def finished_in_browser(url: str | None) -> bool:
    """A gate the browser extension can carry on with when the HTTP flow cannot."""

    return bool(url) and links_module.browser_gate_site(url) is not None


def downloadable(track: Track, gate_url: str | None) -> bool:
    """Whether there is anything to fetch: a free download, a direct file or a gate."""

    return is_free_page(gate_url or "") or track.provider == "soundcloud" and bool(track.free_download or gate_url)


def _gate_failure_group(error: Exception) -> str:
    cause: BaseException | None = error
    while cause is not None and not isinstance(cause, (requests.RequestException, ConnectionError, TimeoutError)):
        if isinstance(cause, OSError):
            return "other"  # this computer's disk, however the transfer wrapped it
        cause = cause.__cause__
    return next((name for name, types in FAILURE_GROUPS if isinstance(error, types)), "other")


# Failures whose text the gate code writes itself (the step that stopped, never a path or a provider's
# own error text), so the log alone tells which step a gate failed at.
_LOGGED_REASONS = (*gate_models.BROWSER_REQUIRED_ERRORS, gate_models.GateEffectUnknown)


def _log_outcome(
    track: Track, url: str | None, status: str, error: Exception | None = None, after: str | None = None,
) -> None:
    """One row's result in the log: site, track, status, failure group and, for a gate step, its reason
    (``after``: why the HTTP flow handed it to the browser); never a query or an email."""

    site = links_module.host_of(url) if url else "soundcloud.com"
    label = log_safe_text(track.label)[:120]
    if error is None:
        LOGGER.info("Download %s %s: %s", site, label, status)
        return
    why = ""
    if isinstance(error, _LOGGED_REASONS):
        why = f" reason={log_safe_text(error)[:200]}" + (f" after={log_safe_text(after)[:200]}" if after else "")
    LOGGER.warning("Download %s %s: %s [%s] type=%s%s", site, label, status, _gate_failure_group(error),
                   type(error).__name__, why)


@dataclass
class _BatchProgress:
    """What one batch pass has produced so far, shared between its two stages."""

    total: int = 0
    completed: int = 0
    failed: int = 0
    cancelled: int = 0
    hubs_changed: bool = False
    browser_items: list[tuple[Track, str]] = field(default_factory=list)
    # Why the HTTP flow gave up on each browser item, keyed by track: the
    # browser's own failure is only half the story without it.
    browser_reasons: dict[str, str] = field(default_factory=dict)
    deferred: int = 0
    failure_groups: Counter = field(default_factory=Counter)

    def record(
        self,
        track: Track,
        gate_url: str | None,
        outcome: str,
        result,
        changed: bool,
        *,
        attended: bool = False,
    ) -> str:
        """Sort one finished pool item into the bag.

        A browser handoff is provisional. A resolved hub and a
        deferred browser item each have their own terminal event for this pass.
        """

        self.hubs_changed = self.hubs_changed or changed
        if outcome == "no_download":
            self.total -= 1
            return "no_download"
        elif outcome == "cancelled":
            self.cancelled += 1
            return "cancelled"
        elif outcome == "downloaded":
            self.completed += 1
            return "downloaded"
        elif (isinstance(result, gate_models.BROWSER_REQUIRED_ERRORS) and finished_in_browser(gate_url)
              # A refusal is an answer; with social steps switched off only the person may do them.
              and not isinstance(result, gate_models.GateRejected)
              and (attended or not isinstance(result, gate_models.GateSocialActionsDisabled))):
            if len(self.browser_items) < BROWSER_BATCH_MAX:
                self.browser_items.append((track, gate_url))
                self.browser_reasons[track.key] = str(result)
            else:
                self.deferred += 1
                return "not_started"
        else:
            self.failed += 1
            if isinstance(result, Exception):
                self.failure_groups[_gate_failure_group(result)] += 1
            return "failed"
        return "waiting"

    def summary(self) -> "DownloadSummary":
        return DownloadSummary(self.completed, self.failed, self.total, dict(self.failure_groups), self.cancelled)


@dataclass(frozen=True)
class DownloadRequest:
    source: str
    generation: str
    directory: Path
    timeout: float


@dataclass(frozen=True)
class DownloadSummary:
    completed: int
    failed: int
    total: int
    failure_groups: dict[str, int]
    cancelled: int = 0


@dataclass(frozen=True)
class DownloadEvent:
    operation_id: str
    kind: Literal[
        "progress",
        "downloaded",
        "failed",
        "unrecorded",
        "cancelled",
        "waiting",
        "no_download",
        "not_started",
        "metadata",
        "gate_page",
        "gate_write",
        "gate_no_write",
        "hubs",
        "status",
        "browser_started",
        "browser_finished",
        "summary",
    ]
    key: str = ""
    path: Path | None = None
    message: str = ""
    label: str = ""
    # A failure's FAILURE_GROUPS name, so the desktop can say why in plain words.
    group: str = ""
    progress: float = 0.0
    count: int = 0
    fields: dict = field(default_factory=dict)
    summary: DownloadSummary | None = None


class DownloadWorkflow:
    """One admitted operation, retaining the existing HTTP pool/browser sequence.

    Inputs are private track copies. Events contain keys and an operation ID;
    effects are committed before delivery. Only an ``attended`` run shows the
    browser for the gates that need a person; otherwise they fail with their
    reason. Without the person's gate agreement in ``config`` no gate is opened.
    """

    def __init__(self, service, request, handle, *, client, config, emit, attended=False, progress=None):
        self.service = service
        self.attended = attended
        self.request = request
        self.handle = handle
        self.client = client
        self.config = config
        self.emit = emit
        self.progress = progress

    def send(self, kind, **values):
        if "message" in values:
            values["message"] = log_safe_text(values["message"])
        self.emit(DownloadEvent(self.handle.id, kind, **values))

    def failed(self, track, error, *, label="", message=None):
        values = dict(key=track.key, label=label, message=message or str(error),
                      group=_gate_failure_group(error) if isinstance(error, Exception) else "other")
        if isinstance(error, PublishedFileUnrecorded):
            self.send("unrecorded", path=error.result.path, **values)
        else:
            self.send("failed", **values)

    def normalise(self, track, url):
        if not self.request.source or not links_module.hub_links(track):
            return url, False
        changed = bool(
            collection.expand_link_hubs(
                [track], timeout=self.request.timeout, cancel=self.handle.cancel
            )
        )
        if changed:
            fields = {
                name: deepcopy(getattr(track, name))
                for name in (
                    "purchase_url",
                    "purchase_title",
                    "extra_links",
                    "description",
                )
            }
            self.service.metadata.merge_track_metadata(
                self.request.source, self.request.generation, {track.key: fields}
            )
            self.send("metadata", key=track.key, fields=fields)
        return acquisition_download_link(track, links_module.categorise(track)), changed

    def fetch(self, track, url):
        def on_progress(downloaded, total):
            pct = min(1.0, downloaded / total) if total and total > 0 else 0.5
            self.send("progress", key=track.key, progress=pct)

        self.send("progress", key=track.key)
        return self.service.fetch(
            self.client(),
            track,
            self.request.directory,
            gate_url=url,
            on_progress=on_progress,
            cancel=self.handle.cancel,
        )

    def attempt(self, item):
        track, url = item
        changed = False
        token = gate_models.gate_write_possible.set(False)
        observation = gate_models.gate_write_observer.set(
            lambda actual: self.send("gate_write", key=track.key, fields={"url": actual or url})
        )
        page = gate_models.gate_page_observer.set(
            lambda actual: self.send("gate_page", key=track.key, fields={
                "page": handoff_key(actual), "target": gate_target(actual),
            })
        )
        try:
            check_cancelled(self.handle.cancel)
            if is_free_page(url or ""):  # no gate: it asks for nothing, so no agreement is needed
                return track, url, "downloaded", self.fetch(track, url), False
            if track.provider != "soundcloud":
                return track, url, "no_download", None, False
            url, changed = self.normalise(track, url)
            check_cancelled(self.handle.cancel)
            if not downloadable(track, url):
                if changed:
                    return track, url, "no_download", None, changed
                raise gate_models.GateUnavailable("no proven download route after link inspection")
            if url and getattr(self.config, "gates_agreed", False) is not True:
                raise gate_models.GateAgreementRequired("the gate information was not accepted yet")
            return track, url, "downloaded", self.fetch(track, url), changed
        except Cancelled:
            return track, url, "cancelled", None, changed
        except Exception as exc:
            if gate_models.gate_write_possible.get() and not isinstance(exc, PublishedFileUnrecorded):
                exc = gate_models.GateEffectUnknown(str(exc))
            elif isinstance(exc, gate_models.GateGone) and not (
                url and (links_module.store_for_url(url) == "gate" or can_resolve(url))
            ):
                exc = gate_models.GateUnavailable(str(exc))
            return track, url, "failed", exc, changed
        finally:
            possible = gate_models.gate_write_possible.get()
            gate_models.gate_write_possible.reset(token)
            gate_models.gate_page_observer.reset(page)
            gate_models.gate_write_observer.reset(observation)
            if not possible:
                self.send("gate_no_write", key=track.key)

    def run_batch(self, items):
        items = [item for item in items if downloadable(*item)]
        progress = _BatchProgress(total=len(items))
        if self.progress:
            self.progress("Downloading", 0, len(items))
        started, op = time.monotonic(), self.handle.id[:8]
        LOGGER.info("Download batch started: %d tracks op=%s", len(items), op)
        try:
            # Exiting the pool waits for actual thread completion, including cancel.
            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = [pool.submit(self.attempt, item) for item in items]
                for index, future in enumerate(as_completed(futures), 1):
                    track, url, outcome, result, changed = future.result()
                    verdict = progress.record(track, url, outcome, result, changed, attended=self.attended)
                    if verdict not in {"waiting", "not_started", "no_download"}:
                        _log_outcome(track, url, verdict, result if verdict == "failed" else None)
                    if verdict == "downloaded":
                        self.send("downloaded", key=track.key, path=Path(result))
                    elif verdict == "failed":
                        self.failed(track, result, label=track.label)
                    else:
                        self.send(verdict, key=track.key)
                    if self.progress:
                        self.progress("Downloading", index - progress.cancelled, len(items))
            if progress.hubs_changed:
                self.send("hubs")
            if progress.browser_items:
                self.browser_pass(progress)
        except BaseException as exc:
            LOGGER.info("Download batch ended: outcome=%s type=%s op=%s elapsed=%.3fs",
                        "cancelled" if isinstance(exc, Cancelled) else "raised",
                        type(exc).__name__, op, time.monotonic() - started)
            raise
        LOGGER.info("Download batch ended: %d downloaded, %d failed, %d cancelled, %d left for another run, "
                    "of %d op=%s elapsed=%.3fs", progress.completed, progress.failed,
                    progress.cancelled, progress.deferred, progress.total, op, time.monotonic() - started)
        self.send("summary", summary=progress.summary())

    def browser_pass(self, progress):
        tracks = {track.key: track for track, _url in progress.browser_items}
        urls = {track.key: url for track, url in progress.browser_items}
        started, op = time.monotonic(), self.handle.id[:8]
        LOGGER.info("Browser gate batch started: %d gates op=%s", len(tracks), op)
        result = None
        entered = False

        def bind(key, url):
            self.send("gate_write", key=key, fields={"url": url})

        total = len(tracks)
        def advance(done):
            if self.progress:
                self.progress("Downloading gates in the background", total - len(tracks) + done, total, "gates")

        try:
            self.send("browser_started", count=total)
            advance(0)
            check_cancelled(self.handle.cancel)
            entered = True
            result = self.service.finish_gates(
                progress.browser_items,
                self.request.directory,
                self.handle.cancel,
                config=self.config,
                status=lambda message: self.send("status", message=message),
                attend=lambda _reasons: self.attended,
                progress=advance,
                bind=bind,
            )
        except Cancelled:
            result = FileBatchResult(cancelled=True)
        except Exception as exc:
            error = (
                gate_models.GateEffectUnknown("The browser did not confirm the gate outcome")
                if entered else gate_models.GateUnavailable(str(exc))
            )
            result = FileBatchResult(failures=tuple((key, error) for key in tracks))
        except BaseException as exc:
            LOGGER.info("Browser gate batch ended: outcome=raised type=%s op=%s elapsed=%.3fs",
                        type(exc).__name__, op, time.monotonic() - started)
            raise
        finally:
            if result is not None:
                LOGGER.info("Browser gate batch ended: %d downloaded, %d failed%s op=%s elapsed=%.3fs",
                            len(result.completed), len(result.failures), ", cancelled" if result.cancelled else "",
                            op, time.monotonic() - started)
            self.send("browser_finished")
        advance(len(result.completed) + len(result.failures))
        for complete in result.completed:
            _log_outcome(tracks[complete.key], urls[complete.key], "downloaded in the browser")
            progress.completed += 1
            self.send("downloaded", key=complete.key, path=complete.path)
        for key, exc in result.failures:
            if isinstance(exc, gate_models.GateGone):
                # A browser attempt does not prove that it stopped before submitting.
                exc = gate_models.GateEffectUnknown("The browser did not confirm the gate outcome")
            reason = progress.browser_reasons.get(key)
            _log_outcome(tracks[key], urls[key], "failed in the browser", exc, after=reason)
            progress.failed += 1
            progress.failure_groups[_gate_failure_group(exc)] += 1
            message = f"{exc} (after: {reason})" if reason else str(exc)
            self.failed(tracks[key], exc, message=message, label=tracks[key].label)
        if result.cancelled:
            settled = {item.key for item in result.completed} | {
                key for key, _exc in result.failures
            }
            for key in tracks.keys() - settled:
                progress.cancelled += 1
                self.send("cancelled", key=key)
