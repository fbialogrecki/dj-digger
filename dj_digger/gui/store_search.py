"""Desktop store discovery commands. Opaque handles, never client-supplied URLs."""

from copy import deepcopy
from dataclasses import asdict
from uuid import uuid4

from .. import links
from ..automation_errors import AutomationError
from ..services import store_search as stores
from ..services.operations import OperationBusy
from ..webext.link import ExtensionMissing
from ..webext.page import PageError


class StoreSearch:
    store_context = None
    store_cancel = None
    store_pending = None

    def reset_stores(self):
        if self.store_cancel is not None:
            self.store_cancel.set()
        self.store_context = self.store_pending = None
        self.store_choices = {}

    def store_source(self):
        return self.record.source if self.record else ""

    def store_csv(self):
        return bool(self.record and self.record.source.startswith(f"csv:{self.record.provider}:"))

    def store_allowed(self, track):
        return bool((self.record or self.folder) and stores.permitted(track, self.store_csv()))

    def store_current(self, context):
        return (context is not None and context is self.store_context
                and context[0] == self.generation and not self.closing
                and self.services.state.db.store_revision(context[1]) == context[2])

    async def overlay_stores(self, tracks):
        saved = await self.io(stores.decisions, self.services.state.db, tracks)
        stores.apply_decisions(tracks, saved)
        return saved

    async def store_imported(self, record):
        context = self.store_context
        mode = self.services.config.store_search
        if (mode == "never" or self.record is not record or record.partial or record.youtube_api
                or not self.store_current(context)):
            return
        tracks = [r.track for r in self.rows]
        targets = await self.io(stores.eligible, self.services.state.db, tracks, user_supplied=self.store_csv())
        if not targets or not self.store_current(context):
            return
        token = uuid4().hex
        keys = {track.key for track, _ in targets}
        self.store_pending = token, keys, False, set()
        payload = dict(generation=self.generation, source=record.source, token=token)
        if mode == "always" and not self.services.operations.active():
            await self.dispatch("store_search", payload)
        else:
            self.send("storeOffer", dict(payload, count=len(keys)))

    def store_results(self, code, results=(), saved=None, resume=""):
        payload = []
        for result in results:
            token = uuid4().hex
            self.store_choices[token] = result
            prior = saved.get((result.key, result.store))
            candidates = [{k: v for k, v in asdict(c).items() if k not in ("url", "store")}
                          for c in result.candidates]
            payload.append(dict(key=result.key, store=result.store, token=token, status=result.status,
                                saved=prior.status if prior else "", candidates=candidates))
        self.send("storeResults", dict(generation=self.generation, source=self.store_source(),
                                       code=code, results=payload, resume=resume))

    def store_request(self, values):
        return (values.get("generation") == self.generation and self.store_current(self.store_context)
                and values.get("source", self.store_source()) == self.store_source())

    def store_tracks(self, keys):
        tracks = [r.track for r in self.rows if r.track.key in keys and not r.track.youtube_api]
        allowed = {t.key for t in tracks if self.store_allowed(t)}
        return [deepcopy(t) for t in tracks if t.key in allowed]

    async def action_store_review(self, values):
        if not self.store_request(values):
            return self.store_results("stale")
        context = self.store_context
        tracks = self.store_tracks(set(values.get("keys", [])))
        saved = await self.io(stores.decisions, self.services.state.db, tracks)
        if self.store_current(context):
            self.store_choices.clear()
            self.store_results("ok" if saved else "empty", saved.values(), saved)

    async def action_store_search(self, values):
        if not self.store_request(values):
            return self.store_results("stale")
        context = self.store_context
        if "token" in values:
            if (not self.store_pending or values["token"] != self.store_pending[0]
                    or values.get("source") != context[1]):
                return self.store_results("stale")
            _, keys, manual, completed = self.store_pending
        else:
            keys, manual, completed = set(values.get("keys", [])), True, set()
        tracks = self.store_tracks(keys)
        if not tracks:
            return self.store_results("blocked" if keys else "empty")
        db = self.services.state.db
        code, found = "ok", []

        async def work(handle):
            nonlocal code
            self.store_pending = None
            self.store_choices.clear()
            self.store_cancel = handle.cancel

            def progress(result, done, total):
                handle.report("store_search", done, total, "items")
                completed.add((result.key, result.store))
                found.append(result)

            try:
                results = await self.io(stores.search, db, tracks, handle.cancel, manual=manual,
                                        user_supplied=self.store_csv(), preferred=self.services.config.cart_version,
                                        listener=self.services.browser_link, completed=completed, progress=progress,
                                        current=lambda: self.store_current(context))
                if handle.cancel.is_set():
                    code = "cancelled"
                elif not results:
                    code = "empty"
                return results
            except ExtensionMissing:
                code = "missing"
                return found
            except (AutomationError, PageError, OSError):
                code = "blocked"
            finally:
                self.store_cancel = None
            return []

        try:
            # Its own lane: a first search can take an hour, and downloads and carts go on meanwhile.
            results = await self.job("store_search", work, lane="search")
        except OperationBusy:
            return self.store_results("busy")
        if not self.store_current(context):
            if context[0] == self.generation:
                self.store_results("stale")
            return
        saved = await self.refresh_stores(context)
        if saved is None:
            return
        resume = ""
        if code in ("cancelled", "missing"):
            resume = uuid4().hex
            self.store_pending = resume, keys, manual, completed
        self.store_results(code, results, saved, resume)

    async def refresh_stores(self, context):
        saved = await self.io(stores.decisions, self.services.state.db, [r.track for r in self.rows])
        if not self.store_current(context):
            return None
        stores.apply_decisions([r.track for r in self.rows], saved)
        for row in self.rows:
            row.records = links.categorise(row.track)
        self.send_rows(self.generation)
        return saved

    async def action_store_cover(self, values):
        """One shown candidate's cover by its result token and index; the address never comes from the window.
        Always answered, '' when absent or refused, so the window's few requests in flight move on."""
        from ..stores.search import artwork_bytes
        from .artwork import store_cover
        token, index, image = values.get("token"), values.get("index"), ""
        token = token if isinstance(token, str) else ""
        index = index if type(index) is int else -1
        try:
            result = self.store_choices.get(token)
            if (result and 0 <= index < len(result.candidates)
                    and result.candidates[index].artwork and not self.closing):
                image = await self.io(lambda: store_cover(artwork_bytes(result.candidates[index].artwork)))
        finally:
            if not self.closing:
                self.send("storeCover", dict(token=token, index=index, image=image), copy=False)

    async def action_store_decide(self, values):
        token = values.get("token")
        if (not self.store_request(values) or values.get("source") != self.store_source()
                or not isinstance(token, str) or token not in self.store_choices):
            return self.store_results("stale")
        result = self.store_choices.pop(token)
        context = self.store_context
        choice = values.get("choice")
        args = self.services.state.db, result.key, result.store
        guards = dict(expected=result.revision, current=lambda: self.store_current(context))
        if choice == "forget":
            changed = await self.io(stores.forget, *args, **guards)
            status = ""
        elif result.candidates and (choice == "reject" or
                                    type(choice) is int and 0 <= choice < len(result.candidates)):
            item = None if choice == "reject" else result.candidates[choice]
            changed = await self.io(stores.decide, *args, item, **guards)
            status = "manual" if item else "rejected"
        else:
            return self.store_results("blocked")
        if not changed:
            return self.store_results("stale")
        if await self.refresh_stores(context) is not None:
            self.send("storeDecision", dict(generation=self.generation, source=context[1],
                                            key=result.key, store=result.store, status=status))
