"""The "Gates need you" reasons in the window's language, with track labels and unknown text kept as they came (offline)."""
# ruff: noqa: F811 - the backend fixtures come from test_gui and are taken as arguments by name.
import ast
from pathlib import Path

import pytest

pytest.importorskip('PySide6')
from PySide6.QtCore import QTranslator  # noqa: E402
from test_gui import app, backend, online_rows, wait_event  # noqa: E402,F401

from dj_digger.gui.backend import GATE_REASONS, GATE_TEMPLATES, gate_reason, line_text  # noqa: E402
from dj_digger.gui.bridge import LANGUAGES  # noqa: E402

DRIVER = Path('dj_digger/gates/browser.py')
# Reasons the batch defers that are not raised as a _NeedsPerson message.
DEFERRED = ('The browser did not confirm the gate step', 'the browser is asking where to save the download',
            'the browser flagged the download as unsafe', 'the hidden browser could not open the gate')
LABEL = 'A: {0} <b>x</b> https://x.example/?t=1&u={1} {'


def raised_reasons(value):
    """Every message the driver hands a person, with each f-string value filled in as ``value``."""
    tree = ast.parse(DRIVER.read_text(encoding='utf-8'))
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
            continue
        if call.func.id in ('_NeedsPerson', '_KnownManualStep'):
            message = call.args[0]
        elif call.func.id == '_settle':
            message = call.args[-1]
        else:
            continue
        if isinstance(message, ast.Constant):
            yield message.value
        elif isinstance(message, ast.JoinedStr):
            yield ''.join(part.value if isinstance(part, ast.Constant) else value for part in message.values)


def translator_for(code):
    translator = QTranslator()
    assert translator.load(f'dj_digger/gui/translations/{code}.qm')
    return lambda text: translator.translate('Bridge', text) or text


def test_every_reason_the_driver_defers_is_a_catalog_word():
    source = DRIVER.read_text(encoding='utf-8')
    for reason in DEFERRED:
        assert f'"{reason}"' in source, f'{reason!r} is no longer deferred word for word'
    rendered = {*raised_reasons('Hypeddit'), *raised_reasons('next')}
    assert 'the gate wants a CAPTCHA solved' in rendered
    for reason in [*rendered, *DEFERRED]:
        assert isinstance(gate_reason(reason), list), reason
    # A word the driver no longer says would only sit in the catalog.
    assert GATE_REASONS == {reason for reason in [*rendered, *DEFERRED] if gate_reason(reason) == [reason]}


@pytest.mark.parametrize('code', LANGUAGES)
def test_gate_reasons_read_in_every_language(code):
    tr = translator_for(code)
    words = [*GATE_REASONS, *(template for _, template in GATE_TEMPLATES), 'the provider']
    for word in words:
        assert tr(word) != word and ';' not in word + tr(word), word
    sign_in = gate_reason('accounts.spotify.com wants you to sign in or to allow Hypeddit')
    assert line_text(['{0}: {1}', LABEL, sign_in], tr) == tr('{0}: {1}').format(
        LABEL, tr('{0} wants you to sign in or to allow {1}').format('accounts.spotify.com', 'Hypeddit'))
    nameless = line_text(gate_reason('the provider wants you to sign in or to allow GateRush'), tr)
    assert nameless.startswith(tr('the provider')) and 'GateRush' in nameless


def test_unknown_reasons_stay_as_they_came():
    tr = translator_for('pl')
    # Text the driver never says is no catalog key and no template, even when it looks like one.
    for reason in ('failed', '{0} <i>page</i> {1}', 'the gate wants a CAPTCHA solved, says the page'):
        assert gate_reason(reason) == reason
        assert line_text(['{0}: {1}', LABEL, gate_reason(reason)], tr) == tr('{0}: {1}').format(LABEL, reason)
    # A page's own step title is a value, never looked up.
    assert gate_reason("the gate's Follow {0} step did not clear") == ["the gate's {0} step did not clear", 'Follow {0}']
    assert gate_reason("the gate's the provider step did not clear") == ["the gate's {0} step did not clear", 'the provider']
    # Unknown text is still shown, without a credential it may carry.
    leaky = gate_reason('see https://x.example/cb?access_token=SECRET123')
    assert leaky.startswith('see https://x.example/cb') and 'SECRET123' not in leaky


SENTINEL = 'placeholderForOfflineCheck'


@pytest.mark.parametrize('value', ['demo-' + SENTINEL + '@example.invalid',
                                   'https://example.invalid/path?access_token=' + SENTINEL,
                                   'Authorization: Bearer ' + SENTINEL])
