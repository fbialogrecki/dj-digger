"""The desktop's combined Download-or-cart job over services/acquire.py, fully offline."""
# ruff: noqa: F811 - the backend fixtures come from test_gui and are taken as arguments by name.
import threading
from decimal import Decimal
from pathlib import Path

import pytest

pytest.importorskip('PySide6')
from test_gui import FakeLink, app, backend, extension, wait_event  # noqa: E402,F401

from dj_digger.automation_errors import AutomationError  # noqa: E402
from dj_digger.cart_models import CartBatchOutcome, CartItem, CartProgress, CartResult  # noqa: E402
from dj_digger.gate_models import GateGone, GateRejected  # noqa: E402
from dj_digger.models import Cancelled, LinkRecord, Track  # noqa: E402
from dj_digger.rows import Row  # noqa: E402
from dj_digger.webext import page  # noqa: E402
from dj_digger.webext.link import ExtensionError, ExtensionMissing  # noqa: E402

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
    def __init__(self, gate_error=None, started=None):
        self.calls, self.gate_error, self.started = [], gate_error, started

    def download_track(self, track, directory, **kwargs):
        self.calls.append(track.key)
        if self.started is not None:
            self.started.set()
            # Cancelled from the window while this transfer runs.
            kwargs['cancel'].wait(10)
            raise Cancelled()
        if kwargs.get('gate_url') and self.gate_error:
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


def setup(worker, tmp_path, rows, client, cart):
    worker.rows, worker.record = rows, None
    worker.services.config.download_directory = str(tmp_path / 'Downloads')
    worker.services.config.first_run = False
    worker.services._client, worker.services._cart = client, cart
    worker.services.opening.open_one = lambda *args: pytest.fail('a combined run never opens a link itself')


def report(events, busy=None):
    """The next combined report, after recording every status text the job showed on the way."""
    while True:
        kind, value = events.get(timeout=10)
        if kind == 'error':
            pytest.fail(value['text'])
        if kind == 'busy' and busy is not None and value['value']:
            busy.append((value['text'], value.get('args')))
        if kind == 'question':
            assert value['title'] == 'Download and cart results' and value['cancel'] == 'Close'
            fields = {f['name']: f for f in value['fields']}
            assert value['fields'][-1] is fields['next']
            return value['id'], fields['summary']['args'], sections(fields), fields['next']


def sections(fields):
    """Each report section's lines; every selected track is in exactly one."""
    return {name.removeprefix('results_'): f['value'].splitlines() for name, f in fields.items()
            if name.startswith('results_')}


def finish(events):
    wait_event(events, 'rows')
    while wait_event(events, 'busy')['value']:
        pass


def six_rows():
    # The selection's matrix, in a view order that differs from the row order.
    return [track_row(1, download=True, store=True), track_row(2, download=True, store=True),
            track_row(3, download=True), track_row(4, store=True), track_row(5, gate=True, store=True), track_row(6)]


ORDER = ['6', '3', '1', '4', '5', '2']


