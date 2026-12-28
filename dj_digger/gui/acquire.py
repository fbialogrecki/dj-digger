"""The desktop's one "Download / add to cart" job: its order, its one question and its report (§3.5)."""

import re
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from ..automation_errors import AutomationError
from ..config import is_real_email, real_name
from ..diagnostics import log_safe_text
from ..links import categorise, is_openable
from ..models import check_cancelled
from ..paths import playlist_download_directory
from ..services import store_search as stores
from ..services.acquire import (
    ADDED_EARLIER,
    NO_FILE,
    STORES,
    AcquireLedger,
    AcquireRun,
    cart_requests,
    replayable,
)
from ..services.downloads import DownloadRequest, DownloadWorkflow, acquisition_download_link
from ..webext.link import ExtensionError, ExtensionMissing
from ..webext.page import PageError


@dataclass
class Acquired:
    """The last run, kept for its report's own next steps; the next click replaces it."""

    run: AcquireRun
    request: DownloadRequest
    record: object
    scope: str
    generation: object
    marked: set = field(default_factory=set)
    notice: list | None = None
    id: str = field(default_factory=lambda: uuid4().hex)


class AcquireJobs:
    # Store Adds of this desktop session that a run must never repeat (services/acquire.py).
    acquire_ledger = None
    acquired = None

    async def action_acquire(self, values):
        """Each selected track by the route fixed at the click: downloaded, or put in its store's cart."""
        rows, record = self.targets(values), self.record
        if not rows:
            return
        services, config = self.services, self.services.config
        source = record.source if record else ''
        self.acquire_ledger = self.acquire_ledger or AcquireLedger(
            services.state.db.path.with_name('acquire-holds.sqlite3'))
        directory = playlist_download_directory(config.download_directory,
                                                record.title if record and not record.youtube_api else '')
        request = DownloadRequest(source, services.state.db.crate_generation(source), directory, 20)
        scope = self.view_scope()
        run = AcquireRun(rows, order=values.get('order', ()), source=source, generation=request.generation,
                         directory=directory, status=lambda key: services.state.get(key, scope),
                         ledger=self.acquire_ledger, routes=values.get('routes', 'both'),
                         prefer=config.prefer, stores=values.get('stores', ()),
                         search=config.store_search != 'never')
        if any(role in {'gate_only', 'both'} for role in run.roles.values()):
            services.client  # a client that cannot start says so before anything runs
            if config.first_run:
                config.first_run = False
                self.send('message', {'text': 'Downloading to {0}; change the folder in Settings', 'args': [config.download_directory]})
        acquired = Acquired(run, request, record, scope, values['generation'])
        await self.acquire_job(acquired, lambda handle: self.acquire_all(acquired, handle))

    async def action_acquire_next(self, values):
        """A step the person picked in the report. ``id`` ties it to the run the report shows."""
        acquired, choice = self.acquired, values.get('choice')
        if acquired is None or values.get('id') != acquired.id:
            return
        run = acquired.run
        if choice == 'page':
            if url := acquire_page(run, values.get('key')):
                await self.io(self.services.opening.open_one, url, values['key'], self.services.config.browser, acquired.scope)
                await self.refresh_rows()
        elif choice in {'handoff', 'focus', 'playlist'}:
            async def quick(handle):
                acquired.notice = await getattr(self, 'acquire_' + choice)(acquired, handle)
            await self.acquire_job(acquired, quick)
        elif choice in {'resume', 'connect', 'retry', 'login', 'profile', 'gates', 'cart'}:
            await self.acquire_job(acquired, lambda handle: self.acquire_again(acquired, handle, choice))

    async def acquire_job(self, acquired, steps):
        """One job over the run, then its report: also after Cancel, a lost browser or an error."""
        started = False
        async def work(handle):
            nonlocal started
            started, acquired.notice, self.acquired = True, None, acquired
            try:
                await steps(handle)
            finally:
                acquired.run.stop()
                await self.refresh_rows()
        try:
            await self.job('Downloading or adding to carts', work)
        finally:
            if started and not self.closing:
                self.send('acquireReport', acquire_report(acquired, len(await self.io(acquired.run.retry_keys))))
                if self.scan_library and any(d.download and d.download.kind == 'downloaded'
                                             for d in acquired.run.dispositions.values()):
                    self.match_saved()

    async def acquire_all(self, acquired, handle):
        """The whole order of a run. Free first: gates, the stores, then the store search. Store first: the
        stores, the store search, then the gates that are left. Last, the one question about gates only a
        person can finish."""
        run, step = acquired.run, AcquireSteps(self, acquired, handle)
        if run.needs_consent and not await self.gates_agreed(handle.cancel):
            run.declined = True
        # A gate or hub can turn out to hold only a store link, so the stores have the last word either way.
        await self.fresh_login(run, handle.cancel)
        for phase in (step.gates, step.shop) if run.prefer == 'free' else (step.shop, step.gates, step.carts):
            await phase()
        waiting = () if run.browser_missing else run.person_keys()
        if waiting:
            choice = await self.ask_gates_or_cart(run, waiting, handle.cancel)
            if choice == 'open':
                await step.open(waiting)
            elif choice == 'cart':
                run.buy_instead(run.cart_keys(waiting))
                await step.carts()

    async def acquire_again(self, acquired, handle, choice):
        """The report's follow-ups. An uncertain cart is read again before anything is added a second time."""
        run, step = acquired.run, AcquireSteps(self, acquired, handle)
        if choice == 'connect':
            await self.connect_browser(handle.cancel)
        if choice in {'resume', 'connect', 'retry'}:
            run.browser_missing = False
            await run.reconcile(self.services.cart, handle.cancel)
            check_cancelled(handle.cancel)
            if choice == 'retry':
                await self.io(run.retry_held)
            run.resume()
            return await self.acquire_all(acquired, handle)
        if choice == 'cart':
            run.buy_instead(run.cart_keys(run.person_keys()))
            await step.carts()
        elif choice == 'gates':
            await step.open(run.person_keys())
        elif choice == 'login':
            await self.authenticate(handle.cancel)
            keys, run.signed_in = run.sign_in_keys(), True
            await step.open(keys)
        elif await self.gates_agreed(handle.cancel, again=True):
            await step.open(run.stopped_keys({'profile'}))

    async def fresh_login(self, run, cancel):
        """Before SoundCloud's own files: a saved login it no longer accepts is renewed now, else they are left out."""
        if not run.account_files():
            return
        def signed_in():
            return bool(self.services.client.oauth_token)
        had = await self.io(signed_in)
        self.login_expired_asked = True  # asked here, inside the run's own job
        try:
            run.signed_in = await self.io(self.services.check_login)
            check_cancelled(cancel)
            if had and not run.signed_in and await self.unless_closed(self.ask_login_expired(cancel), cancel):
                await self.unless_closed(self.authenticate(cancel), cancel)
                run.signed_in = await self.io(signed_in)
        except ValueError as exc:  # the sign-in did not work out; the report offers it again
            self.send('message', {'text': str(exc)})
        finally:
            self.login_expired_asked = False

    async def gates_agreed(self, cancel, *, again=False):
        """Once in a lifetime, before the first gate: what gates get. ``again`` asks for a missing name or email."""
        from .backend import field
        config = self.services.config
        if config.gates_agreed and not again:
            return True
        def validate(answer):
            if answer['user_email'] and not is_real_email(answer['user_email']):
                raise ValueError('Enter a valid email')
            return answer
        answer = await self.unless_closed(self.form(
            'Free downloads behind gates',
            'A gate gives the file for something in return. dj-digger opens gates for you: they get this name and '
            'email, and they may like, follow, repost or comment from the accounts you are signed in to in your '
            'browser. You are asked this only once; Settings can change the name and email and switch likes, follows '
            'and reposts off.',
            [field('user_name', 'Name', real_name(config.user_name)),
             field('user_email', 'Email', config.user_email if config.has_real_email() else '',
                   hint='Some gates ask for one before the download.')],
            validate, cancel, ok='Agree and continue', dismiss='Not now'), cancel)
        if answer is None:
            return False
        if not await self.io(self.services.accounts.save_preferences, {**answer, 'gates_agreed': True}):
            raise OSError('Could not save preferences')
        return True

    async def ask_gates_or_cart(self, run, waiting, cancel):
        """The run's one question, at its end: ``open``, ``cart`` or None for later."""
        from .backend import field, lines_field
        in_store = run.cart_keys(waiting)
        options = [['open', 'Open gates ({0})', len(waiting)]]
        if in_store:
            options.append(['cart', 'Add to cart ({0})', len(in_store)])
        lines = [['{0}: {1}', run.rows[key].track.label, acquire_reason(run, key)] for key in waiting]
        def opened(ident):
            # The browser panel shows how many wait and may answer this question (action_remote).
            self.gates_waiting = (ident, len(waiting))
            self.publish_browser()
        try:
            answer = await self.unless_closed(self.ask(
                'Some gates need you', 'Everything else is done. These gates want something only you can do, such as a '
                'login or a CAPTCHA.',
                [lines_field('gates', '', lines), field('next', '', 'open', 'buttons', options)],
                cancel, dismiss='Not now', opened=opened), cancel, {})
        finally:
            self.gates_waiting = None
            self.publish_browser()
        return answer.get('next')

    async def acquire_search(self, acquired, handle):
        """The one place a run looks tracks up in the stores: last with free first, before the gates with the
        store first. The tracks and their order are AcquireRun.search_keys(); what is already decided is
        not looked up again, and every new answer is saved. True when a track got a store link."""
        run, config = acquired.run, self.services.config
        keys = run.search_keys()
        if not keys:
            return False
        csv = acquired.request.source.startswith('csv:')
        rows = [run.rows[key] for key in keys]
        tracks = [row.track for row in rows if stores.permitted(row.track, csv)]
        db, wanted = self.services.state.db, run.stores or STORES
        done = set(await self.io(stores.decisions, db, tracks))
        done.update((track.key, store) for track in tracks for store in STORES if store not in wanted)
        try:
            await self.io(stores.search, db, tracks, handle.cancel, manual=True, user_supplied=csv,
                          preferred=config.cart_version, listener=self.services.browser_link, completed=done,
                          progress=lambda _result, count, total: handle.report('store_search', count, total, 'items'))
        except ExtensionMissing:
            run.browser_missing = True
        except (AutomationError, PageError, OSError):
            pass  # what it did not answer is reported as not finished
        saved = await self.io(stores.decisions, db, tracks)
        stores.apply_decisions(tracks, saved)
        outcomes, asked = {}, {track.key for track in tracks}
        for row in rows:
            answers = [saved[key].status if (key := (row.track.key, store)) in saved else '' for store in wanted]
            outcomes[row.track.key] = (
                'found' if {'manual', 'certain'} & set(answers) else 'choose' if 'choose' in answers
                else 'unfinished' if '' in answers and row.track.key in asked else 'none')
            row.records = categorise(row.track)
        run.searched(rows, outcomes)
        check_cancelled(handle.cancel)
        return 'found' in outcomes.values()

    async def acquire_focus(self, acquired, handle):
        await self.services.cart.focus_carts()

    async def acquire_playlist(self, acquired, handle):
        """Hand the Beatport tracks the cart could not take to Soundiiz as one playlist."""
        from ..services.purchases import prepare_playlist
        record, (requests, outcome) = acquired.record, acquired.run.playlist()
        exported = await prepare_playlist(requests, outcome, record.title if record and not record.youtube_api else '',
                                          Path(self.services.config.download_directory), self.services.config.browser,
                                          io=self.io)
        return [PLAYLIST_NOTES['limit' if exported.limit_exceeded else 'failed' if exported.import_failed else 'sent'],
                str(exported.path or '')]

    async def acquire_handoff(self, acquired, handle):
        """Hand the report's next failed pages to the browser once, off the UI thread; the outcome as a note.
        Tabs change no row, hold or status, and nothing here retries, reconnects or falls back (§3.5)."""
        from ..webext import link, page
        run = acquired.run
        urls, _left = run.handoff_urls()
        handle.report('Opening failed pages in the browser', 0, len(urls), 'links')
        try:
            result = await self.io(page.hand_off, urls)
        except ValueError:
            run.handoff_consume(urls)  # refused locally before anything was sent: never offered again
            return [HANDOFF_NOTES['refused'], len(urls)]
        except AutomationError as exc:
            if isinstance(exc, ExtensionMissing):
                code = 'site_access' if str(exc) == link.SITE_ACCESS else 'missing'
            else:
                code = exc.code if isinstance(exc, ExtensionError) else ''
            if code not in {'site_access', 'missing', 'unknown_cmd', 'no_window'}:
                # Sent, but delivery is unknown: the whole batch is spent so no page can open twice.
                run.handoff_consume(urls)
                code = 'unconfirmed'
            return [HANDOFF_NOTES[code], len(urls)]
        handle.report('Opening failed pages in the browser', result.opened, len(urls), 'links')
        run.handoff_consume(urls[:result.opened])
        if result.opened < len(urls):
            return [HANDOFF_NOTES['partial'], result.opened, len(urls)]
        return [HANDOFF_NOTES['grouped' if result.grouped else 'ungrouped'], result.opened]


