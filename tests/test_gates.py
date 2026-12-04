import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from bs4 import BeautifulSoup

from dj_digger import gate_models
from dj_digger.automation_errors import AutomationError
from dj_digger.config import DEFAULT_NAME
from dj_digger.gates import browser as gate_browser
from dj_digger.gates import hubs as gate_hubs
from dj_digger.gates import providers as gates
from dj_digger.gates.hubs import inspect_link_page
from dj_digger.gates.providers import (
    resolve_gate_download_url,
    resolve_hypeddit_download_url,
    resolve_toneden_download_url,
)
from dj_digger.models import Track
from dj_digger.webext.link import SITE_ACCESS, ExtensionMissing

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_html(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_hypeddit_gate_ignores_foreign_hot_or_not_audio_and_soundcloud_preview():
    inspection = gates.inspect_hypeddit_html(
        "https://hypeddit.com/sinexvsylum/starryeyed",
        fixture_html("hypeddit_gate_hot_or_not.html"),
    )

    assert inspection.kind == "gate"
    assert inspection.manifest is not None


def test_hypeddit_gate_uses_its_manifest_post_not_a_recommendation_file():
    session = session_for_gate(fixture_html("hypeddit_gate_hot_or_not.html"))

    result = resolve_hypeddit_download_url(
        "https://hypeddit.com/sinexvsylum/starryeyed",
        session,
        config=StubConfig("dj@example.com"),
    )

    assert result == "https://hypeddit.com/download/file.wav"
    assert len(_posted_to(session, "/gate/download/ul")) == 1


def test_soundcloud_preview_path_is_never_a_gate_file():
    assert (
        gates._clean_url(
            "https://cf-preview-media.sndcdn.com/preview/example.128.mp3"
        )
        is None
    )


def _toneden_session(status, body=None):
    session = MagicMock(spec=requests.Session)
    response = MagicMock(status_code=status)
    response.json.return_value = body
    session.get.return_value = response
    return session


def test_a_live_toneden_gate_goes_to_the_browser():
    session = _toneden_session(200, {"post": {"unlock": {"unlock_type": "download", "platform": "soundcloud"}}})

    with pytest.raises(gate_models.GateAuthenticationRequired):
        resolve_toneden_download_url("https://www.toneden.io/badcomputer/post/bad-computer-4me", session)

    [call] = session.get.call_args_list
    assert call.args == (gates.TONEDEN_POSTS_API,)
    assert call.kwargs["params"] == {"author_username": "badcomputer", "link_path": "bad-computer-4me"}
    assert call.kwargs["allow_redirects"] is False


def test_a_toneden_post_that_is_gone_fails_without_the_browser():
    session = _toneden_session(404)

    with pytest.raises(gate_models.GateUnavailable, match="no longer exists") as caught:
        resolve_toneden_download_url("https://toneden.io/ilovedjcj/post/wish-goshfather", session)

    assert not isinstance(caught.value, gate_models.BROWSER_REQUIRED_ERRORS)


def test_a_toneden_post_without_a_download_is_not_a_browser_job():
    session = _toneden_session(200, {"post": {"unlock": {"unlock_type": "stream"}}})

    with pytest.raises(gate_models.GateUnavailable, match="no download"):
        resolve_toneden_download_url("https://www.toneden.io/a/post/b", session)


@pytest.mark.parametrize("status, wanted", [(404, True), (410, True), (200, False), (500, False)])
def test_a_gate_page_answering_404_is_gone(status, wanted):
    session = MagicMock(spec=requests.Session)
    session.get.return_value = MagicMock(status_code=status, headers={})

    assert gates.gate_page_gone("https://theartistunion.com/tracks/5832b2", session) is wanted
    assert gates.gate_page_gone("http://127.0.0.1/tracks/1", session) is False  # never fetched


def test_resolve_gate_download_url_routing():
    session = session_for_gate(gate_html(steps="sc"))

    assert resolve_gate_download_url(
        "https://hypeddit.com/test",
        session,
        config=StubConfig("dj@example.com"),
    ) == "https://hypeddit.com/download/file.wav"
    assert resolve_gate_download_url("https://example.com/other", session) is None


class StubConfig:
    """A profile a gate form can be filled in from, without touching real config."""

    def __init__(self, email, gate_social_actions=True):
        self.user_name = "Music Listener"
        self.user_email = email
        self.gate_social_actions = gate_social_actions

    def has_real_email(self):
        return not self.user_email.endswith(".invalid")

    def random_comment(self):
        return "Fire!"


def _gate_session():
    return session_for_gate(gate_html(steps="sc"))


def test_a_placeholder_email_is_warned_about_before_it_reaches_a_gate(caplog):
    """These resolvers post a name and an address to somebody else's server."""

    with caplog.at_level("WARNING"):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/abc1234",
            _gate_session(),
            config=StubConfig("dj-digger@example.invalid"),
        )

    assert any("placeholder address" in record.message for record in caplog.records)


def test_an_address_the_user_set_is_submitted_without_complaint(caplog):
    with caplog.at_level("WARNING"):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/abc1234",
            _gate_session(),
            config=StubConfig("dj@example.com"),
        )

    assert not any("placeholder address" in record.message for record in caplog.records)


def _stepping_gate_session():
    """A gate page used to exercise exact request payloads."""

    session = MagicMock(spec=requests.Session)
    resp = MagicMock()
    resp.status_code = 200
    resp.text = (
        '<html><head><meta name="csrf-token" content="tok123"></head>'
        '<body><input name="fan_gate_id" value="42">'
        '<input name="nwSteps" value="email,sc"></body></html>'
    )
    session.get.return_value = resp
    post_resp = MagicMock()
    post_resp.status_code = 200
    post_resp.text = ""
    post_resp.json.return_value = {
        "status": "T",
        "download_status": True,
        "URL": "https://hypeddit.com/download/file.wav",
    }
    session.post.return_value = post_resp
    return session


def _posted_to(session, endpoint):
    """Every payload this session posted to an endpoint whose URL ends in ``endpoint``."""

    return [
        call.kwargs.get("data", {})
        for call in session.post.call_args_list
        if call.args and call.args[0].endswith(endpoint)
    ]


def gate_html(*, steps, spotify_value=""):
    spotify_input = (
        f'<input name="additional_sp_user_id[]" value="{spotify_value}">'
        if spotify_value
        else ""
    )
    return (
        '<html><head><meta name="csrf-token" content="tok123"></head><body>'
        '<input name="fan_gate_id" value="42">'
        '<input name="current_download_file_listner" value="gate-file">'
        f'<input name="nwSteps" value="{steps}">'
        '<input name="wrndk" value="42x9">'
        '<input name="gvf" value="0">'
        f"{spotify_input}</body></html>"
    )


def session_for_gate(page, download_payload=None):
    session = MagicMock(spec=requests.Session)
    session.get.return_value = MagicMock(status_code=200, text=page)

    def post(url, **kwargs):
        response = MagicMock(status_code=200)
        if url.endswith("/gate/download/ul"):
            response.json.return_value = download_payload or {
                "download_status": True,
                "URL": "https://hypeddit.com/download/file.wav",
            }
        else:
            response.json.return_value = {}
        return response

    session.post.side_effect = post
    return session


def test_placeholder_email_stops_before_hypeddit_receives_any_post():
    session = session_for_gate(gate_html(steps="email,sc"))

    with pytest.raises(RuntimeError, match="real email") as caught:
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/zrw7vu",
            session,
            config=StubConfig("dj-digger@example.invalid"),
        )

    assert type(caught.value).__name__ == "GateProfileRequired"
    session.post.assert_not_called()


def test_hypeddit_captcha_stays_an_actionable_manual_case():
    session = session_for_gate(
        gate_html(steps="email,sc").replace(
            "</body>", '<div class="g-recaptcha"></div></body>'
        )
    )

    with pytest.raises(RuntimeError, match="CAPTCHA.*browser completion"):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/captcha",
            session,
            config=StubConfig("dj@example.com"),
        )

    session.post.assert_not_called()


def test_makeba_marks_desktop_social_steps_complete_without_pathway_posts():
    fixtures = Path(__file__).parent / "fixtures"
    page = (fixtures / "hypeddit_makeba.html").read_text(encoding="utf-8")
    response = json.loads(
        (fixtures / "hypeddit_makeba_download.json").read_text(encoding="utf-8")
    )
    session = session_for_gate(page, response)

    result = resolve_hypeddit_download_url(
        "https://hypeddit.com/corruptedmind/makeba",
        session,
        config=StubConfig("dj@example.com", gate_social_actions=True),
    )

    assert result == "https://hypeddit.com/download/fixture-makeba.wav"
    payload = _posted_to(session, "/gate/download/ul")[0]
    assert payload["skip_gate_steps[]"] == ["ig", "sc"]
    assert payload["additional_ig_user_id[]"] == ["fixture-instagram-user"]
    assert payload["additional_sc_user_id[]"] == ["fixture-soundcloud-user"]
    assert payload["external_id"] == "fixture-external-id"
    assert payload["wrndk"] == "fixture-wrndk"
    assert _posted_to(session, "/setGatePathway") == []
    assert _posted_to(session, "/setGatePathwayOr") == []


def test_spotify_step_is_a_click_through_marker():
    """Hypeddit clears its Spotify step through its own OAuth app and session.

    Nothing done with a user's own Spotify login reaches the gate, so the step
    is reported like the other click-throughs and no provider is called.
    """

    session = session_for_gate(
        gate_html(steps="sc,sp", spotify_value="ART|0oVDzp5DK2caqb6FuL2mhp")
    )

    result = resolve_hypeddit_download_url(
        "https://hypeddit.com/track/xngfus",
        session,
        config=StubConfig("dj@example.com"),
    )

    assert result
    payloads = _posted_to(session, "/gate/download/ul")
    assert len(payloads) == 1
    assert payloads[0]["skip_gate_steps[]"] == ["sc", "sp"]


def test_social_steps_respect_the_social_actions_switch():
    session = session_for_gate(
        gate_html(steps="sc,sp", spotify_value="ART|0oVDzp5DK2caqb6FuL2mhp")
    )

    with pytest.raises(RuntimeError, match="social steps"):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/xngfus",
            session,
            config=StubConfig("dj@example.com", gate_social_actions=False),
        )

    session.post.assert_not_called()


def test_email_is_submitted_only_in_the_single_desktop_download_post():
    session = session_for_gate(gate_html(steps="email"))

    resolve_hypeddit_download_url(
        "https://hypeddit.com/track/email",
        session,
        config=StubConfig("dj@example.com"),
    )

    assert _posted_to(session, "/verifyEmailAddress") == []
    payloads = _posted_to(session, "/gate/download/ul")
    assert len(payloads) == 1
    assert payloads[0]["email"] == "dj@example.com"


def test_a_refused_unlock_is_retried_once_as_skippable():
    """The page's skipper buttons send is_skippable=1; a refusal earns one such retry."""

    session = session_for_gate(gate_html(steps="sc"))
    replies = iter([{"download_status": False}, {"download_status": True, "URL": "https://hypeddit.com/download/file.wav"}])
    real_post = session.post.side_effect

    def post(url, **kwargs):
        response = real_post(url, **kwargs)
        if url.endswith("/gate/download/ul"):
            response.json.return_value = next(replies)
        return response

    session.post.side_effect = post

    result = resolve_hypeddit_download_url(
        "https://hypeddit.com/track/retry", session, config=StubConfig("dj@example.com")
    )

    assert result == "https://hypeddit.com/download/file.wav"
    payloads = _posted_to(session, "/gate/download/ul")
    assert [p["is_skippable"] for p in payloads] == ["0", "1"]
    assert all(p["skip_gate_steps[]"] == ["sc"] for p in payloads)


