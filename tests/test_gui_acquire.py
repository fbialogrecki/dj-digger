"""The desktop's one "Download / add to cart" job over services/acquire.py, fully offline."""

import threading
import time
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from qt import wait_event

from dj_digger.automation_errors import AutomationError
from dj_digger.cart_models import CartBatchOutcome, CartItem, CartProgress, CartResult
from dj_digger.gate_models import (
    GateBrowserLost,
    GateBrowserPageFailed,
    GateCaptchaRequired,
    GateGone,
    GateProtocolChanged,
    GateRejected,
    GateUnavailable,
)
from dj_digger.gui.backend import line_text
from dj_digger.models import Cancelled, LinkRecord, Track
from dj_digger.rows import Row
from dj_digger.services.downloads import FileBatchResult
from dj_digger.soundcloud_errors import SoundCloudError, SoundCloudLoginRequired
from dj_digger.webext import page
from dj_digger.webext.link import ExtensionError, ExtensionMissing

GATE = 'https://hypeddit.com/track/abc'


def track_row(key, *, gate=False, download=False, store=False):
    track = Track(f'Track {key}', f'https://soundcloud.com/example/t{key}', id=key)
    records = []
    if gate:
        track.purchase_url = gate if isinstance(gate, str) else GATE
        records.append(LinkRecord('gate', track, track.purchase_url, ''))
    if download:
        track.downloadable = track.has_downloads_left = True
    if store:
        records.append(LinkRecord('bandcamp', track, f'https://artist.bandcamp.com/track/t{key}', ''))
    return Row(key, track, records)


class Client:
    oauth_token = None

    def __init__(self, gate_error=None, started=None):
        self.calls, self.gate_error, self.started = [], gate_error, started

    def download_track(self, track, directory, **kwargs):
        self.calls.append(track.key)
        if isinstance(self.gate_error, dict) and track.key in self.gate_error:
            raise self.gate_error[track.key]
        if self.started is not None:
            self.started.set()
            # Cancelled from the window while this transfer runs.
            kwargs['cancel'].wait(10)
            raise Cancelled()
        if kwargs.get('gate_url') and isinstance(self.gate_error, Exception):
            raise self.gate_error
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f'{track.id}.wav'
        path.write_bytes(b'audio')
        return path

    def close(self):
        pass


class Cart:
    """The cart session's combined-run surface: preflight, approve, observed Adds, read-only reconcile."""

    def __init__(self, interrupt=None):
        self.requests, self.adds, self.focused, self.interrupt = [], [], 0, interrupt
        self.reconciled = []

    async def run_batch(self, requests, cancel, *, approve, on_click, on_result, progress, show_carts, nyp_price, op):
        assert show_carts is False
        self.requests.append([r.track.key for r in requests])
        plan = await approve(_plan(requests))
        results = []
        for index, item in enumerate(plan.items):
            # 'skip' leaves this item without a result, 'stop' ends the batch, 'lost' drops the extension.
            verdict = self.interrupt(self, index, item, on_click, on_result) if self.interrupt else None
            if verdict == 'lost':
                raise ExtensionMissing('the browser went away')
            if verdict == 'stop':
                break
            if verdict == 'skip':
                continue
            on_click(item, 'scope')
            self.adds.append(item.track_key)
            result = CartResult(item.track_key, item.track_label, item.store, 'added', add_attempted=True)
            on_result(result)
            results.append(result)
            progress(CartProgress('adding', index + 1, len(plan.items)))
        return CartBatchOutcome(plan.results + tuple(results), ('bandcamp',) if results else ())

    async def reconcile(self, items, cancel):
        items = list(items)
        self.reconciled.append([item.track_key for item, _scope in items])
        return tuple(CartResult(item.track_key, item.track_label, item.store, 'already_in_cart', add_attempted=True)
                     for item, _scope in items)

    async def focus_carts(self):
        self.focused += 1

    async def close(self):
        pass


def _plan(requests):
    from dj_digger.cart_models import CartPlan
    return CartPlan(tuple(CartItem(r.track.key, r.track.label, store, url, url, r.track.key, r.track.title,
                                   Decimal('1.00'), 'USD') for r in requests for store, url in r.links[:1]))


def setup(worker, tmp_path, rows, client, cart, **config):
    worker.rows, worker.record = rows, None
    worker.services.config.download_directory = str(tmp_path / 'Downloads')
    worker.services.config.first_run = False
    worker.services.config.gates_agreed = True
    worker.services.config.store_search = 'never'
    for name, value in config.items():
        setattr(worker.services.config, name, value)
    worker.services._client, worker.services._cart = client, cart
    worker.services.opening.open_one = lambda *args: pytest.fail('a run never opens a link itself')


def click(worker, order, **values):
    keys = [str(key) for key in order]
    worker.submit('acquire', {'keys': keys, 'order': keys, 'generation': worker.generation, 'routes': 'both', **values})


def step(worker, report, choice, key=''):
    worker.submit('acquire_next', {'id': report['id'], 'choice': choice, 'key': key})


def reported(events, answer=None):
    """The run's report, and the titles of the questions asked before it; ``answer`` (worker, values) replies."""
    asked = []
    while True:
        kind, value = events.get(timeout=10)
        if kind == 'error':
            pytest.fail(value['text'])
        if kind == 'question':
            asked.append(value['title'])
            assert answer, value['title']
            worker, values = answer
            worker.answer(value['id'], values)
        if kind == 'acquireReport':
            return value, asked


