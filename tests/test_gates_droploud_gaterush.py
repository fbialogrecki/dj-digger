"""Droploud and GateRush: the HTTP resolvers' routing, and their browser drivers (offline)."""

import json
import re
from unittest.mock import MagicMock

import pytest
import requests
from test_gates import _DJ as _PROFILE
from test_gates import (
    StubConfig,
    _download,
    _gate_browser,
    _GatePage,
    _Popup,
    _Profile,
    _track,
    _tracks,
    fixture_html,
)

from dj_digger import gate_models
from dj_digger.gates import browser as gate_browser
from dj_digger.gates.providers import (
    resolve_droploud_download_url,
    resolve_gate_download_url,
    resolve_gaterush_download_url,
)

_DL_ID = "678f3aa8-8167-4b63-90a3-111f3a27fd8d"
_DL_GATE = f"https://droploud.com/track/{_DL_ID}"
_DL_API = "https://api.droploud.com/api"
_DL_FILE = "https://pub-0123456789abcdef.r2.dev/tracks/waterfall.wav?X-Amz-Signature=abc"
_GR_GATE = "https://gaterush.me/9w9HQB"
_GR_FILE = "https://files.gaterush.example/9w9HQB/hear-that-sound.wav"


def _droploud_page(steps=None):
    """The fixture page, with its gate's steps replaced when ``steps`` is given."""

    page = fixture_html("droploud_gate.html")
    if steps is None:
        return page
    match = re.search(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', page)
    flight = json.loads(match.group(1))
    start = flight.index('{"gateData":')
    gate, end = json.JSONDecoder().raw_decode(flight, start)
    gate["gateData"]["steps"] = steps
    flight = flight[:start] + json.dumps(gate) + flight[end:]
    return page[:match.start(1)] + json.dumps(flight) + page[match.end(1):]


def _gaterush_page(steps=None):
    page = fixture_html("gaterush_gate.html")
    if steps is None:
        return page
    return re.sub(r"steps: \[.*\]\n", lambda _m: f"steps: {json.dumps(steps)}\n", page)


def _reply(status=200, body=None, headers=None, text=""):
    reply = MagicMock(status_code=status, headers=headers or {}, text=text)
    reply.json.return_value = body if body is not None else {}
    return reply


def _session(gets, posts=None):
    """A session answering each GET/POST by the first URL suffix that matches."""

    session = MagicMock(spec=requests.Session)

    def answer(table):
        def respond(url, *args, **kwargs):
            for suffix, reply in table.items():
                if url.endswith(suffix):
                    return reply
            raise AssertionError(f"unexpected request to {url}")
        return respond

    session.get.side_effect = answer(gets)
    session.post.side_effect = answer(posts or {})
    return session


def _posts(session):
    assert all(call.kwargs["allow_redirects"] is False for call in session.post.call_args_list)
    return [(call.args[0], call.kwargs.get("json") or call.kwargs.get("data")) for call in session.post.call_args_list]


_DJ = StubConfig("dj@example.com")


class _NamedConfig(StubConfig):
    def __init__(self, email, name, **kwargs):
        super().__init__(email, **kwargs)
        self.user_name = name


_GR_EMAIL = {"id": "email", "name": "Email", "allowSkip": False, "data": {"collectName": True, "slug": "9w9HQB"}}
_GR_IG = {"id": "instagram", "name": "Instagram Follow", "allowSkip": False,
          "data": {"igFollowAccounts": "[{\"url\":\"https://instagram.com/_blotterr\",\"username\":\"_blotterr\"}]"}}
_GR_SC_SKIPPABLE = {"id": "soundcloud", "name": "SoundCloud Actions", "allowSkip": True,
                    "data": {"enableScComment": False, "actions": ["like"]}}


def _gaterush_session(page, download=None):
    download = download or _reply(status=302, headers={"Location": _GR_FILE})
    return _session(
        {"/download/9w9HQB": download, _GR_GATE: _reply(text=page)},
        {"/save-email/9w9HQB": _reply(body={"success": True}), "/gate-step/9w9HQB": _reply(body={"success": True})},
    )


# ------------------------------------------------------------------ both over HTTP

_DL_EMAIL = [{"id": "email", "type": "email"}]


def _droploud_session(steps=None, download=None):
    return _session(
        {_DL_GATE: _reply(text=_droploud_page(steps))},
        {"/step": _reply(body={"ok": True}),
         "/download": download or _reply(body={"download_url": _DL_FILE, "type": "r2"})},
    )


@pytest.mark.parametrize("gate, session", [
    (_DL_GATE, _droploud_session()), (_GR_GATE, _gaterush_session(_gaterush_page())),
], ids=["droploud", "gaterush"])
def test_a_soundcloud_step_goes_to_the_browser_before_anything_is_posted(gate, session):
    with pytest.raises(gate_models.GateAuthenticationRequired, match="SoundCloud"):
        resolve_gate_download_url(gate, session, config=_DJ)

    session.post.assert_not_called()


@pytest.mark.parametrize("gate, session", [
    (_DL_GATE, _droploud_session(_DL_EMAIL)), (_GR_GATE, _gaterush_session(_gaterush_page([_GR_EMAIL]))),
], ids=["droploud", "gaterush"])
def test_an_email_step_waits_for_a_real_address(gate, session):
    with pytest.raises(gate_models.GateProfileRequired):
        resolve_gate_download_url(gate, session, config=_NamedConfig("dj-digger@example.invalid", "DJ Seven"))

    session.post.assert_not_called()


@pytest.mark.parametrize("gate, session, error", [
    pytest.param(_DL_GATE, _droploud_session(_DL_EMAIL, _reply(status=403, body={"error": "step not completed"})),
                 gate_models.GateRejected, id="droploud refused"),
    pytest.param(_DL_GATE, _droploud_session(_DL_EMAIL, _reply(body={"download_url": "http://127.0.0.1/file.wav"})),
                 gate_models.GateProtocolChanged, id="droploud private address"),
    pytest.param(_DL_GATE, _droploud_session(_DL_EMAIL, _reply(body={"type": "r2"})),
                 gate_models.GateProtocolChanged, id="droploud no address"),
    pytest.param(_GR_GATE, _gaterush_session(_gaterush_page([_GR_IG]), _reply(status=403)),
                 gate_models.GateProtocolChanged, id="gaterush unexplained 403"),
    pytest.param(_GR_GATE, _gaterush_session(
        _gaterush_page([_GR_IG]), _reply(status=302, headers={"Location": "http://10.0.0.1/file.wav"})),
                 gate_models.GateProtocolChanged, id="gaterush private address"),
])
def test_a_download_that_is_refused_or_unsafe_is_never_a_file(gate, session, error):
    with pytest.raises(error):
        resolve_gate_download_url(gate, session, config=_DJ)
    assert session.post.called, "the steps were done; the download itself was refused"


@pytest.mark.parametrize("gate", [_DL_GATE, _GR_GATE], ids=["droploud", "gaterush"])
def test_a_page_that_is_gone_says_so(gate):
    with pytest.raises(gate_models.GateGone):
        resolve_gate_download_url(gate, _session({gate: _reply(status=404)}), config=_DJ)


# ------------------------------------------------------------------ Droploud over HTTP


def test_a_droploud_gate_with_only_an_email_step_sends_it_with_consent_then_takes_the_file():
    session = _droploud_session(_DL_EMAIL)

    assert resolve_gate_download_url(_DL_GATE, session, config=_DJ) == _DL_FILE

    (step_url, step), (download_url, download) = _posts(session)
    assert step_url == f"{_DL_API}/gate/{_DL_ID}/step"
    assert step == {"session_id": step["session_id"], "step": "email", "value": "dj@example.com", "consent": True}
    assert download_url == f"{_DL_API}/gate/{_DL_ID}/download"
    assert download == {"session_id": step["session_id"]}
    assert re.fullmatch(r"[0-9a-f-]{36}", step["session_id"])


def test_a_droploud_page_without_gate_data_is_a_protocol_change_not_a_silent_none():
    session = _session({_DL_GATE: _reply(text="<html><body>maintenance</body></html>")})

    with pytest.raises(gate_models.GateProtocolChanged):
        resolve_droploud_download_url(_DL_GATE, session, config=_DJ)


# ------------------------------------------------------------------ GateRush over HTTP

def test_a_gaterush_gate_posts_only_its_required_steps_and_never_a_comment():
    skippable_email = {**_GR_EMAIL, "allowSkip": True}
    session = _gaterush_session(_gaterush_page([skippable_email, _GR_SC_SKIPPABLE, _GR_IG]))

    assert resolve_gaterush_download_url(_GR_GATE, session, config=_DJ) == _GR_FILE

    assert _posts(session) == [
        ("https://gaterush.me/gate-step/9w9HQB", {"stepId": "instagram", "_csrf": "fixture-csrf-token"}),
    ]


def test_a_gaterush_email_step_sends_the_configured_name_with_the_address():
    session = _gaterush_session(_gaterush_page([_GR_EMAIL]))

    resolve_gaterush_download_url(_GR_GATE, session, config=_NamedConfig("dj@example.com", "DJ Seven"))

    assert _posts(session) == [
        ("https://gaterush.me/save-email/9w9HQB",
         {"name": "DJ Seven", "email": "dj@example.com", "_csrf": "fixture-csrf-token"}),
    ]


def test_a_gaterush_gate_that_wants_a_name_the_profile_lacks_is_left_to_a_person():
    session = _gaterush_session(_gaterush_page([_GR_EMAIL]))

    with pytest.raises(gate_models.GateManualActionRequired, match="name"):
        resolve_gaterush_download_url(_GR_GATE, session, config=_DJ)  # the placeholder name

    session.post.assert_not_called()


def test_a_gaterush_follow_step_is_not_claimed_once_social_actions_are_refused():
    session = _gaterush_session(_gaterush_page([_GR_IG]))

    with pytest.raises(gate_models.GateSocialActionsDisabled):
        resolve_gaterush_download_url(_GR_GATE, session, config=StubConfig("dj@example.com", gate_social_actions=False))

    session.post.assert_not_called()


# ------------------------------------------------------------------ the browser drivers (hidden work window)

_SC_CONNECT = "https://soundcloud.com/connect?client_id=x"
_INSTAGRAM = "https://instagram.com/_blotterr"


class _Ctl:
    def __init__(self, page, selector):
        self.page, self.selector = page, selector

    @property
    def first(self):
        return self

    def count(self):
        return self.page.count(self.selector)

    def is_visible(self):
        return bool(self.page.count(self.selector))

    def get_attribute(self, name, timeout=None):
        return self.page.attribute(self.selector, name)

    def inner_text(self, timeout=None):
        return self.page.text(self.selector)

    def fill(self, value, timeout=None):
        self.page.filled[self.selector] = value

    def click(self, timeout=None, force=False):
        self.page.clicked.append(self.selector)
        self.page.click(self.selector)


class _SitePage:
    """What both fake gates share: a tab with popups, a clock and a download handler."""

    def __init__(self, context, *, signed_in=True):
        self.context = context
        self.url = "about:blank"
        self.handlers = {}
        self.opener = lambda: None
        self.closed = False
        self.signed_in = signed_in
        self.clicked, self.filled, self.posted, self.popups = [], {}, [], []

    def on(self, event, callback):
        self.handlers[event] = callback

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True

    def goto(self, url, **_kwargs):
        self.url = url

    def announce_download(self):
        pass

    def locator(self, selector):
        return _Ctl(self, selector)

    def attribute(self, selector, name):
        return None

    def text(self, selector):
        return ""

    def _open(self, url):
        popup = _Popup(self, url)
        self.popups.append(popup)
        self.context.pages.append(popup)
        return popup

    def wait_for_timeout(self, milliseconds):
        self.context.clock["t"] += milliseconds / 1000
        for popup in self.popups:
            if popup.closed or popup.url == _INSTAGRAM:
                continue
            popup.polls += 1
            if popup.polls == 1:
                popup.url = _SC_CONNECT
            elif popup.polls == 2 and (self.signed_in or self.context.attended):
                self.connected(popup)

    def connected(self, popup):
        raise NotImplementedError


class _GateRushPage(_SitePage):
    """gate-liquid.js: one step at a time in #stepStage, #progress counts them, #download turns .ready."""

    def __init__(self, context, steps=("email", "soundcloud", "instagram"), *, skippable=(), collect_name=False,
                 comment=False, accounts=1, **kwargs):
        super().__init__(context, **kwargs)
        self.steps, self.skippable, self.collect_name, self.comment = list(steps), set(skippable), collect_name, comment
        self.index, self.follow_clicks = 0, 2 * accounts

    @property
    def step(self):
        return self.steps[self.index] if self.index < len(self.steps) else None

    def count(self, selector):
        step = self.step
        return int({
            gate_browser.GATERUSH_PROGRESS: True,
            gate_browser.GATERUSH_DOWNLOAD: step is None,
            gate_browser.GATERUSH_SKIP: step in self.skippable,
            gate_browser.GATERUSH_EMAIL: step == "email",
            gate_browser.GATERUSH_NAME: step == "email" and self.collect_name,
            gate_browser.GATERUSH_EMAIL_SUBMIT: step == "email",
            gate_browser.GATERUSH_CONNECT: step == "soundcloud",
            gate_browser.GATERUSH_COMMENT: step == "soundcloud" and self.comment,
            gate_browser.GATERUSH_FOLLOW: step == "instagram" and self.follow_clicks > 0,
        }.get(selector, False))

    def attribute(self, selector, name):
        assert (selector, name) == (gate_browser.GATERUSH_PROGRESS, "aria-valuenow")
        return str(self.index)

    def click(self, selector):
        if selector == gate_browser.GATERUSH_SKIP:
            self.index += 1
        elif selector == gate_browser.GATERUSH_EMAIL_SUBMIT:
            if self.collect_name and not self.filled.get(gate_browser.GATERUSH_NAME):
                return  # flash(name): the step stays
            self.posted.append(("save-email", self.filled.get(gate_browser.GATERUSH_NAME),
                                self.filled[gate_browser.GATERUSH_EMAIL]))
            self.index += 1
        elif selector == gate_browser.GATERUSH_CONNECT:
            self._open("https://gaterush.me/auth/soundcloud?slug=9w9HQB")
        elif selector == gate_browser.GATERUSH_FOLLOW:
            self.follow_clicks -= 1
            if self.follow_clicks % 2:
                self._open(_INSTAGRAM)  # the profile; the same button confirms once armed
            elif not self.follow_clicks:
                self.posted.append(("gate-step", "instagram"))
                self.index += 1
        elif selector == gate_browser.GATERUSH_DOWNLOAD:
            self.handlers["download"](_download("Hear That Sound.wav", b"RIFF-gr"))

    def connected(self, popup):
        popup.url = "https://gaterush.me/auth/soundcloud/callback"
        popup.closed = True  # the callback tells the gate and closes itself
        self.posted.append(("soundcloud", self.filled.get(gate_browser.GATERUSH_COMMENT)))
        self.index += 1


def _batch(monkeypatch, tmp_path, factory, url, *, profile=_PROFILE, attend=None, **browser):
    launches = _gate_browser(monkeypatch, factory, offscreen=True, **browser)
    asked = []
    result = gate_browser.download_hypeddit_batch_in_browser(
        [(_track(), url)], tmp_path, None, config=profile,
        attend=attend or (lambda reasons: asked.append(reasons) or False),
    )
    return launches, asked, result


def test_a_gaterush_step_the_gate_lets_you_skip_is_skipped_without_sending_anything(tmp_path, monkeypatch):
    launches, _asked, result = _batch(
        monkeypatch, tmp_path, lambda ctx: _GateRushPage(ctx, skippable={"email", "soundcloud"}), _GR_GATE,
    )

    [page] = launches[0][1].made
    assert page.posted == [("gate-step", "instagram")] and gate_browser.GATERUSH_EMAIL not in page.filled
    assert [key for key, _path in result.completed] == ["7"]


@pytest.mark.parametrize("factory, reason", [
    (lambda ctx: _GateRushPage(ctx, signed_in=False), "soundcloud.com wants you to sign in or to allow GateRush"),
    (lambda ctx: _GateRushPage(ctx, collect_name=True), "the gate wants a name and the profile has none"),
])
def test_a_gaterush_step_nobody_can_finish_alone_is_asked_about_not_shown(tmp_path, monkeypatch, factory, reason):
    profile = _Profile("dj@example.com", name="Music Listener")  # the placeholder name
    launches, asked, result = _batch(monkeypatch, tmp_path, factory, _GR_GATE, profile=profile)

    assert asked == [{"7": reason}] and [hidden for hidden, _ctx in launches] == [True]
    [(key, error)] = result.failures
    assert key == "7" and isinstance(error, gate_models.GateManualActionRequired)


def test_a_gaterush_sign_in_finishes_in_the_same_window_shown_when_the_person_says_so(tmp_path, monkeypatch):
    launches, _asked, result = _batch(
        monkeypatch, tmp_path, lambda ctx: _GateRushPage(ctx, signed_in=False), _GR_GATE, attend=lambda reasons: True,
    )

    assert [hidden for hidden, _ctx in launches] == [True, False] and launches[0][1] is launches[1][1]
    assert [key for key, _path in result.completed] == ["7"]


def test_gaterush_steps_are_not_clicked_once_consent_is_withdrawn(tmp_path, monkeypatch):
    profile = _Profile("dj@example.com")
    profile.gate_social_actions = False
    launches, _asked, result = _batch(monkeypatch, tmp_path, _GateRushPage, _GR_GATE, profile=profile)

    [page] = launches[0][1].made
    assert page.clicked == [] and page.posted == []
    [(_key, error)] = result.failures
    assert isinstance(error, gate_models.GateSocialActionsDisabled)


class _DroploudPage(_SitePage):
    """The v2 gate card (#dltg-card-t): the email form (or a reveal button), SoundCloud's Connect, a link
    step's Open buttons and "I've done it", then "Download unlocked". The card is there before the page's
    scripts (``started``), and a finished link step fades out with its buttons already gone."""

    def __init__(self, context, steps=("email", "soundcloud", "instagram"), *, manual_repost=False, **kwargs):
        super().__init__(context, **kwargs)
        self.steps, self.manual_repost = list(steps), manual_repost
        self.revealed, self.consent, self.index, self.honor = "email" in steps, False, 0, "todo"
        self.started = False

    def wait_for_timeout(self, milliseconds):
        super().wait_for_timeout(milliseconds)
        self.started = True
        if self.honor == "fading":
            self.honor, self.index = "todo", self.index + 1

    @property
    def step(self):
        if not self.revealed:
            return "reveal"
        return self.steps[self.index] if self.index < len(self.steps) else "done"

    def text(self, selector):
        assert selector == gate_browser.DROPLOUD_TITLE
        return {"reveal": "Free Download", "email": "Free Download", "soundcloud": "Connect SoundCloud",
                "repost": "Repost the track", "creator": "Not on creator accounts", "instagram": "Follow on Instagram",
                "done": "Download unlocked"}[self.step]

    def count(self, selector):
        step = self.step
        return int({
            gate_browser.DROPLOUD_READY: self.started,
            gate_browser.DROPLOUD_TITLE: True,
            gate_browser.DROPLOUD_EMAIL: step == "email",
            gate_browser.DROPLOUD_CONSENT: step == "email" and not self.consent,
            gate_browser.DROPLOUD_EMAIL_SUBMIT: step == "email",
            gate_browser.DROPLOUD_CONNECT: step == "soundcloud",
            # the name link of a row not yet opened ("Didn't open" rows included); an Open button: todo only
            gate_browser.DROPLOUD_HONOR_OPEN: step == "instagram" and self.honor in (
                ("todo", "blocked") if ".ds-honor-n " in gate_browser.DROPLOUD_HONOR_OPEN else ("todo",)),
            gate_browser.DROPLOUD_HONOR_BLOCKED: step == "instagram" and self.honor == "blocked",
            gate_browser.DROPLOUD_HONOR_DONE: step == "instagram" and self.honor != "fading",
            gate_browser.DROPLOUD_REVEAL: step == "reveal",
            gate_browser.DROPLOUD_DOWNLOAD: step in ("reveal", "done"),
        }.get(selector, False))

    def click(self, selector):
        step = self.step
        assert self.started, "a click before the page's scripts run is lost"
        if selector == gate_browser.DROPLOUD_CONSENT:
            self.consent = True
        elif selector == gate_browser.DROPLOUD_EMAIL_SUBMIT:
            if self.consent:  # "Tick the box to continue" otherwise
                self.posted.append(("email", self.filled[gate_browser.DROPLOUD_EMAIL]))
                self.index += 1
        elif selector == gate_browser.DROPLOUD_CONNECT:
            self._open(f"https://api.droploud.com/api/soundcloud/connect?track_id={_DL_ID}&session_id=s")
        elif selector == gate_browser.DROPLOUD_HONOR_OPEN and ".ds-honor-n " in selector:
            self.honor = "open"  # the page records it; the extension does not follow a target=_blank link
        elif selector == gate_browser.DROPLOUD_HONOR_OPEN:
            # the Open button's window.open: refused by the browser for a click without a user gesture
            self.honor = "blocked"
        elif selector == gate_browser.DROPLOUD_HONOR_DONE:
            assert self.honor == "open", "I've done it stays aria-disabled until the link was opened"
            self.posted.append(("instagram",))
            self.honor = "fading"
        elif selector == gate_browser.DROPLOUD_REVEAL and step == "reveal":
            self.revealed = True
        elif selector == gate_browser.DROPLOUD_DOWNLOAD and step == "done":
            self.handlers["download"](_download("Waterfall.wav", b"RIFF-dl"))

    def connected(self, popup):
        popup.url = "https://api.droploud.com/"  # its callback, reduced to its host by the extension
        self.posted.append(("soundcloud",))
        if self.manual_repost:
            self.steps[self.index] = "repost"
        else:
            self.index += 1


@pytest.mark.parametrize("gate, factory, posted, body", [
    (_GR_GATE, lambda ctx: _GateRushPage(ctx, collect_name=True, comment=True),
     [("save-email", "DJ Seven", "dj@example.com"), ("soundcloud", "Massive tune!"), ("gate-step", "instagram")],
     b"RIFF-gr"),
    (_DL_GATE, _DroploudPage, [("email", "dj@example.com"), ("soundcloud",), ("instagram",)], b"RIFF-dl"),
], ids=["gaterush", "droploud"])
def test_a_gate_finishes_in_a_hidden_window_not_an_offscreen_frame(tmp_path, monkeypatch, gate, factory, posted, body):
    launches, asked, result = _batch(monkeypatch, tmp_path, factory, gate)

    assert asked == [] and [(hidden, ctx.asked_offscreen, ctx.shows) for hidden, ctx in launches] == [(True, False, 0)]
    [page] = launches[0][1].made
    assert page.posted == posted
    # Droploud's Open button is refused without a user gesture; its name link records the visit.
    assert gate_browser.DROPLOUD_HONOR_BLOCKED not in page.clicked
    assert page.popups and all(popup.closed for popup in page.popups), "every provider page was closed"
    [(key, path)] = result.completed
    assert key == "7" and path.read_bytes() == body and result.failures == ()


def test_a_droploud_gate_without_an_email_step_is_opened_by_its_own_button(tmp_path, monkeypatch):
    launches, _asked, result = _batch(monkeypatch, tmp_path, lambda ctx: _DroploudPage(ctx, steps=("soundcloud",)), _DL_GATE)

    [page] = launches[0][1].made
    assert page.clicked[0] == gate_browser.DROPLOUD_REVEAL and page.posted == [("soundcloud",)]
    assert [key for key, _path in result.completed] == ["7"]


def test_a_droploud_repost_by_hand_is_left_to_a_person(tmp_path, monkeypatch):
    launches, asked, result = _batch(
        monkeypatch, tmp_path, lambda ctx: _DroploudPage(ctx, steps=("soundcloud",), manual_repost=True), _DL_GATE,
    )

    assert asked == [{"7": "Droploud wants the track reposted on SoundCloud by hand"}]
    [(key, error)] = result.failures
    assert key == "7" and isinstance(error, gate_models.GateManualActionRequired)


def test_droploud_names_a_creator_account_as_the_reason(tmp_path, monkeypatch):
    _launches, asked, _result = _batch(monkeypatch, tmp_path, lambda ctx: _DroploudPage(ctx, steps=("creator",)), _DL_GATE)

    assert asked == [{"7": "Droploud gives no downloads to creator accounts"}]


def test_hypeddit_stays_offscreen_while_a_gaterush_gate_of_the_same_batch_gets_the_hidden_window(tmp_path, monkeypatch):
    launches = _gate_browser(
        monkeypatch, lambda ctx: _GatePage(ctx) if ctx.offscreen else _GateRushPage(ctx), offscreen=True,
    )
    first, second = _tracks(1, 2)

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(first, "https://hypeddit.com/track/seven"), (second, _GR_GATE)], tmp_path, None, config=_PROFILE,
    )

    assert [(hidden, ctx.offscreen) for hidden, ctx in launches] == [(True, True), (True, False)]
    assert sorted(key for key, _path in result.completed) == ["1", "2"] and result.failures == ()


