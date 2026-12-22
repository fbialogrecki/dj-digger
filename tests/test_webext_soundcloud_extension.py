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
    def __init__(self, process, page_html):
        super().__init__(process)
        self.page_html, self.documents, self.held, self.clicks = page_html, [], [], []

    def paused(self, request, url):
        if url == TRACK and request["resourceType"] == "Document":
            self.held.append(request)  # answered once the page reports clicks
        else:
            self.refuse(request)

    def event(self, message):
        super().event(message)
        if message.get("method") == "Runtime.bindingCalled":
            self.clicks.append(message["params"]["payload"])


@pytest.fixture
def extension(request):
    fixture = (ROOT / "tests/fixtures/soundcloud_playlist_removal_modal.html").read_bytes()
    state = getattr(request, "param", "selected")
    html = fixture.replace(b"<!doctype html>", f'<!doctype html><html data-state="{state}">'.encode(), 1) + HOST.encode()
    with launch_for_extension("djd-ext-") as process:
        browser = RemovalBrowser(process, html)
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


def run_removal(browser, worker, args):
    """Start the real command; attach a click reporter to its tab before its document loads."""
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
                browser.documents.append(TRACK)
                browser.fulfill(browser.held.pop(), browser.page_html, "default-src 'none'; script-src 'unsafe-inline'")
        time.sleep(.05)
    assert not browser.held, "the worker finished before its fixture tab became visible"
    return browser.evaluate(worker, "removal"), browser.clicks


@pytest.mark.parametrize("extension", ["selected"], indirect=True)
def test_worker_removes_with_one_row_click_in_its_own_tab(extension):
    browser, worker = extension
    outcome, clicks = run_removal(browser, worker, dict(track=TRACK, account=ACCOUNT, destination=DESTINATION))
    assert outcome == {"result": {"destination": DESTINATION}}
    assert len(clicks) == 3 and sum("addToPlaylistButton" in c for c in clicks) == 1
    assert browser.documents == [TRACK]
    tabs = [t for t in browser.command("Target.getTargets")["targetInfos"] if t["url"] == TRACK]
    assert tabs == []  # the command closed its tab


@pytest.mark.parametrize("extension", ["unselected"], indirect=True)
def test_worker_never_clicks_a_row_that_is_not_a_member(extension):
    browser, worker = extension
    outcome, clicks = run_removal(browser, worker, dict(track=TRACK, account=ACCOUNT, destination=DESTINATION))
    assert outcome == {"error": "unconfirmed"}
    assert browser.documents == [TRACK]
    assert clicks == ["sc-button-more", "sc-button-addtoset moreActions__button"]


@pytest.mark.parametrize("extension", ["selected"], indirect=True)
def test_worker_refuses_a_foreign_playlist_without_opening_a_tab(extension):
    browser, worker = extension
    outcome, clicks = run_removal(browser, worker, dict(track=TRACK, account=ACCOUNT,
                                                        destination="https://soundcloud.com/someone/sets/x"))
    assert outcome == {"error": "refused"} and clicks == [] and browser.documents == []