@pytest.mark.parametrize('variant', ['downloaded', 'gone-approve', 'gone-decline', 'gone-close', 'rejected'])
def test_one_job_routes_the_six_roles_and_reports_in_selection_order(backend, tmp_path, variant):
    worker, events = backend
    error = {'downloaded': None, 'rejected': GateRejected('the gate refused the download')}.get(
        variant, GateGone('the gate page no longer exists'))
    client, cart = Client(error), Cart()
    setup(worker, tmp_path, six_rows(), client, cart)
    worker.services.state.set('1', 'got')
    worker.services.state.set('2', 'skip')
    busy = []
    worker.submit('acquire', {'keys': ORDER, 'order': ORDER, 'generation': worker.generation})
    ident, counts, lines, choice = report(events, busy)

    # Owned and skipped rows cost no call at all; the gate goes first and only the store-only row reaches a cart.
    assert sorted(client.calls) == ['3', '5'] and cart.requests == [['4']] and cart.adds == ['4']
    # Each section keeps the selection's order.
    assert lines['skipped'] == ['Track 6: no download and no Bandcamp or Beatport link', 'Track 1: already owned',
                                'Track 2: marked Skip']
    assert lines['done'][0] == 'Track 3: downloaded' and lines['done'][1].startswith('Track 4: in Bandcamp cart')
    assert sum(counts) == 6
    # One job, its phases and the cart counters in the status bar.
    assert [text for text, _ in busy].count('Downloading or adding to carts') == 1
    assert ('Adding to store carts: {0} of {1}', [1, 1]) in busy
    options = [value for value, _label in choice['options']]
    assert choice['value'] == 'focus', 'Enter only shows the carts'
    if variant == 'downloaded':
        assert lines['done'][2] == 'Track 5: downloaded' and counts == [2, 1, 3, 0, 0, 0, 0]
        assert options == ['focus'] and set(lines) == {'done', 'skipped'}
    elif variant == 'rejected':
        # The refusal came before any gate write, so it is a plain failure.
        assert lines['download_failed'] == [lines['download_failed'][0]] and options == ['focus']
        assert lines['download_failed'][0].startswith('Track 5: the gate refused') and counts == [1, 1, 3, 1, 0, 0, 0]
    else:
        assert lines['download_failed'] == ['Track 5: the gate is gone; nothing was added to a cart']
        assert options == ['gone', 'focus'] and counts == [1, 1, 3, 1, 0, 0, 0]
    answer = {'downloaded': None, 'rejected': None, 'gone-approve': {'next': 'gone'},
              'gone-decline': {'next': ''}, 'gone-close': None}[variant]
    worker.answer(ident, answer)
    if variant == 'gone-approve':
        ident, counts, lines, choice = report(events)
        assert cart.requests == [['4'], ['5']] and cart.adds == ['4', '5']
        assert lines['done'][2].startswith('Track 5: in Bandcamp cart') and counts == [1, 2, 3, 0, 0, 0, 0]
        assert [value for value, _ in choice['options']] == ['focus']
        worker.answer(ident, None)
    finish(events)
    assert sorted(client.calls) == ['3', '5'], 'no gate is tried twice'
    assert cart.adds == (['4', '5'] if variant == 'gone-approve' else ['4'])
    assert worker.services.state.get('4') == 'opened' and worker.services.state.get('3') == 'got'
    assert worker.services.state.get('1') == 'got' and worker.services.state.get('2') == 'skip'


def test_partial_disconnect_resumes_only_safe_work_after_connecting(extension, tmp_path):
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
    worker.submit('acquire', {'keys': ['1', '2', '3'], 'order': ['1', '2', '3'], 'generation': worker.generation})
    ident, counts, lines, choice = report(events)
    assert cart.adds == ['1', '2'] and counts == [0, 1, 0, 0, 1, 0, 1]
    assert lines['unknown'] == ['Track 2: Add to cart sent but not confirmed; check the cart, it is never sent again']
    assert lines['cart_failed'] == ['Track 3: cart step not started; Resume runs it']
    assert [value for value, _ in choice['options']] == ['connect', 'focus']
    worker.answer(ident, {'next': 'connect'})
    connect = wait_event(events, 'question')
    assert connect['title'] == 'Connect browser'
    worker.answer(connect['id'], {'next': 'check'})
    ident, counts, lines, choice = report(events)
    # Resume reads the uncertain Add without clicking, then runs only the row that never started.
    assert cart.reconciled == [['2']] and cart.requests == [['1', '2', '3'], ['3']]
    assert cart.adds == ['1', '2', '3'] and counts == [0, 3, 0, 0, 0, 0, 0]
    assert [value for value, _ in choice['options']] == ['focus']
    worker.answer(ident, {'next': 'focus'})
    ident, *_ = report(events)
    assert cart.focused == 1
    worker.answer(ident, None)
    finish(events)
    assert [worker.services.state.get(key) for key in ('1', '2', '3')] == ['opened'] * 3