@pytest.mark.parametrize('pattern', ["the gate's {} step did not clear", 'the {} step did not clear', '{}'])
def test_a_page_value_crosses_the_bridge_without_a_credential(value, pattern):
    import json

    from dj_digger.gui.backend import lines_field
    reason = gate_reason(pattern.format(value))
    field = lines_field('gates', '', [['{0}: {1}', 'Example {0}', reason]])
    assert SENTINEL not in json.dumps(field), field
    if pattern != '{}':  # still the catalog template, in the window's language, around the redacted value
        tr = translator_for('pl')
        template = pattern.replace('{}', '{0}')
        assert reason[0] == template
        assert line_text(field['lines'][0], tr) == tr('{0}: {1}').format('Example {0}', tr(template).format(reason[1]))


def test_page_values_keep_their_braces_and_program_words_stay_whole():
    tr = translator_for('pl')
    reason = gate_reason("the gate's Follow {0} token=SECRET step did not clear")
    assert reason == ["the gate's {0} step did not clear", 'Follow {0} token=<redacted>']
    assert line_text(reason, tr) == tr("the gate's {0} step did not clear").format('Follow {0} token=<redacted>')
    for said in ('the Spotify step did not clear', 'the Apple Music step did not clear',
                 'accounts.spotify.com wants you to sign in or to allow Hypeddit'):
        assert line_text(gate_reason(said)) == said
    # A title over several lines is no template value and is cleaned as a whole.
    assert gate_reason("the gate's Follow\ntoken=SECRET step did not clear") == "the gate's Follow token=<redacted> step did not clear"


def test_gates_need_you_sends_reasons_the_bridge_translates(app, backend, tmp_path):
    from PySide6.QtQml import QQmlApplicationEngine

    from dj_digger.gui.bridge import Bridge
    from dj_digger.models import LinkRecord
    from dj_digger.services.downloads import FileBatchResult

    worker, events = backend
    worker.rows = online_rows(3)
    worker.services.config.download_directory = str(tmp_path)
    worker.services.config.first_run = False
    for row in worker.rows:
        url = f'https://hypeddit.com/track/{row.track.key}'
        row.records = [LinkRecord('gate', row.track, url, '')]
        row.track.purchase_url = url
    worker.rows[0].track.title = LABEL
    reasons = dict(zip((row.track.key for row in worker.rows),
                       ('the gate wants a CAPTCHA solved', 'accounts.spotify.com wants you to sign in or to allow Hypeddit',
                        '{0} <b>Provider</b> says no')))
    answers = []

    class Client:
        def download_track(self, track, directory, **kwargs):
            from dj_digger.gate_models import GateCaptchaRequired
            raise GateCaptchaRequired('Hypeddit CAPTCHA requires browser completion')

        def close(self):
            pass

    def finish_gates(items, directory, cancel, *, config, status=None, attend=None, progress=None):
        answers.append(attend({track.key: reasons[track.key] for track, _url in items}))
        return FileBatchResult()

    worker.services._client = Client()
    worker.services.downloads.finish_gates = finish_gates
    worker.submit('download', {'keys': list(reasons), 'generation': worker.generation})
    question = wait_event(events, 'question')
    gates = question['fields'][0]
    # The English value is what the dialog showed before, line for line, in the batch's order.
    assert sorted(gates['value'].splitlines()) == sorted([f'{LABEL}: the gate wants a CAPTCHA solved',
                                           'Track 1: accounts.spotify.com wants you to sign in or to allow Hypeddit',
                                           'Track 2: {0} <b>Provider</b> says no'])
    shown = []

    class PassiveBackend:
        def __init__(self, emit):
            pass

        def submit(self, *args):
            pass

    bridge = Bridge(QQmlApplicationEngine(), backend_factory=PassiveBackend, home_path=tmp_path / 'home')
    bridge.question.connect(shown.append)
    tr = translator_for('pl')
    try:
        bridge.language('pl')
        bridge.receive('question', dict(question, fields=[dict(field) for field in question['fields']]))
    finally:
        bridge.language('en')
    assert shown[0]['title'] == tr('Gates need you')
    assert sorted(shown[0]['fields'][0]['value'].splitlines()) == sorted([
        f"{LABEL}: {tr('the gate wants a CAPTCHA solved')}",
        'Track 1: ' + tr('{0} wants you to sign in or to allow {1}').format('accounts.spotify.com', 'Hypeddit'),
        'Track 2: {0} <b>Provider</b> says no'])
    assert tr('the gate wants a CAPTCHA solved') != 'the gate wants a CAPTCHA solved'
    worker.answer(question['id'], {'next': 'skip'})
    while True:  # Skip these goes on to the results, which are closed unanswered
        kind, value = events.get(timeout=10)
        if kind == 'question':
            worker.answer(value['id'], None)
        if kind == 'busy' and not value['value']:
            break
    assert answers == [False]