def test_no_retry_when_nothing_was_skipped():
    session = session_for_gate(gate_html(steps="email"), download_payload={"download_status": False})

    with pytest.raises(RuntimeError, match="did not unlock"):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/email-only", session, config=StubConfig("dj@example.com")
        )

    assert len(_posted_to(session, "/gate/download/ul")) == 1


def test_steps_select_groups_pick_the_cheapest_alternative():
    """dw beats a follow, a follow beats a provider login; email needs a real address."""

    page = gate_html(steps="sc,sp,email").replace(
        "</body>", '<input name="steps_select" value="dw|sc,sp|dz,email"></body>'
    )
    session = session_for_gate(page)

    resolve_hypeddit_download_url(
        "https://hypeddit.com/track/groups", session, config=StubConfig("dj@example.com")
    )

    payload = _posted_to(session, "/gate/download/ul")[0]
    assert payload["skip_gate_steps[]"] == ["sp"], "dw is not social, sp is the cheap half of sp|dz"
    assert payload["steps"] == "sc,sp,email", "the declared list is sent as the page declares it"
    assert payload["email"] == "dj@example.com"


def test_a_group_offering_only_provider_logins_still_needs_the_browser():
    page = gate_html(steps="dz").replace(
        "</body>", '<input name="steps_select" value="dz|ap"></body>'
    )
    session = session_for_gate(page)

    with pytest.raises(gate_models.GateAuthenticationRequired):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/oauth-only", session, config=StubConfig("dj@example.com")
        )


def test_hypeddit_flows_are_bounded_per_host_not_serialized():
    """Two workers on two gates used to queue behind one global lock."""

    import threading

    inside = threading.Barrier(2, timeout=2)

    def make_session():
        session = session_for_gate(gate_html(steps="sc"))
        real_get = session.get

        def get(url, **kwargs):
            inside.wait()  # both flows must be in here at the same time
            return real_get(url, **kwargs)

        session.get = get
        return session

    results = []

    def flow(slug):
        results.append(
            resolve_hypeddit_download_url(
                f"https://hypeddit.com/track/{slug}", make_session(), config=StubConfig("dj@example.com")
            )
        )

    workers = [threading.Thread(target=flow, args=(slug,)) for slug in ("one", "two")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(5)

    assert len(results) == 2 and all(results)


def test_rejected_hypeddit_download_is_actionable():
    session = session_for_gate(
        gate_html(steps="sc"), download_payload={"download_status": False}
    )

    with pytest.raises(RuntimeError, match="did not unlock"):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/rejected",
            session,
            config=StubConfig("dj@example.com"),
        )


def test_download_flow_captcha_reply_is_typed_for_browser_completion():
    session = session_for_gate(
        gate_html(steps="sc"),
        download_payload={"download_status": False, "captcha_required": True},
    )

    with pytest.raises(gate_models.GateCaptchaRequired, match="CAPTCHA"):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/captcha-reply",
            session,
            config=StubConfig("dj@example.com"),
        )

    assert len(_posted_to(session, "/gate/download/ul")) == 1


def test_gate_telemetry_is_best_effort_and_never_blocks_download():
    page = gate_html(steps="sc").replace(
        '<input name="gvf" value="0">',
        '<input name="gvf" value="0"><input name="gvt" value="visit-token">',
    )
    session = session_for_gate(page)

    original = session.post.side_effect

    def post(url, **kwargs):
        if url.endswith("/gate/ge"):
            raise requests.RequestException("telemetry down")
        return original(url, **kwargs)

    session.post.side_effect = post
    assert resolve_hypeddit_download_url(
        "https://hypeddit.com/track/telemetry",
        session,
        config=StubConfig("dj@example.com"),
    ) == "https://hypeddit.com/download/file.wav"
    assert len(_posted_to(session, "/gate/ge")) == 1
    assert len(_posted_to(session, "/gate/download/ul")) == 1


def test_missing_steps_is_a_hub_not_an_invented_email_soundcloud_gate():
    page = '<html><body><a href="https://label.bandcamp.com/track/a">Buy</a></body></html>'
    inspection = gates.inspect_hypeddit_html("https://hypeddit.com/a", page)

    assert inspection.kind == "hub"
    assert inspection.manifest is None


def test_global_captcha_asset_does_not_turn_a_smartlink_into_a_challenge():
    inspection = gates.inspect_hypeddit_html(
        "https://hypeddit.com/duxnbass/epitome",
        fixture_html("hypeddit_smartlink_captcha_asset.html"),
    )

    assert inspection.kind == "hub"
    assert {gates.store_for_url(url) for url, _label in inspection.shops} == {
        "bandcamp",
        "beatport",
    }


def test_duxnbass_fixture_is_a_removable_hub_with_only_purchase_stores():
    inspection = inspect_link_page(
        "https://hypeddit.com/duxnbass/epitome",
        HubSession(
            fixture_html("hypeddit_hub_shops.html"),
            landed="https://hypeddit.com/duxnbass/epitome",
        ),
    )

    assert inspection.recognized is True
    assert inspection.keep_original is False
    assert {gates.store_for_url(url) for url, _label in inspection.shops} == {
        "bandcamp",
        "beatport",
    }


def test_a_recognised_empty_smartlink_is_still_a_hub():
    inspection = gates.inspect_hypeddit_html(
        "https://hypeddit.com/empty",
        fixture_html("hypeddit_hub_empty.html"),
    )

    assert inspection.kind == "hub"
    assert inspection.shops == ()


def test_unknown_hypeddit_page_is_a_protocol_error_not_no_download():
    session = session_for_gate("<html><body>new client-rendered gate</body></html>")

    with pytest.raises(gate_models.GateProtocolChanged, match="no supported download manifest"):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/future/gate", session, config=StubConfig("dj@example.com")
        )

    session.post.assert_not_called()


def test_ky9i8z_smartlink_id_does_not_turn_the_wrapper_into_a_gate():
    page = """
    <html><body>
      <input name="fan_gate_id" value="806138">
      <a href="https://hypeddit.com/track/nmqt0z" data-button_type="DOWNLOAD">Free 320kbps</a>
      <a href="https://www.beatport.com/release/ghetto-bass/2470877">Beatport</a>
      <a href="https://terrenceandphillip.bandcamp.com/">Bandcamp</a>
    </body></html>
    """

    inspection = gates.inspect_hypeddit_html(
        "https://hypeddit.com/link/ky9i8z", page
    )

    assert inspection.kind == "hub"
    assert inspection.manifest is None
    assert inspection.nested_gates == ("https://hypeddit.com/track/nmqt0z",)
    assert [url for url, _label in inspection.shops] == [
        "https://www.beatport.com/release/ghetto-bass/2470877",
        "https://terrenceandphillip.bandcamp.com/",
    ]


def test_gate_hosts_must_match_exactly():
    assert gates.can_resolve("https://www.hypeddit.com/track/ok") is True
    assert gates.can_resolve("https://hypeddit.com.attacker.example/track/no") is False
    assert gates.can_resolve("https://evil.toneden.io/post/no") is False


def test_hypeddit_page_redirect_to_localhost_is_blocked_before_second_get():
    session = MagicMock(spec=requests.Session)
    redirect = MagicMock(
        status_code=302,
        headers={"Location": "http://127.0.0.1:8080/admin"},
    )
    session.get.return_value = redirect

    with pytest.raises(gate_models.GateProtocolChanged, match="unsafe address"):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/x",
            session,
            config=StubConfig("dj@example.com"),
        )

    assert session.get.call_count == 1


def test_only_one_hypeddit_browser_batch_runs_at_a_time(tmp_path):
    assert gate_browser._BATCH_LOCK.acquire(blocking=False)
    try:
        with pytest.raises(gate_models.GateUnavailable, match="already running"):
            gate_browser.download_hypeddit_in_browser(
                Track(title="T", permalink_url="https://soundcloud.com/a/t"),
                "https://hypeddit.com/track/x",
                tmp_path,
                None,
            )
    finally:
        gate_browser._BATCH_LOCK.release()


def test_hypeddit_browser_batch_uses_one_context_and_maps_each_tab_download(
    tmp_path, monkeypatch
):
    contexts = []

    class Download:
        def __init__(self, name, body):
            self.suggested_filename = name
            self.body = body

        def discard(self):
            pass

        def save_as(self, destination):
            Path(destination).write_bytes(self.body)

    class Page:
        def __init__(self, context):
            self.context = context
            self.url = "about:blank"
            self.handlers = {}
            self.opener = None

        def on(self, event, callback):
            self.handlers[event] = callback

        def goto(self, url, **_kwargs):
            self.url = url
            marker = url.rsplit("/", 1)[-1]
            self.handlers["download"](
                Download(f"{marker}.wav", f"RIFF-{marker}".encode())
            )

        def wait_for_timeout(self, _timeout):
            pass

    class Context:
        def __init__(self):
            self.pages = [Page(self)]
            self.handlers = {}

        def on(self, event, callback):
            self.handlers[event] = callback

        def new_page(self):
            page = Page(self)
            self.pages.append(page)
            self.handlers["page"](page)
            return page

        def clear_cookies(self, *, name):
            pass

    @contextmanager
    def browser_context(*_args, **_kwargs):
        context = Context()
        contexts.append(context)
        yield context

    monkeypatch.setattr("dj_digger.webext.page.session", browser_context)
    tracks = [
        Track(
            id=index,
            title=f"Track {index}",
            permalink_url=f"https://soundcloud.com/a/{index}",
        )
        for index in (1, 2)
    ]

    result = gate_browser.download_hypeddit_batch_in_browser(
        [
            (tracks[0], "https://hypeddit.com/track/one"),
            (tracks[1], "https://hypeddit.com/track/two"),
        ],
        tmp_path,
        None,
    )

    assert len(contexts) == 1
    assert len(contexts[0].pages) == 2
    assert result.failures == ()
    assert [key for key, _path in result.completed] == ["1", "2"]
    assert [path.read_bytes() for _key, path in result.completed] == [
        b"RIFF-one",
        b"RIFF-two",
    ]


class _Popup:
    """A window the gate opened: a provider page to look at, or its OAuth login."""

    def __init__(self, opener, url):
        self.opener = opener
        self.url = url
        self.closed = False
        self.polls = 0

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True


class _Control:
    """What one selector matched; what happens on click is the page's business."""

    def __init__(self, page, selector, slide):
        self.page, self.selector, self.slide = page, selector, slide

    @property
    def first(self):
        return self

    def locator(self, selector):
        return _Control(self.page, selector, self.slide)

    def count(self):
        return self.page.count(self.selector, self.slide)

    def is_visible(self):
        return self.page.visible(self.selector)

    def get_attribute(self, name):
        return self.page.attribute(name, self.slide)

    def fill(self, value):
        self.page.fill(self.selector, value)

    def click(self, timeout=None, force=False):
        self.page.click(self.selector, self.slide)


_CLICK_STEPS = {"sc", "ig", "yt"}
_SOCIAL_PAGE = "https://soundcloud.com/artist"
_SPOTIFY_LOGIN = "https://accounts.spotify.com/authorize?client_id=x"
_SPOTIFY_CALLBACK = "https://hypeddit.com/spotify_callback?code=ok"
_GATE = "https://hypeddit.com/track/seven"
_HOT_OR_NOT = "https://hypeddit.com/hot-or-not/tech-house"