def test_cancel_during_the_gate_pass_ends_the_job_without_a_cart_or_report(backend, tmp_path):
    worker, events = backend
    started = threading.Event()
    client, cart = Client(started=started), Cart()
    setup(worker, tmp_path, [track_row(1, download=True, store=True), track_row(2, store=True)], client, cart)
    worker.submit('acquire', {'keys': ['1', '2'], 'order': ['1', '2'], 'generation': worker.generation})
    assert started.wait(10)
    worker.submit('cancel')
    asked = []
    while (event := events.get(timeout=10)) != ('message', {'text': 'Cancelled'}):
        asked += [event[1]['title']] if event[0] == 'question' else []
    assert asked == [] and client.calls == ['1'] and cart.requests == []
    assert worker.services.state.get('1') == 'new'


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
    worker.submit('acquire', {'keys': ['1', '2'], 'order': ['1', '2'], 'generation': worker.generation})
    asked = []
    while (event := events.get(timeout=10)) != ('message', {'text': 'Cancelled'}):
        assert event[0] != 'error', event
        asked += [event[1]['title']] if event[0] == 'question' else []
    assert asked == [] and cart.adds == ['1'] and cart.requests == [['1', '2']]
    assert [worker.services.state.get(key) for key in ('1', '2')] == ['opened', 'new']


@pytest.mark.parametrize('action', ['download', 'acquire'])
def test_source_is_captured_before_first_run_settings_yields(backend, tmp_path, action):
    from dj_digger.crate_models import CrateRecord

    worker, events = backend
    client = Client()
    setup(worker, tmp_path, [track_row(1, download=True)], client, Cart())
    worker.record = CrateRecord(source='playlist-a', title='Warehouse / Session A')
    worker.services.config.first_run = True
    generations, loads = [], []
    db, library = worker.services.state.db, worker.services.library
    crate_generation, load = db.crate_generation, library.load
    db.crate_generation = lambda source: generations.append(source) or crate_generation(source)
    library.load = lambda source: loads.append(source) or load(source)
    worker.submit(action, {'keys': ['1'], 'order': ['1'], 'generation': worker.generation})
    settings = wait_event(events, 'question')
    assert settings['title'] == 'Preferences'
    # Another playlist opens while first-run Settings waits; the chosen base folder changes too.
    worker.record = CrateRecord(source='playlist-b', title='Other')
    base = tmp_path / 'Chosen'
    answer = {f['name']: f['value'] for f in settings['fields']}
    worker.answer(settings['id'], dict(answer, download_directory=str(base)))
    if action == 'acquire':
        ident, *_ = report(events)
        worker.answer(ident, None)
    finish(events)
    assert generations[0] == 'playlist-a'
    assert Path(worker.services.state.db.all_track_local_files()['1']).parent == base / 'Warehouse Session A'
    if action == 'acquire':
        # The store step reloads the original playlist; only the final view refresh reads the new one.
        assert loads[0] == 'playlist-a' and loads[-1] == 'playlist-b'


def test_holds_from_an_earlier_launch_are_report_only(backend, tmp_path):
    from dj_digger.services.acquire import AcquireLedger
    from dj_digger.services.acquire_holds import digest, gate_target, product_target

    worker, events = backend
    client, cart = Client(), Cart()
    setup(worker, tmp_path, [track_row(1, gate=True), track_row(2, store=True), track_row(3, store=True)], client, cart)
    # A previous launch reserved a gate and a store product, then lost the outcome.
    path = worker.services.state.db.path.with_name('acquire-holds.sqlite3')
    AcquireLedger(path).holds.reserve([('1', 'gate', gate_target(GATE)), ('2', 'cart', product_target('bandcamp', '2'))])
    worker.submit('acquire', {'keys': ['1', '2', '3'], 'order': ['1', '2', '3'], 'generation': worker.generation})
    while (event := events.get(timeout=10))[0] != 'question':
        assert event[0] != 'error', event
    fields = {f['name']: f for f in event[1]['fields']}
    lines = sections(fields)
    assert lines['held'] == ['Track 1: held, nothing sent: Previous attempt is held for review',
                             'Track 2: held, nothing sent: Previous attempt is held for review']
    assert len(lines['done']) == 1 and lines['done'][0].startswith('Track 3: in Bandcamp cart')
    assert fields['summary']['args'] == [0, 1, 0, 0, 0, 2, 0] and 'acquire-holds.sqlite3' in fields['held']['value']
    assert [value for value, _ in fields['next']['options']] == ['focus'], 'a hold is never resumable'
    assert client.calls == [] and cart.requests == [['3']] and cart.adds == ['3']
    worker.answer(event[1]['id'], None)
    finish(events)
    assert AcquireLedger(path).holds.tracks().keys() >= {digest('track', key) for key in ('1', '2')}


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
    worker.submit('acquire', {'keys': ['1', '2'], 'order': ['1', '2'], 'generation': worker.generation})
    ident, counts, lines, choice = report(events)
    assert lines == {'cart_failed': ['Track 1: not added: Store product ID or identity changed before Add',
                                     'Track 2: not added: Store price or currency changed before Add']}
    assert counts == [0, 0, 0, 0, 2, 0, 0] and choice['options'] == [] and cart.adds == []
    worker.answer(ident, None)
    finish(events)