def lines(report):
    """Each section's tracks with the reason in English; every selected track is in exactly one."""
    return {section['name']: [row['label'] + (': ' + line_text(row['reason']) if row['reason'] else '')
                              for row in section['rows']] for section in report['sections']}


def names(report):
    return [name for name, _label, _count in report['actions']]


ORDER = ['6', '3', '1', '4', '5', '2']


@pytest.mark.parametrize('variant', ['downloaded', 'gone', 'rejected', 'broken'])
def test_one_click_routes_every_kind_of_track_and_reports_in_selection_order(backend, tmp_path, variant):
    worker, events = backend
    error = {'gone': GateGone('the gate page no longer exists'), 'rejected': GateRejected('no'),
             'broken': OSError('connection reset')}.get(variant)
    client, cart = Client(error), Cart()
    rows = [track_row(1, download=True, store=True), track_row(2, download=True, store=True),
            track_row(3, download=True), track_row(4, store=True), track_row(5, gate=True, store=True), track_row(6)]
    setup(worker, tmp_path, rows, client, cart)
    worker.services.state.set('1', 'got')
    worker.services.state.set('2', 'skip')
    click(worker, ORDER)
    report, asked = reported(events)
    said = lines(report)
    assert asked == [] and sorted(client.calls) == ['3', '5'], 'owned and skipped tracks cost no call'
    assert said['skipped'] == ['Track 1: already owned', 'Track 2: marked Skip']
    assert said['downloaded'] == ['Track 3'] + (['Track 5'] if variant == 'downloaded' else [])
    if variant in {'gone', 'rejected'}:  # a certain no: the store follows by itself
        assert cart.adds == ['4', '5'] and [r.split(':')[0] for r in said['cart']] == ['Track 4', 'Track 5']
        assert said['failed'] == ['Track 6: no free download and no store link']
    else:
        assert cart.adds == ['4'] and cart.requests == [['4']]
    if variant == 'broken':  # a failure never buys
        assert said['failed'][1].startswith('Track 5: ') and 'resume' in names(report)
    assert [worker.services.state.get(key) for key in ('4', '3', '1', '2')] == ['opened', 'got', 'got', 'skip']


@pytest.mark.parametrize('routes, stores, calls, adds', [
    ('download', (), ['1', '2'], []), ('cart', (), [], ['1', '3']), ('cart', ('beatport',), [], []),
    ('both', (), ['1', '2'], ['3'])])
def test_the_route_of_the_click_decides(backend, tmp_path, routes, stores, calls, adds):
    worker, events = backend
    client, cart = Client(), Cart()
    setup(worker, tmp_path, [track_row(1, gate=True, store=True), track_row(2, download=True), track_row(3, store=True)],
          client, cart)
    click(worker, [1, 2, 3], routes=routes, stores=stores)
    reported(events)
    assert sorted(client.calls) == calls and cart.adds == adds


@pytest.mark.parametrize(('free', 'broken', 'calls', 'adds', 'said'), [
    ('https://bandcamp.com/download?fsig=0a&id=1', False, ['1'], [], {'downloaded': ['Track 1']}),
    ('https://bandcamp.com/download?fsig=0a&id=1', True, ['1'], ['1'], {'cart': ['Track 1: in Bandcamp cart']}),
    ('email', False, [], ['1'], {'cart': ['Track 1: in Bandcamp cart; free if you give Bandcamp your email']}),
])
def test_a_store_page_that_gives_the_track_away(backend, tmp_path, monkeypatch, free, broken, calls, adds, said):
    worker, events = backend
    client, cart = Client(GateProtocolChanged('changed') if broken else None), Cart()
    plan = _plan
    monkeypatch.setitem(globals(), '_plan', lambda requests: replace(
        plan(requests), items=tuple(replace(item, free=free) for item in plan(requests).items)))
    setup(worker, tmp_path, [track_row(1, store=True)], client, cart, gates_agreed=False)
    click(worker, [1])
    report, asked = reported(events)
    assert (asked, client.calls, cart.adds) == ([], calls, adds)
    assert {name: rows for name, rows in lines(report).items() if rows} == said
    assert [row['page'] for section in report['sections'] for row in section['rows']] == [free == 'email']


def test_a_free_track_bandcamp_only_emails_says_so(backend, tmp_path, monkeypatch):
    worker, events = backend

    class Emails(Cart):
        async def run_batch(self, requests, cancel, **options):
            return CartBatchOutcome(tuple(CartResult(
                r.track.key, r.track.label, 'bandcamp', 'skipped', 'no Buy button', 'unavailable', free='email', absent=True)
                for r in requests))

    setup(worker, tmp_path, [track_row(1, store=True)], Client(), Emails())
    click(worker, [1])
    report, _ = reported(events)
    assert lines(report)['failed'] == ['Track 1: free on Bandcamp, which emails the link. Open its page to get it']