class AcquireSteps:
    """The passes of one job over a run: its gates, its carts, and the store search between or after them."""

    def __init__(self, worker, acquired, handle):
        self.worker, self.acquired, self.run, self.handle = worker, acquired, acquired.run, handle

    async def gates(self, attended=False, given_away=False):
        """Every gate in line, or only the files a store page gave away, then once more those a passing fault stopped."""
        await self.gate_batches(attended, given_away)
        if self.run.second_try():
            await self.gate_batches(attended, given_away)

    async def gate_batches(self, attended, given_away):
        """Batches of gates, each settled and its holds freed before the next one is reserved."""
        worker, run, handle = self.worker, self.run, self.handle
        put, flushing = worker.progress_batch({'generation': self.acquired.generation})
        done, total = 0, len(run.downloads_waiting(given_away))
        def emit(event):
            run.record_download(event)
            if event.kind == 'progress':
                put(event.key, event.progress)
            elif event.kind == 'downloaded':
                put(event.key, 1.0)
            elif event.kind in {'waiting', 'no_download', 'not_started'}:
                put(event.key, .5)  # on to the browser, the store or a later run
            elif event.kind in {'failed', 'unrecorded', 'cancelled'}:
                put(event.key, -1)
            elif event.kind == 'status':
                worker.send('message', {'text': event.message})
        def progress(stage, count, of, unit='tracks'):
            # The browser counts its own batch; the tracks count over the whole run.
            handle.report(stage, *((count, of) if unit == 'gates' else (done + count, total)), unit)
        workflow = DownloadWorkflow(worker.services.downloads, self.acquired.request, handle,
                                    client=lambda: worker.services.client, config=worker.services.config,
                                    emit=emit, attended=attended, progress=progress)
        while items := await worker.io(run.download_items, given_away):
            try:
                async with flushing():
                    await worker.io(workflow.run_batch, items)
            finally:
                run.seal_gates()
            done += len(items)
            check_cancelled(handle.cancel)

    async def open(self, keys):
        """The person is there now: these gates once more, in a window if they need one."""
        self.run.open_gates(keys)
        await self.gates(attended=True)
        await self.shop()

    async def shop(self):
        await self.carts()
        if await self.worker.acquire_search(self.acquired, self.handle):
            await self.carts()

    async def carts(self):
        worker, run, handle, acquired = self.worker, self.run, self.handle, self.acquired
        if run.routes == 'download':
            return
        services = worker.services
        fresh = await worker.reloaded(list(run.rows.values()), acquired.record)
        await run.run_cart(
            services.cart, fresh, handle.cancel, status=run.status, nyp_price=services.config.nyp_price, op=handle.id[:8],
            progress=lambda update: handle.report(update.stage, update.completed, update.total, 'items'))
        def remember():
            # A track now in a store's cart was acted on, as an opened link is (§3.3).
            for key in run.keys:
                if run.dispositions[key].kind == 'in_cart' and key not in acquired.marked:
                    services.state.mark_opened(key, acquired.scope)
                    acquired.marked.add(key)
            _requests, outcome = run.playlist()
            if run.source and outcome.results:
                services.library.remember_beatport(run.source, run.generation, outcome)
        await worker.io(remember)
        check_cancelled(handle.cancel)
        if run.downloads_waiting(given_away=True):
            await self.gates(given_away=True)
            await self.carts()  # a file that did not come can still be bought