class _GatePage:
    """A desktop Hypeddit gate: Download reveals step slides, one current at a time.

    A follow link opens the provider's page; Spotify's Connect opens its
    login, which comes back to Hypeddit's callback by itself only when the
    profile is signed in - or when a person is at the window to sign in.
    """

    def __init__(
        self,
        context,
        *,
        steps=("sc", "sp", "ig", "email", "dw"),
        spotify_signed_in=True,
        callback_closes=True,
        captcha=False,
        person_finishes=False,
        late_popup=False,
        asks_name=False,
        detours=0,
        wants_comment=False,
    ):
        self.context = context
        self.wants_comment = wants_comment
        self.comment = None
        self.url = "about:blank"
        self.detours = detours
        self.visited = []
        self.handlers = {}
        self.opener = None
        self.steps = list(steps)
        self.index = 0
        self.clicked = []
        self.history = []  # the click logs of earlier loads of this tab
        self.closed = False
        self.email = None
        self.name = None
        self.asks_name = asks_name
        self.polls = 0
        self.popups = []
        self.pending = self._fresh_pending()
        self.spotify_signed_in = spotify_signed_in
        self.callback_closes = callback_closes
        self.captcha = captcha
        self.captcha_shown = False
        self.person_finishes = person_finishes
        self.late_popup = late_popup
        self.opening = None

    def _fresh_pending(self):
        return {n: 1 for n, kind in enumerate(self.steps) if kind in _CLICK_STEPS}

    def announce_download(self):
        self.announced = getattr(self, "announced", 0) + 1

    def on(self, event, callback):
        self.handlers[event] = callback

    def close(self):
        self.closed = True
        if self in self.context.pages:
            self.context.pages.remove(self)

    def goto(self, url, **_kwargs):
        if self.clicked:  # a reload starts the gate over
            self.history.append(self.clicked)
            self.clicked, self.index, self.captcha_shown = [], 0, False
            self.pending = self._fresh_pending()
        self.visited.append(url)
        if self.detours:
            self.detours -= 1
            url = _HOT_OR_NOT
        self.url = url

    @property
    def on_gate(self):
        return self.url != _HOT_OR_NOT

    def is_closed(self):
        return self.closed

    @property
    def kind(self):
        return self.steps[self.index] if self.index < len(self.steps) else None

    def locator(self, selector):
        slide = self.index if selector == gate_browser.GATE_CURRENT_SLIDE else None
        return _Control(self, selector, slide)

    def count(self, selector, slide):
        if selector == gate_browser.GATE_CURRENT_SLIDE:
            return 1 if self.kind and self.on_gate else 0
        if selector == gate_browser.GATE_PENDING_ACTION:
            return self.pending.get(slide, 0)
        if selector == gate_browser.GATE_NAME_INPUT:
            return int(self.asks_name)
        if selector == gate_browser.GATE_COMMENT_INPUT:
            return int(self.wants_comment and self.kind in _CLICK_STEPS)
        return 1

    def visible(self, selector):
        if selector == gate_browser.GATE_START_BUTTON:
            return self.on_gate and not self.clicked
        if selector == gate_browser.GATE_CAPTCHA:
            return self.captcha_shown
        if selector == gate_browser.HYPEDDIT_DOWNLOAD_BUTTON:
            return self.kind == "dw"
        return True

    def attribute(self, name, slide):
        if name == "class":
            return f"{self.steps[slide]} fangate-slider-content"
        return str(slide)

    def fill(self, selector, value):
        if selector == gate_browser.GATE_EMAIL_INPUT:
            self.email = value
        elif selector == gate_browser.GATE_NAME_INPUT:
            self.name = value
        elif selector == gate_browser.GATE_COMMENT_INPUT:
            self.comment = value

    def click(self, selector, slide):
        self.clicked.append((self.kind, selector))
        if selector == gate_browser.GATE_PENDING_ACTION:
            self.pending[slide] -= 1
            self._open(_SOCIAL_PAGE)
        elif selector == gate_browser.GATE_NEXT_BUTTON:
            if not self.pending.get(slide):
                self.index += 1
        elif selector == gate_browser.GATE_CONNECT_BUTTON:
            if self.late_popup:
                self.opening = _SPOTIFY_LOGIN  # reaches the client on the next poll
            else:
                self._open(_SPOTIFY_LOGIN)
        elif selector == gate_browser.GATE_EMAIL_SUBMIT:
            if self.captcha:
                self.captcha_shown = True
            elif self.asks_name and not self.name:
                pass  # "Please enter your name." - the slide stays.
            else:
                self.index += 1
        elif selector == gate_browser.HYPEDDIT_DOWNLOAD_BUTTON:
            if gate_browser.GATE_DOWNLOAD_COOKIE in self.context.cookies:
                return  # Hypeddit answers download_status false; nothing arrives
            self.context.cookies.add(gate_browser.GATE_DOWNLOAD_COOKIE)
            self.handlers["download"](_download("gate.wav", b"RIFF-gate"))

    def _open(self, url):
        popup = _Popup(self, url)
        self.popups.append(popup)
        self.context.pages.append(popup)

    def wait_for_timeout(self, milliseconds):
        self.polls += 1
        self.context.clock["t"] += milliseconds / 1000
        if self.opening:
            self._open(self.opening)
            self.opening = None
        for popup in self.popups:
            if popup.closed or popup.url != _SPOTIFY_LOGIN and popup.url != _SPOTIFY_CALLBACK:
                continue
            popup.polls += 1
            if not (self.spotify_signed_in or self.context.attended):
                continue  # Spotify keeps asking for a login nobody types.
            if popup.polls == 2:
                # The callback loads, tells the gate to move on, and closes.
                popup.url = _SPOTIFY_CALLBACK
                self.index += 1
            elif popup.polls >= 3 and self.callback_closes:
                popup.closed = True
        if self.person_finishes and self.context.attended and self.polls >= 3:
            self.handlers["download"](_download("hand.wav", b"RIFF-hand"))


class _GateContext:
    def __init__(self, page_factory, clock, *, attended, launches=None, offscreen=False):
        self.offscreen = offscreen  # a session without any browser window: it cannot be shown
        self.factory = page_factory
        self.clock = clock
        self.attended = attended
        self.launches = launches
        self.shows = 0
        self.closed_at_show = []
        self.made = []  # every tab ever opened, closed ones too
        self.pages = [page_factory(self)]
        self.made += self.pages
        self.handlers = {}
        self.cookies = set()

    def on(self, event, callback):
        self.handlers[event] = callback

    def new_page(self):
        page = self.factory(self)
        self.pages.append(page)
        self.made.append(page)
        self.handlers["page"](page)
        return page

    def show(self):
        assert not self.offscreen, "an offscreen session cannot be shown"
        self.shows += 1
        self.closed_at_show = [page for page in self.made if getattr(page, "closed", False)]
        self.attended = True
        if self.launches is not None:
            self.launches.append((False, self))

    @property
    def visible(self):
        return self.attended

    def clear_cookies(self, *, name):
        self.cookies.discard(name)


def _gate_browser(monkeypatch, page_factory, *, offscreen=False, extension="1.5.0", consent=False):
    """The window's states, as (hidden, context): one entry when it opened and one
    more when it was shown - the same context - on a clock the fakes advance.
    With ``offscreen`` a hidden session that asks for it is granted one (Chromium);
    its tabs are closed when it ends, as the adapter does. ``extension`` is the
    connected extension's version, ``consent`` its SoundCloud approval."""

    grant = offscreen
    clock = {"t": 0.0}
    monkeypatch.setattr(gate_browser, "_now", lambda: clock["t"])
    launches = []

    @contextmanager
    def session(visible=False, listener=None, *, offscreen=False):
        granted = offscreen and grant and not visible
        context = _GateContext(page_factory, clock, attended=visible, launches=launches, offscreen=granted)
        context.asked_offscreen = offscreen
        launches.append((not visible, context))
        try:
            yield context
        finally:
            if granted:
                for page in context.made:
                    page.closed = True
                context.pages.clear()

    monkeypatch.setattr("dj_digger.webext.page.session", session)
    monkeypatch.setattr("dj_digger.webext.page.extension_version", lambda listener=None: extension)
    monkeypatch.setattr("dj_digger.webext.page.soundcloud_consent", lambda listener=None: consent)
    return launches


def _download(name, body):
    class Download:
        suggested_filename = name

        def discard(self):
            pass

        def save_as(self, destination):
            Path(destination).write_bytes(body)

    return Download()


class _Profile:
    def __init__(self, email, *, real=True, name="DJ Seven"):
        self.user_email = email
        self.user_name = name
        self.real = real

    custom_comments = ("Massive tune!",)

    def has_real_email(self):
        return self.real

    def random_comment(self):
        return self.custom_comments[0]


_DJ = _Profile("dj@example.com")
_PLACEHOLDER = _Profile("digger@example.invalid", real=False)
_NAMELESS = _Profile("dj@example.com", name=DEFAULT_NAME)
_WALKED = [
    gate_browser.GATE_START_BUTTON,
    gate_browser.GATE_PENDING_ACTION,
    gate_browser.GATE_NEXT_BUTTON,
    gate_browser.GATE_CONNECT_BUTTON,
    gate_browser.GATE_PENDING_ACTION,
    gate_browser.GATE_NEXT_BUTTON,
    gate_browser.GATE_EMAIL_SUBMIT,
    gate_browser.HYPEDDIT_DOWNLOAD_BUTTON,
]


def _track():
    return Track(id=7, title="Seven", permalink_url="https://soundcloud.com/a/7")


def test_a_hidden_browser_walks_the_gate_and_downloads_without_a_window(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx))
    messages = []

    path = gate_browser.download_hypeddit_in_browser(
        _track(), "https://hypeddit.com/track/seven", tmp_path, None,
        status=messages.append, config=_DJ,
    )

    assert [headless for headless, _context in launches] == [True]
    page = launches[0][1].pages[0]
    assert [selector for _kind, selector in page.clicked] == _WALKED
    assert page.email == "dj@example.com"
    assert [popup.url for popup in page.popups] == [_SOCIAL_PAGE, _SPOTIFY_CALLBACK, _SOCIAL_PAGE]
    assert all(popup.closed for popup in page.popups), "provider pages are closed unread"
    assert messages == []
    assert path.read_bytes() == b"RIFF-gate"


def test_a_gate_detoured_to_the_hot_or_not_poll_is_opened_again_hidden(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx, detours=1))

    path = gate_browser.download_hypeddit_in_browser(_track(), _GATE, tmp_path, None, config=_DJ)

    assert [headless for headless, _context in launches] == [True], "no window for a detour"
    page = launches[0][1].pages[0]
    assert page.visited == [_GATE, _GATE]
    assert [selector for _kind, selector in page.clicked] == _WALKED
    assert path.read_bytes() == b"RIFF-gate"


def test_a_second_gate_downloads_although_the_first_left_its_cookie(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx, steps=("email", "dw")))
    tracks = [Track(id=n, title=f"Track {n}", permalink_url=f"https://soundcloud.com/a/{n}") for n in (1, 2)]

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(tracks[0], _GATE), (tracks[1], "https://hypeddit.com/track/eight")],
        tmp_path, None, config=_DJ,
    )

    assert [headless for headless, _context in launches] == [True]
    assert result.failures == ()
    assert [key for key, _path in result.completed] == ["1", "2"]