@pytest.mark.parametrize('accepted', [True, False])
@pytest.mark.parametrize('renew', ['ok', 'cancel', 'fail'])
def test_an_expired_sign_in_is_renewed_before_the_artists_own_files(backend, tmp_path, monkeypatch, accepted, renew):
    worker, events = backend

    class Account(Client):
        oauth_token = 'saved'

        def check_login(self, guard):
            with guard():
                if not accepted:
                    self.oauth_token = None

        def download_track(self, track, directory, **kwargs):
            if not self.oauth_token and not kwargs.get('gate_url'):
                self.calls.append(track.key)
                raise SoundCloudLoginRequired('sign in')
            return super().download_track(track, directory, **kwargs)

    client = Account()

    async def authenticate(cancel):
        if renew == 'fail':
            raise ValueError('No sign-in found')
        client.oauth_token = 'fresh'

    setup(worker, tmp_path, [track_row(1, download=True), track_row(2, gate=True)], client, Cart())
    monkeypatch.setattr(worker, 'authenticate', authenticate)
    click(worker, [1, 2])
    report, asked = reported(events, None if accepted else (worker, None if renew == 'cancel' else {}))
    assert asked == ([] if accepted else ['SoundCloud login expired']) and not worker.login_expired_asked
    if accepted or renew == 'ok':
        assert lines(report)['downloaded'] == ['Track 1', 'Track 2']
    else:
        assert lines(report)['failed'] == ['Track 1: needs a SoundCloud sign-in'] and names(report) == ['login']


def test_a_gate_that_gave_nothing_leaves_the_artists_own_file_to_a_sign_in(backend, tmp_path, monkeypatch):
    """Signed out, such a track was reported with the gate's fault, though SoundCloud has the file."""
    worker, events = backend
    client, cart = Client(GateGone('the gate page no longer exists')), Cart()

    async def authenticate(cancel):
        client.oauth_token, client.gate_error = 'fresh', None

    setup(worker, tmp_path, [track_row(1, gate=True, download=True, store=True)], client, cart)
    monkeypatch.setattr(worker, 'authenticate', authenticate)
    click(worker, [1])
    report, _ = reported(events)
    assert lines(report)['failed'] == ['Track 1: needs a SoundCloud sign-in'] and names(report) == ['login']
    step(worker, report, 'login')
    report, _ = reported(events)
    assert lines(report)['downloaded'] == ['Track 1'] and cart.adds == []


def test_store_first_buys_before_it_opens_a_gate(backend, tmp_path):
    worker, events = backend
    client, cart = Client(), Cart()
    setup(worker, tmp_path, [track_row(1, gate=True, store=True), track_row(2, gate=True)], client, cart, prefer='buy')
    click(worker, [1, 2])
    report, _ = reported(events)
    assert cart.adds == ['1'] and client.calls == ['2']
    assert [section['name'] for section in report['sections']] == ['downloaded', 'cart']


def found(monkeypatch, result=None, seen=None):
    """A store search that finds a Bandcamp page for every track, or answers ``result`` for it."""
    from dj_digger.services import store_search

    def search(db, tracks, cancel, *, completed=(), progress=None, **options):
        for track in tracks:
            seen.append(track.key)
            if result == 'lost':
                raise ExtensionMissing('gone')
            for store in ('bandcamp', 'beatport'):
                if (track.key, store) not in completed:
                    url = f'https://artist.bandcamp.com/track/t{track.key}'
                    hit = store == 'bandcamp' and result is None
                    db.save_store_decision(track.key, store, 'manual' if hit else result or 'none', [
                        dict(store=store, url=url, artist='', title=track.title, version='', duration=0)] if hit else [], time.time())
    monkeypatch.setattr(store_search, 'search', search)


@pytest.mark.parametrize('prefer, calls, adds', [('free', ['1', '2'], ['2', '3']), ('buy', [], ['1', '2', '3'])])
def test_the_store_search_runs_last_or_before_the_gates(backend, tmp_path, monkeypatch, prefer, calls, adds):
    worker, events = backend
    searched = []
    found(monkeypatch, seen=searched)
    client, cart = Client({'2': GateGone('gone')}), Cart()
    setup(worker, tmp_path, [track_row(1, gate=True), track_row(2, gate=True), track_row(3)], client, cart,
          store_search='ask', prefer=prefer)
    click(worker, [1, 2, 3])
    reported(events)
    assert sorted(client.calls) == calls and cart.adds == adds
    assert searched == (['2', '3'] if prefer == 'free' else ['1', '2', '3'])


@pytest.mark.parametrize('result', [None, 'none', 'choose'])
def test_no_failed_gate_is_a_dead_end(backend, tmp_path, monkeypatch, result):
    """Each track whose gate failed with nothing sent ends in the cart, a choice, or "not in the stores"."""
    worker, events = backend
    errors = {'1': GateGone('the gate page no longer exists'), '2': GateProtocolChanged('new form'),
              '3': SoundCloudError('bit.ly gates cannot be finished automatically'),
              '4': GateBrowserPageFailed('no answer'), '5': GateUnavailable('down'), '6': OSError(28, 'No space left')}
    searched = []
    found(monkeypatch, result, searched)
    client, cart = Client(errors), Cart()
    setup(worker, tmp_path, [track_row(n, gate=f'https://wump.io/{n}') for n in range(1, 7)], client, cart,
          store_search='always')
    click(worker, range(1, 7))
    report, asked = reported(events)
    assert asked == [] and sorted(searched) == ['1', '2', '3', '4', '5']  # the disk's fault stays with the disk
    assert sorted(client.calls) == ['1', '2', '3', '3', '4', '4', '5', '6']  # a passing fault gets a second try
    said = lines(report)
    if result is None:
        assert sorted(cart.adds) == ['1', '2', '3', '4', '5'] and len(said['failed']) == 1
    else:
        assert cart.adds == [] and len(said['failed']) == 6
        rows = report['sections'][0]['rows']
        assert [row['choose'] for row in rows] == [result == 'choose'] * 5 + [False]
        if result == 'none':
            assert [line.endswith('; not found in the stores') for line in said['failed']] == [True] * 5 + [False]
    assert said['failed'][-1].startswith('Track 6: the download failed')