def test_a_plain_http_gaterush_link_is_opened_over_https(tmp_path, monkeypatch):
    launches, _asked, result = _batch(monkeypatch, tmp_path, _GateRushPage, "http://gaterush.me/9w9HQB")

    [page] = launches[0][1].made
    assert page.url == _GR_GATE and [key for key, _path in result.completed] == ["7"]


def test_an_extension_too_old_for_droploud_and_gaterush_fails_those_rows_with_its_update_not_a_page_error(
    tmp_path, monkeypatch,
):
    """Extension 1.4.5 refuses droploud.com and gaterush.me ("host is not allowlisted"); a desktop at 1.8.0
    failed every such row in under a second as "the browser could not open the gate page"."""
    from test_gates import _GATE

    from dj_digger.webext.page import PageError

    class OldExtensionPage(_GatePage):
        def goto(self, url, **kwargs):
            if "hypeddit.com" not in url:  # 1.4.5's allowlist: neither Droploud nor GateRush
                raise PageError("refused", "host is not allowlisted")
            return super().goto(url, **kwargs)

    launches = _gate_browser(monkeypatch, OldExtensionPage, offscreen=True, extension="1.4.5")
    one, two, three = _tracks(1, 2, 3)

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(one, _DL_GATE), (two, _GR_GATE), (three, _GATE)], tmp_path, None, config=_PROFILE,
    )

    failures = dict(result.failures)
    assert sorted(failures) == ["1", "2"] and all(type(e) is gate_models.GateBrowserOutdated for e in failures.values())
    assert str(failures["1"]) == ("Update the dj-digger browser extension to 1.5.0 or newer: "
                                  "version 1.4.5 cannot open Droploud gates")
    assert str(failures["2"]).endswith("cannot open GateRush gates")
    assert [ctx.asked_offscreen for _hidden, ctx in launches] == [True], "no window for the refused rows"
    assert [key for key, _path in result.completed] == ["3"], "the Hypeddit row still runs"