# The report's sections, in order; every track is in exactly one (acquire_section). The last two start folded.
ACQUIRE_SECTIONS = (('downloaded', 'Downloaded'), ('cart', 'In the cart'), ('failed', 'Failed'),
                    ('skipped', 'Skipped'), ('unconfirmed', 'Unconfirmed'))
# What a row says when its kind alone says it (services/acquire.py).
ACQUIRE_REASONS = {
    'owned': 'already owned', 'skip': 'marked Skip', 'gate_not_started': 'not started', 'store_not_started': 'not started',
    'gone': 'the gate is gone', 'refused': 'the gate refused the download', 'no_download': 'no download offered',
    'search_not_started': 'the store search did not finish', 'choose': 'several store tracks match; choose one',
    'shared_gate': 'same gate as {0}, so it was not opened again',
    'cart_uncertain': 'sent to the cart but not confirmed; look in the cart',
    'store_report': 'its store link is gone',
}
# By (route, whether the store search was part of the run).
NOTHING_FOUND = {
    ('download', False): 'no free download',
    ('cart', True): 'not found in the stores', ('cart', False): 'no store link',
    ('both', True): 'no free download and not found in the stores', ('both', False): 'no free download and no store link',
}
PLAYLIST_NOTES = {
    'limit': 'Soundiiz accepts at most 200 tracks; the playlist file was saved to {0}',
    'failed': 'Soundiiz did not take the playlist; its file was saved to {0}',
    'sent': 'Soundiiz opened with the playlist; its file is {0}',
}