def test_a_provider_that_wants_a_login_moves_the_gate_to_a_window(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx, spotify_signed_in=False))
    messages = []

    path = gate_browser.download_hypeddit_in_browser(
        _track(), "https://hypeddit.com/track/seven", tmp_path, None,
        status=messages.append, config=_DJ,
    )

    assert [headless for headless, _context in launches] == [True, False]
    assert launches[0][1] is launches[1][1] and launches[0][1].shows == 1
    page = launches[0][1].pages[0]
    assert page.history[0][-1][1] == gate_browser.GATE_CONNECT_BUTTON
    assert page.visited == ["https://hypeddit.com/track/seven"] * 2, "reloaded in place"
    assert messages[0] == (
        "Opening the browser window for 1 gate: accounts.spotify.com wants you to sign in or to allow Hypeddit"
    )
    assert "Complete accounts.spotify.com in the browser window" in messages[1]
    assert [selector for _kind, selector in page.clicked] == _WALKED, (
        "the steps before and after the login are still walked for the person"
    )
    assert path.read_bytes() == b"RIFF-gate"


def test_every_gate_reaches_login_before_waiting_for_the_person(tmp_path, monkeypatch):
    class Page(_GatePage):
        def __init__(self, context):
            super().__init__(context, spotify_signed_in=False)
            self.connected_at = None

        def goto(self, url, **kwargs):
            self.connected_at = None  # a reload starts the gate over
            super().goto(url, **kwargs)

        def click(self, selector, slide):
            if selector == gate_browser.GATE_CONNECT_BUTTON:
                assert self.connected_at is None, 'Connect must not be repeated on resume'
                self.connected_at = self.context.clock['t']
            super().click(selector, slide)

        def wait_for_timeout(self, milliseconds):
            context = self.context
            pages = [page for page in context.pages if isinstance(page, Page)]
            ready = all(page.connected_at is not None for page in pages)
            if context.attended and ready and not getattr(context, 'logins_ready', False):
                context.logins_ready = True
                for page in pages:
                    for popup in page.popups:
                        popup.polls = 0
            attended = context.attended
            # The person signs in only after all gates have reached Connect.
            context.attended = attended and ready
            try:
                super().wait_for_timeout(milliseconds)
            finally:
                context.attended = attended

    launches = _gate_browser(monkeypatch, Page)
    items = [(Track(id=i, title=f'Track {i}', permalink_url=f'https://soundcloud.com/a/{i}'),
              f'https://hypeddit.com/track/{i}') for i in (1, 2, 3)]
    result = gate_browser.download_hypeddit_batch_in_browser(
        items, tmp_path, None, config=_DJ, time_limit=2,
    )
    assert [hidden for hidden, _context in launches] == [True, False]
    for _hidden, context in launches:
        pages = [page for page in context.pages if isinstance(page, Page)]
        times = [page.connected_at for page in pages]
        assert None not in times
        assert max(times) - min(times) < 2
    assert result.failures == ()
    assert {key for key, _path in result.completed} == {'1', '2', '3'}
    assert not result.cancelled


def test_cancel_during_provider_wait_does_not_start_other_gates(tmp_path, monkeypatch):
    from threading import Event

    cancel = Event()

    class Page(_GatePage):
        def __init__(self, context):
            super().__init__(context, steps=('sp', 'dw'), spotify_signed_in=False)

        def wait_for_timeout(self, milliseconds):
            super().wait_for_timeout(milliseconds)
            cancel.set()

    launches = _gate_browser(monkeypatch, Page)
    items = [(Track(id=i, title=f'Track {i}', permalink_url=f'https://soundcloud.com/a/{i}'),
              f'https://hypeddit.com/track/{i}') for i in (1, 2)]
    result = gate_browser.download_hypeddit_batch_in_browser(items, tmp_path, cancel, config=_DJ)
    assert result.cancelled and not result.failures and not result.completed
    assert len(launches) == 1
    assert launches[0][1].pages[1].clicked == []


def test_a_login_popup_that_shows_up_a_moment_after_the_click_is_still_waited_for(
    tmp_path, monkeypatch
):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx, late_popup=True))

    path = gate_browser.download_hypeddit_in_browser(
        _track(), "https://hypeddit.com/track/seven", tmp_path, None, config=_DJ
    )

    assert [headless for headless, _context in launches] == [True]
    page = launches[0][1].pages[0]
    assert [selector for _kind, selector in page.clicked] == _WALKED
    assert path.read_bytes() == b"RIFF-gate"


def test_a_callback_popup_that_stays_open_is_closed_once_it_is_home(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx, callback_closes=False))

    path = gate_browser.download_hypeddit_in_browser(
        _track(), "https://hypeddit.com/track/seven", tmp_path, None, config=_DJ
    )

    assert [headless for headless, _context in launches] == [True]
    callback = launches[0][1].pages[0].popups[1]
    assert callback.url == _SPOTIFY_CALLBACK and callback.closed
    assert path.read_bytes() == b"RIFF-gate"


def test_a_missing_email_is_left_to_the_person_at_the_window(tmp_path, monkeypatch):
    launches = _gate_browser(
        monkeypatch, lambda ctx: _GatePage(ctx, steps=("email", "dw"), person_finishes=True)
    )
    messages = []

    path = gate_browser.download_hypeddit_in_browser(
        _track(), "https://hypeddit.com/track/seven", tmp_path, None,
        status=messages.append, config=_PLACEHOLDER,
    )

    assert [headless for headless, _context in launches] == [True, False]
    assert launches[0][1].pages[0].email is None
    assert messages == [
        "Opening the browser window for 1 gate: the gate wants an email address and the profile has none",
        "Seven: the gate wants an email address and the profile has none; finish it in the browser window",
    ]
    assert path.read_bytes() == b"RIFF-hand"


def test_a_gate_that_asks_for_a_name_gets_it_from_the_profile(tmp_path, monkeypatch):
    launches = _gate_browser(
        monkeypatch, lambda ctx: _GatePage(ctx, steps=("email", "dw"), asks_name=True)
    )
    messages = []

    path = gate_browser.download_hypeddit_in_browser(
        _track(), "https://hypeddit.com/track/seven", tmp_path, None,
        status=messages.append, config=_DJ,
    )

    assert [headless for headless, _context in launches] == [True]
    page = launches[0][1].pages[0]
    assert (page.name, page.email) == ("DJ Seven", "dj@example.com")
    assert messages == []
    assert path.read_bytes() == b"RIFF-gate"


def test_a_missing_name_is_left_to_the_person_at_the_window(tmp_path, monkeypatch):
    launches = _gate_browser(
        monkeypatch,
        lambda ctx: _GatePage(ctx, steps=("email", "dw"), asks_name=True, person_finishes=True),
    )
    messages = []

    path = gate_browser.download_hypeddit_in_browser(
        _track(), "https://hypeddit.com/track/seven", tmp_path, None,
        status=messages.append, config=_NAMELESS,
    )

    assert [headless for headless, _context in launches] == [True, False]
    assert launches[0][1].pages[0].email is None, "nothing is typed before the name stops it"
    assert messages == [
        "Opening the browser window for 1 gate: the gate wants a name and the profile has none",
        "Seven: the gate wants a name and the profile has none; finish it in the browser window",
    ]
    assert path.read_bytes() == b"RIFF-hand"


def test_a_captcha_on_the_email_step_needs_the_window(tmp_path, monkeypatch):
    launches = _gate_browser(
        monkeypatch,
        lambda ctx: _GatePage(ctx, steps=("email", "dw"), captcha=True, person_finishes=True),
    )
    messages = []

    path = gate_browser.download_hypeddit_in_browser(
        _track(), "https://hypeddit.com/track/seven", tmp_path, None,
        status=messages.append, config=_DJ,
    )

    assert [headless for headless, _context in launches] == [True, False]
    assert messages[0] == "Opening the browser window for 1 gate: the gate wants a CAPTCHA solved"
    assert path.read_bytes() == b"RIFF-hand"


def test_social_actions_disabled_uses_passive_watcher_only(tmp_path, monkeypatch):
    def page_factory(ctx):
        page = _GatePage(ctx)
        original_goto = page.goto

        def goto(url, **kwargs):
            original_goto(url, **kwargs)
            page.handlers["download"](_download("hand.wav", b"RIFF-hand"))

        page.goto = goto
        return page

    launches = _gate_browser(monkeypatch, page_factory)

    path = gate_browser.download_hypeddit_in_browser(
        _track(), "https://hypeddit.com/track/nine", tmp_path, None, social=False
    )

    assert [headless for headless, _context in launches] == [True]
    assert launches[0][1].pages[0].clicked == []
    assert path.read_bytes() == b"RIFF-hand"


def test_unknown_gate_dom_is_handed_to_the_window(tmp_path, monkeypatch):
    class BarePage:
        def __init__(self, context):
            self.context = context
            self.url = "about:blank"
            self.handlers = {}
            self.opener = None

        def on(self, event, callback):
            self.handlers[event] = callback

        def goto(self, url, **_kwargs):
            self.url = url
            if self.context.attended:
                self.handlers["download"](_download("bare.wav", b"RIFF-bare"))

        def wait_for_timeout(self, _timeout):
            pass

    launches = _gate_browser(monkeypatch, BarePage)
    messages = []

    path = gate_browser.download_hypeddit_in_browser(
        _track(), "https://hypeddit.com/track/ten", tmp_path, None, status=messages.append
    )

    assert [headless for headless, _context in launches] == [True, False]
    assert messages == [
        "Opening the browser window for 1 gate: the gate page has no step controls this program knows"
    ]
    assert path.read_bytes() == b"RIFF-bare"


def _tracks(*ids):
    return [Track(id=i, title=f"Track {i}", permalink_url=f"https://soundcloud.com/a/{i}") for i in ids]


def test_the_visible_pass_keeps_the_window_and_reloads_only_the_deferred_tab(tmp_path, monkeypatch):
    made = iter(range(10))

    def page_factory(ctx):  # the second gate wants a Spotify login nobody is typing
        if next(made) == 1:
            return _GatePage(ctx, steps=("sp", "dw"), spotify_signed_in=False)
        return _GatePage(ctx, steps=("email", "dw"))

    launches = _gate_browser(monkeypatch, page_factory)
    messages = []
    tracks = _tracks(1, 2, 3)

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(track, f"https://hypeddit.com/track/{track.id}") for track in tracks],
        tmp_path, None, config=_DJ, status=messages.append,
    )

    assert [hidden for hidden, _context in launches] == [True, False]
    context = launches[0][1]
    assert launches[1][1] is context and context.shows == 1
    first, deferred, third = context.made
    assert len(context.made) == 3, "no tab is opened twice"
    assert context.closed_at_show == [first, third], "settled tabs are closed before the window shows"
    assert [page for page in context.pages if isinstance(page, _GatePage)] == [deferred]
    assert deferred.visited == ["https://hypeddit.com/track/2"] * 2, "reloaded in place"
    assert first.visited == ["https://hypeddit.com/track/1"]
    assert third.visited == ["https://hypeddit.com/track/3"]
    assert len(deferred.popups) == 2 and deferred.popups[0].closed, "the stale login popup was closed, a new one opened"
    assert result.failures == () and not result.cancelled
    assert sorted(key for key, _path in result.completed) == ["1", "2", "3"]
    assert messages[0].startswith("Opening the browser window for 1 gate: accounts.spotify.com")