# ------------------------------------------------------------------ SoundCloud's consent page (tab.approveSoundCloud)

# secure.soundcloud.com/authorize?client_id=...: the extension reports a page off its allowlist by its host only
_SC_CONSENT = "https://secure.soundcloud.com/"
_NOT_ALLOWED = "secure.soundcloud.com wants you to sign in or to allow GateRush"
_TURN_ON = (f"{_NOT_ALLOWED}; turn on SoundCloud approval in the dj-digger browser extension's panel or options "
            "to let it allow GateRush for you")


def _approve(page, target, gate_host):
    """The extension's tab.approveSoundCloud: refused with ``page.reply``, else Allow is pressed."""

    from dj_digger.webext.page import PageError, PageTimeout

    page.approvals.append(gate_host)
    if page.reply:
        raise (PageTimeout if page.reply == "timeout" else PageError)(page.reply, "the extension did not press Allow")
    target.allowed = True


class _ConsentGateRushPage(_GateRushPage):
    """GateRush whose Connect popup goes through /auth/soundcloud to SoundCloud's consent page and stays there
    until Allow is pressed; ``callback`` False: allowed, but GateRush never hears back. ``withdraw``: the
    profile whose social actions are turned off right after the Connect."""

    def __init__(self, context, *, reply=None, callback=True, withdraw=None, **kwargs):
        super().__init__(context, steps=("soundcloud",), **kwargs)
        self.reply, self.callback, self.withdraw, self.approvals = reply, callback, withdraw, []

    def click(self, selector):
        super().click(selector)
        if selector == gate_browser.GATERUSH_CONNECT:
            popup = self.popups[-1]
            popup.approve_soundcloud = lambda gate_host: _approve(self, popup, gate_host)
            if self.withdraw is not None:
                self.withdraw.gate_social_actions = False

    def wait_for_timeout(self, milliseconds):
        self.context.clock["t"] += milliseconds / 1000
        for popup in self.popups:
            if popup.closed:
                continue
            if popup.url != _SC_CONSENT:
                popup.url = _SC_CONSENT
            elif getattr(popup, "allowed", False) and self.callback:
                self.connected(popup)