def acquire_held(disposition):
    """Nothing was sent because an earlier attempt, perhaps before a restart, may have gone through."""
    cart, event = disposition.cart, disposition.download
    # The run itself writes a blocked gate row; every workflow event carries its operation ID.
    return bool(cart and cart.code == 'pending_review' or disposition.kind == 'gate_report' and event
                and not event.operation_id and event.message in CART_REASONS)


def acquire_section(disposition):
    kind = disposition.kind
    if disposition.unproven or kind == 'cart_uncertain' or acquire_held(disposition):
        return 'unconfirmed'
    return {'downloaded': 'downloaded', 'in_cart': 'cart', 'owned': 'skipped', 'skip': 'skipped',
            'duplicate': 'skipped', 'shared_gate': 'skipped'}.get(kind, 'failed')


def acquire_reason(run, key):
    """Plain words for one track as [template, *values] for the bridge to translate; gate and store texts
    stay values, never templates."""
    reason = _acquire_reason(run, key)
    disposition = run.dispositions[key]
    if (key in run.unsold and key not in run.by_email and acquire_section(disposition) == 'failed'
            and disposition.kind in {*NO_FILE, 'gate_report', 'store_report'}):
        return ['{0}; not found in the stores', reason]
    return reason


def _acquire_reason(run, key):
    disposition = run.dispositions[key]
    kind, cart, event = disposition.kind, disposition.cart, disposition.download
    if disposition.unproven:
        return ['the gate may have been used; look there first']
    if acquire_held(disposition):
        return ['an earlier attempt may have gone through']
    if kind == 'in_cart':
        return ['{0}; free if you give Bandcamp your email', cart_status(cart)] if key in run.by_email else cart_status(cart)
    if kind == 'store_report' and cart and cart.free:
        return [BY_EMAIL if cart.free == 'email' else GIVEN_AWAY]
    if kind in {'store_report', 'duplicate'} and cart:
        return store_reason(cart)
    if run.needs_sign_in(key):
        return failure_reason('login', '')
    if kind == 'gate_report' and event:
        return failure_reason(event.group, event.message)
    if kind == 'shared_gate':
        return [ACQUIRE_REASONS[kind], run.rows[run.shared[key]].track.label]
    if kind == 'neither':
        return [NOTHING_FOUND[run.routes, run.search]]
    if kind == 'gate_not_started' and run.declined:
        return ['waits for your answer about gates']
    if kind.endswith('_not_started') and run.browser_missing:
        return ['not started: the browser is not connected']
    return [ACQUIRE_REASONS[kind]] if kind in ACQUIRE_REASONS else []