def failing_cart():
    """Every store row but the last fails before any Add; the last is added, so Show carts is preselected."""
    def interrupt(cart, index, item, on_click, on_result):
        if index < len(cart.requests[-1]) - 1:
            on_result(CartResult(item.track_key, item.track_label, item.store, 'failed', 'no Add button', 'store_structure'))
            return 'skip'
        return None
    return Cart(interrupt)


def handing_off(monkeypatch, worker, outcome):
    """The production adapter's place in the backend, answering ``outcome`` once per click."""
    calls = []

    def hand_off(urls):
        calls.append((urls, threading.current_thread()))
        if isinstance(outcome, Exception):
            raise outcome
        return page.HandoffResult(*outcome)
    monkeypatch.setattr(page, 'hand_off', hand_off)
    return calls


def option(choice, value):
    return next((entry for entry in choice['options'] if entry[0] == value), None)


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
    (ExtensionError('timeout', 'late'), 'Pages opened: unknown, of {0}. The browser did not confirm; check it '
     'yourself. These pages are not offered again.', [8], PAGES[8:]),
    (AutomationError('disconnected'), 'Pages opened: unknown, of {0}. The browser did not confirm; check it '
     'yourself. These pages are not offered again.', [8], PAGES[8:]),
    (ExtensionError('partial', 'odd'), 'Pages opened: unknown, of {0}. The browser did not confirm; check it '
     'yourself. These pages are not offered again.', [8], PAGES[8:]),
    (ValueError('refused'), 'Pages opened: none of {0}. They did not pass the safety check and are not offered '
     'again.', [8], PAGES[8:]),
], ids=['grouped', 'ungrouped', 'partial', 'disconnected', 'old-extension', 'no-window', 'timeout', 'lost',
        'unexpected-code', 'refused'])
def test_failed_pages_open_once_per_click_and_the_report_stays(backend, tmp_path, monkeypatch, outcome, note, args, kept):
    worker, events = backend
    rows = [track_row(key, store=True) for key in range(1, 11)]
    client, cart = Client(), failing_cart()
    setup(worker, tmp_path, rows, client, cart)
    calls = handing_off(monkeypatch, worker, outcome)
    order = [str(key) for key in range(1, 11)]
    worker.submit('acquire', {'keys': order, 'order': order, 'generation': worker.generation})
    question = next_report(events)
    fields = {f['name']: f for f in question['fields']}
    lines, choice = sections(fields), fields['next']
    assert [line.split(':')[0] for line in lines['cart_failed']] == [f'Track {key}' for key in range(1, 10)]
    assert lines['cart_failed'][0] == 'Track 1: failed no Add button' and len(lines['done']) == 1
    assert option(choice, 'handoff') == ['handoff', 'Open failed pages in the browser ({0})', 8]
    assert choice['value'] == 'focus', 'Enter never opens pages'
    assert fields['handoff_more']['args'] == [9, 8] and calls == []
    worker.answer(question['id'], {'next': 'handoff'})
    question = next_report(events)
    ident, fields = question['id'], {f['name']: f for f in question['fields']}
    choice = fields['next']
    # One call per click, off the backend's loop; the tabs change no row, Add, download or status.
    assert [urls for urls, _ in calls] == [tuple(PAGES[:8])]
    assert calls[0][1] not in {worker.thread, threading.main_thread()}
    assert question['fields'][0] == dict(fields['handoff_result'], value=note, args=args)
    assert sections(fields) == lines and fields['summary']['args'] == [0, 1, 0, 0, 9, 0, 0]
    assert option(choice, 'handoff') == (['handoff', 'Open failed pages in the browser ({0})', min(8, len(kept))]
                                         if kept else None)
    assert ('handoff_more' in fields) == (len(kept) > 8)
    assert client.calls == [] and cart.adds == ['10'] and len(cart.requests) == 1 and cart.focused == 0
    worker.answer(ident, None)
    finish(events)
    assert len(calls) == 1, 'nothing is retried'
    assert [worker.services.state.get(str(key)) for key in range(1, 11)] == ['new'] * 9 + ['opened']