def test_the_hidden_pass_runs_offscreen_and_needs_no_window(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx, steps=("email", "dw")), offscreen=True)
    tracks = _tracks(1, 2)

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(track, f"https://hypeddit.com/track/{track.id}") for track in tracks],
        tmp_path, None, config=_DJ,
    )

    # one offscreen document per gate: a document starts only one download by itself
    assert [hidden for hidden, _context in launches] == [True, True], "no visible window was ever opened"
    for _hidden, context in launches:
        assert context.offscreen and context.asked_offscreen and context.shows == 0
    assert result.failures == () and [key for key, _path in result.completed] == ["1", "2"]


def test_a_spotify_login_nobody_is_signed_in_to_is_finished_in_a_new_visible_window(tmp_path, monkeypatch):
    made = iter(range(10))

    def page_factory(ctx):  # the second gate wants Spotify, which waits for a sign-in offscreen
        if not ctx.offscreen or next(made) == 1:
            return _GatePage(ctx, steps=("sp", "dw"), spotify_signed_in=False)
        return _GatePage(ctx, steps=("email", "dw"))

    launches = _gate_browser(monkeypatch, page_factory, offscreen=True)
    messages = []

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(track, f"https://hypeddit.com/track/{track.id}") for track in _tracks(1, 2, 3)],
        tmp_path, None, config=_DJ, status=messages.append,
    )

    assert [hidden for hidden, _context in launches] == [True, True, True, False]  # a document per gate
    offscreens, window = [context for _hidden, context in launches[:3]], launches[3][1]
    assert all(o.offscreen and o.shows == 0 for o in offscreens) and not window.offscreen
    assert window.attended and window.shows == 0
    [tab] = window.made  # the window's first tab takes the deferred row; nothing else opens there
    assert tab.visited == ["https://hypeddit.com/track/2"]
    assert gate_browser.GATE_CONNECT_BUTTON in [sel for _kind, sel in tab.clicked]
    assert result.failures == () and not result.cancelled
    assert sorted(key for key, _path in result.completed) == ["1", "2", "3"]
    assert messages[0] == "Opening the browser window for 1 gate: accounts.spotify.com wants you to sign in or to allow Hypeddit"


def test_a_spotify_connect_signed_in_finishes_offscreen_without_a_window(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx, steps=("sp", "dw")), offscreen=True)

    result = gate_browser.download_hypeddit_batch_in_browser([(_track(), _GATE)], tmp_path, None, config=_DJ)

    assert [hidden for hidden, _context in launches] == [True]
    [page] = launches[0][1].made
    assert gate_browser.GATE_CONNECT_BUTTON in [sel for _kind, sel in page.clicked]
    assert page.popups and page.popups[0].closed, "the sign-in tab came back to Hypeddit and was closed"
    assert result.failures == () and [key for key, _path in result.completed] == ["7"]


def test_other_provider_logins_are_still_deferred_offscreen(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx, steps=("dz", "dw")), offscreen=True)
    asked = []

    gate_browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE)], tmp_path, None, config=_DJ, attend=lambda reasons: asked.append(reasons) or False,
    )

    assert asked == [{"7": "the gate wants a provider login (Connect)"}]
    assert gate_browser.GATE_CONNECT_BUTTON not in [sel for _kind, sel in launches[0][1].made[0].clicked]


def test_a_read_that_times_out_before_any_submission_gets_one_more_offscreen_go(tmp_path, monkeypatch):
    timed_out = []

    class Page(_GatePage):
        def count(self, selector, slide):
            if selector == gate_browser.GATE_CURRENT_SLIDE and not timed_out:
                timed_out.append(selector)
                raise TimeoutError("could not read the first step")
            return super().count(selector, slide)

    launches = _gate_browser(monkeypatch, lambda ctx: Page(ctx, steps=("yt", "dw")), offscreen=True)
    asked = []

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE)], tmp_path, None, config=_DJ, attend=lambda reasons: asked.append(reasons) or False,
    )

    assert timed_out and asked == []
    assert [hidden for hidden, _context in launches] == [True, True], "no window, two offscreen goes"
    assert [selector for _, selector in launches[0][1].made[0].clicked] == [gate_browser.GATE_START_BUTTON]
    assert result.failures == () and [key for key, _path in result.completed] == ["7"]


def test_a_gate_the_offscreen_frame_cannot_open_is_tried_in_a_window(tmp_path, monkeypatch):
    class Page(_GatePage):
        def goto(self, url, **kwargs):
            if self.context.offscreen:
                raise TimeoutError("the frame never reported the page")
            super().goto(url, **kwargs)

    launches = _gate_browser(monkeypatch, lambda ctx: Page(ctx, steps=("email", "dw")), offscreen=True)

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE)], tmp_path, None, config=_DJ
    )

    assert [hidden for hidden, _context in launches] == [True, False]
    assert result.failures == () and [key for key, _path in result.completed] == ["7"]


def test_without_offscreen_the_hidden_window_is_shown_as_before(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx, spotify_signed_in=False))

    gate_browser.download_hypeddit_in_browser(_track(), _GATE, tmp_path, None, config=_DJ)

    assert [hidden for hidden, _context in launches] == [True, False]
    context = launches[0][1]
    assert context.asked_offscreen and not context.offscreen, "asked, not granted"
    assert launches[1][1] is context and context.shows == 1, "the same window, shown"


def test_deferred_rows_wait_for_the_person_and_skipping_opens_nothing(tmp_path, monkeypatch):
    launches = _gate_browser(
        monkeypatch, lambda ctx: _GatePage(ctx, steps=("sp", "dw"), spotify_signed_in=False), offscreen=True
    )
    asked = []

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE)], tmp_path, None, config=_DJ,
        attend=lambda reasons: asked.append(reasons) or False,
    )

    assert asked == [{"7": "accounts.spotify.com wants you to sign in or to allow Hypeddit"}]
    assert [hidden for hidden, _context in launches] == [True], "no window without the person's yes"
    [(key, error)] = result.failures
    assert key == "7" and isinstance(error, gate_browser.GateManualActionRequired)
    assert "open the gate in the browser" in str(error)


def test_deferred_rows_open_in_a_window_when_the_person_says_so(tmp_path, monkeypatch):
    launches = _gate_browser(
        monkeypatch, lambda ctx: _GatePage(ctx, steps=("sp", "dw"), spotify_signed_in=False), offscreen=True
    )

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE)], tmp_path, None, config=_DJ, attend=lambda reasons: True,
    )

    assert [hidden for hidden, _context in launches] == [True, False]
    assert result.failures == () and [key for key, _path in result.completed] == ["7"]


def test_without_offscreen_the_hidden_window_stays_hidden_when_skipped(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _GatePage(ctx, spotify_signed_in=False))

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(_track(), _GATE)], tmp_path, None, config=_DJ, attend=lambda reasons: False,
    )

    assert launches[0][1].shows == 0
    assert [key for key, _error in result.failures] == ["7"]


_TD_GATE = "https://www.toneden.io/badcomputer/post/bad-computer-4me"
_TD_AUTH = "https://www.toneden.io/auth/soundcloud?spotlightTrackID=1&clientAuth=true"
_TD_CONNECT = "https://soundcloud.com/connect?client_id=x"
_TD_CALLBACK = "https://www.toneden.io/auth/soundcloud/callback"
_TD_FILE = "https://www.toneden.io/api/v1/attachments/1/download"


class _ToneDenTab(_Popup):
    """A tab a framed ToneDen gate opened: its sign-in, or its file."""

    def __init__(self, opener, url):
        super().__init__(opener, url)
        self.handlers = {}

    def on(self, event, callback):
        self.handlers[event] = callback


class _ToneDenPage:
    """A ToneDen gate: the big button opens the unlock step (locked) or, once open, the file's tab.

    A fan ToneDen does not know gets the step's sign-in as a tab, which comes back to ToneDen
    by itself only when SoundCloud is signed in - or a person is there; after that the
    reloaded page knows the fan, and the step is a plain request.
    """

    def __init__(self, context, *, signed_in=True, fan=False, unlocked=False):
        self.context = context
        self.url = "about:blank"
        self.handlers = {}
        self.opener = None
        self.closed = False
        self.signed_in = signed_in
        self.fan = fan
        self.unlocked = unlocked
        self.step = "start"
        self.clicked = []
        self.reloads = 0
        self.tabs = []

    def on(self, event, callback):
        self.handlers[event] = callback

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True

    def goto(self, url, **_kwargs):
        self.url, self.step = url, "start"

    def reload(self, **_kwargs):
        self.reloads += 1
        self.step = "start"

    def locator(self, selector):
        return _Control(self, selector, None)

    def count(self, selector, _slide):
        locked = self.step == "unlock" and not self.unlocked
        if selector in (gate_browser.TONEDEN_LOCKED, gate_browser.TONEDEN_PENDING_STEP):
            return int(locked)
        return 0

    def visible(self, selector):
        return True

    def click(self, selector, _slide):
        self.clicked.append(selector)
        if selector == gate_browser.TONEDEN_GATE_BUTTON:
            if not self.unlocked:
                self.step = "unlock"
                return
            tab = self._open(_TD_FILE)
            tab.handlers["download"](_download("4Me (Original Mix).mp3", b"ID3-4me"))
        elif selector == gate_browser.TONEDEN_PENDING_STEP:
            if self.fan:
                self.unlocked = True  # POST attachments/<id>/unlock
            else:
                self._open(_TD_AUTH)

    def _open(self, url):
        tab = _ToneDenTab(self, url)
        self.tabs.append(tab)
        self.context.pages.append(tab)
        self.context.handlers["page"](tab)
        return tab

    def wait_for_timeout(self, milliseconds):
        self.context.clock["t"] += milliseconds / 1000
        for tab in self.tabs:
            if tab.closed or tab.url == _TD_FILE:
                continue
            tab.polls += 1
            if tab.polls == 1:
                tab.url = _TD_CONNECT
            elif tab.polls == 2 and (self.signed_in or self.context.attended):
                tab.url = _TD_CALLBACK  # ToneDen's server now knows the fan
                self.fan = True


def test_a_toneden_gate_signs_in_and_downloads_offscreen_without_a_window_or_a_question(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _ToneDenPage(ctx), offscreen=True)
    asked = []

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(_track(), _TD_GATE)], tmp_path, None, config=_DJ, attend=lambda reasons: asked.append(reasons) or False,
    )

    assert asked == [] and [hidden for hidden, _context in launches] == [True]
    context = launches[0][1]
    assert context.offscreen and context.shows == 0
    [page] = context.made
    sign_in, file_tab = page.tabs
    assert sign_in.closed and sign_in.url == _TD_CALLBACK, "the sign-in tab came back to ToneDen and was closed"
    assert page.reloads == 1, "the gate was reloaded once ToneDen knew the fan"
    assert page.clicked == [
        gate_browser.TONEDEN_GATE_BUTTON, gate_browser.TONEDEN_PENDING_STEP,  # -> sign-in tab
        gate_browser.TONEDEN_GATE_BUTTON, gate_browser.TONEDEN_PENDING_STEP,  # -> the page's own unlock
        gate_browser.TONEDEN_GATE_BUTTON,  # -> the file's tab
    ]
    assert file_tab.url == _TD_FILE
    [(key, path)] = result.completed
    assert key == "7" and path.read_bytes() == b"ID3-4me" and result.failures == ()