def acquire_page(run, key):
    """The page where a person can finish this track by hand: its gate, its store, else the track itself."""
    row = run.rows.get(key)
    if row is None:
        return None
    disposition = run.dispositions[key]
    gate = acquisition_download_link(row.track, row.records)
    store = next((url for _store, url in cart_requests((row,), run.stores)[0].links), None)
    pages = (store, gate) if disposition.cart is not None or disposition.kind.startswith('store') else (gate, store)
    if disposition.kind in NO_FILE:
        pages = (store,)
    return next((url for url in (*pages, row.track.permalink_url) if url and is_openable(url)), None)


def acquire_report(acquired, retry):
    """The run's one report: a section per outcome in the order of the selection, and the steps still open.
    ``retry`` counts the tracks an unconfirmed attempt holds back."""
    run = acquired.run
    rows = {name: [] for name, _ in ACQUIRE_SECTIONS}
    for key in run.keys:
        disposition = run.dispositions[key]
        name = acquire_section(disposition)
        rows[name].append(dict(key=key, label=run.rows[key].track.label, reason=acquire_reason(run, key),
                               choose=disposition.kind == 'choose' or key in run.choices and name == 'failed',
                               page=(name in {'failed', 'unconfirmed'} or disposition.kind == 'shared_gate'
                                     or name == 'cart' and key in run.by_email)
                               and bool(acquire_page(run, key))))
    person = run.person_keys()
    actions = []
    def offer(name, label, count=1):
        if count:
            actions.append([name, label, count])
    if run.browser_missing:
        offer('connect', 'Connect browser and try again')
    else:
        offer('gates', 'Open gates ({0})', len(person))
        offer('cart', 'Add to cart ({0})', len(run.cart_keys(person)))
        offer('resume', 'Try again ({0})', len(replayable(run)))
    offer('login', 'Sign in to SoundCloud ({0})', len(run.sign_in_keys()))
    offer('profile', 'Add name and email ({0})', len(run.stopped_keys({'profile'})))
    offer('retry', 'Try unconfirmed again ({0})', retry)
    urls, left = run.handoff_urls()
    offer('handoff', 'Open failed pages ({0})', 0 if person else len(urls))
    offer('playlist', 'Send playlist to Soundiiz', len(run.playlist()[0]))
    offer('focus', 'Show carts', len(run.cart_stores))
    notes = [acquired.notice] if acquired.notice else []
    if retry:
        notes.append(['Unconfirmed: {0}. The gate or store may already have got them, so trying again can send your '
                      'email, a follow or a repost a second time. Carts are read again first.', retry])
    elif rows['unconfirmed']:
        notes.append(['Another track on the same gate or product is unconfirmed. Try that one again first.'])
    if left > len(urls) and not person:
        notes.append(['Failed pages left to open: {0}. Each click opens the next {1}.', left, len(urls)])
    return dict(id=acquired.id, notes=notes, actions=actions,
                sections=[dict(name=name, label=label, rows=rows[name]) for name, label in ACQUIRE_SECTIONS if rows[name]])


