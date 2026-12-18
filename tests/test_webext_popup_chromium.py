"""The unpacked extension's real popup and welcome page in sandboxed, offline Chromium.

Every language in ``_locales`` and both themes: the toolbar panel with every card showing fits
320 x 600 px without clipping a control, the welcome page never scrolls sideways, and neither page
asks the network for anything. The stored player state is synthetic; ``chrome.i18n.getMessage`` is
pointed at each language's own messages before the page's scripts run.
"""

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
LANGS = sorted(p.name for p in (EXTENSION / "_locales").iterdir())
MAX = 9007199254740991
# Every card at once, with long names: gates with the approval offer, the page's import, a huge job, Skip track.
PLAYER = dict(
    title="Midnight Groove (Extended Club Mix) [Remastered 2026 Edition] feat. Somebody",
    artist="DJ Example & The Very Long Collective Name", playing=True, position=83.0, duration=312.0,
    at=time.time(), seed=926833366, artwork="", colors=None, needs=12, skipToken="a" * 32,
    jobs=dict(busy=True, state="running", id="e" * 32, name="Opening failed pages in the browser",
              stage="Opening failed pages in the browser", label="Opening failed pages in the browser",
              done=1234567, total=MAX, unit="links", cancelled=False, cancellable=True),
)
LINKS = ["https://djdigger.app/", "https://github.com/fbialogrecki/dj-digger", "https://www.instagram.com/peregrin.bonheur/"]