def test_soundcloud_consent_is_allowed_by_the_extension_within_the_unattended_wait(tmp_path, monkeypatch):
    """The owner's GateRush rows waited 20 s on SoundCloud's consent page and were deferred, every run."""
    launches, asked, result = _batch(
        monkeypatch, tmp_path, _ConsentGateRushPage, _GR_GATE, extension="1.5.1", consent=True)

    [page] = launches[0][1].made
    assert page.approvals == ["gaterush.me"] and page.posted == [("soundcloud", None)]
    assert asked == [] and [hidden for hidden, _ctx in launches] == [True]
    assert [key for key, _path in result.completed] == ["7"] and result.failures == ()


@pytest.mark.parametrize("extension, consent, reply, approvals, reason", [
    pytest.param("1.5.0", True, None, [], _NOT_ALLOWED, id="extension-1.5.0"),
    pytest.param("1.5.1", False, None, [], _TURN_ON, id="approval-off"),
    pytest.param("1.5.1", True, "no_permission", ["gaterush.me"], _TURN_ON, id="approval-taken-back"),
    pytest.param("1.5.1", True, "refused", ["gaterush.me", "gaterush.me"], _NOT_ALLOWED, id="refused"),
])
def test_soundcloud_consent_the_extension_does_not_allow_is_left_to_a_person(
    tmp_path, monkeypatch, extension, consent, reply, approvals, reason,
):
    launches, asked, result = _batch(
        monkeypatch, tmp_path, lambda ctx: _ConsentGateRushPage(ctx, reply=reply), _GR_GATE,
        extension=extension, consent=consent)

    [page] = launches[0][1].made
    assert page.approvals == approvals and page.posted == []
    assert asked == [{"7": reason}]
    [(key, error)] = result.failures
    assert key == "7" and type(error) is gate_models.GateManualActionRequired