def cart_status(result):
    """A cart result's status as [template, *values] for the bridge to translate: in a store's cart apart from to a
    playlist; an unknown status stays as it is."""
    if result.status in ('added', 'already_in_cart'):
        return ['in {0} cart' if result.status == 'added' else 'already in {0} cart', (result.store or 'store').capitalize()]
    return [CART_STATUSES[result.status]] if result.status in CART_STATUSES else ['{0}', result.status]


CART_STATUSES = {'playlist_ready': 'to playlist', 'skipped': 'skipped', 'failed': 'failed'}
# The cart's identity, price, continuity and hold stops (services/purchases.py, services/acquire.py,
# stores/bandcamp.py), in the person's language. Nothing was sent, except after Add
# by itself. Any other reason is a store's or a page's own text and is shown as it is.
GIVEN_AWAY = 'free or pay-what-you-want on Bandcamp. Open its page to get it'
BY_EMAIL = 'free on Bandcamp, which emails the link. Open its page to get it'
_LISTED_PRICE = 'Product identity or listed price changed after the product check. Nothing was added'
CART_REASONS = {
    'Store cart changed before Add': 'Store cart changed before Add. Nothing was added',
    'Store cart changed after preflight': 'Store cart changed after the product check. Nothing was added',
    'Store cart changed after Add': 'Store cart changed after Add. '
                                    'The track may be in the cart. Check the cart in the store. It is not added again automatically',
    'Store product ID or identity changed before Add': 'Store product ID or identity changed before Add',
    'Store price or currency changed before Add': 'Store price or currency changed before Add',
    'product identity or price changed after preflight':
        'Product identity or price changed after the product check. Nothing was added',
    'product identity or price changed after cart inspection':
        'Product identity or price changed after the cart check. Nothing was added',
    'bandcamp product identity or listed price changed after preflight': _LISTED_PRICE,
    'beatport product identity or listed price changed after preflight': _LISTED_PRICE,
    'cart state is uncertain after Add': 'Cart state is uncertain after Add. '
                                         'The track may be in the cart. Check the cart in the store. It is not added again automatically',
    'not signed in to Beatport in the browser': 'not signed in to Beatport in the browser',
    'bought on this Beatport account already; not added again': 'already bought on this Beatport account',
    'exact Bandcamp track is sold only as part of a full album': 'Bandcamp sells it only as part of an album',
    'Bandcamp item has no positive cart price; open this name-your-price item manually': GIVEN_AWAY,
    "the store's security check did not clear on its own; complete it in the browser":
        'the store wants a security check. Complete it in the browser',
    ADDED_EARLIER: ADDED_EARLIER,
    'Previous attempt is held for review': 'Previous attempt is held for review',
    'Previous gate attempt is held for review': 'Previous gate attempt is held for review',
    'Previous cart or gate attempt is held for review': 'Previous cart or gate attempt is held for review',
}
# What a cart result's code means, for every reason not named above. The other codes never reach a report row
# (services/acquire.py turns them into "not started", "unconfirmed" or "duplicate").
CART_CODES = {
    'unavailable': 'the store does not sell this track separately',
    'unsafe_match': 'the store has no track that certainly matches',
    'price_conflict': 'the store price has changed', 'store_structure': 'the store page has changed',
    'browser_failure': 'the browser could not open the store page', 'unsafe_redirect': 'the store link leads somewhere else',
    'ledger_full': 'DJ Digger could not keep a record of this attempt, so nothing was added',
    'playlist_ready': 'ready for a Beatport playlist',
}