def test_a_gate_for_a_person_is_looked_for_in_the_stores_before_the_question(backend, tmp_path, monkeypatch):
    worker, events = backend
    found(monkeypatch, seen=[])
    cart = Cart()
    setup(worker, tmp_path, [track_row(1, gate=True)], Client({'1': GateCaptchaRequired('solve it')}), cart,
          store_search='always')
    monkeypatch.setattr(worker.services.downloads, 'finish_gates', lambda items, *args, **kwargs: FileBatchResult(
        failures=tuple((track.key, GateCaptchaRequired('solve it')) for track, _url in items)))
    click(worker, [1])
    report, asked = reported(events, (worker, {'next': 'cart'}))
    assert asked == ['Some gates need you'] and cart.adds == ['1'] and names(report) == ['focus']


@pytest.mark.parametrize('result, reason', [
    ('none', 'no free download and not found in the stores'), ('choose', 'several store tracks match; choose one'),
    ('lost', 'not started: the browser is not connected')])
def test_what_the_search_did_not_settle_is_named(backend, tmp_path, monkeypatch, result, reason):
    worker, events = backend
    found(monkeypatch, result, [])
    setup(worker, tmp_path, [track_row(1)], Client(), Cart(), store_search='always')
    click(worker, [1])
    report, _ = reported(events)
    assert lines(report) == {'failed': [f'Track 1: {reason}']}
    assert names(report) == (['connect'] if result == 'lost' else [])
    assert report['sections'][0]['rows'][0]['choose'] == (result == 'choose')


@pytest.mark.parametrize('answer', ['agree', 'refuse'])
def test_one_consent_in_a_lifetime_comes_before_the_first_gate(backend, tmp_path, answer):
    worker, events = backend
    client = Client()
    # Whoever already gave a name and an email still sees once what gates get.
    setup(worker, tmp_path, [track_row(1, gate=True), track_row(2, download=True)], client, Cart(),
          gates_agreed=False, user_name='Ann', user_email='ann@dj.pl')
    click(worker, [1, 2])
    question = wait_event(events, 'question')
    assert question['title'] == 'Free downloads behind gates' and client.calls == []
    assert [f['value'] for f in question['fields']] == ['Ann', 'ann@dj.pl']
    worker.answer(question['id'], {'user_name': 'Ann', 'user_email': 'ann@dj.pl'} if answer == 'agree' else None)
    report, asked = reported(events)
    assert asked == []
    if answer == 'refuse':
        assert client.calls == ['2'], 'no gate step without the answer'
        assert lines(report)['failed'] == ['Track 1: waits for your answer about gates']
        assert not worker.services.config.gates_agreed and 'resume' in names(report)
        step(worker, report, 'resume')
        question = wait_event(events, 'question')
        worker.answer(question['id'], {'user_name': 'Ann', 'user_email': ''})
        report, asked = reported(events)
    assert sorted(client.calls) == ['1', '2'] and worker.services.config.gates_agreed is True
    worker.rows = [track_row(3, gate='https://hypeddit.com/track/three')]
    click(worker, [3])
    assert reported(events)[1] == [], 'never asked again'


@pytest.mark.parametrize('choice', ['open', 'cart', None])
def test_gates_for_a_person_end_in_one_question(backend, tmp_path, monkeypatch, choice):
    worker, events = backend
    client, cart = Client(), Cart()
    rows = [track_row(key, gate=f'https://hypeddit.com/track/g{key}', store=key == 1) for key in (1, 2)]
    rows.append(track_row(3, download=True))
    setup(worker, tmp_path, rows, client, cart)
    client.gate_error = GateCaptchaRequired('solve the CAPTCHA')
    attended = []

    def finish_gates(items, directory, cancel, *, attend, **kwargs):
        """In the background both gates stop at a CAPTCHA with nothing sent; with the person there they give the file."""
        attended.append((attend(()), [track.key for track, _url in items]))
        if not attend(()):
            return FileBatchResult(failures=tuple((track.key, client.gate_error) for track, _url in items))
        directory.mkdir(parents=True, exist_ok=True)
        done = []
        for track, _url in items:
            (directory / f'{track.key}.wav').write_bytes(b'audio')
            done.append(worker.services.downloads.record(track.key, directory / f'{track.key}.wav'))
        return FileBatchResult(completed=tuple(done))
    monkeypatch.setattr(worker.services.downloads, 'finish_gates', finish_gates)
    click(worker, [1, 2, 3])
    question = wait_event(events, 'question')
    assert question['title'] == 'Some gates need you' and '3' in client.calls, 'asked when all else is done'
    assert question['fields'][-1]['options'] == [['open', 'Open gates ({0})', 2], ['cart', 'Add to cart ({0})', 1]]
    worker.answer(question['id'], {'next': choice} if choice else None)
    report, asked = reported(events)
    assert asked == [], 'one question'
    said = lines(report)
    if choice == 'open':
        assert said == {'downloaded': ['Track 1', 'Track 2', 'Track 3']} and attended[-1] == (True, ['1', '2'])
    else:
        assert not any(there for there, _ in attended)
        assert ('Track 2: needs a CAPTCHA solved' in said['failed']) and cart.adds == (['1'] if choice else [])
        assert 'gates' in names(report)


