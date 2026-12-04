"""Run the unpacked extension's real worker removal command in sandboxed, offline Chromium.

Only the SoundCloud track document is fulfilled locally; every other request fails. The host
page script reconstructs More -> dropdown -> modal -> deselect from the captured fragments;
it is synthetic, not a recording of a signed-in session.
"""

import base64
import json
import os
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "dj_digger" / "webext" / "extension"
CHROMIUM = shutil.which("chromium") or shutil.which("chromium-browser")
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


class Browser:
    def __init__(self, process, page_html):
        self.process, self.page_html = process, page_html
        self.pending, self.serial, self.documents, self.paused, self.clicks = b"", 0, [], [], []

    def send(self, method, session=None, **params):
        self.serial += 1
        message = {"id": self.serial, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        self.process.stdin.write(json.dumps(message).encode() + b"\0")
        return self.serial

    def command(self, method, session=None, **params):
        wanted = self.send(method, session, **params)
        deadline = time.monotonic() + 30
        while True:
            while b"\0" not in self.pending:
                assert select.select([self.process.stdout], [], [], 5)[0] and time.monotonic() < deadline, method
                chunk = os.read(self.process.stdout.fileno(), 65536)
                assert chunk, f"Chromium exited during {method}"
                self.pending += chunk
            frame, self.pending = self.pending.split(b"\0", 1)
            message = json.loads(frame)
            if message.get("method") == "Fetch.requestPaused":
                request = message["params"]
                if request["request"]["url"] == TRACK and request["resourceType"] == "Document":
                    self.paused.append(request["requestId"])  # answered once the page reports clicks
                else:
                    self.send("Fetch.failRequest", requestId=request["requestId"], errorReason="BlockedByClient")
            elif message.get("method") == "Runtime.bindingCalled":
                self.clicks.append(message["params"]["payload"])
            elif message.get("id") == wanted:
                assert "error" not in message, (method, message["error"])
                return message["result"]

    def fulfill(self, request):
        self.documents.append(TRACK)
        self.send("Fetch.fulfillRequest", requestId=request, responseCode=200, responseHeaders=[
            {"name": "Content-Type", "value": "text/html; charset=utf-8"},
            {"name": "Content-Security-Policy", "value": "default-src 'none'; script-src 'unsafe-inline'"}],
            body=base64.b64encode(self.page_html).decode())

    def evaluate(self, session, expression):
        reply = self.command("Runtime.evaluate", session, expression=expression, awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in reply, reply["exceptionDetails"]
        return reply["result"].get("value")


@pytest.fixture
def extension(request):
    if not CHROMIUM or os.name != "posix":
        pytest.skip("requires Chromium with a POSIX debugging pipe")
    fixture = (ROOT / "tests/fixtures/soundcloud_playlist_removal_modal.html").read_bytes()
    state = getattr(request, "param", "selected")
    html = fixture.replace(b"<!doctype html>", f'<!doctype html><html data-state="{state}">'.encode(), 1) + HOST.encode()
    # A short profile path: Chromium's singleton socket path is length limited.
    profile = tempfile.mkdtemp(prefix="djd-ext-")
    # No user native-host manifests or browser state: a private HOME and XDG tree under the profile.
    env = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "DBUS_SESSION_BUS_ADDRESS")}
    env.update(HOME=profile, XDG_CONFIG_HOME=f"{profile}/config", XDG_CACHE_HOME=f"{profile}/cache",
               XDG_DATA_HOME=f"{profile}/data")
    with subprocess.Popen(
        ["sh", "-c", 'exec "$@" 3<&0 4>&1 </dev/null >/dev/null', "cdp", CHROMIUM,
         "--headless", "--remote-debugging-pipe", "--enable-unsafe-extension-debugging", "--no-first-run",
         "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND",
         "--proxy-server=http://127.0.0.1:9", f"--user-data-dir={profile}", "about:blank"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0, env=env,
    ) as process:
        browser = Browser(process, html)
        try:
            # Intercept external documents before startup. The worker's packaged JSON,
            # scripts and welcome page must still load from its own extension origin.
            browser.command("Fetch.enable", patterns=[{"urlPattern": "http://*"}, {"urlPattern": "https://*"}])
            try:
                identifier = browser.command("Extensions.loadUnpacked", path=str(EXTENSION))["id"]
            except AssertionError as error:
                pytest.skip(f"this Chromium cannot load an unpacked extension over CDP: {error}")
            worker = None
            for _ in range(100):
                worker = next((t for t in browser.command("Target.getTargets")["targetInfos"]
                               if t["type"] == "service_worker" and identifier in t["url"]), None)
                if worker:
                    break
                time.sleep(.05)
            assert worker, "extension worker did not start"
            session = browser.command("Target.attachToTarget", targetId=worker["targetId"], flatten=True)["sessionId"]
            for _ in range(100):  # the target can appear before background.js has run
                if browser.evaluate(session, "typeof ready !== 'undefined'"):
                    break
                time.sleep(.05)
            else:
                pytest.fail("the extension worker did not initialize")
            browser.evaluate(session, "ready.then(() => true)")
            # A null port also occurs before the first connection. Wait for the real
            # missing-host disconnect, then install the stand-in in the same worker turn.
            for _ in range(100):
                if browser.evaluate(session, """(() => {
                    if (!missing || port !== null) return false;
                    connect = () => {};
                    port = { postMessage() {}, disconnect() {} };
                    return true;
                })()"""):
                    break
                time.sleep(.05)
            else:
                pytest.fail("the isolated browser did not report a missing native host")
            yield browser, session
        finally:
            if process.poll() is None:
                process.kill()
            shutil.rmtree(profile, ignore_errors=True)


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
        if browser.paused:
            new = [t for t in browser.command("Target.getTargets")["targetInfos"]
                   if t["type"] == "page" and t["targetId"] not in tabs
                   and not t["url"].startswith("chrome-extension://")]  # the install's welcome tab can open late
            # Fetch can pause the first navigation before getTargets exposes its tab.
            # Keep the document paused until the click reporter is attached.
            if new:
                assert len(new) == 1
                page = browser.command("Target.attachToTarget", targetId=new[0]["targetId"], flatten=True)["sessionId"]
                browser.command("Runtime.enable", page)
                browser.command("Runtime.addBinding", page, name="report")
                browser.fulfill(browser.paused.pop())
        time.sleep(.05)
    assert not browser.paused, "the worker finished before its fixture tab became visible"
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
