"""SoundCloud's consent page in offline Chromium: what tab.approveSoundCloud's page function presses (dom.js)."""

import json

import pytest
from cdp import EXTENSION
from test_bandcamp_chromium import ChromiumPage
from test_bandcamp_chromium import chromium as chromium
from test_webext_soundcloud_chromium import load_fixture

# A GateRush consent URL shaped like the owner's of 2026-12-03, with made-up one-time values. Served from the
# fixture by CDP: nothing is sent to SoundCloud, and the page's own script is blocked.
URL = ("https://secure.soundcloud.com/authorize?client_id=IWf1zoGb9JbTkq6lr7843fQzFFVgsQG8"
       "&redirect_uri=https%3A%2F%2Fgaterush.me%2Fcallback%2Fsoundcloud&response_type=code"
       "&code_challenge=fixture-challenge&code_challenge_method=S256&state=fixture-state")
# Every click and form submission, by the pressed button's id or its type; nothing leaves the page.
RECORD = """
    globalThis.clicks = [];
    globalThis.submits = [];
    document.addEventListener('click', event => {
        const button = event.target.closest('button, input');
        clicks.push(button ? (button.id || button.type) : event.target.localName);
    }, true);
    document.addEventListener('submit', event => {
        submits.push(event.submitter ? (event.submitter.id || event.submitter.type) : 'none');
        event.preventDefault();
    }, true);
"""


@pytest.fixture
def press(chromium, pytestconfig):
    """Open a fixture at URL, apply ``change`` in the page, then run the page function ``times`` as the
    extension does: in one isolated world, for the URL it checked (``href``). Its replies, clicks and submits."""

    dom = (EXTENSION / "dom.js").read_text()

    def run(name, change=None, href=URL, times=1):
        page = ChromiumPage(chromium, "", URL)
        load_fixture(page, URL, (pytestconfig.rootpath / "tests/fixtures" / name).read_bytes())
        page.evaluate(RECORD)
        if change:
            page.evaluate(f"void ({change})")
        world = page.command("Page.createIsolatedWorld", frameId=page.frame, worldName="djd-consent")
        context = world["executionContextId"]
        page.command("Runtime.evaluate", contextId=context, expression=dom)
        reply = page.command("Runtime.evaluate", contextId=context, awaitPromise=True, returnByValue=True,
                             expression=f"""(async () => {{
                                 const replies = [];
                                 for (let i = 0; i < {times}; i++) replies.push(await djDom.approveConsent({json.dumps(href)}, Date.now() + 300));
                                 return replies;
                             }})()""")
        assert "exceptionDetails" not in reply, reply.get("exceptionDetails")
        return reply["result"]["value"], page.evaluate("clicks"), page.evaluate("submits")

    return run


@pytest.mark.parametrize("name", ["soundcloud_consent_pl.html", "soundcloud_consent_en.html"])
def test_allow_is_pressed_in_any_interface_language(press, name):
    assert press(name) == ([{"ok": True}], ["submit_approval"], ["submit_approval"])


def test_allow_is_pressed_once_per_page(press):
    (first, second), clicks, submits = press("soundcloud_consent_pl.html", times=2)
    assert first == {"ok": True} and second["code"] == "refused"
    assert clicks == submits == ["submit_approval"]


@pytest.mark.parametrize("name, change", [
    pytest.param("soundcloud_consent_signin.html", None, id="sign-in-page"),
    pytest.param("soundcloud_consent_pl.html", "document.querySelector('#submit_approval').remove()",
                 id="no-allow-button"),
    pytest.param("soundcloud_consent_pl.html", "document.querySelector('button[type=button]').type = 'submit'",
                 id="cancel-is-a-submit"),
    pytest.param("soundcloud_consent_pl.html", "document.querySelector('button[type=button]').removeAttribute('type')",
                 id="cancel-without-a-type-is-a-submit"),
    pytest.param("soundcloud_consent_pl.html",
                 "(() => { const allow = document.querySelector('#submit_approval'); allow.removeAttribute('id');"
                 " allow.type = 'button'; document.querySelector('button:not([id])').id = 'submit_approval'; })()",
                 id="allow-id-on-cancel"),
    pytest.param("soundcloud_consent_pl.html",
                 "document.querySelector('.form-buttons').insertAdjacentHTML('beforeend', "
                 "'<input type=image alt=x>')", id="an-image-submit-too"),
    pytest.param("soundcloud_consent_pl.html",
                 "document.querySelector('main').append(document.querySelector('form').cloneNode(true))",
                 id="two-consent-forms"),
    pytest.param("soundcloud_consent_pl.html",
                 "document.body.insertAdjacentHTML('beforeend', '<button id=submit_approval>x</button>')",
                 id="a-second-allow-id"),
    pytest.param("soundcloud_consent_pl.html", "document.querySelector('#submit_approval').disabled = true",
                 id="disabled"),
])
def test_anything_but_one_allow_button_in_one_consent_form_is_refused(press, name, change):
    [result], clicks, submits = press(name, change)
    assert result["ok"] is False and result["code"] == "refused"
    assert clicks == [] and submits == []


def test_a_document_that_is_not_the_checked_url_is_refused(press):
    [result], clicks, submits = press("soundcloud_consent_pl.html", href=URL.replace("S256", "plain"))
    assert result["ok"] is False and clicks == [] and submits == []