def test_a_soundcloud_consent_page_slow_to_load_is_asked_once_more(tmp_path, monkeypatch):
    class Slow(_ConsentGateRushPage):
        reply = property(lambda self: "refused" if len(self.approvals) == 1 else None, lambda self, value: None)

    launches, asked, result = _batch(monkeypatch, tmp_path, Slow, _GR_GATE, extension="1.5.1", consent=True)

    [page] = launches[0][1].made
    assert page.approvals == ["gaterush.me", "gaterush.me"] and page.posted == [("soundcloud", None)]
    assert asked == [] and [key for key, _path in result.completed] == ["7"]


@pytest.mark.parametrize("reply", [None, "timeout", "unconfirmed", "tab_closed"])
def test_soundcloud_consent_allowed_without_the_gate_hearing_back_is_not_tried_again(tmp_path, monkeypatch, reply):
    """A second go would open a new consent, approve it again and repeat GateRush's steps. An answer that is
    not a refusal before the press (a timeout, a lost reply) may follow the press, so it counts as one."""
    launches, asked, result = _batch(
        monkeypatch, tmp_path, lambda ctx: _ConsentGateRushPage(ctx, reply=reply, callback=False), _GR_GATE,
        extension="1.5.1", consent=True)

    [page] = launches[0][1].made
    assert page.approvals == ["gaterush.me"] and asked == []
    [(key, error)] = result.failures
    assert key == "7" and isinstance(error, gate_models.GateEffectUnknown)
    assert "GateRush did not confirm SoundCloud after its consent was approved or may have been" in str(error)