def cart_reason(reason):
    if same := re.fullmatch('same store product as (.+)', reason):
        return ['the same store product as {0}', same[1]]
    return [CART_REASONS[reason]] if reason in CART_REASONS else reason


def store_reason(cart):
    """Why a store did not take a track, as [template, *values]. The engine's own English stays in the log;
    the person reads what the result's code means."""
    reason = cart_reason(cart.reason)
    if isinstance(reason, list):
        return reason
    return [CART_CODES[cart.code]] if cart.code in CART_CODES else ['{0}', reason] if reason else cart_status(cart)


# Why a gate waits for a person, as gates/browser.py says it word for word, in the person's language.
# Captured values (a host, a site, a step) are never looked up and carry no credential. Any other text is
# shown as it came, without credentials.
GATE_REASONS = frozenset({
    'the gate wants a CAPTCHA solved', 'the gate wants a provider login (Connect)',
    'the gate wants an email address and the profile has none', 'the gate wants a name and the profile has none',
    'Droploud wants the track reposted on SoundCloud by hand', 'Droploud gives no downloads to creator accounts',
    "the gate's download button is not where it was",
    'the gate did not reach its download button', 'the gate did not reach its download', "the gate's link did not open",
    "the gate's step is not one this program knows", "the gate's next step is not one this program knows",
    'the gate page has no step controls this program knows', 'Hypeddit returned to its poll instead of the gate',
    "the gate's step did not clear", "the gate's next step did not clear", 'the next step did not clear',
    'The browser did not confirm the gate step', 'the hidden browser could not open the gate',
    'the browser is asking where to save the download', 'the browser flagged the download as unsafe',
})
# The gate's own step comes before any step, which would also match it.
GATE_TEMPLATES = (
    (re.compile(r"(?P<where>\S+|the provider) wants you to sign in or to allow (\w+); turn on SoundCloud approval in the "
                r"dj-digger browser extension's panel or options to let it allow \2 for you"),
     "{0} wants you to sign in or to allow {1}. Turn on SoundCloud approval in the dj-digger browser extension's "
     "panel or options so it can allow {1} for you"),
    (re.compile(r'(?P<where>\S+|the provider) wants you to sign in or to allow (\w+)'), '{0} wants you to sign in or to allow {1}'),
    (re.compile(r'(\w+) did not confirm SoundCloud after its consent was approved or may have been'),
     '{0} did not confirm SoundCloud after its consent was approved or may have been'),
    (re.compile(r"the gate's (\w+) step is not one this program knows"), "the gate's {0} step is not one this program knows"),
    (re.compile(r"the gate's (.+) step did not clear"), "the gate's {0} step did not clear"),
    (re.compile(r'the (.+) step did not clear'), 'the {0} step did not clear'),
)