def test_three_hundred_gates_stop_half_way_and_go_on_later(backend, tmp_path):
    worker, events = backend
    rows = [track_row(key, gate=f'https://hypeddit.com/track/g{key}') for key in range(1, 301)]
    client = Client()
    setup(worker, tmp_path, rows, client, Cart())
    download = client.download_track

    def cancelling(track, directory, **kwargs):
        if len(client.calls) == 150:
            worker.services.operations.cancel(worker.services.operations.visible)
        return download(track, directory, **kwargs)
    client.download_track = cancelling
    click(worker, range(1, 301))
    report, asked = reported(events)
    said = lines(report)
    assert asked == [] and sum(map(len, said.values())) == 300 and 150 <= len(said['downloaded']) < 160
    assert said['failed'][-1] == 'Track 300: not started' and 'unconfirmed' not in said
    client.download_track = download
    step(worker, report, 'resume')
    report, _ = reported(events)
    assert len(lines(report)['downloaded']) == 300 and sorted(client.calls, key=int) == [str(key) for key in range(1, 301)]


def test_a_lost_browser_leaves_the_rest_for_connect(extension, tmp_path):
    worker, events, _folder, _removed = extension
    rows = [track_row(key, gate=f'https://hypeddit.com/track/g{key}') for key in range(1, 21)]
    client = Client({'3': GateBrowserLost('the extension went away')})
    setup(worker, tmp_path, rows, client, Cart())
    click(worker, range(1, 21))
    report, asked = reported(events)
    said = lines(report)
    assert asked == [] and len(client.calls) == 8, 'no further batch without the browser'
    assert 'Track 20: not started: the browser is not connected' in said['failed'] and names(report)[0] == 'connect'
    client.gate_error = None
    step(worker, report, 'connect')
    connect = wait_event(events, 'question')
    assert connect['title'] == 'Connect browser'
    worker.answer(connect['id'], {'next': 'check'})
    report, _ = reported(events)
    assert len(lines(report)['downloaded']) == 20


def test_an_uncertain_cart_is_read_before_anything_is_added_again(extension, tmp_path):
    worker, events, _folder, _removed = extension
    rows = [track_row(key, store=True) for key in (1, 2, 3)]

    def interrupt(cart, index, item, on_click, on_result):
        if len(cart.requests) > 1:
            return None
        if index == 1:
            on_click(item, 'scope')  # Add sent, then the extension restarted before the check
            cart.adds.append(item.track_key)
            return 'skip'
        if index == 2:
            on_result(CartResult(item.track_key, item.track_label, item.store, 'failed', code='not_started'))
            return 'lost'
        return None

    cart = Cart(interrupt)
    setup(worker, tmp_path, rows, Client(), cart)
    click(worker, [1, 2, 3])
    report, _ = reported(events)
    said = lines(report)
    assert cart.adds == ['1', '2'] and len(said['cart']) == 1
    assert said['unconfirmed'] == ['Track 2: sent to the cart but not confirmed; look in the cart']
    assert said['failed'] == ['Track 3: not started: the browser is not connected']
    assert names(report) == ['connect', 'retry', 'focus']
    step(worker, report, 'connect')
    connect = wait_event(events, 'question')
    worker.answer(connect['id'], {'next': 'check'})
    report, _ = reported(events)
    assert cart.reconciled == [['2']] and cart.requests == [['1', '2', '3'], ['3']]
    assert cart.adds == ['1', '2', '3'] and len(lines(report)['cart']) == 3 and names(report) == ['focus']
    step(worker, report, 'focus')
    reported(events)
    assert cart.focused == 1
    assert [worker.services.state.get(key) for key in ('1', '2', '3')] == ['opened'] * 3


def test_cancel_during_the_gates_still_reports_and_buys_nothing(backend, tmp_path):
    worker, events = backend
    started = threading.Event()
    client, cart = Client(started=started), Cart()
    setup(worker, tmp_path, [track_row(1, download=True, store=True), track_row(2, store=True), track_row(3)],
          client, cart, store_search='ask')
    click(worker, [1, 2, 3])
    assert started.wait(10)
    worker.submit('cancel')
    report, asked = reported(events)
    assert asked == [] and client.calls == ['1'] and cart.requests == []
    assert lines(report) == {'failed': ['Track 1: not started', 'Track 2: not started',
                                        'Track 3: the store search did not finish']}
    assert names(report) == ['resume'] and worker.services.state.get('1') == 'new'


def test_cancel_during_the_cart_pass_keeps_what_was_added_and_adds_nothing_more(backend, tmp_path):
    worker, events = backend

    def interrupt(cart, index, item, on_click, on_result):
        if index == 1:
            worker.services.operations.cancel(worker.services.operations.visible)
            on_result(CartResult(item.track_key, item.track_label, item.store, 'failed',
                                 'cart operation was cancelled', 'cancelled'))
            return 'stop'
        return None

    cart = Cart(interrupt)
    setup(worker, tmp_path, [track_row(1, store=True), track_row(2, store=True)], Client(), cart)
    click(worker, [1, 2])
    report, asked = reported(events)
    assert asked == [] and cart.adds == ['1'] and cart.requests == [['1', '2']]
    assert [section['name'] for section in report['sections']] == ['cart', 'failed']
    assert [worker.services.state.get(key) for key in ('1', '2')] == ['opened', 'new']