@pytest.mark.parametrize("withdrawn", ["before", "after-connect"])
def test_soundcloud_consent_is_never_allowed_without_social_actions(tmp_path, monkeypatch, withdrawn):
    profile = _Profile("dj@example.com")
    profile.gate_social_actions = withdrawn != "before"
    launches, _asked, result = _batch(
        monkeypatch, tmp_path,
        lambda ctx: _ConsentGateRushPage(ctx, withdraw=profile if withdrawn != "before" else None), _GR_GATE,
        profile=profile, extension="1.5.1", consent=True)

    [page] = launches[0][1].made
    assert page.approvals == []
    assert page.clicked == ([] if withdrawn == "before" else [gate_browser.GATERUSH_CONNECT])
    [(_key, error)] = result.failures
    assert isinstance(error, gate_models.GateSocialActionsDisabled)


class _SameTabDroploudPage(_DroploudPage):
    """Droploud with its popup blocked: Connect takes the gate tab itself through SoundCloud's consent page
    (via api.droploud.com/api/soundcloud/connect), and Allow brings it back to the gate, whose new page shows
    the first card again until Droploud's server says what is done."""

    def __init__(self, context, **kwargs):
        super().__init__(context, steps=("email", "soundcloud"), **kwargs)
        self.reply, self.approvals, self.allowed, self.landing = None, [], False, None
        self.leaving, self.stale = False, 0

    @property
    def step(self):
        return "email" if self.stale else super().step

    def count(self, selector):
        from dj_digger.webext.page import PageError

        if self.leaving:
            raise PageError("tab_closed", "the page is going away")
        return super().count(selector)

    def click(self, selector):
        assert not self.stale, "the first card is shown again, already done"
        if selector != gate_browser.DROPLOUD_CONNECT:
            return super().click(selector)
        from dj_digger.webext.page import PageError

        self.leaving = True
        raise PageError("unconfirmed", "page did not confirm the action")

    def approve_soundcloud(self, gate_host):
        _approve(self, self, gate_host)

    def wait_for_timeout(self, milliseconds):
        super().wait_for_timeout(milliseconds)
        self.stale = max(0, self.stale - 1)
        if self.leaving:
            self.leaving, self.landing, self.url = False, self.url, _SC_CONSENT
        elif self.url == _SC_CONSENT and self.allowed:
            self.url, self.stale = self.landing, 4
            self.posted.append(("soundcloud",))
            self.index += 1


