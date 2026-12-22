"""Run the unpacked extension's real worker removal command in sandboxed, offline Chromium.

Only the SoundCloud track document is fulfilled locally; every other request fails. The host
page script reconstructs More -> dropdown -> modal -> deselect from the captured fragments;
it is synthetic, not a recording of a signed-in session.
"""

import json
import time

import pytest
from cdp import ROOT, Browser, launch_for_extension

TRACK = "https://soundcloud.com/test-artist/test-track"
ACCOUNT = "https://soundcloud.com/konto-testowe"
DESTINATION = f"{ACCOUNT}/sets/test-set"
HOST = """<script>
addEventListener('DOMContentLoaded', () => {
  const $ = s => document.querySelector(s);
  const insert = (name, into = document.body) => into.append(document.getElementById(name).content.cloneNode(true));
  insert(document.documentElement.dataset.state, $('.addToPlaylistItem__actions'));
  const modal = $('.addToPlaylistTabs');
  modal.remove();
  insert('track-more');
  const more = $('.listenEngagement__actions .sc-button-more'), dropdown = $('#track-dropdown');
  more.classList.remove('sc-button-selected');
  dropdown.hidden = true;
  document.addEventListener('click', event => {
    const target = event.target.closest('button');
    window.report(target?.className ?? '');
    if (target === more) { more.classList.add('sc-button-selected'); dropdown.hidden = false; }
    else if (target === dropdown.querySelector('button')) document.body.append(modal);
    else if (target?.matches('.addToPlaylistButton')) {
      const actions = target.parentElement;
      target.remove();
      insert('unselected', actions);
    }
  }, true);
});
</script>"""


class RemovalBrowser(Browser):
    def __init__(self, process):
        super().__init__(process)
        self.held, self.clicks = [], []

    def paused(self, request, url):
        if url == TRACK and request["resourceType"] == "Document":
            self.held.append(request)  # answered once the page reports clicks
        else:
            self.refuse(request)

    def event(self, message):
        super().event(message)
        if message.get("method") == "Runtime.bindingCalled":
            self.clicks.append(message["params"]["payload"])


@pytest.fixture(scope="module")
def extension():
    with launch_for_extension("djd-ext-") as process:
        browser = RemovalBrowser(process)
        # Intercept external documents before startup. The worker's packaged JSON,
        # scripts and welcome page must still load from its own extension origin.
        browser.command("Fetch.enable", patterns=[{"urlPattern": "http://*"}, {"urlPattern": "https://*"}])
        session = browser.attach_worker(browser.load_extension())
        # A null port also occurs before the first connection. Wait for the real
        # missing-host disconnect, then install the stand-in in the same worker turn.
        browser.wait(session, """(() => {
            if (!missing || port !== null) return false;
            connect = () => {};
            port = { postMessage() {}, disconnect() {} };
            return true;
        })()""", "the isolated browser did not report a missing native host")
        yield browser, session


def run_removal(browser, worker, state, destination=DESTINATION):
    """Start the real command; attach a click reporter to its tab before its document, a row in `state`, loads."""
    fixture = (ROOT / "tests/fixtures/soundcloud_playlist_removal_modal.html").read_bytes()
    html = fixture.replace(b"<!doctype html>", f'<!doctype html><html data-state="{state}">'.encode(), 1) + HOST.encode()
    args = dict(track=TRACK, account=ACCOUNT, destination=destination)
    browser.clicks.clear()
    documents = 0
    tabs = {t["targetId"] for t in browser.command("Target.getTargets")["targetInfos"] if t["type"] == "page"}
    browser.evaluate(worker, f"""(() => {{
        globalThis.removalDone = false;
        globalThis.removal = removePlaylistTrack({json.dumps(args)}, {{ signal: new AbortController().signal }})
            .then(result => ({{ result }}), error => ({{ error: error.code }}))
            .finally(() => {{ removalDone = true; }});
    }})()""")
    deadline = time.monotonic() + 30
    while not browser.evaluate(worker, "removalDone"):
        assert time.monotonic() < deadline, "removal did not finish"
        if state == "unselected" and len(browser.clicks) == 2:  # both openers went out: only the row is left to wait for
            time.sleep(.5)  # a few more looks at it
            browser.evaluate(worker, "globalThis.realNow ??= Date.now, Date.now = () => realNow() + 20000, true")
        if browser.held:
            new = [t for t in browser.command("Target.getTargets")["targetInfos"]
                   if t["type"] == "page" and t["targetId"] not in tabs
                   and not t["url"].startswith("chrome-extension://")]  # the install's welcome tab can open late
            # Fetch can pause the first navigation before getTargets exposes its tab.
            # Keep the document paused until the click reporter is attached.
            if new:
                assert len(new) == 1
                page = browser.attach(new[0]["targetId"])
                browser.command("Runtime.enable", page)
                browser.command("Runtime.addBinding", page, name="report")
                documents += 1
                browser.fulfill(browser.held.pop(), html, "default-src 'none'; script-src 'unsafe-inline'")
        time.sleep(.05)
    assert not browser.held and documents == (destination == DESTINATION)
    assert not [t for t in browser.command("Target.getTargets")["targetInfos"] if t["url"] == TRACK]  # it closed its tab
    return browser.evaluate(worker, "removal"), browser.clicks


def test_worker_removes_with_one_row_click_in_its_own_tab(extension):
    outcome, clicks = run_removal(*extension, "selected")
    assert outcome == {"result": {"destination": DESTINATION}}
    assert len(clicks) == 3 and sum("addToPlaylistButton" in c for c in clicks) == 1


def test_worker_never_clicks_a_row_that_is_not_a_member(extension):
    outcome, clicks = run_removal(*extension, "unselected")
    assert outcome == {"error": "unconfirmed"}
    assert clicks == ["sc-button-more", "sc-button-addtoset moreActions__button"]


def test_worker_refuses_a_foreign_playlist_without_opening_a_tab(extension):
    assert run_removal(*extension, "selected", "https://soundcloud.com/someone/sets/x") == ({"error": "refused"}, [])


def test_playing_desktop_keeps_priority_while_reconnecting(extension):
    """An MV3 worker wakes before the native relay has replayed the app's snapshot."""
    browser, worker = extension
    outcome = browser.evaluate(worker, """(async () => {
        await api.storage.session.set({djdPlayer: {playing:true}});
        const state = {playing:true, target:"fixture"};
        players = async () => [{tab:{id:42}, state}];
        let calls = 0;
        inspectPlayer = async () => { calls++; return true; };
        const toggle = {action:"toggle", target:state.target};
        const read = await browserPlaying();
        const command = await browserPlaying(toggle);
        onMessage({event:"app-offline"});
        const offline = await browserPlaying(toggle);
        return {read, command, offline, calls};
    })()""")
    assert outcome == {"read": None, "command": None, "offline": True, "calls": 1}
