"""Offline browser gate dispatch and redirect reservations."""

from threading import Event

import pytest
from test_acquire import new_run, row
from test_acquire_holds import run_gates, services_at
from test_gates import (
    _DJ,
    _GATE,
    _HOT_OR_NOT,
    _TD_GATE,
    _gate_browser,
    _GatePage,
    _ToneDenPage,
    _track,
)

from dj_digger.gate_models import (
    GateAuthenticationRequired,
    GateEffectUnknown,
    GateProtocolChanged,
    GateUnavailable,
)
from dj_digger.gates import browser
from dj_digger.services.acquire import AcquireLedger, replayable
from dj_digger.services.acquire_holds import AcquireHolds, gate_target

_ORIGINAL = "https://hypeddit.com/track/first-private-path?token=private-query"
_LANDED = "https://www.hypeddit.com/track/second-private-path?token=private-query"


@pytest.mark.parametrize(
    ("control", "steps"),
    [
        (browser.GATE_EMAIL_SUBMIT, ("email", "dw")),
        (browser.GATE_PENDING_ACTION, ("yt", "dw")),
        (browser.GATE_NEXT_BUTTON, ("yt", "dw")),
        (browser.GATE_CONNECT_BUTTON, ("sp", "dw")),
        (browser.HYPEDDIT_DOWNLOAD_BUTTON, ("dw",)),
        (browser.TONEDEN_GATE_BUTTON, ()),
        (browser.TONEDEN_PENDING_STEP, ()),
    ],
)
def test_a_lost_click_reply_never_gets_a_second_pass(tmp_path, monkeypatch, caplog, control, steps):
    dispatched = []
    messages = []
    tab_class = _GatePage if steps else _ToneDenPage

    class Page(tab_class):
        def click(self, selector, slide):
            if selector == control:
                dispatched.append(selector)
                raise TimeoutError(_LANDED)
            super().click(selector, slide)

    launches = _gate_browser(
        monkeypatch, lambda ctx: Page(ctx, steps=steps) if steps else Page(ctx), offscreen=True,
    )
    result = browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE if steps else _TD_GATE)], tmp_path, None, config=_DJ,
        attend=lambda _: pytest.fail("a possible write must stay out of the attended retry"),
        status=messages.append,
    )
    assert dispatched == [control]
    assert len(launches) == 1
    assert result.completed == ()
    [(_, error)] = result.failures
    assert isinstance(error, GateEffectUnknown)
    assert not messages
    assert "second-private-path" not in caplog.text + str(error)
    assert "private-query" not in caplog.text + str(error)


def test_lost_reply_in_an_attended_pass_stops_that_pass(tmp_path, monkeypatch):
    sends = []

    class Page(_GatePage):
        def goto(self, url, **kwargs):
            if self.context.offscreen:
                raise TimeoutError("before any control was available")
            super().goto(url, **kwargs)

        def click(self, selector, slide):
            if selector == browser.GATE_EMAIL_SUBMIT:
                sends.append(selector)
                raise TimeoutError("email was sent, reply lost")
            super().click(selector, slide)

    launches = _gate_browser(monkeypatch, lambda ctx: Page(ctx, steps=("email",)), offscreen=True)
    prompts = []
    result = browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE)], tmp_path, None, config=_DJ, time_limit=1,
        attend=lambda reasons: prompts.append(reasons) or True,
    )
    assert sends == [browser.GATE_EMAIL_SUBMIT]
    assert len(prompts) == 1 and [hidden for hidden, _ in launches] == [True, False]
    assert isinstance(result.failures[0][1], GateEffectUnknown)


def test_combined_run_never_reopens_a_provider_pause_after_connect(tmp_path, monkeypatch):
    launches = _gate_browser(
        monkeypatch, lambda ctx: _GatePage(ctx, steps=("sp", "dw"), spotify_signed_in=False),
        offscreen=True,
    )
    result = browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE)], tmp_path, None, config=_DJ, bind=lambda *_: None,
        attend=lambda _: pytest.fail("prior Connect may have submitted a provider action"),
    )
    assert len(launches) == 1
    assert isinstance(result.failures[0][1], GateEffectUnknown)


def test_cancel_during_form_fill_never_reaches_the_submit_control(tmp_path, monkeypatch):
    cancel = Event()

    class Page(_GatePage):
        def fill(self, selector, value):
            super().fill(selector, value)
            if selector == browser.GATE_EMAIL_INPUT:
                cancel.set()

    launches = _gate_browser(monkeypatch, lambda ctx: Page(ctx, steps=("email",)), offscreen=True)
    result = browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE)], tmp_path, cancel, config=_DJ,
    )
    assert result.cancelled and not result.failures and not result.completed
    assert len(launches) == 1
    assert [control for _, control in launches[0][1].made[0].clicked] == [browser.GATE_START_BUTTON]


class NeedsBrowser:
    def __init__(self, _cancel):
        pass

    def download_track(self, *_args, **_kwargs):
        raise GateAuthenticationRequired("browser required")