class Browser:
    def __init__(self, process):
        self.process, self.pending, self.serial, self.requests = process, b"", 0, []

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
            if message.get("method") == "Fetch.requestPaused":  # nothing leaves this browser
                self.requests.append(message["params"]["request"]["url"])
                self.send("Fetch.failRequest", requestId=message["params"]["requestId"], errorReason="BlockedByClient")
            elif message.get("id") == wanted:
                assert "error" not in message, (method, message["error"])
                return message["result"]

    def evaluate(self, session, expression):
        reply = self.command("Runtime.evaluate", session, expression=expression, awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in reply, reply["exceptionDetails"]
        return reply["result"].get("value")

    def wait(self, session, expression, what):
        for _ in range(200):
            if self.evaluate(session, expression):
                return
            time.sleep(.025)
        pytest.fail(what() if callable(what) else what)


@pytest.fixture(scope="module")
def extension():
    if not CHROMIUM or os.name != "posix":
        pytest.skip("requires Chromium with a POSIX debugging pipe")
    profile = tempfile.mkdtemp(prefix="djd-pop-")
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
        browser = Browser(process)
        try:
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
            browser.wait(session, "typeof ready !== 'undefined'", "the extension worker did not initialize")
            browser.evaluate(session, "ready.then(() => true)")
            # No native host here: once that is reported, the worker stops retrying, and a retry it already
            # scheduled can no longer overwrite the state the tests store (djdTestSet).
            browser.wait(session, "missing && port === null && (connect = () => {}, true)", "no missing-host report")
            browser.evaluate(session, """(() => {
                globalThis.djdTestSet = api.storage.session.set.bind(api.storage.session);
                Object.defineProperty(api.storage.session, "set", { value: () => Promise.resolve() });
                return true;
            })()""")
            yield browser, session, identifier
        finally:
            if process.poll() is None:
                process.kill()
            shutil.rmtree(profile, ignore_errors=True)


def messages(lang):
    def read(name):
        return json.loads((EXTENSION / "_locales" / name / "messages.json").read_text(encoding="utf-8"))
    return {**read("en"), **read(lang)}


def open_page(browser, url, lang, dark, width, height, prelude=""):
    # Start in the extension's own origin: a process swap on the way from about:blank can drop the prelude.
    target = browser.command("Target.createTarget", url=url.rsplit("/", 1)[0] + "/icons/icon-16.png")["targetId"]
    page = browser.command("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
    browser.command("Page.enable", page)
    browser.wait(page, "document.readyState === 'complete' && location.protocol === 'chrome-extension:'", "the tab did not open")
    browser.command("Emulation.setDeviceMetricsOverride", page, width=width, height=height, deviceScaleFactor=1, mobile=False)
    browser.command("Emulation.setEmulatedMedia", page, features=[{"name": "prefers-color-scheme", "value": "dark" if dark else "light"}])
    script = "globalThis.djdPrelude = true;" + prelude
    if lang:  # else the browser's own catalogue
        script += f"const djdMessages = {json.dumps(messages(lang))};" \
                  "Object.defineProperty(chrome.i18n, 'getMessage', {value: (k) => djdMessages[k]?.message ?? ''});"
    browser.command("Page.addScriptToEvaluateOnNewDocument", page, source=script)
    browser.command("Page.navigate", page, url=url)
    browser.wait(page, "globalThis.djdPrelude === true && document.readyState !== 'loading'", "the prelude did not run")
    return target, page


@pytest.mark.parametrize("dark", [True, False], ids=["dark", "light"])
@pytest.mark.parametrize("lang", LANGS)
def test_the_popup_fits_with_every_card_in_every_language(extension, lang, dark):
    browser, worker, identifier = extension
    pair = ["#b8286a", "#3a5fd6", "#ff2fa8", "#1e9bff"] if dark else ["#ff2187", "#4d77ff", "#ff0094", "#42b1ff"]
    state = dict(PLAYER, colors=pair, dark=dark, at=time.time())
    browser.evaluate(worker, f"djdTestSet({{djdPlayer: {json.dumps(state)}, djdStatus: {{connected: true}}}}).then(() => true)")
    # The panel opened over a SoundCloud playlist: the background still decides what the URL is.
    over = "chrome.tabs.query = async () => [{url: 'https://soundcloud.com/someone/sets/a-set'}];"
    target, page = open_page(browser, f"chrome-extension://{identifier}/popup.html", lang, dark, 320, 600, over)
    try:
        browser.wait(page, "['gates', 'import', 'job', 'skipTrack', 'consentButton'].every(id => !document.getElementById(id)?.hidden)",
                     lambda: "not every card showed: " + json.dumps(browser.evaluate(page, "[...document.querySelectorAll('main > *, #consentButton')].filter(e => e.hidden).map(e => e.id)")))
        result = browser.evaluate(page, """(() => {
          const main = document.getElementById("panel"), shown = (e) => e.getClientRects().length > 0;
          const visible = [...main.querySelectorAll("*")].filter(shown);
          return {
            height: main.getBoundingClientRect().height, size: main.dataset.size, lang: document.documentElement.lang,
            theme: document.documentElement.dataset.theme, width: document.documentElement.scrollWidth,
            outside: visible.filter((e) => e.getBoundingClientRect().right > 320.5 || e.getBoundingClientRect().left < -0.5).map((e) => e.id || e.className || e.tagName),
            clipped: [...main.querySelectorAll("button")].filter(shown).filter((b) => b.scrollWidth > b.clientWidth + 1 || b.scrollHeight > b.clientHeight + 1).map((b) => b.id),
            untranslated: [...document.querySelectorAll("[data-i18n]")].filter((e) => !e.textContent.trim()).map((e) => e.dataset.i18n),
            job: document.getElementById("jobLabel").textContent, count: document.getElementById("jobCount").textContent,
          };
        })()""")
    finally:
        browser.command("Target.closeTarget", targetId=target)
    assert result["lang"] == messages(lang)["locale"]["message"]
    assert result["theme"] == ("dark" if dark else "light")
    assert result["height"] <= 600, result
    assert result["width"] <= 320, result
    assert result["outside"] == [] and result["clipped"] == [], result
    assert result["untranslated"] == []
    assert result["job"] == messages(lang)["job_opening_failed_pages_in_the_browser"]["message"]
    assert "9" in result["count"] and "/" in result["count"], result["count"]  # 2^53 - 1, grouped for the language
    assert browser.requests == []


@pytest.mark.parametrize("width", [1280, 360])
@pytest.mark.parametrize("dark", [True, False], ids=["dark", "light"])
@pytest.mark.parametrize("lang", LANGS)
def test_the_welcome_page_reads_in_every_language_without_sideways_scrolling(extension, lang, dark, width):
    browser, worker, identifier = extension
    browser.evaluate(worker, "djdTestSet({djdPlayer: null, djdStatus: {connected: false, missing: true}}).then(() => true)")
    target, page = open_page(browser, f"chrome-extension://{identifier}/welcome.html", lang, dark, width, 900)
    try:
        browser.wait(page, "document.readyState === 'complete' && !!document.getElementById('access').textContent", "the status never rendered")
        result = browser.evaluate(page, """(() => ({
          width: document.documentElement.scrollWidth, inner: innerWidth, lang: document.documentElement.lang,
          links: [...document.querySelectorAll(".links a")].map((a) => [a.href, a.target, a.rel, a.textContent.trim()]),
          install: !document.getElementById("install").hidden, link: document.getElementById("link").textContent,
          untranslated: [...document.querySelectorAll("[data-i18n]")].filter((e) => !e.textContent.trim()).map((e) => e.dataset.i18n),
          dark: getComputedStyle(document.body).color === "rgb(236, 236, 239)",
        }))()""")
    finally:
        browser.command("Target.closeTarget", targetId=target)
    assert result["width"] <= result["inner"], result
    assert result["lang"] == messages(lang)["locale"]["message"]
    assert [link[0] for link in result["links"]] == LINKS
    assert all(link[1] == "_blank" and link[2] == "noopener noreferrer" and link[3] for link in result["links"])
    assert result["install"] and result["link"] == messages(lang)["w_link_missing"]["message"]
    assert result["untranslated"] == []
    assert result["dark"] == dark
    assert browser.requests == []


def test_the_popup_reads_the_browsers_own_catalogue(extension):
    """No stand-in: the packaged _locales through the real chrome.i18n, in the browser's language."""
    browser, worker, identifier = extension
    state = dict(PLAYER, colors=["#b8286a", "#3a5fd6", "#ff2fa8", "#1e9bff"], dark=True, at=time.time())
    browser.evaluate(worker, f"djdTestSet({{djdPlayer: {json.dumps(state)}, djdStatus: {{connected: true}}}}).then(() => true)")
    target, page = open_page(browser, f"chrome-extension://{identifier}/popup.html", None, True, 320, 600)
    try:
        browser.wait(page, "!document.getElementById('gates').hidden", "the gates never showed")
        ui = browser.evaluate(page, "chrome.i18n.getUILanguage()")
        result = browser.evaluate(page, """({lang: document.documentElement.lang, open: document.getElementById("gatesOpen").textContent,
          gates: document.getElementById("gatesText").textContent})""")
    finally:
        browser.command("Target.closeTarget", targetId=target)
    lang = ui.split("-")[0] if ui.split("-")[0] in LANGS else "en"
    assert result["lang"] == lang
    assert result["open"] == messages(lang)["gates_open"]["message"]
    assert result["gates"] == messages(lang)["gates_waiting"]["message"].replace("{n}", "12")


def key(browser, page, name):
    code = {"Tab": 9, "Enter": 13}[name]
    for kind in ("rawKeyDown", "char", "keyUp") if name == "Enter" else ("rawKeyDown", "keyUp"):
        browser.command("Input.dispatchKeyEvent", page, type=kind, key=name, code=name, windowsVirtualKeyCode=code,
                        **({"text": "\r"} if kind == "char" else {}))


def test_the_desktop_wins_and_the_panel_works_from_the_keyboard_with_the_real_worker(extension):
    """The MV3 worker woken without the relay's replay (its desktop is null) still reads the stored player
    as playing: it hides a playing SoundCloud tab, and the panel shows the app even over a remembered
    SoundCloud source. The controls take Tab in reading order, and Enter on Skip track goes through the
    worker, which refuses it here (no app behind it): the panel says so and keeps the focus on the button,
    which comes back. Once the app pauses, the playing tab takes the panel."""
    browser, worker, identifier = extension
    state = dict(PLAYER, colors=["#b8286a", "#3a5fd6", "#ff2fa8", "#1e9bff"], dark=True, at=time.time())
    assert browser.evaluate(worker, "desktop") is None
    # A playing SoundCloud tab without loading SoundCloud: the worker's own tab scan answers with it.
    tab = dict(source="soundcloud", target="sc:1", startedAt=1, title="Tab Track", artist="Tab Artist", artwork="",
               playing=True, duration=200.0, seekable=True, position=10.0, at=time.time(), canToggle=True,
               canPrev=True, canNext=True)
    browser.evaluate(worker, f"(globalThis.djdPlayers = players, players = async () => [{{tab: {{id: 7, active: true}},"
                             f" state: {json.dumps(tab)}}}], true)")
    browser.evaluate(worker, f"djdTestSet({{djdPlayer: {json.dumps(state)}, djdStatus: {{connected: true}},"
                             " djdPanelSource: 'soundcloud'}).then(() => true)")
    over = "chrome.tabs.query = async () => [{url: 'https://soundcloud.com/someone/sets/a-set'}];"
    target, page = open_page(browser, f"chrome-extension://{identifier}/popup.html", "en", True, 320, 600, over)
    en = messages("en")
    try:
        browser.wait(page, "!document.getElementById('importButton').hidden && !document.getElementById('skipTrack').hidden",
                     "the panel never showed the import and Skip track")
        playing = browser.evaluate(page, "chrome.runtime.sendMessage({op: 'browser-playing'})")
        shown = browser.evaluate(page, """({source: document.getElementById("source").dataset.source,
          name: document.getElementById("sourceName").textContent, title: document.getElementById("title").textContent,
          link: document.getElementById("linkText").textContent, state: document.getElementById("link").dataset.state})""")
        browser.command("Page.bringToFront", page)
        order = []
        for _ in range(11):
            key(browser, page, "Tab")
            order.append(browser.evaluate(page, "document.activeElement.id"))
        while browser.evaluate(page, "document.activeElement.id") != "skipTrack":
            key(browser, page, "Tab")
        key(browser, page, "Enter")
        browser.wait(page, "document.getElementById('notice').textContent !== ''", "Enter on Skip track did nothing")
        refused = browser.evaluate(page, """({notice: document.getElementById("notice").textContent,
          held: document.getElementById("skipTrack").getAttribute("aria-disabled"), focus: document.activeElement.id})""")
        browser.wait(page, "!document.getElementById('skipTrack').hasAttribute('aria-disabled')", "Skip track never came back")
        again = browser.evaluate(page, "document.activeElement.id")
        browser.evaluate(worker, f"djdTestSet({{djdPlayer: {json.dumps(dict(state, playing=False))}}}).then(() => true)")
        browser.wait(page, "document.getElementById('source').dataset.source === 'soundcloud'", "the playing tab never took over")
        paused = browser.evaluate(page, """({title: document.getElementById("title").textContent,
          name: document.getElementById("sourceName").textContent, skip: document.getElementById("skipTrack").hidden})""")
        paused["tab"] = browser.evaluate(page, "chrome.runtime.sendMessage({op: 'browser-playing'}).then((t) => t?.title)")
        gone = []
        for status, text in (({"connected": True}, "link_closed"), ({"connected": False, "missing": True}, "link_missing"),
                             ({"connected": False, "error": "relay gone"}, "link_offline")):
            browser.evaluate(worker, f"djdTestSet({{djdPlayer: null, djdStatus: {json.dumps(status)}}}).then(() => true)")
            browser.wait(page, f"document.getElementById('linkText').textContent === {json.dumps(en[text]['message'])}",
                         lambda text=text: f"{text}: " + browser.evaluate(page, "document.getElementById('linkText').textContent"))
            gone.append(browser.evaluate(page, """[document.getElementById("source").hidden ? "" : document.getElementById("source").dataset.source, document.getElementById("skipTrack").hidden,
              !document.getElementById("install").hidden, document.getElementById("link").title]"""))
    finally:
        browser.evaluate(worker, "(players = globalThis.djdPlayers, true)")
        browser.command("Target.closeTarget", targetId=target)
    assert playing is None
    assert shown == {"source": "desktop", "name": "dj-digger", "title": PLAYER["title"],
                     "link": en["link_running"]["message"], "state": "ok"}
    assert order == ["gatesOpen", "gatesSkip", "consentButton", "importButton", "record", "seek",
                     "prev", "toggle", "next", "skipTrack", "cancel"], order
    assert refused == {"notice": en["skip_failed"]["message"], "held": "true", "focus": "skipTrack"}
    assert again == "skipTrack"
    assert paused == {"title": "Tab Track", "name": "SoundCloud", "skip": True, "tab": "Tab Track"}
    # Closed, not installed (with the download offer), no link (its reason on hover); the tab plays on, no Skip track.
    assert gone == [["soundcloud", True, False, ""], ["soundcloud", True, True, ""], ["soundcloud", True, False, "relay gone"]]
    assert browser.requests == []


def test_cancel_names_the_job_the_press_began_on_in_real_chromium(extension):
    """Real pointer and key events: a job replaced between press and release is not cancelled, nor the one
    that replaced it; a whole click or Enter sends the shown job's id once. The panel's messages are recorded
    before the worker, which here has no app to pass them to."""
    browser, worker, identifier = extension
    first, second = "1" * 32, "2" * 32
    def store(op, done):
        state = dict(PLAYER, at=time.time(), jobs=dict(PLAYER["jobs"], id=op, done=done, total=9, unit="files"))
        browser.evaluate(worker, f"djdTestSet({{djdPlayer: {json.dumps(state)}, djdStatus: {{connected: true}}}}).then(() => true)")
        browser.wait(page, f"document.getElementById('jobCount').textContent.startsWith('Files: {done} /')", f"job {done} never showed")
    record = """const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime); globalThis.djdSent = [];
      chrome.runtime.sendMessage = (m) => (m?.op === "cancel" && djdSent.push(m), djdSend(m));"""
    browser.evaluate(worker, "djdTestSet({djdPlayer: null, djdStatus: {connected: true}}).then(() => true)")
    target, page = open_page(browser, f"chrome-extension://{identifier}/popup.html", "en", True, 320, 600, record)
    def mouse(kind):
        box = browser.evaluate(page, "(({x, y, width, height}) => [x + width / 2, y + height / 2])(document.getElementById('cancel').getBoundingClientRect())")
        browser.command("Input.dispatchMouseEvent", page, type=kind, x=box[0], y=box[1], button="left", clickCount=1)
    def space(kind):
        browser.command("Input.dispatchKeyEvent", page, type=kind, key=" ", code="Space", windowsVirtualKeyCode=32,
                        **({"text": " "} if kind == "char" else {}))
    sent = lambda: browser.evaluate(page, "djdSent")  # noqa: E731
    try:
        browser.command("Page.bringToFront", page)
        store(first, 1)
        mouse("mousePressed")
        store(second, 2)
        mouse("mouseReleased")
        time.sleep(.2)
        stale_pointer = sent()
        browser.evaluate(page, "(document.getElementById('cancel').focus(), true)")
        space("rawKeyDown")
        space("char")
        store(first, 3)
        space("keyUp")
        time.sleep(.2)
        stale_key = sent()
        mouse("mousePressed")
        mouse("mouseReleased")
        browser.wait(page, "djdSent.length === 1", "a whole click sent nothing")
        held = browser.evaluate(page, "document.getElementById('cancel').getAttribute('aria-disabled')")
        mouse("mousePressed")
        mouse("mouseReleased")
        store(second, 4)
        key(browser, page, "Enter")
        browser.wait(page, "djdSent.length === 2", "Enter sent nothing")
        time.sleep(.2)
        result = sent()
    finally:
        browser.command("Target.closeTarget", targetId=target)
    assert stale_pointer == [] and stale_key == []
    assert held == "true"
    assert result == [{"op": "cancel", "operationId": first}, {"op": "cancel", "operationId": second}]
    assert browser.requests == []