def test_the_playlist_of_the_click_is_kept_for_the_whole_run(backend, tmp_path):
    from dj_digger.crate_models import CrateRecord

    worker, events = backend
    setup(worker, tmp_path, [track_row(1, gate=True), track_row(2, store=True)], Client(), Cart(), gates_agreed=False)
    worker.record = CrateRecord(source='playlist-a', title='Warehouse / Session A')
    loads, library = [], worker.services.library
    load = library.load
    library.load = lambda source: loads.append(source) or load(source)
    click(worker, [1, 2])
    question = wait_event(events, 'question')
    worker.record = CrateRecord(source='playlist-b', title='Other')  # another playlist opens meanwhile
    worker.answer(question['id'], {'user_name': '', 'user_email': ''})
    reported(events)
    assert Path(worker.services.state.db.all_track_local_files()['1']).parent == tmp_path / 'Downloads/Warehouse Session A'
    assert loads[0] == 'playlist-a'


def test_beatport_tracks_the_cart_cannot_take_go_to_one_soundiiz_playlist(backend, tmp_path, monkeypatch):
    from dj_digger.crate_models import CrateRecord
    from dj_digger.services import purchases

    worker, events = backend

    class Playlists(Cart):
        async def run_batch(self, requests, cancel, **options):
            self.requests.append([r.track.key for r in requests])
            return CartBatchOutcome(tuple(CartResult(r.track.key, r.track.label, 'beatport', 'playlist_ready',
                                                     'no login', 'playlist_ready') for r in requests))

    remembered, sent = [], []
    rows = [track_row(1, store=True), track_row(2, store=True)]
    for row in rows:
        row.track.purchase_url = row.records[0].link_url  # a playlist's rows are read again from their tracks
    setup(worker, tmp_path, rows, Client(), Playlists())
    worker.record = CrateRecord(source='playlist-a', title='Warehouse')
    worker.services.library.remember_beatport = lambda *args: remembered.append(args)

    async def prepare(requests, outcome, title, *args, **kwargs):
        sent.append(([r.track.key for r in requests], len(outcome.results), title))
        return SimpleNamespace(path='/x/Warehouse.csv', limit_exceeded=False, import_failed=False)
    monkeypatch.setattr(purchases, 'prepare_playlist', prepare)
    click(worker, [1, 2])
    report, _ = reported(events)
    assert remembered and remembered[0][0] == 'playlist-a' and 'playlist' in names(report)
    step(worker, report, 'playlist')
    report, _ = reported(events)
    assert sent == [(['1', '2'], 2, 'Warehouse')]
    assert [line_text(note) for note in report['notes']] == ['Soundiiz opened with the playlist; its file is /x/Warehouse.csv']


def test_holds_from_an_earlier_launch_wait_for_an_explicit_retry(backend, tmp_path):
    from dj_digger.services.acquire import AcquireLedger
    from dj_digger.services.acquire_holds import digest, gate_target, product_target

    worker, events = backend
    client, cart = Client(), Cart()
    setup(worker, tmp_path, [track_row(1, gate=True), track_row(2, store=True), track_row(3, store=True)], client, cart)
    # A previous launch reserved a gate and a store product, then lost the outcome.
    path = worker.services.state.db.path.with_name('acquire-holds.sqlite3')
    AcquireLedger(path).holds.reserve([('1', 'gate', gate_target(GATE)), ('2', 'cart', product_target('bandcamp', '2'))])
    click(worker, [1, 2, 3])
    report, _ = reported(events)
    assert lines(report)['unconfirmed'] == [f'Track {key}: an earlier attempt may have gone through' for key in (1, 2)]
    assert report['actions'] == [['retry', 'Try unconfirmed again ({0})', 2], ['focus', 'Show carts', 1]]
    assert client.calls == [] and cart.requests == [['3']] and cart.adds == ['3']
    assert AcquireLedger(path).holds.snapshot()[0].keys() >= {digest('track', key) for key in ('1', '2')}
    step(worker, report, 'retry')
    report, _ = reported(events)
    assert client.calls == ['1'] and cart.adds == ['3', '2'] and list(lines(report)) == ['downloaded', 'cart']
    assert AcquireLedger(path).holds.snapshot()[0] == {}


def test_store_conflicts_read_apart_and_are_not_resumable(backend, tmp_path):
    worker, events = backend

    class Conflicting(Cart):
        async def run_batch(self, requests, cancel, *, approve, on_click, on_result, **options):
            self.requests.append([r.track.key for r in requests])
            plan = await approve(_plan(requests))
            results = (
                CartResult('1', 'Track 1', 'bandcamp', 'skipped', 'id moved', 'price_changed', conflict='identity'),
                CartResult('2', 'Track 2', 'bandcamp', 'skipped', 'price moved', 'price_changed', conflict='price'),
            )
            for result in results:
                on_result(result)
            return CartBatchOutcome(plan.results + results)

    cart = Conflicting()
    setup(worker, tmp_path, [track_row(1, store=True), track_row(2, store=True)], Client(), cart)
    click(worker, [1, 2])
    report, _ = reported(events)
    assert lines(report) == {'failed': ['Track 1: Store product ID or identity changed before Add',
                                        'Track 2: Store price or currency changed before Add']}
    assert report['actions'] == [] and cart.adds == []