def next_report(events):
    while (event := events.get(timeout=10))[0] != 'question':
        assert event[0] != 'error', event
    assert event[1]['title'] == 'Download and cart results'
    return event[1]


def test_enter_shows_the_carts_and_only_a_click_opens_failed_pages(app, backend, tmp_path, monkeypatch):  # noqa: F811
    import copy

    import shiboken6
    from PySide6.QtCore import QPointF, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
    from PySide6.QtTest import QSignalSpy, QTest

    from dj_digger.gui.bridge import Bridge

    worker, events = backend
    rows = [track_row(key, store=True) for key in (1, 2, 3)]
    cart = failing_cart()
    setup(worker, tmp_path, rows, Client(), cart)
    calls = handing_off(monkeypatch, worker, (2, True))

    class Answers:
        def __init__(self, emit):
            self.answers = []
        def submit(self, *args):
            pass
        def answer(self, ident, values):
            self.answers.append((ident, values))

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'qml-config'))
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda items: warnings.extend(str(w) for w in items))
    bridge = Bridge(engine, backend_factory=Answers, home_path=tmp_path)
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    try:
        window = engine.rootObjects()[0]
        window.setProperty('animations', False)
        bridge.receive('ready', {})

        def qml(expression):
            return QQmlExpression(QQmlEngine.contextForObject(window), window, expression).evaluate()[0]

        def settle():
            painted = QSignalSpy(window.frameSwapped)
            window.update()
            assert painted.wait(3000)

        def show_next_report():
            """Hand the backend's next report to the real dialog, unchanged, and wait until it is open."""
            while (event := events.get(timeout=10))[0] != 'question':
                assert event[0] != 'error', event
            bridge.receive('question', copy.deepcopy(event[1]))
            for _ in range(200):
                if qml('dialog.opened'):
                    break
                QTest.qWait(10)
            assert qml('dialog.opened') and qml('dialog.ident') == event[1]['id']
            settle()
            return event[1]

        def find(name, item=None):
            """A footer button by objectName: Repeater delegates are only in the item tree."""
            item = item or window.contentItem()
            if item.objectName() == name and item.property('visible'):
                return item
            return next((found for child in item.childItems() if (found := find(name, child))), None)

        def forward():
            ident, values = bridge.backend.answers[-1]
            worker.answer(ident, values)
            return values

        worker.submit('acquire', {'keys': ['1', '2', '3'], 'order': ['1', '2', '3'], 'generation': worker.generation})
        show_next_report()
        handoff = find('choice-handoff')
        assert handoff.property('text') == 'Open failed pages in the browser (2)'
        assert not handoff.property('preferred') and find('choice-focus').property('preferred')
        # Enter never takes the handoff: with the footer focused, as on opening, it does nothing;
        # from the dialog's content it submits the preselected Show carts.
        QTest.keyClick(window, Qt.Key_Return)
        QTest.qWait(50)
        assert bridge.backend.answers == [] and qml('dialog.opened')
        qml('dialogScroll.forceActiveFocus()')
        QTest.keyClick(window, Qt.Key_Return)
        assert forward().get('next') == 'focus'
        show_next_report()
        assert cart.focused == 1 and calls == []
        handoff = find('choice-handoff')
        point = handoff.mapToScene(QPointF(handoff.width() / 2, handoff.height() / 2)).toPoint()
        QTest.mouseClick(window, Qt.LeftButton, pos=point)
        assert forward().get('next') == 'handoff'
        question = show_next_report()
        assert [urls for urls, _ in calls] == [(PAGES[0], PAGES[1])]
        fields = {f['name']: f for f in question['fields']}
        assert fields['handoff_result']['args'] == [2]
        assert qml('dialog.fields[0].value') == 'Pages opened in your browser: 2, in one new tab group.'
        assert find('choice-handoff') is None, 'an opened page is not offered again'
        QTest.keyClick(window, Qt.Key_Escape)
        ident, values = bridge.backend.answers[-1]
        assert values is None
        worker.answer(ident, None)
        finish(events)
        assert len(calls) == 1 and cart.adds == ['3']
        assert not warnings
    finally:
        shiboken6.delete(engine)