def gate_reason(reason):
    """A gate's reason as [template, *values] for the bridge to translate, or the text as it came."""
    if reason in GATE_REASONS:
        return [reason]
    for pattern, template in GATE_TEMPLATES:
        if match := pattern.fullmatch(reason):
            values = [log_safe_text(value) for value in match.groups()]  # a step title is the page's own text
            if match.groupdict().get('where') == 'the provider':  # the driver's word for a page without a host
                values[0] = [values[0]]
            return [template, *values]
    return log_safe_text(reason)


# What one click on Open failed pages in the browser did; site_access, missing, unknown_cmd and no_window opened nothing.
HANDOFF_NOTES = {
    'grouped': 'Pages opened in your browser: {0}, in one new tab group.',
    'ungrouped': 'Pages opened in your browser: {0}, as separate tabs; this browser did not group them.',
    'partial': 'Pages opened in your browser: {0} of {1}. The browser stopped before the rest; they stay here.',
    'missing': 'Pages opened: none of {0}. The browser extension is not connected; connect it, then try again.',
    'site_access': 'Pages opened: none of {0}. The browser extension is connected, but the browser withholds its site '
                   'access; review that in the browser\'s extension settings, then try again.',
    'unknown_cmd': 'Pages opened: none of {0}. The browser extension is too old for this; update it, then try again.',
    'no_window': 'Pages opened: none of {0}. Bring a normal, non-private browser window to the front, then try again.',
    'unconfirmed': 'Pages opened: unknown, of {0}. The browser did not confirm; check it yourself. '
                   'These pages are not offered again.',
    'refused': 'Pages opened: none of {0}. They did not pass the safety check and are not offered again.',
}


# Why a download failed, in plain words, by the service's failure group.
FAILURE_REASONS = {
    'auth': 'needs you to sign in on the gate site',
    'captcha': 'needs a CAPTCHA solved',
    'consent': 'wants a follow, like or comment (switched off in Settings)',
    'manual': 'needs a step only you can do',
    'rejected': 'the gate refused the download',
    'protocol': 'the gate has changed',
    'login': 'needs a SoundCloud sign-in',
    'profile': 'needs your name and email (Settings)',
    'outdated': 'the browser extension is out of date',
    'navigation': 'the browser could not open the gate page',
}


def failure_reason(group, message):
    """One failed download as [template, *values]: the gate's own step when it is known word for word, else
    the plain phrase of its group, else the message as it came."""
    main = log_safe_text(message.partition(' (after: ')[0])  # what failed, not what came before it
    step = gate_reason(main.removesuffix('; open the gate in the browser to finish it'))
    if group == 'manual' and step:
        return step if isinstance(step, list) else ['{0}', step[:200]]
    if 'timed out' in main.lower() or 'timeout' in main.lower():
        return ['timed out']
    if group in FAILURE_REASONS:
        return [FAILURE_REASONS[group]]
    return ['the download failed: {0}', main[:200]] if main else ['the download failed']