def failing_cart():
    """Every store row but the last fails before any Add; the last is added."""
    def interrupt(cart, index, item, on_click, on_result):
        if index < len(cart.requests[-1]) - 1:
            on_result(CartResult(item.track_key, item.track_label, item.store, 'failed', 'no Add button', 'store_structure'))
            return 'skip'
        return None
    return Cart(interrupt)


def handing_off(monkeypatch, outcome):
    """The production adapter's place in the backend, answering ``outcome`` once per click."""
    calls = []

    def hand_off(urls):
        calls.append((urls, threading.current_thread()))
        if isinstance(outcome, Exception):
            raise outcome
        return page.HandoffResult(*outcome)
    monkeypatch.setattr(page, 'hand_off', hand_off)
    return calls


PAGES = [f'https://artist.bandcamp.com/track/t{key}' for key in range(1, 10)]


@pytest.mark.parametrize('outcome, note, args, kept', [
    ((8, True), 'Pages opened in your browser: {0}, in one new tab group.', [8], PAGES[8:]),
    ((8, False), 'Pages opened in your browser: {0}, as separate tabs; this browser did not group them.', [8], PAGES[8:]),
    ((3, True), 'Pages opened in your browser: {0} of {1}. The browser stopped before the rest; they stay here.',
     [3, 8], PAGES[3:]),
    (ExtensionMissing('not connected'), 'Pages opened: none of {0}. The browser extension is not connected; '
     'connect it, then try again.', [8], PAGES),
    (ExtensionError('unknown_cmd', 'old'), 'Pages opened: none of {0}. The browser extension is too old for this; '
     'update it, then try again.', [8], PAGES),
    (ExtensionError('no_window', 'none'), 'Pages opened: none of {0}. Bring a normal, non-private browser window to '
     'the front, then try again.', [8], PAGES),
    (AutomationError('disconnected'), 'Pages opened: unknown, of {0}. The browser did not confirm; check it '
     'yourself. These pages are not offered again.', [8], PAGES[8:]),
    (ExtensionError('partial', 'odd'), 'Pages opened: unknown, of {0}. The browser did not confirm; check it '
     'yourself. These pages are not offered again.', [8], PAGES[8:]),
    (ValueError('refused'), 'Pages opened: none of {0}. They did not pass the safety check and are not offered '
     'again.', [8], PAGES[8:]),
], ids=['grouped', 'ungrouped', 'partial', 'disconnected', 'old-extension', 'no-window', 'lost',
        'unexpected-code', 'refused'])
def test_failed_pages_open_once_per_click_and_the_report_stays(backend, tmp_path, monkeypatch, outcome, note, args, kept):
    worker, events = backend
    rows = [track_row(key, store=True) for key in range(1, 11)]
    client, cart = Client(), failing_cart()
    setup(worker, tmp_path, rows, client, cart)
    calls = handing_off(monkeypatch, outcome)
    click(worker, range(1, 11))
    first, _ = reported(events)
    assert first['actions'] == [['handoff', 'Open failed pages ({0})', 8], ['focus', 'Show carts', 1]]
    assert first['notes'] == [['Failed pages left to open: {0}. Each click opens the next {1}.', 9, 8]] and calls == []
    step(worker, first, 'handoff')
    report, _ = reported(events)
    # One call per click, off the backend's loop; the tabs change no row, Add, download or status.
    assert [urls for urls, _ in calls] == [tuple(PAGES[:8])]
    assert calls[0][1] not in {worker.thread, threading.main_thread()}
    assert report['notes'][0] == [note, *args] and lines(report) == lines(first)
    assert ('handoff' in names(report)) == bool(kept) and (len(report['notes']) == 2) == (len(kept) > 8)
    assert client.calls == [] and cart.adds == ['10'] and len(cart.requests) == 1 and cart.focused == 0
    assert [worker.services.state.get(str(key)) for key in range(1, 11)] == ['new'] * 9 + ['opened']


def test_a_step_of_an_older_report_does_nothing(backend, tmp_path):
    worker, events = backend
    cart = Cart()
    setup(worker, tmp_path, [track_row(1, store=True)], Client(), cart)
    click(worker, [1])
    reported(events)
    worker.submit('acquire_next', {'id': 'other', 'choice': 'focus', 'key': ''})
    click(worker, [1])
    reported(events)
    assert cart.focused == 0


class Gates(Client):
    """Each gate row's own outcome: an exception to raise, or a production call that records its evidence."""

    def __init__(self, outcomes):
        super().__init__()
        self.outcomes = outcomes

    def download_track(self, track, directory, **kwargs):
        self.calls.append(track.key)
        outcome = self.outcomes[track.key]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome(kwargs['gate_url'])


