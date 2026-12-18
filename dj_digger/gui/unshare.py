"""One desktop review per selection or outermost download job."""

from .. import browser
from ..models import Cancelled
from ..services.unshare import Unshare, UnshareError, browser_url, repost_label


class RepostReview:
    def __init__(self, backend, handle, *, manual=False):
        self.backend = backend
        self.handle = handle
        self.generation = backend.generation
        self.mode = "manual" if manual else backend.services.config.unshare
        self.service = Unshare(lambda: backend.services.client)
        self.started = self.interrupted = False
        self.failure = ""
        self.items = []

    def current(self):
        worker = self.backend
        return (
            not self.interrupted
            and not worker.closing
            and not self.handle.cancel.is_set()
            and worker.services.operations.current(self.handle)
            and self.generation == worker.generation
            and (self.mode == "manual" or self.mode == worker.services.config.unshare)
        )

    def observe(self, event):
        if event.kind == "cancelled" or (event.kind == "summary" and event.summary.cancelled):
            self.interrupted = True

    async def before(self):
        if self.started or self.mode not in ("ask", "always"):
            return
        self.started = True
        if not self.current():
            self.interrupted = True
            return
        self.handle.report("unshare_read")
        try:
            await self.backend.io(self.service.before, self.handle.cancel)
        except UnshareError as exc:
            self.failure = exc.code
        except Exception:
            self.failure = "unavailable"
        finally:
            self.handle.report("")

    def result(self, reason, removed=(), unknown=(), remaining=()):
        self.backend.send(
            "unshareResult",
            dict(
                operation=self.handle.id,
                mode=self.mode,
                items=self.items,
                reason=reason,
                removed=list(map(str, removed)),
                unknown=list(map(str, unknown)),
                remaining=list(map(str, remaining)),
            ),
        )

    async def finish(self, tracks=None):
        if not self.current() or (tracks is None and not self.started):
            return
        if self.failure:
            if self.failure != "session":
                self.result(self.failure)
            return
        worker, handle = self.backend, self.handle
        if tracks is not None:
            # Repeated playlist entries may share one provider identity. Never
            # let order resolve a disagreement about its destination.
            unique, urls = {}, {}
            for track in tracks:
                url = browser_url(track)
                if (
                    track.id in unique
                    and browser_url(unique[track.id]) != url
                    or url
                    and urls.setdefault(url, track.id) != track.id
                ):
                    return self.result("selection")
                unique.setdefault(track.id, track)
            tracks = tuple(unique.values())
        handle.report("unshare_read")
        try:
            if tracks is None:
                review = await worker.io(self.service.after, handle.cancel)
            else:
                review = await worker.io(self.service.manual, tracks, handle.cancel)
        except UnshareError as exc:
            self.failure = exc.code
        except Exception:
            self.failure = "unavailable"
        if not self.current():
            return
        if self.failure:
            if tracks and self.failure in ("unavailable", "session", "incomplete", "rate_limit"):
                self.items = [
                    dict(
                        id=str(t.id),
                        title=repost_label(t.title),
                        artist=repost_label(t.artist),
                        url=url,
                        origin="browser",
                    )
                    for t in tracks
                    if (url := browser_url(t))
                ]
            if not self.items:
                return self.result(self.failure)
            account, username, existing = "", "", 0
        else:
            account, username, existing = (
                str(review.account_id),
                review.username,
                review.existing_count,
            )
            self.items = [
                dict(id=str(t.id), title=t.title, artist=t.artist, url=t.url, origin=t.origin)
                for t in review.items
            ]
            if not self.items:
                if tracks:
                    self.result("empty")
                return

        # No gate currently supplies a verified mutation receipt. In both enabled
        # modes every addition requires the desktop's explicit per-item selection.
        handle.report("unshare_review")
        payload = dict(
            operation=handle.id,
            mode=self.mode,
            accountId=account,
            username=username,
            existingCount=existing,
            items=self.items,
            reason=self.failure,
        )
        try:
            answer = await worker.request_answer(
                "unshareReview", payload, handle.cancel, current=self.current
            )
        except Cancelled:
            return
        items = {item["id"]: item for item in self.items}
        ids = answer.get("ids") if isinstance(answer, dict) else None
        if (
            not self.current()
            or not isinstance(ids, list)
            or not ids
            or len(items) != len(self.items)
            or len(ids) > len(items)
            or any(not isinstance(key, str) or key not in items for key in ids)
            or len(set(ids)) != len(ids)
            or answer.get("accountId") != account
            or answer.get("action") != ("open" if self.failure else "remove")
        ):
            return self.result("selection")
        if self.failure:
            for i, key in enumerate(ids):
                if not self.current():
                    return self.result("cancelled", remaining=ids[i:])
                handle.report("unshare_open", i, len(ids), "links")
                if not await worker.io(
                    browser.open_url, items[key]["url"], worker.services.config.browser
                ):
                    return self.result("unavailable", remaining=ids[i:])
            handle.report("unshare_open", len(ids), len(ids), "links")
            return self.result("opened")

        def progress(done, total):
            handle.report("unshare_remove", done, total)

        progress(0, len(ids))
        try:
            outcome = await worker.io(
                self.service.remove, tuple(map(int, ids)), handle.cancel, self.current, progress
            )
        except Exception:
            # An unexpected failure may follow a write. Do not retry, log the
            # transport exception or claim that any selected item was untouched.
            return self.result("unconfirmed", unknown=ids)
        self.result(outcome.reason, outcome.removed, outcome.unknown, outcome.remaining)