@pytest.mark.parametrize("cancel_after_click", [False, True])
def test_landed_gate_is_held_across_runs_after_an_exception_or_cancel(tmp_path, monkeypatch, cancel_after_click):
    sends = []
    cancel = Event()

    class Page(_GatePage):
        def goto(self, url, **kwargs):
            super().goto(url, **kwargs)
            self.url = _LANDED

        def click(self, selector, slide):
            if selector == browser.GATE_EMAIL_SUBMIT:
                sends.append(self.url)
                if cancel_after_click:
                    cancel.set()
                raise TimeoutError("reply lost")
            super().click(selector, slide)

    launches = _gate_browser(monkeypatch, lambda ctx: Page(ctx, steps=("email",)), offscreen=True)
    path = tmp_path / "holds.sqlite3"
    with services_at(tmp_path) as app:
        app.config.user_email = _DJ.user_email
        app.config.user_name = _DJ.user_name
        original = row(1, gate=_ORIGINAL)
        run = new_run([original], tmp_path, ledger=AcquireLedger(path))

        class Client(NeedsBrowser):
            def __init__(self, cancel_event):
                nonlocal cancel
                cancel = cancel_event

        assert run_gates(app, run, Client)
        event = run.dispositions["1"].download
        assert event.kind == ("cancelled" if cancel_after_click else "failed")
        assert replayable(run) == ()
    with services_at(tmp_path) as restarted:
        for key, url in enumerate((_ORIGINAL, _LANDED), 2):
            again = new_run([row(key, gate=url)], tmp_path, ledger=AcquireLedger(path))
            assert run_gates(restarted, again, NeedsBrowser) == []
    assert len(launches) == 1 and sends == [_LANDED]
    assert b"private-query" not in path.read_bytes()
    assert b"private-path" not in path.read_bytes()


@pytest.mark.parametrize("block", ["other hold", "alias limit"])
def test_landed_reservation_failure_blocks_every_control(tmp_path, monkeypatch, block):
    holds = AcquireHolds(tmp_path / "holds.sqlite3")
    [owner] = holds.reserve([("7", "gate", gate_target(_ORIGINAL))])
    holds.bind(owner, gate_target(_ORIGINAL))
    if block == "other hold":
        [other] = holds.reserve([("8", "gate", gate_target(_LANDED))])
        holds.bind(other, gate_target(_LANDED))
    else:
        for name in ("alias1", "alias2"):
            holds.bind(owner, gate_target(f"https://hypeddit.com/track/{name}"))

    class Page(_GatePage):
        def goto(self, url, **kwargs):
            super().goto(url, **kwargs)
            self.url = _LANDED

    launches = _gate_browser(monkeypatch, lambda ctx: Page(ctx, steps=("email",)), offscreen=True)
    result = browser.download_hypeddit_batch_in_browser(
        [(_track(), _ORIGINAL)], tmp_path, None, config=_DJ,
        bind=lambda _key, url: holds.bind(owner, gate_target(url)),
    )
    assert len(launches) == 1 and launches[0][1].made[0].clicked == []
    assert isinstance(result.failures[0][1], GateUnavailable)


@pytest.mark.parametrize("redirect", [
    "https://outside.example/private-redirect?token=private-query",
    "https://who:secret@hypeddit.com/private-redirect",
    "https://hypeddit.com:8443/private-redirect",
])
def test_hot_or_not_followup_must_validate_the_landed_address(tmp_path, monkeypatch, caplog, redirect):
    class Page(_GatePage):
        def goto(self, url, **kwargs):
            super().goto(url, **kwargs)
            self.url = _HOT_OR_NOT if len(self.visited) == 1 else redirect

    launches = _gate_browser(monkeypatch, Page, offscreen=True)
    result = browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE)], tmp_path, None, config=_DJ,
        bind=lambda *_: pytest.fail("an invalid landing must not be bound"),
    )
    assert len(launches) == 1 and launches[0][1].made[0].clicked == []
    [(_, error)] = result.failures
    assert isinstance(error, GateProtocolChanged)
    assert "private-redirect" not in caplog.text + str(error)
    assert "secret" not in caplog.text + str(error)


def test_toneden_callback_reload_requires_a_valid_bound_page_before_more_controls(tmp_path, monkeypatch):
    bound = []

    class Page(_ToneDenPage):
        def reload(self, **kwargs):
            super().reload(**kwargs)
            self.url = "https://outside.example/private-redirect?token=secret"

    launches = _gate_browser(monkeypatch, Page, offscreen=True)
    result = browser.download_hypeddit_batch_in_browser(
        [(_track(), _TD_GATE)], tmp_path, None, config=_DJ,
        bind=lambda _key, url: bound.append(url),
    )
    [page] = launches[0][1].made
    assert bound == [_TD_GATE]
    assert page.clicked == [browser.TONEDEN_GATE_BUTTON, browser.TONEDEN_PENDING_STEP]
    assert len(launches) == 1
    assert isinstance(result.failures[0][1], GateEffectUnknown)