def test_a_toneden_gate_a_fan_already_unlocked_just_downloads(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _ToneDenPage(ctx, fan=True, unlocked=True), offscreen=True)

    result = gate_browser.download_hypeddit_batch_in_browser([(_track(), _TD_GATE)], tmp_path, None, config=_DJ)

    [page] = launches[0][1].made
    assert page.clicked == [gate_browser.TONEDEN_GATE_BUTTON] and page.reloads == 0
    assert [key for key, _path in result.completed] == ["7"]


def test_a_toneden_sign_in_nobody_is_signed_in_for_is_asked_about_not_shown(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _ToneDenPage(ctx, signed_in=False), offscreen=True)
    asked = []

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(_track(), _TD_GATE)], tmp_path, None, config=_DJ, attend=lambda reasons: asked.append(reasons) or False,
    )

    assert asked == [{"7": "soundcloud.com wants you to sign in or to allow ToneDen"}]
    assert [hidden for hidden, _context in launches] == [True], "no window without the person's yes"
    [page] = launches[0][1].made
    assert page.tabs[0].url == _TD_CONNECT, "the provider's page was waited out, never touched"
    [(key, error)] = result.failures
    assert key == "7" and isinstance(error, gate_browser.GateManualActionRequired)


def test_a_toneden_sign_in_finishes_at_the_window_when_the_person_says_so(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _ToneDenPage(ctx, signed_in=False), offscreen=True)

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(_track(), _TD_GATE)], tmp_path, None, config=_DJ, attend=lambda reasons: True,
    )

    assert [hidden for hidden, _context in launches] == [True, False]
    assert result.failures == () and [key for key, _path in result.completed] == ["7"]


def test_toneden_steps_are_not_clicked_once_consent_is_withdrawn(tmp_path, monkeypatch):
    launches = _gate_browser(monkeypatch, lambda ctx: _ToneDenPage(ctx), offscreen=True)
    profile = _Profile("dj@example.com")
    profile.gate_social_actions = False  # withdrawn in Settings after the batch started

    result = gate_browser.download_hypeddit_batch_in_browser([(_track(), _TD_GATE)], tmp_path, None, config=profile)

    [page] = launches[0][1].made
    assert page.clicked == []
    [(_key, error)] = result.failures
    assert isinstance(error, gate_models.GateSocialActionsDisabled)


def test_a_comment_step_is_filled_with_a_profile_comment(tmp_path, monkeypatch):
    launches = _gate_browser(
        monkeypatch, lambda ctx: _GatePage(ctx, steps=("sc", "dw"), wants_comment=True)
    )

    result = gate_browser.download_hypeddit_batch_in_browser([(_track(), _GATE)], tmp_path, None, config=_DJ)

    [page] = launches[0][1].made
    assert page.comment in _DJ.custom_comments
    assert result.failures == ()


class _SlowDownloadPage(_GatePage):
    """A gate whose Download answers a few polls after the click, like a real transfer."""

    arrives_after = 3
    never = False

    def click(self, selector, slide):
        if selector != gate_browser.HYPEDDIT_DOWNLOAD_BUTTON:
            return super().click(selector, slide)
        context = self.context
        context.clicks.append((self, context.clock["t"]))
        if not self.never and any(not page.never for page, _due in context.in_flight):
            context.overlap = True  # recorded, not asserted: a click swallows exceptions
        if not self.never:
            context.in_flight.append((self, context.ticks + self.arrives_after))

    def wait_for_timeout(self, milliseconds):
        super().wait_for_timeout(milliseconds)
        context = self.context
        context.ticks += 1
        for entry in list(context.in_flight):
            page, due = entry
            if context.ticks >= due:
                context.in_flight.remove(entry)
                key = page.url.rsplit("/", 1)[-1]
                page.handlers["download"](_download(f"{key}.wav", f"RIFF-{key}".encode()))


def _slow_batch(monkeypatch, tmp_path, page_factory, ids):
    launches = _gate_browser(monkeypatch, page_factory)
    original = _GateContext.__init__

    def init(self, *args, **kwargs):
        self.clicks, self.ticks, self.in_flight, self.overlap = [], 0, [], False
        original(self, *args, **kwargs)

    monkeypatch.setattr(_GateContext, "__init__", init)
    result = gate_browser.download_hypeddit_batch_in_browser(
        [(track, f"https://hypeddit.com/track/{track.id}") for track in _tracks(*ids)],
        tmp_path, None, config=_DJ,
    )
    return launches[0][1], result


def test_a_gate_waits_for_the_download_in_flight_before_clicking_its_own(tmp_path, monkeypatch):
    context, result = _slow_batch(
        monkeypatch, tmp_path, lambda ctx: _SlowDownloadPage(ctx, steps=("dw",)), (1, 2, 3)
    )

    assert result.failures == ()
    assert not context.overlap, "a Download was pressed while another gate's was still coming"
    assert sorted((key, path.read_bytes()) for key, path in result.completed) == [
        ("1", b"RIFF-1"), ("2", b"RIFF-2"), ("3", b"RIFF-3"),
    ]
    assert len(context.clicks) == 3, "each Download is pressed once, one after the other"


def test_a_download_that_never_reports_holds_the_others_for_fifteen_seconds(tmp_path, monkeypatch):
    class Page(_SlowDownloadPage):
        def __init__(self, context):
            super().__init__(context, steps=("dw",))
            self.never = not context.made  # the first gate's download goes missing

    context, result = _slow_batch(monkeypatch, tmp_path, Page, (1, 2))

    (silent, silent_at), (other, other_at) = context.clicks
    assert silent.never and not other.never
    assert other_at - silent_at >= gate_browser.DOWNLOAD_TURN_SECONDS
    assert [key for key, _path in result.completed] == ["2"]
    assert [key for key, _error in result.failures] == ["1"]


class _DownloadEventPage(_GatePage):
    """A gate whose Download ends with whichever event the test names."""

    def __init__(self, context, event, payload, *, when=lambda context: True):
        super().__init__(context, steps=("dw",))
        self.event, self.payload, self.when = event, payload, when

    def click(self, selector, slide):
        if selector == gate_browser.HYPEDDIT_DOWNLOAD_BUTTON and self.when(self.context):
            self.clicked.append((self.kind, selector))
            self.handlers[self.event](self.payload)
            return
        super().click(selector, slide)


def test_a_download_the_browser_holds_back_waits_for_the_window(tmp_path, monkeypatch):
    held = {"downloadId": 4, "tabId": 9, "reason": "save_as_dialog"}
    launches = _gate_browser(
        monkeypatch,
        lambda ctx: _DownloadEventPage(
            ctx, "download_blocked", held, when=lambda context: not context.attended
        ),
    )
    messages = []

    path = gate_browser.download_hypeddit_in_browser(
        _track(), _GATE, tmp_path, None, status=messages.append, config=_DJ
    )

    assert [hidden for hidden, _context in launches] == [True, False]
    assert messages == [
        "Opening the browser window for 1 gate: the browser is asking where to save the download"
    ]
    assert path.read_bytes() == b"RIFF-gate"


def test_a_download_still_held_back_at_the_window_is_reported_not_accepted(tmp_path, monkeypatch):
    held = {"downloadId": 4, "tabId": 9, "reason": "danger: file"}
    launches = _gate_browser(
        monkeypatch, lambda ctx: _DownloadEventPage(ctx, "download_blocked", held)
    )
    messages = []

    with pytest.raises(gate_models.GateManualActionRequired, match="flagged the download as unsafe"):
        gate_browser.download_hypeddit_in_browser(
            _track(), _GATE, tmp_path, None, status=messages.append, config=_DJ
        )

    assert [hidden for hidden, _context in launches] == [True, False]
    assert messages[-1] == "Seven: the browser flagged the download as unsafe; nothing was kept"
    assert list(tmp_path.glob("*.wav")) == []


def test_a_download_that_fails_in_the_browser_is_a_download_error(tmp_path, monkeypatch):
    failed = {"downloadId": 4, "error": "NETWORK_FAILED"}
    launches = _gate_browser(
        monkeypatch, lambda ctx: _DownloadEventPage(ctx, "download_failed", failed)
    )

    with pytest.raises(gate_models.GateDownloadError, match="NETWORK_FAILED"):
        gate_browser.download_hypeddit_in_browser(_track(), _GATE, tmp_path, None, config=_DJ)

    assert [hidden for hidden, _context in launches] == [True], "a failed transfer is not deferred"


@pytest.mark.parametrize(
    ("error", "wanted"),
    [
        (
            ExtensionMissing("The dj-digger browser extension is not connected"),
            "Connect the dj-digger browser extension",
        ),
        (AutomationError("browser extension restarted"), "browser extension restarted"),
    ],
)
def test_without_a_connected_browser_every_row_is_unavailable(tmp_path, monkeypatch, error, wanted):
    def session(*_args, **_kwargs):
        raise error

    monkeypatch.setattr("dj_digger.webext.page.session", session)
    items = [(track, f"https://hypeddit.com/track/{track.id}") for track in _tracks(1, 2)]

    result = gate_browser.download_hypeddit_batch_in_browser(items, tmp_path, None)

    assert result.completed == () and not result.cancelled
    assert [key for key, _error in result.failures] == ["1", "2"]
    assert all(isinstance(failure, gate_models.GateBrowserLost) for _key, failure in result.failures)
    assert all(wanted in str(failure) for _key, failure in result.failures)


def test_a_browser_without_site_access_is_told_so_not_to_connect(tmp_path, monkeypatch):
    def session(*_args, **_kwargs):
        raise ExtensionMissing(SITE_ACCESS)

    monkeypatch.setattr("dj_digger.webext.page.session", session)
    result = gate_browser.download_hypeddit_batch_in_browser(
        [(track, f"https://hypeddit.com/track/{track.id}") for track in _tracks(1)], tmp_path, None)
    assert [str(failure) for _key, failure in result.failures] == [SITE_ACCESS]


def test_a_browser_lost_mid_batch_fails_the_rows_without_asking_a_person(tmp_path, monkeypatch):
    """Closing the browser or a restarting extension ends the link: not a step for a person."""

    class Page(_GatePage):
        def goto(self, url, **kwargs):
            self.context.lost = AutomationError("browser extension restarted")
            raise self.context.lost

    launches = _gate_browser(monkeypatch, lambda ctx: Page(ctx, steps=("email", "dw")), offscreen=True)
    asked = []

    result = gate_browser.download_hypeddit_batch_in_browser(
        [(track, f"https://hypeddit.com/track/{track.id}") for track in _tracks(1, 2)],
        tmp_path, None, config=_DJ, attend=asked.append,
    )

    assert asked == [] and len(launches) == 1, "no question, no window, no second gate on a dead link"
    assert [key for key, _error in result.failures] == ["1", "2"] and not result.cancelled
    assert all(isinstance(error, gate_models.GateBrowserLost) for _key, error in result.failures)