UNKNOWN = '; the gate may have been used. Check it there; this action does not send it again'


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
    worker.submit('acquire', {'keys': ['2', '1'], 'order': ['2', '1'], 'generation': worker.generation})
    question = next_report(events)
    fields = {f['name']: f for f in question['fields']}
    # A gone page after a possible write, and a lost transport, read the same way.
    assert sections(fields) == {'unknown': ['Track 2: not confirmed' + UNKNOWN, 'Track 1: not confirmed' + UNKNOWN]}
    assert fields['summary']['args'] == [0, 0, 0, 0, 0, 0, 2]
    assert fields['next']['options'] == [] and fields['next']['value'] == '', 'no handoff, Resume or Show carts'
    text = str(question)
    assert not any(word in text for word in ('gone', 'changed', 'HTTPS', 'secret', 'retries'))
    assert sorted(client.calls) == ['1', '2'] and cart.requests == []
    worker.answer(question['id'], None)
    finish(events)
    assert [worker.services.state.get(key) for key in ('1', '2')] == ['new', 'new']


def test_a_gate_that_provably_stopped_before_a_write_is_still_offered(backend, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from dj_digger.gates import providers

    worker, events = backend
    monkeypatch.setattr(providers, 'follow_redirects', lambda _session, url, **_: (
        SimpleNamespace(status_code=200, text='<html><main>Gate page</main></html>'), url))
    client = Gates({'1': lambda url: providers.resolve_hypeddit_download_url(url, object())})
    setup(worker, tmp_path, [track_row(1, gate=True)], client, Cart())
    calls = handing_off(monkeypatch, worker, (1, True))
    worker.submit('acquire', {'keys': ['1'], 'order': ['1'], 'generation': worker.generation})
    question = next_report(events)
    fields = {f['name']: f for f in question['fields']}
    lines = sections(fields)
    assert list(lines) == ['download_failed'] and len(lines['download_failed']) == 1
    assert fields['summary']['args'] == [0, 0, 0, 1, 0, 0, 0]
    assert fields['next']['options'] == [['handoff', 'Open failed pages in the browser ({0})', 1]]
    worker.answer(question['id'], {'next': 'handoff'})
    question = next_report(events)
    assert [urls for urls, _ in calls] == [(GATE,)] and question['fields'][0]['args'] == [1]
    worker.answer(question['id'], None)
    finish(events)


@pytest.mark.parametrize('reason, note', [
    ('site access', 'Pages opened: none of {0}. The browser extension is connected, but the browser withholds its '
     "site access; review that in the browser's extension settings, then try again."),
    ('not connected', 'Pages opened: none of {0}. The browser extension is not connected; connect it, then try again.'),
])
def test_withheld_site_access_reads_apart_from_a_disconnect_and_keeps_the_batch(backend, tmp_path, monkeypatch,
                                                                               reason, note):
    from dj_digger.webext import link

    worker, events = backend

    class Listener:
        """The production adapter's listener when the browser connects without granting site access."""
        def __init__(self):
            self.connections = 0

        def connection(self, *args, **kwargs):
            self.connections += 1
            raise ExtensionMissing(link.SITE_ACCESS if reason == 'site access' else 'no extension said hello')

    listener = Listener()
    monkeypatch.setattr(page, '_default_listener', listener)
    rows = [track_row(key, store=True) for key in (1, 2, 3)]
    cart = failing_cart()
    setup(worker, tmp_path, rows, Client(), cart)
    worker.submit('acquire', {'keys': ['1', '2', '3'], 'order': ['1', '2', '3'], 'generation': worker.generation})
    question = next_report(events)
    worker.answer(question['id'], {'next': 'handoff'})
    question = next_report(events)
    fields = {f['name']: f for f in question['fields']}
    # Nothing was sent, so the same pages stay offered; nothing reconnects or asks for permissions.
    assert question['fields'][0] == dict(fields['handoff_result'], value=note, args=[2])
    assert option(fields['next'], 'handoff') == ['handoff', 'Open failed pages in the browser ({0})', 2]
    assert listener.connections == 1 and cart.adds == ['3'] and len(cart.requests) == 1
    worker.answer(question['id'], None)
    finish(events)
    assert listener.connections == 1