def test_soundcloud_consent_in_the_droploud_tab_itself_is_allowed_too(tmp_path, monkeypatch):
    launches, asked, result = _batch(
        monkeypatch, tmp_path, _SameTabDroploudPage, _DL_GATE, extension="1.5.1", consent=True)

    [page] = launches[0][1].made
    assert page.approvals == ["droploud.com"] and page.popups == []
    assert page.posted == [("email", "dj@example.com"), ("soundcloud",)]
    assert asked == [] and [key for key, _path in result.completed] == ["7"] and result.failures == ()


@pytest.mark.parametrize("status, error", [
    (401, gate_models.GateProtocolChanged), (403, gate_models.GateProtocolChanged),
    (419, gate_models.GateProtocolChanged), (404, gate_models.GateGone), (429, gate_models.GateRejected),
])
@pytest.mark.parametrize("gate", [_DL_GATE, _GR_GATE], ids=["droploud", "gaterush"])
def test_an_unexplained_http_error_is_no_refusal(gate, status, error):
    """The first step was not taken, so nothing is held and the browser may try (§10.2)."""
    session = _session({_DL_GATE: _reply(text=_droploud_page(_DL_EMAIL)), _GR_GATE: _reply(text=_gaterush_page([_GR_IG]))},
                       {"/step": _reply(status=status), "/gate-step/9w9HQB": _reply(status=status)})
    token = gate_models.gate_write_possible.set(False)
    try:
        with pytest.raises(error):
            resolve_gate_download_url(gate, session, config=_DJ)
        assert gate_models.gate_write_possible.get() is False
    finally:
        gate_models.gate_write_possible.reset(token)