@pytest.mark.parametrize('closed', ['first', 'other', 'completed', 'parent_with_popup', 'window'])
def test_manual_gate_tab_closure_does_not_abort_other_downloads(tmp_path, monkeypatch, closed):
    class Page(_GatePage):
        def __init__(self, context):
            super().__init__(context, steps=())
            self.closed = False

        def is_closed(self):
            return self.closed

        def wait_for_timeout(self, milliseconds):
            context = self.context
            context.clock['t'] += milliseconds / 1000
            context.waits = getattr(context, 'waits', 0) + 1
            assert context.attended and context.waits <= 2
            if context.waits == 1:
                first, second = context.pages
                if closed == 'completed':
                    first.handlers['download'](_download('1.wav', b'RIFF-1'))
                if closed == 'parent_with_popup':
                    popup = Page(context)
                    popup.opener = first
                    popup.url = 'https://hypeddit.com/download/1'
                    context.pages.append(popup)
                    first.handlers['popup'](popup)
                if closed == 'other':
                    second.closed = True
                    return
                first.closed = True
                if closed == 'window':
                    second.closed = True
                # Playwright rejects a pending wait when its page is closed.
                # Keep closed pages in the fake list to cover stale references.
                raise RuntimeError('Target page, context or browser has been closed')
            for page in context.pages:
                if not page.closed:
                    key = page.url.rsplit('/', 1)[-1]
                    page.handlers['download'](_download(f'{key}.wav', f'RIFF-{key}'.encode()))

    launches = _gate_browser(monkeypatch, Page)
    items = [(Track(id=i, title=f'Track {i}', permalink_url=f'https://soundcloud.com/a/{i}'),
              f'https://hypeddit.com/track/{i}') for i in (1, 2)]
    result = gate_browser.download_hypeddit_batch_in_browser(items, tmp_path, None, social=False)
    assert [hidden for hidden, _context in launches] == [True, False]
    assert launches[-1][1].waits <= 2
    failed = {'first': {'1'}, 'other': {'2'}, 'window': {'1', '2'}}.get(closed, set())
    assert {key for key, _error in result.failures} == failed
    assert {key for key, _path in result.completed} == {'1', '2'} - failed
    assert all(path.read_bytes() == f'RIFF-{key}'.encode() for key, path in result.completed)
    assert all(isinstance(error, gate_models.GateManualActionRequired) for _key, error in result.failures)
    assert not result.cancelled


def test_soundcloud_click_through_never_calls_soundcloud_or_mobile_step_endpoints():

    session = _stepping_gate_session()
    resolve_hypeddit_download_url(
        "https://hypeddit.com/track/abc1234",
        session,
        config=StubConfig("dj@example.com", gate_social_actions=True),
    )

    assert _posted_to(session, "/setSC") == []
    assert _posted_to(session, "/setYT") == []
    payloads = _posted_to(session, "/gate/download/ul")
    assert payloads[0]["skip_gate_steps[]"] == ["sc"]


def test_all_social_click_through_steps_are_skipped_without_external_requests():
    session = session_for_gate(gate_html(steps="sc,ig,yt"))
    gate_url = "https://hypeddit.com/track/click-through"

    resolve_hypeddit_download_url(
        gate_url,
        session,
        config=StubConfig("dj@example.com", gate_social_actions=True),
    )

    assert [call.args[0] for call in session.get.call_args_list] == [gate_url]
    assert _posted_to(session, "/gate/download/ul")[0]["skip_gate_steps[]"] == [
        "sc",
        "ig",
        "yt",
    ]
    assert len(session.post.call_args_list) == 1


def test_social_steps_stop_before_any_post_when_they_were_refused():
    session = _stepping_gate_session()
    with pytest.raises(gate_models.GateSocialActionsDisabled):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/track/abc1234",
            session,
            config=StubConfig("dj@example.com", gate_social_actions=False),
        )

    session.post.assert_not_called()


def _soup(page):
    return BeautifulSoup(page, "html.parser")


def test_a_shop_page_that_merely_mentions_downloads_is_still_a_shop():
    """The word used to be matched anywhere on the page, footers included."""

    page = """
    <html><body>
      <a class="retailer-link" href="https://label.bandcamp.com/album/x">Bandcamp</a>
      <footer>Instant download with every vinyl order. Digital downloads FAQ.</footer>
      <script>var downloadTracker = init("download");</script>
    </body></html>
    """
    assert gate_hubs._offers_a_download(_soup(page)) is False


def test_a_gate_in_another_language_is_recognised_as_a_gate():
    """A German or Spanish gate used to be rewritten into a list of shops."""

    for button in ("Herunterladen", "Descargar", "Télécharger", "Pobierz"):
        page = f'<html><body><button class="gate-cta">{button}</button></body></html>'
        assert gate_hubs._offers_a_download(_soup(page)) is True, button


def test_a_download_button_is_still_found_when_it_is_a_submit_input():
    page = '<html><body><input type="submit" value="Free Download"></body></html>'
    assert gate_hubs._offers_a_download(_soup(page)) is True


class HubSession:
    """Answers a hub page and the redirect wrappers on it, without a network."""

    def __init__(self, page, redirects=None, landed="https://label.ampsuite.com/releases/links?id=1"):
        self.page = page
        self.redirects = redirects or {}
        self.landed = landed
        self.asked = []

    def get(self, url, **kwargs):
        self.asked.append(url)
        response = MagicMock()
        response.close.return_value = None
        if url in self.redirects:
            response.status_code = 302
            response.headers = {"Location": self.redirects[url]}
            response.text = ""
            response.url = url
            return response
        response.status_code = 200
        response.headers = {}
        response.text = self.page
        response.url = self.landed
        return response


HUB_PAGE = """
<html><body>
  <a class="retailer-link" href="/releases/link-redirect?store_id=1"><span>Beatport</span></a>
  <a class="retailer-link" href="/releases/link-redirect?store_id=20"><span>Bandcamp</span></a>
  <a class="retailer-link" href="https://open.spotify.com/album/xyz"><span>Spotify</span></a>
  <a href="/about">About the label</a>
</body></html>
"""


def test_a_hub_page_gives_up_the_shops_behind_its_own_redirects():
    session = HubSession(
        HUB_PAGE,
        redirects={
            "https://label.ampsuite.com/releases/link-redirect?store_id=1":
                "https://www.beatport.com/release/know-your-place/7057750",
            "https://label.ampsuite.com/releases/link-redirect?store_id=20":
                "https://label.bandcamp.com/album/know-your-place",
        },
    )

    inspection = inspect_link_page(
        "https://label.ampsuite.com/releases/links?id=1", session
    )

    assert inspection.keep_original is False
    assert [url for url, _text in inspection.shops] == [
        "https://www.beatport.com/release/know-your-place/7057750",
        "https://label.bandcamp.com/album/know-your-place",
    ]
    assert [text for _url, text in inspection.shops] == ["Beatport", "Bandcamp"]


def test_a_hub_page_does_not_offer_the_streaming_services_it_lists():
    """Spotify is on the page, but you cannot buy the record there."""

    session = HubSession(HUB_PAGE)
    inspection = inspect_link_page(
        "https://label.ampsuite.com/releases/links?id=1", session
    )
    assert not any("spotify" in url for url, _text in inspection.shops)


def test_hypeddit_smart_link_keeps_only_its_beatport_destination():
    page = """
    <html><head><title>Whiplash EP by Sota</title></head><body>
      <a class="hype-btn" href="https://www.beatport.com/release/whiplash/3629013">Buy</a>
      <a href="https://open.spotify.com/album/stream-only">Listen</a>
    </body></html>
    """

    inspection = inspect_link_page(
        "https://hypeddit.com/l87679",
        HubSession(page, landed="https://hypeddit.com/l87679"),
    )

    assert inspection.keep_original is False
    assert inspection.shops == (
        ("https://www.beatport.com/release/whiplash/3629013", "Buy"),
    )


def test_a_page_that_hands_over_a_file_is_left_as_a_gate():
    """A real follow-to-download gate keeps its badge, shop link or not."""

    page = (
        '<html><body><a href="https://label.bandcamp.com/track/a">Buy</a>'
        "<button>Free Download</button></body></html>"
    )
    assert inspect_link_page(
        "https://hypeddit.com/track/abc", HubSession(page)
    ).keep_original is True

    inspection = inspect_link_page(
        "https://hypeddit.com/track/abc",
        HubSession(page, landed="https://hypeddit.com/track/abc"),
    )
    assert inspection.keep_original is True
    assert inspection.shops == (("https://label.bandcamp.com/track/a", "Buy"),)


def test_hypeddit_hybrid_keeps_shops_and_replaces_wrapper_with_nested_gate():
    page = """
    <html><body>
      <a href="https://www.beatport.com/release/ghetto-bass/2470877">Beatport</a>
      <a href="https://terrenceandphillip.bandcamp.com/">Bandcamp</a>
      <a href="https://hypeddit.com/track/nmqt0z">Free Download</a>
    </body></html>
    """
    inspection = inspect_link_page(
        "https://hypeddit.com/link/ky9i8z",
        HubSession(page, landed="https://hypeddit.com/link/ky9i8z"),
    )

    assert inspection.keep_original is False
    assert inspection.gate_urls == ("https://hypeddit.com/track/nmqt0z",)
    assert {url for url, _text in inspection.shops} == {
        "https://www.beatport.com/release/ghetto-bass/2470877",
        "https://terrenceandphillip.bandcamp.com/",
    }


def test_a_shop_linked_twice_is_returned_once():
    page = (
        '<html><body><a href="https://label.bandcamp.com/album/a">Bandcamp</a>'
        '<a href="/go?store=1">Bandcamp</a></body></html>'
    )
    session = HubSession(
        page,
        redirects={"https://label.ampsuite.com/go?store=1": "https://label.bandcamp.com/album/a"},
    )
    inspection = inspect_link_page(
        "https://label.ampsuite.com/releases/links?id=1", session
    )
    assert len(inspection.shops) == 1


def test_an_unreachable_hub_changes_nothing():
    """None, not []: the caller writes the host off after two of these."""

    session = MagicMock(spec=requests.Session)
    session.get.side_effect = requests.RequestException("nope")
    assert inspect_link_page("https://label.ampsuite.com/x", session) is None


def test_a_host_that_answered_404_is_not_reported_as_unreachable():
    """Something replied. Only silence counts against a host."""

    session = MagicMock(spec=requests.Session)
    session.get.return_value = MagicMock(status_code=404, text="", url="https://label.ampsuite.com/x")
    inspection = inspect_link_page("https://label.ampsuite.com/x", session)
    assert inspection is not None
    assert inspection.shops == () and inspection.keep_original is False


def test_an_address_on_our_own_network_is_never_fetched():
    session = MagicMock(spec=requests.Session)
    inspection = inspect_link_page("http://169.254.169.254/latest/meta-data/", session)
    assert inspection.shops == () and inspection.keep_original is False
    session.get.assert_not_called()


def test_revoked_social_consent_stops_the_next_browser_click(tmp_path, monkeypatch):
    profile = _Profile("dj@example.com")
    profile.gate_social_actions = True

    class RevokingPage(_GatePage):
        def click(self, selector, slide):
            super().click(selector, slide)
            if selector == gate_browser.GATE_PENDING_ACTION:
                profile.gate_social_actions = False

    launches = _gate_browser(monkeypatch, RevokingPage)
    with pytest.raises(gate_models.GateSocialActionsDisabled):
        gate_browser.download_hypeddit_in_browser(_track(), _GATE, tmp_path, None, config=profile)
    assert len(launches) == 1
    clicks = [selector for _, selector in launches[0][1].pages[0].clicked]
    assert clicks == [gate_browser.GATE_START_BUTTON, gate_browser.GATE_PENDING_ACTION]