def test_unproven_gates_read_as_unknown_with_safe_reasons_and_no_action(backend, tmp_path):
    from dj_digger.gate_models import GateEffectUnknown, mark_gate_write

    def written_then_gone(url):
        mark_gate_write(url)  # the request may have reached the gate before its page answered gone
        raise GateGone('the gate page no longer exists or has changed')

    worker, events = backend
    rows = [track_row(1, gate='https://hypeddit.com/track/one'), track_row(2, gate='https://hypeddit.com/track/two')]
    client = Gates({'1': written_then_gone,
                    '2': GateEffectUnknown('HTTPSConnectionPool(host=hypeddit.com): Max retries; token=secret')})
    cart = Cart()
    setup(worker, tmp_path, rows, client, cart)
    click(worker, [2, 1])
    report, _ = reported(events)
    # A gone page after a possible write, and a lost transport, read the same way.
    unknown = 'the gate may have been used; look there first'
    assert lines(report) == {'unconfirmed': [f'Track 2: {unknown}', f'Track 1: {unknown}']}
    assert names(report) == ['retry'], 'no handoff, Try again or Show carts'
    text = str(report)
    assert not any(word in text for word in ('gone', 'changed', 'HTTPS', 'secret', 'retries'))
    assert sorted(client.calls) == ['1', '2'] and cart.requests == []
    assert [worker.services.state.get(key) for key in ('1', '2')] == ['new', 'new']


def test_a_gate_that_provably_stopped_before_a_write_is_still_offered(backend, tmp_path, monkeypatch):
    from dj_digger.gates import providers

    worker, events = backend
    monkeypatch.setattr(providers, 'follow_redirects', lambda _session, url, **_: (
        SimpleNamespace(status_code=200, text='<html><main>Gate page</main></html>'), url))
    client = Gates({'1': lambda url: providers.resolve_hypeddit_download_url(url, object())})
    setup(worker, tmp_path, [track_row(1, gate=True)], client, Cart())
    # The changed gate goes to the browser too, which stops there without sending anything.
    monkeypatch.setattr(worker.services.downloads, 'finish_gates', lambda *_a, **_k: FileBatchResult(
        failures=(('1', GateProtocolChanged('no step controls')),)))
    calls = handing_off(monkeypatch, (1, True))
    click(worker, [1])
    report, asked = reported(events)
    assert asked == [] and list(lines(report)) == ['failed']
    assert ['handoff', 'Open failed pages ({0})', 1] in report['actions']
    step(worker, report, 'handoff')
    report, _ = reported(events)
    assert [urls for urls, _ in calls] == [(GATE,)] and report['notes'][0][1] == 1


def test_withheld_site_access_reads_apart_from_a_disconnect_and_keeps_the_batch(backend, tmp_path, monkeypatch):
    from dj_digger.webext import link

    worker, events = backend

    class Listener:
        """The production adapter's listener when the browser connects without granting site access."""
        def __init__(self):
            self.connections = 0

        def connection(self, *args, **kwargs):
            self.connections += 1
            raise ExtensionMissing(link.SITE_ACCESS)

    listener = Listener()
    monkeypatch.setattr(page, '_default_listener', listener)
    rows = [track_row(key, store=True) for key in (1, 2, 3)]
    cart = failing_cart()
    setup(worker, tmp_path, rows, Client(), cart)
    click(worker, [1, 2, 3])
    report, _ = reported(events)
    step(worker, report, 'handoff')
    report, _ = reported(events)
    # Nothing was sent, so the same pages stay offered; nothing reconnects or asks for permissions.
    assert report['notes'][0] == ['Pages opened: none of {0}. The browser extension is connected, but the browser '
                                  "withholds its site access; review that in the browser's extension settings, then try again.", 2]
    assert ['handoff', 'Open failed pages ({0})', 2] in report['actions']
    assert listener.connections == 1 and cart.adds == ['3'] and len(cart.requests) == 1


@pytest.mark.parametrize('prefer', ['free', 'buy'])
def test_a_store_link_behind_a_hub_goes_to_the_cart_in_the_same_run(backend, tmp_path, monkeypatch, prefer):
    from dj_digger.crate_models import CrateRecord
    from dj_digger.services import collection

    worker, events = backend
    source = 'https://soundcloud.com/a/sets/x'
    track = Track('Song', 'https://soundcloud.com/a/s', id=1, artist='A', purchase_url='https://unknown.example/x')
    worker.services.state.db.save_crate(CrateRecord(source, 'X', [track]).to_json())
    worker.submit('load', {'source': source})
    while events.get(timeout=10)[0] != 'view':
        pass

    def expand(tracks, **_options):
        for item in tracks:
            item.purchase_url = 'https://www.beatport.com/track/song/77'
        return len(tracks)
    monkeypatch.setattr(collection, 'expand_link_hubs', expand)
    record, cart = worker.record, Cart()
    setup(worker, tmp_path, worker.rows, Client(), cart, prefer=prefer)
    worker.record = record
    click(worker, [1])
    report, _ = reported(events)
    assert cart.adds == ['1'] and lines(report) == {'cart': ['A - Song: in Beatport cart']}


def test_two_tracks_on_one_gate_open_it_once(backend, tmp_path):
    from dj_digger.gate_models import mark_gate_write

    class Gates(Client):
        def download_track(self, track, directory, **kwargs):
            mark_gate_write(kwargs['gate_url'])
            return super().download_track(track, directory, **kwargs)

    worker, events = backend
    client = Gates()
    setup(worker, tmp_path, [track_row(1, gate=True), track_row(2, gate=True)], client, Cart())
    click(worker, [1, 2])
    report, _ = reported(events)
    assert len(client.calls) == 1
    used = client.calls[0]
    other = '2' if used == '1' else '1'
    assert lines(report) == {'downloaded': [f'Track {used}'], 'skipped': [
        f'Track {other}: same gate as Track {used}, so it was not opened again']}
    assert [row['page'] for section in report['sections'] for row in section['rows']] == [False, True]