def test_profile_changed_during_fill_is_not_submitted(tmp_path, monkeypatch):
    profile = _Profile("dj@example.com")

    class RevokingPage(_GatePage):
        def fill(self, selector, value):
            super().fill(selector, value)
            if selector == gate_browser.GATE_EMAIL_INPUT:
                profile.real = False

    launches = _gate_browser(monkeypatch, RevokingPage)
    with pytest.raises(gate_models.GateProfileRequired):
        gate_browser.download_hypeddit_in_browser(_track(), _GATE, tmp_path, None, config=profile)
    clicks = [selector for _, selector in launches[0][1].pages[0].clicked]
    assert gate_browser.GATE_EMAIL_SUBMIT not in clicks


def test_cancellation_after_telemetry_prevents_unlock(monkeypatch):
    from threading import Event

    from dj_digger.models import Cancelled

    cancel = Event()
    session = session_for_gate(fixture_html("hypeddit_gate_hot_or_not.html"))
    monkeypatch.setattr(gates, "_ping_telemetry", lambda *args: cancel.set())
    with pytest.raises(Cancelled):
        resolve_hypeddit_download_url(_GATE, session, config=StubConfig("dj@example.com"), cancel=cancel)
    assert not _posted_to(session, "/gate/download/ul")


def test_browser_cancellation_keeps_completed_files_and_real_errors_only(tmp_path, monkeypatch):
    from threading import Event
    from types import SimpleNamespace

    from dj_digger.gates import browser as adapter
    from dj_digger.models import Cancelled, Track

    items = [(Track(id=i, title=str(i), permalink_url=f'https://soundcloud.com/a/{i}'),
              'https://hypeddit.com/a/b') for i in (1, 2, 3)]
    cancel = Event()
    cancel.set()
    result = adapter.download_hypeddit_batch_in_browser(items, tmp_path, cancel)
    assert result.cancelled and not result.failures and not result.completed
    with pytest.raises(Cancelled):
        adapter.download_hypeddit_in_browser(*items[0], tmp_path, cancel)

    watch = adapter._TabWatch({track.key: (track, url) for track, url in items}, tmp_path, cancel, {})
    finished = tmp_path / 'complete.wav'
    finished.write_bytes(b'audio')
    watch.completed['1'] = finished
    watch.failures['2'] = adapter.GateDownloadError('real failure')
    stopped = adapter._await_downloads(SimpleNamespace(pages=[]), [], watch, None,
                                      social=False, email=None, name=None,
                                      attended=False, time_limit=1)
    result = watch.result(stopped)
    assert result.cancelled
    assert result.completed == (('1', finished),)
    assert [key for key, _error in result.failures] == ['2']

    # The workflow sees the actual adapter result, including mixed outcomes.
    from dj_digger.config import AppConfig
    from dj_digger.services.downloads import DownloadRequest, DownloadService, DownloadWorkflow
    from dj_digger.services.operations import OperationCoordinator

    monkeypatch.setattr(adapter, 'download_hypeddit_batch_in_browser', lambda *a, **k: result)
    class State:
        def set_local_file(self, key, path):
            pass
    operations = OperationCoordinator()
    handle = operations.start('Downloading')
    events = []
    workflow = DownloadWorkflow(DownloadService(State()), DownloadRequest('', 'initial', tmp_path, 20),
                                handle, client=lambda: None, config=AppConfig(),
                                emit=events.append, prerequisites=lambda *args: [])
    from dj_digger.services.downloads import _BatchProgress
    progress = _BatchProgress(total=3, browser_items=items)
    workflow.browser_pass(progress)
    assert progress.completed == progress.failed == progress.cancelled == 1
    assert [event.key for event in events if event.kind == 'cancelled'] == ['3']
    operations.finish(handle)


def test_a_page_the_browser_could_not_load_is_a_browser_failure_not_a_gone_gate(tmp_path):
    from threading import Event
    from types import SimpleNamespace

    from dj_digger.gates import browser as adapter
    from dj_digger.models import Track
    from dj_digger.services.downloads import _gate_failure_group
    from dj_digger.webext.page import PageError

    track = Track(id=1, title='1', permalink_url='https://soundcloud.com/a/1')
    watch = adapter._TabWatch({'1': (track, 'https://hypeddit.com/a/b')}, tmp_path, Event(), {})
    watch.offscreen = False

    def goto(*args, **kwargs):
        raise PageError('navigation_failed', 'Error code 2152398861')

    adapter._goto_gate(SimpleNamespace(goto=goto, url='about:blank'), '1', watch)
    failure = watch.failures['1']
    assert isinstance(failure, gate_models.GateBrowserPageFailed)
    assert _gate_failure_group(failure) == 'navigation'


def _name_gate_session(*, verified="T", unlocked=True, page=None):
    """The trimmed name gate, answering /verifyEmailAddress and the unlock the way Hypeddit does."""

    session = MagicMock(spec=requests.Session)
    session.get.return_value = MagicMock(status_code=200, text=page or fixture_html("hypeddit_name_gate.html"))

    def post(url, **kwargs):
        response = MagicMock(status_code=200)
        if url.endswith("/verifyEmailAddress"):
            response.json.return_value = {"status": verified, "eventID": "fixture-event"}
        elif url.endswith("/gate/download/ul"):
            response.json.return_value = (
                {"download_status": True, "URL": "https://hypeddit.com/download/fixture-name.wav"}
                if unlocked else {"download_status": False}
            )
        else:
            response.json.return_value = {}
        return response

    session.post.side_effect = post
    return session


def _named(name="DJ Seven"):
    config = StubConfig("dj@example.com")
    config.user_name = name
    return config


def test_a_gate_asking_for_a_name_is_read_from_its_email_slide():
    manifest = gates.inspect_hypeddit_html(
        "https://hypeddit.com/fixture/name", fixture_html("hypeddit_name_gate.html")
    ).manifest

    assert (manifest.wants_name, manifest.fan_gate_id, manifest.file_id) == (True, "1000001", "fixnam")
    assert not manifest.email_captcha
    assert not gates.inspect_hypeddit_html(
        "https://hypeddit.com/corruptedmind/makeba", fixture_html("hypeddit_makeba.html")
    ).manifest.wants_name


def test_a_name_gate_gets_the_email_and_name_verified_before_the_unlock():
    """verify-email-ul.js posts these five fields before the page's own /gate/download/ul."""

    session = _name_gate_session()

    result = resolve_hypeddit_download_url(
        "https://hypeddit.com/fixture/name", session, config=_named()
    )

    assert result == "https://hypeddit.com/download/fixture-name.wav"
    assert [call.args[0].rsplit("/", 1)[-1] for call in session.post.call_args_list] == [
        "ge", "verifyEmailAddress", "ul",
    ]
    assert _posted_to(session, "/verifyEmailAddress") == [{
        "validateEmailAddress": "dj@example.com",
        "fan_gate_id": "1000001",
        "email_name": "DJ Seven",
        "adcode": "",
        "hypesource": "",
    }]
    verify = session.post.call_args_list[1].kwargs["headers"]
    assert verify["X-CSRF-TOKEN"] == "fixture-csrf-token" and verify["X-Requested-With"] == "XMLHttpRequest"
    unlock = _posted_to(session, "/gate/download/ul")[0]
    assert unlock["email"] == "dj@example.com" and unlock["skip_gate_steps[]"] == ["sc", "ig", "sp"]


def test_a_name_gate_without_a_real_name_sends_no_name_and_goes_to_the_browser():
    session = _name_gate_session(unlocked=False)

    with pytest.raises(gate_models.GateRejected):
        resolve_hypeddit_download_url(
            "https://hypeddit.com/fixture/name", session, config=_named(DEFAULT_NAME)
        )

    assert _posted_to(session, "/verifyEmailAddress") == []


def test_a_refused_email_check_is_rejected_before_any_unlock():
    session = _name_gate_session(verified="F")

    with pytest.raises(gate_models.GateRejected, match="email"):
        resolve_hypeddit_download_url("https://hypeddit.com/fixture/name", session, config=_named())

    assert _posted_to(session, "/gate/download/ul") == []


def test_a_name_gate_past_its_email_attempts_wants_the_captcha_in_a_browser():
    page = fixture_html("hypeddit_name_gate.html").replace('data-attempts=""', 'data-attempts="over"')
    session = _name_gate_session(page=page)

    with pytest.raises(gate_models.GateCaptchaRequired):
        resolve_hypeddit_download_url("https://hypeddit.com/fixture/name", session, config=_named())

    session.post.assert_not_called()


def test_a_name_changed_before_the_email_check_is_not_sent():
    config = _named()
    session = _name_gate_session()
    writes = []

    def observe(url):
        writes.append(url)
        config.user_name = "Someone Else"

    token = gate_models.gate_write_observer.set(observe)
    try:
        with pytest.raises(gate_models.GateProfileRequired):
            resolve_hypeddit_download_url("https://hypeddit.com/fixture/name", session, config=config)
    finally:
        gate_models.gate_write_observer.reset(token)

    assert writes and _posted_to(session, "/verifyEmailAddress") == []


def test_social_actions_turned_off_before_the_email_check_send_no_name():
    config = _named()
    session = _name_gate_session()
    token = gate_models.gate_write_observer.set(lambda url: setattr(config, "gate_social_actions", False))
    try:
        with pytest.raises(gate_models.GateSocialActionsDisabled):
            resolve_hypeddit_download_url("https://hypeddit.com/fixture/name", session, config=config)
    finally:
        gate_models.gate_write_observer.reset(token)

    assert _posted_to(session, "/verifyEmailAddress") == []


def test_a_smart_link_store_button_labelled_download_is_not_a_free_download():
    """Believe, Linkfire and feature.fm label the Beatport and iTunes buttons "Download"."""

    page = """
    <html><body>
      <a href="https://www.beatport.com/release/exodus/1"><button>Download</button></a>
      <a href="https://music.apple.com/album/exodus/2">Download</a>
      <a href="https://open.spotify.com/album/x">Play</a>
    </body></html>
    """
    inspection = inspect_link_page(
        "https://exodus.bfan.link/x", HubSession(page, landed="https://exodus.bfan.link/x")
    )
    assert inspection.keep_original is False
    assert [url for url, _text in inspection.shops] == [
        "https://www.beatport.com/release/exodus/1", "https://music.apple.com/album/exodus/2",
    ]
    # Landing on a smart link through a redirect counts too.
    assert inspect_link_page(
        "https://label.example/go",
        HubSession(page, redirects={"https://label.example/go": "https://armada.lnk.to/x"}),
    ).keep_original is False


def test_a_smart_link_rendered_by_script_stays_as_the_tracks_hub(monkeypatch):
    """No anchors to read: the hub is kept rather than leaving the track with no link."""

    from dj_digger import links
    from dj_digger.services import collection

    session = HubSession('<html><body><div id="app"></div><button>Download</button></body></html>',
                         landed="https://toyax.bfan.link/x")
    session.close = lambda: None
    monkeypatch.setattr("dj_digger.soundcloud.create_requests_session", lambda **kw: session)
    track = Track(title="t", permalink_url="https://soundcloud.com/a/t", purchase_url="https://toyax.bfan.link/x")

    assert collection.expand_link_hubs([track]) == 0
    assert [record.category for record in links.categorise(track)] == ["smartlink"]


def test_a_smart_link_that_lands_on_a_hypeddit_gate_gives_up_that_gate():
    gate = "https://hypeddit.com/sinexvsylum/starryeyed"
    session = HubSession(fixture_html("hypeddit_gate_hot_or_not.html"),
                         redirects={"https://smarturl.it/starry": gate}, landed=gate)
    inspection = inspect_link_page("https://smarturl.it/starry", session)
    assert inspection.keep_original is True and inspection.recognized is True
    assert inspection.gate_urls == (gate,)
