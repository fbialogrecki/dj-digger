"""The unpacked extension's real popup and welcome page in sandboxed, offline Chromium.

Every language in ``_locales`` and both themes: the toolbar panel with every card showing fits
320 x 600 px without clipping a control, and the browser's own toolbar container on a short screen,
the welcome page never scrolls sideways, and neither page asks the network for anything. The stored player state is synthetic; ``chrome.i18n.getMessage`` is
pointed at each language's own messages before the page's scripts run.
"""

import json
import time
from contextlib import contextmanager

import pytest
from cdp import EXTENSION, Browser, launch_for_extension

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
PAIR = ["#b8286a", "#3a5fd6", "#ff2fa8", "#1e9bff"]
# A pair the app may send that is too pale to ring a focused control with.
PALE = ["#ffd6ea", "#d6e0ff", "#ffe0f4", "#e0f2ff"]
SET = "https://soundcloud.com/someone/sets/a-set"
LINKS = ["https://djdigger.app/", "https://github.com/fbialogrecki/dj-digger", "https://www.instagram.com/peregrin.bonheur/"]


class PanelBrowser(Browser):
    def __init__(self, process):
        super().__init__(process)
        self.pages = {}  # url -> a synthetic document served in place of the network

    def paused(self, request, url):
        if url in self.pages:
            self.fulfill(request, self.pages[url])
        else:
            self.requests.append(url)
            self.refuse(request)


@pytest.fixture(scope="module")
def extension():
    # A short screen: the toolbar test needs one.
    with launch_for_extension("djd-pop-", "--screen-info={800x600}") as process:
        browser = PanelBrowser(process)
        browser.command("Fetch.enable", patterns=[{"urlPattern": "http://*"}, {"urlPattern": "https://*"}])
        identifier = browser.load_extension()
        session = browser.attach_worker(identifier)
        # No native host here: once that is reported, the worker stops retrying, and a retry it already
        # scheduled can no longer overwrite the state the tests store (djdTestSet).
        browser.wait(session, "missing && port === null && (connect = () => {}, true)", "no missing-host report")
        browser.evaluate(session, """(() => {
            globalThis.djdTestSet = api.storage.session.set.bind(api.storage.session);
            Object.defineProperty(api.storage.session, "set", { value: () => Promise.resolve() });
            return true;
        })()""")
        yield browser, session, identifier


def messages(lang):
    def read(name):
        return json.loads((EXTENSION / "_locales" / name / "messages.json").read_text(encoding="utf-8"))
    return {**read("en"), **read(lang)}


def longest_job(lang):
    """The language's longest job or stage name, as the app's machine key that popup.js jobName translates."""
    return max((k for k in messages(lang) if k.startswith("job_")), key=lambda k: len(messages(lang)[k]["message"]))[4:]


def open_page(browser, url, lang, dark, width, height, prelude=""):
    # Start in the extension's own origin: a process swap on the way from about:blank can drop the prelude.
    target = browser.command("Target.createTarget", url=url.rsplit("/", 1)[0] + "/icons/icon-16.png")["targetId"]
    page = browser.attach(target)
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


@pytest.fixture
def panel(extension):
    """Opens one of the extension's own pages. They close after the test, which must have asked the network for nothing."""
    browser, _worker, identifier = extension
    opened = []

    def show(name="popup.html", lang="en", dark=True, width=320, height=600, prelude=""):
        target, page = open_page(browser, f"chrome-extension://{identifier}/{name}", lang, dark, width, height, prelude)
        opened.append(target)
        return page

    yield show
    for target in opened:
        browser.command("Target.closeTarget", targetId=target)
    assert browser.requests == []


def store_player(browser, worker, player, **status):
    """The app's player state and the link's status (connected when not given), as the worker stores them."""
    stored = json.dumps(dict(djdPlayer=player, djdStatus=status or dict(connected=True)))
    browser.evaluate(worker, f"djdTestSet({stored}).then(() => true)")


@pytest.mark.parametrize("dark", [True, False], ids=["dark", "light"])
@pytest.mark.parametrize("lang", LANGS)
def test_the_popup_fits_with_every_card_in_every_language(extension, panel, lang, dark):
    browser, worker, _ = extension
    pair = PAIR if dark else ["#ff2187", "#4d77ff", "#ff0094", "#42b1ff"]
    stage = longest_job(lang)  # it wraps beside Cancel: the tallest job card
    state = dict(PLAYER, colors=pair, dark=dark, at=time.time(), jobs=dict(PLAYER["jobs"], stage=stage, label=stage))
    store_player(browser, worker, state)
    # The panel opened over a SoundCloud playlist: the background still decides what the URL is.
    over = "chrome.tabs.query = async () => [{url: 'https://soundcloud.com/someone/sets/a-set'}];"
    page = panel(lang=lang, dark=dark, prelude=over)
    browser.wait(page, "['gates', 'import', 'job', 'skipTrack', 'consentButton'].every(id => !document.getElementById(id)?.hidden)",
                 lambda: "not every card showed: " + json.dumps(browser.evaluate(page, "[...document.querySelectorAll('main > *, #consentButton')].filter(e => e.hidden).map(e => e.id)")))
    browser.evaluate(page, "(say(t('skip_unconfirmed')), true)")  # the longest skip notice, under every card
    result = browser.evaluate(page, """(() => {
      const main = document.getElementById("panel"), shown = (e) => e.getClientRects().length > 0;
      const visible = [...main.querySelectorAll("*")].filter(shown);
      return {
        height: main.getBoundingClientRect().height, size: main.dataset.size, lang: document.documentElement.lang,
        theme: document.documentElement.dataset.theme, width: document.documentElement.scrollWidth,
        outside: visible.filter((e) => e.getBoundingClientRect().right > 320.5 || e.getBoundingClientRect().left < -0.5).map((e) => e.id || e.className || e.tagName),
        notice: document.getElementById("notice").textContent.replaceAll("\\u2060", ""),  // the name's word joiner
        nameLines: (() => {  // "dj-digger" in the notice never breaks at its hyphen
          const text = document.getElementById("notice").firstChild, at = text.data.indexOf("dj-\\u2060digger"), name = document.createRange();
          name.setStart(text, at);
          name.setEnd(text, at + 10);
          return new Set([...name.getClientRects()].map((box) => Math.round(box.top))).size;
        })(),
        clipped: [...main.querySelectorAll("button, #notice")].filter(shown).filter((b) => b.scrollWidth > b.clientWidth + 1 || b.scrollHeight > b.clientHeight + 1).map((b) => b.id),
        untranslated: [...document.querySelectorAll("[data-i18n]")].filter((e) => !e.textContent.trim()).map((e) => e.dataset.i18n),
        job: document.getElementById("jobLabel").textContent, count: document.getElementById("jobCount").textContent,
      };
    })()""")
    assert result["lang"] == messages(lang)["locale"]["message"]
    assert result["theme"] == ("dark" if dark else "light")
    assert result["height"] <= 600, result
    assert result["width"] <= 320, result
    assert result["outside"] == [] and result["clipped"] == [], result
    assert result["notice"] == messages(lang)["skip_unconfirmed"]["message"] and result["nameLines"] == 1, result
    assert result["untranslated"] == []
    assert result["job"] == messages(lang)["job_" + stage]["message"]
    assert "9" in result["count"] and "/" in result["count"], result["count"]  # 2^53 - 1, grouped for the language


@pytest.mark.parametrize("width", [1280, 360])
@pytest.mark.parametrize("dark", [True, False], ids=["dark", "light"])
@pytest.mark.parametrize("lang", LANGS)
def test_the_welcome_page_reads_in_every_language_without_sideways_scrolling(extension, panel, lang, dark, width):
    browser, worker, _ = extension
    store_player(browser, worker, None, connected=False, missing=True)
    page = panel("welcome.html", lang=lang, dark=dark, width=width, height=900)
    browser.wait(page, "document.readyState === 'complete' && !!document.getElementById('access').textContent", "the status never rendered")
    result = browser.evaluate(page, """(() => ({
      width: document.documentElement.scrollWidth, inner: innerWidth, lang: document.documentElement.lang,
      links: [...document.querySelectorAll(".links a")].map((a) => [a.href, a.target, a.rel, a.textContent.trim()]),
      install: !document.getElementById("install").hidden, link: document.getElementById("link").textContent,
      untranslated: [...document.querySelectorAll("[data-i18n]")].filter((e) => !e.textContent.trim()).map((e) => e.dataset.i18n),
      dark: getComputedStyle(document.body).color === "rgb(236, 236, 239)",
    }))()""")
    assert result["width"] <= result["inner"], result
    assert result["lang"] == messages(lang)["locale"]["message"]
    assert [link[0] for link in result["links"]] == LINKS
    assert all(link[1] == "_blank" and link[2] == "noopener noreferrer" and link[3] for link in result["links"])
    assert result["install"] and result["link"] == messages(lang)["w_link_missing"]["message"]
    assert result["untranslated"] == []
    assert result["dark"] == dark


@pytest.mark.parametrize("width", [360, 510, 800])
def test_the_welcome_record_sits_centred_below_the_status_on_a_narrow_page(extension, panel, width):
    """In one column (Firefox's narrowest options tab is 510 px) the record sits below the status card, centred in
    the text column they share."""
    browser, worker, _ = extension
    store_player(browser, worker, None)
    page = panel("welcome.html", width=width, height=900)
    browser.wait(page, "document.readyState === 'complete' && !!document.getElementById('access').textContent", "the status never rendered")
    box = browser.evaluate(page, """(() => { const r = (s) => document.querySelector(s).getBoundingClientRect();
      return {deck: [r(".deck").left, r(".deck").right], column: [r(".hero").left, r(".hero").right], status: r(".status").bottom, top: r(".deck").top}; })()""")
    left, right = box["deck"][0] - box["column"][0], box["column"][1] - box["deck"][1]
    assert abs(left - right) <= 1 and box["top"] >= box["status"], box


def test_the_popup_reads_the_browsers_own_catalogue(extension, panel):
    """No stand-in: the packaged _locales through the real chrome.i18n, in the browser's language."""
    browser, worker, _ = extension
    state = dict(PLAYER, colors=PAIR, dark=True, at=time.time())
    store_player(browser, worker, state)
    page = panel(lang=None)
    browser.wait(page, "!document.getElementById('gates').hidden", "the gates never showed")
    ui = browser.evaluate(page, "chrome.i18n.getUILanguage()")
    result = browser.evaluate(page, """({lang: document.documentElement.lang, open: document.getElementById("gatesOpen").textContent,
      gates: document.getElementById("gatesText").textContent})""")
    lang = ui.split("-")[0] if ui.split("-")[0] in LANGS else "en"
    assert result["lang"] == lang
    assert result["open"] == messages(lang)["gates_open"]["message"]
    assert result["gates"] == messages(lang)["gates_waiting"]["message"].replace("{n}", "12")


def key(browser, page, name):
    code = {"Tab": 9, "Enter": 13, "ArrowRight": 39}[name]
    for kind in ("rawKeyDown", "char", "keyUp") if name == "Enter" else ("rawKeyDown", "keyUp"):
        browser.command("Input.dispatchKeyEvent", page, type=kind, key=name, code=name, windowsVirtualKeyCode=code,
                        **({"text": "\r"} if kind == "char" else {}))


def test_the_desktop_wins_and_the_panel_works_from_the_keyboard_with_the_real_worker(extension, panel):
    """The MV3 worker woken without the relay's replay (its desktop is null) still reads the stored player
    as playing: it hides a playing SoundCloud tab, and the panel shows the app even over a remembered
    SoundCloud source. The controls take Tab in reading order, and Enter on Skip track goes through the
    worker, which refuses it here (no app behind it): the panel says so and keeps the focus on the button,
    which comes back. Once the app pauses, the playing tab takes the panel."""
    browser, worker, _ = extension
    state = dict(PLAYER, colors=PAIR, dark=True, at=time.time())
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
    page = panel(prelude=over)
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
          name: document.getElementById("sourceName").textContent, skip: document.getElementById("skipTrack").hidden,
          focus: document.activeElement.id})""")
        paused["tab"] = browser.evaluate(page, "chrome.runtime.sendMessage({op: 'browser-playing'}).then((t) => t?.title)")
        gone = []
        for status, text in (({"connected": True}, "link_closed"), ({"connected": False, "missing": True}, "link_missing"),
                             ({"connected": False, "error": "relay gone"}, "link_offline")):
            store_player(browser, worker, None, **status)
            browser.wait(page, f"document.getElementById('linkText').textContent === {json.dumps(en[text]['message'])}",
                         lambda text=text: f"{text}: " + browser.evaluate(page, "document.getElementById('linkText').textContent"))
            gone.append(browser.evaluate(page, """[document.getElementById("source").hidden ? "" : document.getElementById("source").dataset.source, document.getElementById("skipTrack").hidden,
              !document.getElementById("install").hidden, document.getElementById("link").title]"""))
    finally:
        browser.evaluate(worker, "(players = globalThis.djdPlayers, true)")
    assert playing is None
    assert shown == {"source": "desktop", "name": "dj-digger", "title": PLAYER["title"],
                     "link": en["link_running"]["message"], "state": "ok"}
    assert order == ["gatesOpen", "gatesSkip", "consentButton", "importButton", "record", "seek",
                     "prev", "toggle", "next", "skipTrack", "cancel"], order
    assert refused == {"notice": en["skip_failed"]["message"], "held": "true", "focus": "skipTrack"}
    assert again == "skipTrack"
    # Skip track went away under the focus: the seek bar, which a stray Enter leaves alone, keeps the keyboard.
    assert paused == {"title": "Tab Track", "name": "SoundCloud", "skip": True, "tab": "Tab Track", "focus": "seek"}
    # Closed, not installed (with the download offer), no link (its reason on hover); the tab plays on, no Skip track.
    assert gone == [["soundcloud", True, False, ""], ["soundcloud", True, True, ""], ["soundcloud", True, False, "relay gone"]]


def test_cancel_names_the_job_the_press_began_on_in_real_chromium(extension, panel):
    """Real pointer and key events: a job replaced between press and release is not cancelled, nor the one
    that replaced it; a whole click or Enter sends the shown job's id once. The panel's messages are recorded
    before the worker, which here has no app to pass them to."""
    browser, worker, _ = extension
    first, second = "1" * 32, "2" * 32
    def store(op, done):
        state = dict(PLAYER, at=time.time(), jobs=dict(PLAYER["jobs"], id=op, done=done, total=9, unit="files"))
        store_player(browser, worker, state)
        browser.wait(page, f"document.getElementById('jobCount').textContent.startsWith('Files: {done} /')", f"job {done} never showed")
    record = """const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime); globalThis.djdSent = [];
      chrome.runtime.sendMessage = (m) => (m?.op === "cancel" && djdSent.push(m), djdSend(m));"""
    store_player(browser, worker, None)
    page = panel(prelude=record)
    def mouse(kind):
        box = browser.evaluate(page, "(({x, y, width, height}) => [x + width / 2, y + height / 2])(document.getElementById('cancel').getBoundingClientRect())")
        browser.command("Input.dispatchMouseEvent", page, type=kind, x=box[0], y=box[1], button="left", clickCount=1)
    def space(kind):
        browser.command("Input.dispatchKeyEvent", page, type=kind, key=" ", code="Space", windowsVirtualKeyCode=32,
                        **({"text": " "} if kind == "char" else {}))
    sent = lambda: browser.evaluate(page, "djdSent")  # noqa: E731
    browser.command("Page.bringToFront", page)
    store(first, 1)
    mouse("mousePressed")
    for kind in ("rawKeyDown", "keyUp"):  # a release of something else ends no press
        browser.command("Input.dispatchKeyEvent", page, type=kind, key="Shift", code="ShiftLeft", windowsVirtualKeyCode=16)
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
    assert stale_pointer == [] and stale_key == []
    assert held == "true"
    assert result == [{"op": "cancel", "operationId": first}, {"op": "cancel", "operationId": second}]


def luminance(color):
    channels = [int(c) / 255 for c in color[color.index("(") + 1:color.index(")")].split(",")[:3]]
    r, g, b = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in channels]
    return .2126 * r + .7152 * g + .0722 * b


def contrast(a, b):
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + .05) / (low + .05)


def tab_to(browser, page, wanted, tries=20):
    for _ in range(tries):
        if browser.evaluate(page, "document.activeElement.id") == wanted:
            return
        key(browser, page, "Tab")
    pytest.fail(f"Tab never reached {wanted}")


@pytest.mark.parametrize("pair", ["default", "pale"])
@pytest.mark.parametrize("dark", [True, False], ids=["dark", "light"])
def test_the_focus_ring_stands_out_on_the_panel_and_its_cards(extension, panel, dark, pair):
    """WCAG 2.2 SC 1.4.11: a keyboard's focus ring keeps 3:1 against what is around it, on the panel and on a
    card, in both themes and whatever colour pair the app sends."""
    browser, worker, _ = extension
    colors = PALE if pair == "pale" else PAIR if dark else ["#ff2187", "#4d77ff", "#ff0094", "#42b1ff"]
    state = dict(PLAYER, colors=colors, dark=dark, at=time.time())
    store_player(browser, worker, state)
    page = panel(dark=dark)
    rings = {}
    browser.wait(page, "!document.getElementById('gates').hidden && !document.getElementById('job').hidden", "the cards never showed")
    browser.command("Page.bringToFront", page)
    for wanted in ("gatesOpen", "seek", "toggle", "skipTrack", "cancel"):
        tab_to(browser, page, wanted)
        rings[wanted] = browser.evaluate(page, """(() => { const e = document.activeElement, ring = getComputedStyle(e);
          const under = e.closest(".card") ?? document.body;
          return [e.matches(":focus-visible"), ring.outlineStyle, parseFloat(ring.outlineWidth), ring.outlineColor,
                  getComputedStyle(under).backgroundColor]; })()""")
    for wanted, (visible, style, width, ring, under) in rings.items():
        assert visible and style == "solid" and width >= 2, (wanted, rings[wanted])
        assert contrast(ring, under) >= 3, (wanted, ring, under, round(contrast(ring, under), 2))


def test_the_focus_stays_in_the_panel_when_its_control_goes_away(extension, panel):
    """A focused control the app's state hides (a finished job's Cancel, answered gates, Skip track at the
    queue's end) hands the keyboard to the seek bar, never to the page: a held or second Enter or Space
    meant for the control that went neither skips, cancels, answers the gates nor changes the track."""
    browser, worker, _ = extension
    state = dict(PLAYER, colors=PAIR, dark=True, needs=3)
    def store(**changes):
        store_player(browser, worker, dict(state, at=time.time(), **changes))
    store()
    record = """const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime); globalThis.djdSent = [];
      chrome.runtime.sendMessage = (m) => (["browser-playing", "page"].includes(m?.op) || djdSent.push(m.op), djdSend(m));"""
    page = panel(prelude=record)
    focus = lambda: browser.evaluate(page, "document.activeElement.id || document.activeElement.tagName")  # noqa: E731
    def press(name, code, text, held=False):
        for kind in ("rawKeyDown", "char", "rawKeyDown", "char", "keyUp") if held else ("rawKeyDown", "char", "keyUp"):
            browser.command("Input.dispatchKeyEvent", page, type=kind, key=name, code=code, windowsVirtualKeyCode=ord(text) if text == " " else 13,
                            autoRepeat=held and kind != "keyUp", **({"text": text} if kind == "char" else {}))
    browser.wait(page, "!document.getElementById('job').hidden && !document.getElementById('gates').hidden", "the cards never showed")
    browser.command("Page.bringToFront", page)
    tab_to(browser, page, "cancel")
    store(jobs=dict(PLAYER["jobs"], busy=False, state="finished"))
    browser.wait(page, "document.getElementById('job').hidden", "the job never ended")
    after_job = focus()
    press("Enter", "Enter", "\r", held=True)
    press("Enter", "Enter", "\r")
    press(" ", "Space", " ")
    time.sleep(.3)
    stray = browser.evaluate(page, "djdSent")
    tab_to(browser, page, "gatesSkip")
    store(jobs=dict(PLAYER["jobs"], busy=False, state="finished"), needs=0)
    browser.wait(page, "document.getElementById('gates').hidden", "the gates never went")
    after_gates = focus()
    tab_to(browser, page, "skipTrack")
    store(jobs=dict(PLAYER["jobs"], busy=False, state="finished"), needs=0, skipToken="")
    browser.wait(page, "document.getElementById('skipTrack').hidden", "Skip track never went")
    after_skip = focus()
    assert stray == []
    assert (after_job, after_gates, after_skip) == ("seek", "seek", "seek")


@pytest.mark.parametrize("flagged", [False, True], ids=["unflagged", "flagged"])
def test_one_held_key_acts_once_in_real_chromium(extension, panel, flagged):
    """A held Enter or Space is one press, as Firefox on X11 sends it too: repeated keydowns without `repeat`
    (unflagged) or with it, and one keyup. Across a new queue position, a desktop session that went and came
    back, or a new job, Skip track and Cancel act at most once, on what the press began on, and a held Enter
    whose control went away clicks nothing it lands on (with nothing to seek, the record would open the app).
    A keyup the panel never saw costs one press of Enter, never a second action. The panel's messages are
    recorded and answered here, so only the panel is under test."""
    browser, worker, _ = extension
    stub = """globalThis.djdSent = []; const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime);
      chrome.runtime.sendMessage = (m) => ["skip-track", "cancel", "launch"].includes(m?.op)
        ? (djdSent.push([m.op, m.token ?? m.operationId ?? ""]), Promise.resolve(m.op === "launch" ? {code: "timeout"} : true)) : djdSend(m);"""
    base = dict(PLAYER, colors=PAIR, dark=True, needs=0, jobs=None)
    def store(player, shows):
        state = json.dumps(dict(base, at=time.time(), **player) if player is not None else None)
        browser.evaluate(worker, f"djdTestSet({{djdPlayer: {state}, djdStatus: {{connected: true}}}}).then(() => true)")
        browser.wait(page, shows, f"{shows} never held")
    def token(t):
        store(dict(skipToken=t), f"!document.getElementById('skipTrack').hidden && !document.getElementById('skipTrack').hasAttribute('aria-disabled')"
                                 f" && document.getElementById('skipTrack').dataset.at !== '{t}' && (document.getElementById('skipTrack').dataset.at = '{t}')")
    def job(op, **more):
        jobs = dict(PLAYER["jobs"], id=op, done=1, total=9, unit="files")
        store(dict(jobs=jobs, skipToken="", **more), f"!document.getElementById('cancel').hidden && document.getElementById('cancel').dataset.at !== '{op}'"
                                                     f" && !document.getElementById('cancel').hasAttribute('aria-disabled') && (document.getElementById('cancel').dataset.at = '{op}')")
    def down(name, repeat=False):
        text, code = ("\r", 13) if name == "Enter" else (" ", 32)
        for kind in ("rawKeyDown", "char"):
            browser.command("Input.dispatchKeyEvent", page, type=kind, key=name, code="Space" if name == " " else name,
                            windowsVirtualKeyCode=code, autoRepeat=repeat and flagged, text=text)
    def hold(name, times=4):
        for _ in range(times):
            down(name, repeat=True)
            time.sleep(.05)
    def up(name):
        browser.command("Input.dispatchKeyEvent", page, type="keyUp", key=name, code="Space" if name == " " else name,
                        windowsVirtualKeyCode=13 if name == "Enter" else 32)
    def focus(id):
        browser.evaluate(page, f"(document.getElementById('{id}').focus(), true)")
    sent = lambda: browser.evaluate(page, "djdSent.splice(0)")  # noqa: E731
    page = panel(prelude=stub)
    got = {}
    browser.command("Page.bringToFront", page)
    a, b, c, d, e, f, g, h = (f"{n:032x}" for n in range(1, 9))
    token(a)
    focus("skipTrack")
    down("Enter")
    token(b)
    hold("Enter")
    up("Enter")
    time.sleep(.2)
    got["enter over a new position"] = sent()
    token(c)
    down(" ")
    token(d)
    hold(" ")
    up(" ")
    time.sleep(.2)
    got["space over a new position"] = sent()
    token(e)
    down("Enter")
    store(None, "document.getElementById('skipTrack').hidden")
    hold("Enter", 2)
    token(f)
    focus("skipTrack")
    hold("Enter")
    up("Enter")
    time.sleep(.2)
    got["enter over another session"] = sent()
    job(g)
    focus("cancel")
    down("Enter")
    job(h)
    hold("Enter")
    up("Enter")
    down(" ")
    job(a)
    hold(" ")
    up(" ")
    time.sleep(.2)
    got["enter, then space, over new jobs"] = sent()
    job(b, title="", duration=0)  # nothing loaded: with Cancel gone the focus goes to the record
    focus("cancel")
    down("Enter")
    store(dict(title="", duration=0), "document.getElementById('job').hidden && document.activeElement.id === 'record'")
    hold("Enter")
    up("Enter")
    time.sleep(.2)
    got["enter over the end of the job"] = sent()
    token(c)
    focus("skipTrack")
    down("Enter")  # its keyup goes elsewhere
    token(d)
    down("Enter")
    up("Enter")
    down("Enter")
    up("Enter")
    time.sleep(.2)
    got["a lost keyup, then two presses"] = sent()
    assert got == {
        "enter over a new position": [["skip-track", a]],
        "space over a new position": [],
        "enter over another session": [["skip-track", e]],
        "enter, then space, over new jobs": [["cancel", g]],
        "enter over the end of the job": [["cancel", b]],
        "a lost keyup, then two presses": [["skip-track", c], ["skip-track", d]],
    }


def test_a_held_enter_opens_one_tab_from_the_welcome_page(extension, panel):
    """The welcome page's links and keys open or ask once per press of Enter, with the held key's keydowns
    flagged or not (Firefox on X11). Clicks are counted and kept from navigating."""
    browser, worker, _ = extension
    store_player(browser, worker, None)
    count = """globalThis.djdClicks = [];
      document.addEventListener("click", (e) => { const a = e.target.closest("a"); if (a) { djdClicks.push(a.href); e.preventDefault(); } }, true);"""
    page = panel("welcome.html", width=1280, height=900, prelude=count)
    def enter(kind, repeat):
        browser.command("Input.dispatchKeyEvent", page, type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13,
                        autoRepeat=repeat, **({"text": "\r"} if kind == "char" else {}))
    browser.command("Page.bringToFront", page)
    browser.wait(page, "document.readyState === 'complete'", "the page never loaded")
    browser.evaluate(page, "(document.querySelectorAll('.links a')[1].focus(), true)")
    for repeat in (False, False, False, True, True):
        enter("rawKeyDown", repeat)
        enter("char", repeat)
        time.sleep(.05)
    enter("keyUp", False)
    enter("rawKeyDown", False)
    enter("char", False)
    enter("keyUp", False)
    clicks = browser.evaluate(page, "djdClicks")
    assert clicks == [LINKS[1], LINKS[1]]


def test_a_skip_sent_but_never_confirmed_does_not_ask_to_try_again(extension, panel):
    """The worker forwarded the skip, but the app's state still shows the same token after 2 s: the skip
    may yet have landed, and this token is never sent again, so the panel neither says it failed nor offers
    a retry. The key stays inert and a second press sends nothing."""
    browser, worker, _ = extension
    stub = """globalThis.djdSkips = []; const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime);
      chrome.runtime.sendMessage = (m) => m?.op === "skip-track" ? (djdSkips.push(m), Promise.resolve(true)) : djdSend(m);"""
    state = dict(PLAYER, colors=PAIR, dark=True, at=time.time(), needs=0)
    store_player(browser, worker, state)
    page = panel(prelude=stub)
    en = messages("en")
    browser.wait(page, "!document.getElementById('skipTrack').hidden", "Skip track never showed")
    browser.command("Page.bringToFront", page)
    tab_to(browser, page, "skipTrack")
    key(browser, page, "Enter")
    browser.wait(page, "djdSkips.length === 1", "Enter on Skip track sent nothing")
    early = browser.evaluate(page, "document.getElementById('notice').textContent")
    time.sleep(2.3)
    key(browser, page, "Enter")
    time.sleep(.3)
    result = browser.evaluate(page, """({notice: document.getElementById("notice").textContent.replaceAll("\\u2060", ""), sent: djdSkips.length,
      held: document.getElementById("skipTrack").getAttribute("aria-disabled"), focus: document.activeElement.id})""")
    assert early == ""  # nothing is claimed before the app's state says
    assert result["notice"] != en["skip_failed"]["message"], result
    assert result["notice"] == en.get("skip_unconfirmed", {}).get("message"), result
    assert {k: result[k] for k in ("sent", "held", "focus")} == {"sent": 1, "held": "true", "focus": "skipTrack"}


@pytest.mark.parametrize("lang", LANGS)
def test_every_job_and_stage_name_reads_whole_beside_cancel(extension, panel, lang):
    """Every job and stage name the panel can show (and Cancelling…) fits the job card beside Cancel without
    an ellipsis: it may take more lines, never a cut."""
    browser, worker, _ = extension
    names = [entry["message"] for k, entry in messages(lang).items() if k.startswith("job_")]
    state = dict(PLAYER, colors=PAIR, dark=True, at=time.time())
    store_player(browser, worker, state)
    page = panel(lang=lang)
    measure = f"""[document.getElementById("panel").dataset.size, {json.dumps(names)}.filter((text) => {{
      const e = document.getElementById("jobLabel");
      e.textContent = text;
      return e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1;
    }})]"""
    browser.wait(page, "!document.getElementById('job').hidden", "the job never showed")
    crowded = browser.evaluate(page, measure)
    alone = dict(state, needs=0, skipToken="", at=time.time())
    browser.evaluate(worker, f"djdTestSet({{djdPlayer: {json.dumps(alone)}}}).then(() => true)")
    browser.wait(page, "document.getElementById('gates').hidden && document.getElementById('panel').dataset.size !== 'mini'", "the cards never went")
    roomy = browser.evaluate(page, measure)
    assert len(names) > 30 and crowded == ["mini", []] and roomy[1] == [], (crowded, roomy)


@contextmanager
def toolbar_panel(extension):
    """Opens the panel in the browser's own toolbar container over a synthetic SoundCloud set, one at a time."""
    browser, worker, identifier = extension

    def panels():
        return [t["targetId"] for t in browser.command("Target.getTargets")["targetInfos"]
                if t["url"] == f"chrome-extension://{identifier}/popup.html"]

    def until(check):
        for _ in range(100):
            if found := check():
                return found
            time.sleep(.05)

    def close():
        for popup in panels():
            browser.command("Target.closeTarget", targetId=popup)
        until(lambda: not panels())  # gone before the next opening

    def open_popup():
        close()
        reply = browser.evaluate(worker, f"chrome.tabs.query({{url: {json.dumps(SET)}}}).then(([t]) => chrome.action.openPopup("
                                         "{windowId: t.windowId})).then(() => 'ok', (e) => String(e?.message ?? e))")
        if reply != "ok":
            pytest.skip(f"this Chromium cannot open the toolbar panel: {reply}")
        popup = until(panels)
        assert popup, "the toolbar panel never opened"
        return browser.attach(popup[0])

    browser.pages[SET] = b"<!doctype html><title>A synthetic set</title><p>A synthetic page."
    browser.pages["https://soundcloud.com/favicon.ico"] = b""  # the tab's own icon, asked by the browser
    tab = browser.command("Target.createTarget", url=SET)["targetId"]
    try:
        until(lambda: browser.evaluate(
            worker, f"chrome.tabs.query({{url: {json.dumps(SET)}}}).then(([t]) => t?.status === 'complete')"))
        yield open_popup
    finally:
        close()
        browser.command("Target.closeTarget", targetId=tab)
        browser.pages.clear()


@pytest.mark.parametrize("cards", ["none", "all"])
def test_the_real_toolbar_panel_fits_a_short_screen(extension, cards):
    """The browser's own toolbar container (action.openPopup over a SoundCloud set) on headless Chromium's
    800 x 600 screen is shorter than 600 px: the panel fits it, Cancel included, without scrolling."""
    browser, worker, identifier = extension
    stage = longest_job("en")
    state = dict(PLAYER, colors=PAIR, dark=True, at=time.time(),
                 jobs=dict(PLAYER["jobs"], stage=stage, label=stage))
    if cards == "none":
        state.update(needs=0, jobs=None)
    store_player(browser, worker, state)
    with toolbar_panel(extension) as open_popup:
        page = open_popup()
        shown = "['gates', 'import', 'job', 'skipTrack']" if cards == "all" else "['import', 'skipTrack']"
        browser.wait(page, f"document.readyState === 'complete' && {shown}.every(id => !document.getElementById(id).hidden)",
                     lambda: "cards: " + json.dumps(browser.evaluate(page, "[...document.querySelectorAll('main > *')].filter(e => !e.hidden).map(e => e.id || e.tagName)")))
        if cards == "all":  # with the longest skip notice of any language under them
            notice = max((messages(lang)["skip_unconfirmed"]["message"] for lang in LANGS), key=len)
            browser.evaluate(page, f"(say({json.dumps(notice)}), true)")
        time.sleep(1)  # the container settles on its size
        box = browser.evaluate(page, """({inner: [innerWidth, innerHeight], scroll: document.documentElement.scrollHeight, room,
          size: document.getElementById("panel").dataset.size, screen: screen.availHeight,
          cancel: document.getElementById("cancel").hidden ? 0 : document.getElementById("cancel").getBoundingClientRect().bottom})""")
    assert box["inner"][1] < 600, box  # the short container
    if cards == "none":  # the player and the import outgrow it: its height is learned
        assert box["inner"][1] <= box["room"] < 600, box
    assert box["scroll"] <= box["inner"][1] + 1 and box["inner"][0] == 320, box  # no scroll bar; 1 px of rounding
    assert box["cancel"] <= box["inner"][1], box
    assert browser.requests == []


# Where each visible control and the record sit, and the panel's size.
LAYOUT = """(() => ({size: document.getElementById("panel").dataset.size, room,
  at: Object.fromEntries([...document.querySelectorAll("#panel button, #panel input")].filter((e) => e.getClientRects().length)
    .map((e) => [e.id, Math.round(e.getBoundingClientRect().top)]))}))()"""


def test_the_real_toolbar_panel_opens_alike_every_time(extension):
    """Five openings of the browser's own toolbar container over the same state on the short screen learn the
    same height and show the same size, every control in the same place."""
    browser, worker, identifier = extension
    state = dict(PLAYER, colors=PAIR, dark=True, at=time.time(), needs=0, jobs=None)
    store_player(browser, worker, state)
    seen = []
    with toolbar_panel(extension) as open_popup:
        for _ in range(5):
            page = open_popup()
            browser.wait(page, "document.readyState === 'complete' && !document.getElementById('skipTrack').hidden", "Skip track never showed")
            time.sleep(1)  # past the panel's settling of the container's height
            seen.append(browser.evaluate(page, LAYOUT))
    assert all(s == seen[0] for s in seen), seen
    assert seen[0]["room"] < 600, seen[0]  # the short screen's container, learned each time
    assert browser.requests == []


def test_a_passing_height_is_no_limit_and_a_lasting_one_is(extension, panel):
    """Firefox passes through low heights while it opens or grows the panel (8 px, or the height before its
    content grew) for well under 100 ms. Such a height never becomes the panel's limit, while one that lasts
    (a short screen's toolbar container) does, and a taller window later lifts it again."""
    browser, worker, _ = extension
    state = dict(PLAYER, colors=PAIR, dark=True, at=time.time(), needs=0, jobs=None)
    store_player(browser, worker, state)
    page = panel()
    def height(h):
        browser.command("Emulation.setDeviceMetricsOverride", page, width=320, height=h, deviceScaleFactor=1, mobile=False)
    seen = {}
    browser.wait(page, "!document.getElementById('skipTrack').hidden", "Skip track never showed")
    seen["open"] = browser.evaluate(page, LAYOUT)
    for passing in (8, 300):
        height(passing)
        browser.wait(page, f"innerHeight === {passing}", "the window never changed")
        time.sleep(.05)
        height(600)
        browser.wait(page, "innerHeight === 600", "the window never came back")
        time.sleep(.6)
        seen[passing] = browser.evaluate(page, LAYOUT)
    height(380)
    time.sleep(.8)
    seen["lasting"] = browser.evaluate(page, LAYOUT)
    height(600)
    time.sleep(.8)
    seen["lifted"] = browser.evaluate(page, LAYOUT)
    assert seen[8] == seen["open"] and seen[300] == seen["open"], seen
    assert seen["lasting"]["room"] == 380 and seen["lasting"]["size"] in ("mini", "tight"), seen
    assert seen["lifted"] == seen["open"], seen


def test_keyboard_seeking_adds_up_and_stays_with_its_track_in_real_chromium(extension, panel):
    """Real arrow keys on the seek bar: 5 s a press, quick presses adding up from where the bar was left (a
    state that answers late never pulls it back), the first sent at once and the latest within 250 ms, a
    second before the end at most, and nothing sent for a track that replaced the one the keys were for."""
    browser, worker, _ = extension
    stub = """globalThis.djdSeeks = []; const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime);
      chrome.runtime.sendMessage = (m) => m?.op === "seek" ? (djdSeeks.push(Math.round(m.fraction * 300 * 10) / 10), Promise.resolve(true)) : djdSend(m);"""
    base = dict(PLAYER, colors=PAIR, dark=True, needs=0, jobs=None, playing=False,
                position=60.0, duration=300.0, seed=11, title="Seek Track")
    def store(**changes):
        state = dict(base, at=time.time(), **changes)
        store_player(browser, worker, state)
    def press(name, times=1):
        for _ in range(times):
            for kind in ("rawKeyDown", "keyUp"):
                browser.command("Input.dispatchKeyEvent", page, type=kind, key=name, code=name,
                                windowsVirtualKeyCode={"ArrowRight": 39, "ArrowLeft": 37, "End": 35, "Home": 36}[name])
    sent = lambda: browser.evaluate(page, "djdSeeks.splice(0)")  # noqa: E731
    bar = lambda: browser.evaluate(page, "[+document.getElementById('seek').value, document.getElementById('elapsed').textContent]")  # noqa: E731
    store()
    page = panel(prelude=stub)
    got = {}
    browser.wait(page, "!document.getElementById('seek').disabled", "the seek bar never came on")
    browser.command("Page.bringToFront", page)
    browser.evaluate(page, "(document.getElementById('seek').focus(), true)")
    press("ArrowRight", 8)
    got["bar at once"] = bar()
    time.sleep(.4)
    got["eight presses"] = sent()
    store()  # the app's state from before the seek, arriving late
    time.sleep(.3)
    got["bar after a late state"] = bar()
    press("ArrowLeft")
    time.sleep(.4)
    got["then one back"] = sent()
    press("End")
    press("ArrowRight", 3)
    time.sleep(.4)
    got["past the end"] = sent()
    press("Home")
    time.sleep(.6)
    sent()
    press("ArrowRight", 2)
    store(seed=12, title="Next Track", position=0.0)
    time.sleep(.5)
    got["the track changed"] = sent()
    assert got == {
        "bar at once": [333, "1:40"],
        "eight presses": [65.0, 100.0],
        "bar after a late state": [333, "1:40"],
        "then one back": [95.0],
        "past the end": [299.0],
        "the track changed": [5.0],
    }, got


def test_a_seek_gesture_stays_with_its_playback_occurrence_in_real_chromium(extension, panel):
    """The app's playbackId names the occurrence a seek is for. The same recording played again (same seed,
    title, artist and length) or a new session is another one. A key due within 250 ms, a held key and a held
    drag begun on the first never reach it. A renewed skipToken in the same occurrence changes nothing, and the
    seek message carries exactly the fraction and the playbackId the gesture began with."""
    browser, worker, _ = extension
    stub = """globalThis.djdSeeks = []; const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime);
      chrome.runtime.sendMessage = (m) => m?.op === "seek" ? (djdSeeks.push(m), Promise.resolve(true)) : djdSend(m);"""
    first, second, third = "1" * 32, "2" * 32, "3" * 32
    base = dict(PLAYER, colors=PAIR, dark=True, needs=0, jobs=None, playing=False,
                position=60.0, duration=300.0, seed=11, title="Seek Track", artist="Seek Artist", playbackId=first,
                skipToken="a" * 32)
    def store(**changes):
        state = dict(base, at=time.time(), **changes)
        store_player(browser, worker, state)
    def key(name, kind="rawKeyDown", repeat=False):
        browser.command("Input.dispatchKeyEvent", page, type=kind, key=name, code=name, autoRepeat=repeat,
                        windowsVirtualKeyCode={"ArrowRight": 39, "End": 35, "Home": 36}[name])
    def press(name, times=1):
        for _ in range(times):
            key(name)
            key(name, "keyUp")
    def mouse(kind, fraction):
        browser.command("Input.dispatchMouseEvent", page, type=kind, x=box["left"] + box["width"] * fraction, y=box["y"],
                        button="left", clickCount=1, buttons=0 if kind == "mouseReleased" else 1)
    def sent():
        return [dict(m, fraction=round(m["fraction"] * 300)) for m in browser.evaluate(page, "djdSeeks.splice(0)")]
    store()
    page = panel(prelude=stub)
    got = {}
    browser.wait(page, "!document.getElementById('seek').disabled", "the seek bar never came on")
    browser.command("Page.bringToFront", page)
    browser.evaluate(page, "(document.getElementById('seek').focus(), true)")
    box = browser.evaluate(page, """(() => { const r = document.getElementById('seek').getBoundingClientRect();
      return {left: r.left + 8, width: r.width - 16, y: r.top + r.height / 2}; })()""")
    started = time.monotonic()
    press("ArrowRight", 2)
    store(playbackId=second, skipToken="b" * 32, position=0.0)  # the same recording again, within 250 ms
    assert time.monotonic() - started < .2, "too slow to change the occurrence inside the keys' 250 ms"
    time.sleep(.5)
    got["two keys, then the next occurrence"] = sent()
    press("ArrowRight")
    got["a key right after"] = sent()
    time.sleep(.4)
    key("ArrowRight")
    store(playbackId=third, position=0.0)  # a new session's occurrence while the arrow is held
    time.sleep(.1)
    key("ArrowRight", repeat=True)
    key("ArrowRight", repeat=True)
    key("ArrowRight", "keyUp")
    time.sleep(.4)
    got["a held arrow across a new session"] = sent()
    press("End")
    got["End right after"] = sent()
    press("Home")
    time.sleep(.7)  # the keys' 250 ms after Home are over
    sent()
    press("ArrowRight", 2)
    store(playbackId=third, skipToken="c" * 32, position=0.0)  # the skipToken renews, the occurrence stays
    time.sleep(.4)
    got["a renewed skipToken"] = sent()
    time.sleep(1.6)  # the keys' hold is over
    mouse("mousePressed", .2)
    mouse("mouseMoved", .4)
    store(playbackId=second, position=0.0)
    time.sleep(.1)
    mouse("mouseMoved", .6)
    mouse("mouseReleased", .6)
    time.sleep(.4)
    got["a drag across occurrences"] = sent()
    got["the bar after it"] = browser.evaluate(page, "document.getElementById('elapsed').textContent")
    mouse("mousePressed", .5)
    mouse("mouseMoved", .3)
    mouse("mouseReleased", .3)
    time.sleep(.2)
    got["the next drag"] = [m.get("playbackId") for m in sent()]
    assert got == {
        "two keys, then the next occurrence": [{"op": "seek", "fraction": 65, "playbackId": first}],
        "a key right after": [{"op": "seek", "fraction": 5, "playbackId": second}],
        "a held arrow across a new session": [{"op": "seek", "fraction": 10, "playbackId": second}],
        "End right after": [{"op": "seek", "fraction": 299, "playbackId": third}],
        "a renewed skipToken": [{"op": "seek", "fraction": 5, "playbackId": third}, {"op": "seek", "fraction": 10, "playbackId": third}],
        "a drag across occurrences": [],
        "the bar after it": "0:00",
        "the next drag": [second],
    }, got


def test_a_press_on_the_seek_thumb_stays_with_what_it_began_on_in_real_chromium(extension):
    """A real mouse pressed on the thumb itself moves nothing, so Chromium sends no input until the pointer moves.
    The press still belongs to what the bar showed. If the next occurrence or the app takes over before the pointer
    moves, its release seeks nothing. A drag released where it began sends no change and leaves keys, the moving
    clock, a click on the bar and a value set without a pointer working."""
    browser, worker, identifier = extension
    stub = """globalThis.djdSent = []; globalThis.djdInputs = 0; const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime);
      chrome.runtime.sendMessage = (m) => ["seek", "browser-command"].includes(m?.op) ? (djdSent.push(m), Promise.resolve(true)) : djdSend(m);
      addEventListener("input", () => djdInputs++, true); addEventListener("change", () => djdInputs += 1000, true);
      chrome.tabs.query = async () => [{url: 'https://soundcloud.com/someone/sets/a-set'}];"""
    first, second = "1" * 32, "2" * 32
    base = dict(PLAYER, colors=PAIR, dark=True, needs=0, jobs=None, playing=False,
                position=60.0, duration=300.0, seed=11, title="Seek Track", artist="Seek Artist", playbackId=first,
                skipToken="a" * 32)
    tab = dict(source="soundcloud", target="sc:1", startedAt=1, title="Tab Track", artist="Tab Artist", artwork="",
               playing=False, duration=200.0, seekable=True, position=40.0, canToggle=True, canPrev=True, canNext=True)
    def store(state, **extra):
        state = state and dict(state, at=time.time())
        browser.evaluate(worker, f"djdTestSet({json.dumps(dict(djdPlayer=state, djdStatus={'connected': True}, **extra))})"
                                 ".then(() => true)")
    def opened():
        target, page = open_page(browser, f"chrome-extension://{identifier}/popup.html", "en", True, 320, 600, stub)
        browser.wait(page, "!document.getElementById('seek').disabled", "the seek bar never came on")
        browser.command("Page.bringToFront", page)
        time.sleep(.3)
        return target, page
    def thumb(page, value="s.value"):
        """Where the thumb's centre is at a value. popup.css makes it 16 px, so it travels the bar's width less 16."""
        return browser.evaluate(page, f"""(() => {{ const s = document.getElementById('seek'), r = s.getBoundingClientRect();
          return [r.left + 8 + (r.width - 16) * {value} / 1000, r.top + r.height / 2]; }})()""")
    def mouse(page, kind, x, y):
        browser.command("Input.dispatchMouseEvent", page, type=kind, x=x, y=y, button="left", clickCount=1,
                        buttons=0 if kind == "mouseReleased" else 1)
    def state(page):
        return browser.evaluate(page, """[djdSent.splice(0).map((m) => [m.op, m.op === "seek" ? Math.round(m.fraction * 1000)
          : m.command, m.playbackId || ""]), djdInputs, document.getElementById("elapsed").textContent,
          +document.getElementById("seek").value]""")
    def clear(page):
        browser.evaluate(page, "(djdInputs = 0, djdSent.length = 0, true)")
    got = {}
    store(base)
    target, page = opened()
    try:
        x, y = thumb(page)
        mouse(page, "mousePressed", x, y)
        time.sleep(.2)
        got["pressed on the thumb"] = state(page)
        store(dict(base, playbackId=second, position=0.0, skipToken="b" * 32))  # the same recording again
        time.sleep(.3)
        mouse(page, "mouseMoved", x + 60, y)
        mouse(page, "mouseReleased", x + 60, y)
        time.sleep(.4)
        got["moved and released on the next occurrence"] = state(page)[::2]
        clear(page)
        x, y = thumb(page)
        mouse(page, "mousePressed", x, y)
        mouse(page, "mouseMoved", x + 60, y)
        time.sleep(.1)
        mouse(page, "mouseMoved", x, y)
        mouse(page, "mouseReleased", x, y)
        time.sleep(.3)
        sent, inputs = state(page)[:2]
        got["released where it began"] = [sent, inputs > 0, inputs // 1000]  # it moved, and no change came
        key(browser, page, "ArrowRight")
        time.sleep(.3)
        got["a key after it"] = state(page)[0]
        store(dict(base, playbackId=second, playing=True, position=100.0))
        time.sleep(2)  # past the 1.5 s the bar holds a key's position
        minutes, seconds = state(page)[2].split(":")
        got["the clock after it moves"] = 100 < int(minutes) * 60 + int(seconds) < 106
        clear(page)
        x, y = thumb(page, 800)
        mouse(page, "mousePressed", x, y)
        mouse(page, "mouseReleased", x, y)
        time.sleep(.3)
        got["a click on the bar"] = state(page)[0]
        browser.evaluate(page, """(() => { const s = document.getElementById('seek'); s.value = 300;
          s.dispatchEvent(new Event('input', {bubbles: true})); s.dispatchEvent(new Event('change', {bubbles: true}));
          return true; })()""")
        time.sleep(.3)
        got["a value set without a pointer"] = state(page)[0]
    finally:
        browser.command("Target.closeTarget", targetId=target)
    browser.evaluate(worker, f"(globalThis.djdPlayers = players, players = async () => [{{tab: {{id: 7, active: true}},"
                             f" state: {json.dumps(dict(tab, at=time.time()))}}}], true)")
    try:
        store(None, djdPanelSource="soundcloud")
        target, page = opened()
        x, y = thumb(page)
        mouse(page, "mousePressed", x, y)
        time.sleep(.2)
        got["pressed on a tab's thumb"] = state(page)[:2]
        store(dict(base, playing=True))  # the app starts playing and takes the panel
        browser.wait(page, "document.getElementById('source').dataset.source === 'desktop'", "the app never took over")
        mouse(page, "mouseMoved", x + 60, y)
        mouse(page, "mouseReleased", x + 60, y)
        time.sleep(.4)
        got["moved and released on the app"] = state(page)[0]
    finally:
        browser.evaluate(worker, "(players = globalThis.djdPlayers, true)")
        browser.command("Target.closeTarget", targetId=target)
    assert got == {
        "pressed on the thumb": [[], 0, "1:00", 200],
        "moved and released on the next occurrence": [[], "0:00"],
        "released where it began": [[], True, 0],
        "a key after it": [["seek", 17, second]],
        "the clock after it moves": True,
        "a click on the bar": [["seek", 800, second]],
        "a value set without a pointer": [["seek", 300, second]],
        "pressed on a tab's thumb": [[], 0],
        "moved and released on the app": [],
    }, got
    assert browser.requests == []


@pytest.mark.parametrize("lang", LANGS)
def test_a_notice_moves_no_control_in_any_language(extension, lang):
    """Skip track's outcomes and a changed tab's notice come and go below everything else, in room the panel
    keeps while one can come, so neither the size nor any control moves (also the job card's Cancel), from the
    player alone to every card."""
    browser, worker, identifier = extension
    states = {
        "player": dict(PLAYER, colors=PAIR, dark=True, needs=0, jobs=None),
        "job": dict(PLAYER, colors=PAIR, dark=True, needs=0),
        "every card": dict(PLAYER, colors=PAIR, dark=True),
    }
    over = "chrome.tabs.query = async () => [{url: 'https://soundcloud.com/someone/sets/a-set'}];"
    moved = {}
    for name, state in states.items():
        store_player(browser, worker, dict(state, at=time.time()))
        target, page = open_page(browser, f"chrome-extension://{identifier}/popup.html", lang, True, 320, 600, over)
        try:
            browser.wait(page, "!document.getElementById('skipTrack').hidden && document.getElementById('linkText').textContent !== t('link_checking')",
                         "Skip track never showed")
            time.sleep(.3)
            before = browser.evaluate(page, LAYOUT)
            for key in ("skipped", "skip_unconfirmed", "skip_failed", "tab_changed"):
                browser.evaluate(page, f"(say(t('{key}')), true)")
                during = browser.evaluate(page, LAYOUT)
                height = browser.evaluate(page, "document.getElementById('panel').getBoundingClientRect().height")
                if during != before or height > 600:
                    moved[(name, key)] = (before, during, height)
            browser.evaluate(page, "(notice = '', render(state), true)")
            if browser.evaluate(page, LAYOUT) != before:
                moved[(name, "gone")] = before
        finally:
            browser.command("Target.closeTarget", targetId=target)
    assert moved == {}, moved
    assert browser.requests == []


def test_skip_track_names_the_queue_position_the_press_began_on_in_real_chromium(extension, panel):
    """Real pointer and key events against the app's queue moving on: a press begun on one position never
    skips another (released after the move, a held Space, Enter held past the worker's 700 ms guard, the
    second click of a double click), while a new press, Enter or an assistive click on the new position does.
    A refusal re-arms for an explicit retry; a lost reply may have been sent, so it is never offered again;
    a reply that arrives after the queue moved is no receipt: the move alone confirms nothing. Presses right
    after one another keep their own positions (no timer of an earlier release ends or swaps a later press).
    The panel's skip-track messages are recorded and answered here (true, false, lost or late), so only the
    panel is under test."""
    browser, worker, _ = extension
    en = messages("en")
    stub = """globalThis.djdSkips = []; globalThis.djdReply = () => Promise.resolve(true);
      const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime);
      chrome.runtime.sendMessage = (m) => m?.op === "skip-track" ? (djdSkips.push(m.token), djdReply(m)) : djdSend(m);"""
    base = dict(PLAYER, colors=PAIR, dark=True, needs=0, jobs=None)
    tokens = iter(f"{n:032x}" for n in range(1, 99))
    def store():
        token = next(tokens)
        browser.evaluate(worker, f"djdTestSet({{djdPlayer: {json.dumps(dict(base, skipToken=token, at=time.time()))}}}).then(() => true)")
        browser.wait(page, f"!document.getElementById('skipTrack').hidden && !document.getElementById('skipTrack').hasAttribute('aria-disabled')"
                           f" && document.getElementById('skipTrack').dataset.token !== {json.dumps(token)} && (document.getElementById('skipTrack').dataset.token = {json.dumps(token)})",
                     f"position {token} never showed")
        return token
    def mouse(kind, count=1):
        box = browser.evaluate(page, "(({x, y, width, height}) => [x + width / 2, y + height / 2])(document.getElementById('skipTrack').getBoundingClientRect())")
        browser.command("Input.dispatchMouseEvent", page, type=kind, x=box[0], y=box[1], button="left", clickCount=count)
    def keys(name, code, text, kinds, repeat=False):
        for kind in kinds:
            browser.command("Input.dispatchKeyEvent", page, type=kind, key=name, code=code, windowsVirtualKeyCode=32 if text == " " else 13,
                            autoRepeat=repeat, **({"text": text} if kind == "char" else {}))
    sent = lambda: browser.evaluate(page, "djdSkips.splice(0)")  # noqa: E731  the messages since the last look
    notice = lambda: browser.evaluate(page, "document.getElementById('notice').textContent.replaceAll('\\u2060', '')")  # noqa: E731
    page = panel(prelude=stub)
    got = {}
    browser.command("Page.bringToFront", page)
    a = store()
    mouse("mousePressed")
    b = store()
    mouse("mouseReleased")
    time.sleep(.3)
    got["pointer released after the move"] = sent()
    browser.evaluate(page, "(document.getElementById('skipTrack').focus(), true)")
    keys(" ", "Space", " ", ("rawKeyDown", "char"))
    keys(" ", "Space", " ", ("rawKeyDown", "char"), repeat=True)
    c = store()
    keys(" ", "Space", " ", ("rawKeyDown", "char"), repeat=True)
    keys(" ", "Space", " ", ("keyUp",))
    time.sleep(.3)
    got["space held across the move"] = sent()
    keys("Enter", "Enter", "\r", ("rawKeyDown", "char"))
    time.sleep(.3)
    d = store()
    for _ in range(9):  # held past the worker's 700 ms guard
        keys("Enter", "Enter", "\r", ("rawKeyDown", "char"), repeat=True)
        time.sleep(.1)
    keys("Enter", "Enter", "\r", ("keyUp",))
    time.sleep(.3)
    got["enter held across the move"] = sent()
    e = store()
    mouse("mousePressed")
    mouse("mouseReleased")
    time.sleep(.3)
    f = store()
    mouse("mousePressed", 2)
    mouse("mouseReleased", 2)
    time.sleep(.3)
    got["double click across the move"] = sent()
    mouse("mousePressed")
    mouse("mouseReleased")
    g = store()
    keys("Enter", "Enter", "\r", ("rawKeyDown", "char", "keyUp"))
    h = store()
    browser.evaluate(page, "(document.getElementById('skipTrack').click(), true)")  # an assistive click: no press
    time.sleep(.3)
    got["new presses on the new positions"] = sent()
    u = store()  # back to back, no pause: each press keeps the position it began on
    mouse("mousePressed")
    mouse("mouseReleased")
    store()
    mouse("mousePressed")
    store()
    mouse("mouseReleased")
    w = store()
    keys("Enter", "Enter", "\r", ("rawKeyDown", "char", "keyUp"))
    store()
    keys(" ", "Space", " ", ("rawKeyDown", "char"))
    z = store()
    keys(" ", "Space", " ", ("keyUp",))
    mouse("mousePressed")
    mouse("mouseReleased")
    time.sleep(.3)
    got["back-to-back presses while the position moves"] = sent()
    o = store()
    mouse("mousePressed")
    keys("Shift", "ShiftLeft", "", ("rawKeyDown", "keyUp"))  # a release of something else ends no press
    store()
    mouse("mouseReleased")
    time.sleep(.3)
    got["pointer held across another key's release"] = sent()
    p = store()
    keys("Enter", "Enter", "\r", ("rawKeyDown", "char"))
    time.sleep(.3)
    x, y = browser.evaluate(page, "(({x, y}) => [x + 4, y + 4])(document.getElementById('title').getBoundingClientRect())")
    for kind in ("mousePressed", "mouseReleased"):  # a click elsewhere while Enter is held
        browser.command("Input.dispatchMouseEvent", page, type=kind, x=x, y=y, button="left", clickCount=1)
    browser.evaluate(page, "(document.getElementById('skipTrack').focus(), true)")
    store()
    for _ in range(4):
        keys("Enter", "Enter", "\r", ("rawKeyDown", "char"), repeat=True)
        time.sleep(.1)
    keys("Enter", "Enter", "\r", ("keyUp",))
    time.sleep(.3)
    got["enter held across a click elsewhere"] = sent()
    browser.evaluate(page, "(djdReply = () => Promise.resolve(false), true)")
    q = store()
    keys("Enter", "Enter", "\r", ("rawKeyDown", "char"))
    for _ in range(12):  # held past the 800 ms a refusal waits before it re-arms
        keys("Enter", "Enter", "\r", ("rawKeyDown", "char"), repeat=True)
        time.sleep(.1)
    keys("Enter", "Enter", "\r", ("keyUp",))
    time.sleep(.3)
    got["enter held after a refusal"] = sent()
    i = store()
    mouse("mousePressed")
    mouse("mouseReleased")
    browser.wait(page, "!document.getElementById('skipTrack').hasAttribute('aria-disabled')", "a refused skip never re-armed")
    refused = notice()
    mouse("mousePressed")
    mouse("mouseReleased")
    time.sleep(.3)
    got["refused, then retried"] = [sent(), refused]
    browser.evaluate(page, "(djdReply = () => Promise.reject(new Error('the reply was lost')), true)")
    j = store()
    mouse("mousePressed")
    mouse("mouseReleased")
    time.sleep(1.2)  # past the 800 ms a refusal waits
    mouse("mousePressed")
    mouse("mouseReleased")
    time.sleep(.3)
    got["reply lost"] = [sent(), notice(), browser.evaluate(page, "document.getElementById('skipTrack').getAttribute('aria-disabled')")]
    browser.evaluate(page, "(djdReply = () => new Promise((r) => { globalThis.djdLate = r; }), true)")
    k = store()
    mouse("mousePressed")
    mouse("mouseReleased")
    browser.wait(page, "typeof djdLate === 'function'", "the late skip was never asked")
    store()
    browser.evaluate(page, "(djdLate(true), true)")
    time.sleep(2.4)  # past the 2 s a sent skip waits for the app
    got["reply after the move"] = [sent(), notice()]
    assert got == {
        "pointer released after the move": [],
        "space held across the move": [],
        "enter held across the move": [c],
        "double click across the move": [e],
        "new presses on the new positions": [f, g, h],
        "back-to-back presses while the position moves": [u, w, z],
        "pointer held across another key's release": [],
        "enter held across a click elsewhere": [p],
        "enter held after a refusal": [q],
        "refused, then retried": [[i, i], en["skip_failed"]["message"]],
        "reply lost": [[j], en["skip_unconfirmed"]["message"], "true"],
        "reply after the move": [[k], en["skip_unconfirmed"]["message"]],
    }, (a, b, d, o)


def test_only_the_apps_receipt_of_the_pressed_token_says_skipped_in_real_chromium(extension, panel):
    """A forwarded skip (the worker's true) is not a written one. Only the app's receipt of the very token
    pressed (djdPlayer.skippedToken) says "Skipped" with its Undo hint, whether it arrives before the worker's
    reply (coalesced storage), after the queue moved, or with the player unloaded at the queue's end. Losing the
    app's state (a disconnect), a new token without a receipt (a natural advance, the token refused on the
    desktop, a legacy desktop that sends none), another session and another item's receipt only ever say the skip
    is not confirmed yet, never that it failed, and no reply or timer of an older press overwrites a newer
    press's notice. Each reply is held per token and released here, in either order against the stored state."""
    browser, worker, _ = extension
    en = messages("en")
    stub = """globalThis.djdSkips = []; globalThis.djdLate = {};
      const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime);
      chrome.runtime.sendMessage = (m) => m?.op === "skip-track"
        ? (djdSkips.push(m.token), new Promise((resolve, reject) => { djdLate[m.token] = {resolve, reject}; }))
        : djdSend(m);"""
    base = dict(PLAYER, colors=PAIR, dark=True, needs=0, jobs=None)
    tokens = iter(f"{n:032x}" for n in range(1, 99))
    def put(**changes):  # what the worker stores: None leaves a field out, player=None is a lost app
        player = changes.pop("player", True) and {k: v for k, v in dict(base, at=time.time(), **changes).items() if v is not None}
        browser.evaluate(worker, f"djdTestSet({{djdPlayer: {json.dumps(player or None)}}}).then(() => true)")
    def arm():  # a fresh position, shown and ready
        token = next(tokens)
        put(skipToken=token)
        browser.wait(page, f"!document.getElementById('skipTrack').hidden && !document.getElementById('skipTrack').hasAttribute('aria-disabled')"
                           f" && document.getElementById('skipTrack').dataset.token !== {json.dumps(token)} && (document.getElementById('skipTrack').dataset.token = {json.dumps(token)})",
                     f"position {token} never showed")
        return token
    def press(token):
        box = browser.evaluate(page, "(({x, y, width, height}) => [x + width / 2, y + height / 2])(document.getElementById('skipTrack').getBoundingClientRect())")
        for kind in ("mousePressed", "mouseReleased"):
            browser.command("Input.dispatchMouseEvent", page, type=kind, x=box[0], y=box[1], button="left", clickCount=1)
        browser.wait(page, f"!!djdLate[{json.dumps(token)}]", f"{token} was never asked")
    def reply(token, how):
        call = 'reject(new Error("lost"))' if how == "lost" else f"resolve({json.dumps(how)})"
        browser.evaluate(page, f"(djdLate[{json.dumps(token)}].{call}, true)")
        time.sleep(.3)
    def said():  # every notice said since the last look, and whether the last one is on screen
        return browser.evaluate(page, """[djdNotices.splice(0), !document.getElementById("notice").hidden
          && document.getElementById("notice").getBoundingClientRect().height > 0]""")
    page = panel(prelude=stub)
    browser.wait(page, "typeof say === 'function'", "the panel never loaded")
    browser.evaluate(page, "(globalThis.djdNotices = [], ((say0) => { say = (text) => (djdNotices.push(text), say0(text)); })(say), true)")
    got = {}
    browser.command("Page.bringToFront", page)
    k = arm()
    press(k)
    reply(k, True)
    put(skipToken=next(tokens), skippedToken=k)
    time.sleep(2.4)
    got["normal skip"] = said()
    for how in (True, False, "lost"):
        k = arm()
        press(k)
        put(skipToken=next(tokens), skippedToken=k)  # the receipt and the next position in one snapshot
        time.sleep(.3)
        reply(k, how)
        time.sleep(2.4)
        got[f"receipt before the reply, then {how}"] = said()
    k = arm()
    press(k)
    reply(k, True)
    put(skipToken=next(tokens))
    time.sleep(.5)
    put(skipToken=next(tokens), skippedToken=k)
    time.sleep(2.4)
    got["receipt after the queue moved"] = said()
    k = arm()
    press(k)
    reply(k, True)
    put(title="", artist="", playing=False, position=0.0, duration=0.0, skipToken=None, skippedToken=k)
    time.sleep(2.4)
    got["receipt with the player unloaded"] = said()
    k = arm()
    press(k)
    put(skipToken=next(tokens))  # the app moved on (a natural advance, or it refused the token)
    reply(k, True)
    time.sleep(2.4)
    got["advance without a receipt before the reply"] = said()
    k = arm()
    press(k)
    put(player=None)  # the link to the app went
    reply(k, True)
    time.sleep(2.4)
    got["disconnect before the reply"] = said()
    k = arm()
    press(k)
    put(title="Another Session", skipToken=next(tokens), skippedToken=next(tokens))  # another instance's own receipt
    reply(k, True)
    time.sleep(2.4)
    got["session switch before the reply"] = said()
    k = arm()
    press(k)
    reply(k, True)
    put(skipToken=next(tokens))  # a desktop that sends no receipt
    time.sleep(2.4)
    got["legacy desktop"] = said()
    k = arm()
    press(k)
    reply(k, "lost")
    put(skipToken=next(tokens), skippedToken=k)
    time.sleep(.3)
    got["lost reply, then the receipt"] = said()
    for how in (False, "lost", True):
        a = arm()
        press(a)
        b = arm()
        press(b)
        put(skipToken=next(tokens), skippedToken=b)
        time.sleep(.3)
        reply(b, True)
        reply(a, how)
        time.sleep(2.4)
        got[f"older reply {how} after the newer receipt"] = said()
    a = arm()
    press(a)
    reply(a, True)
    b = arm()
    press(b)
    time.sleep(2.3)  # the older press's 2 s are over, the newer one's reply still out
    put(skipToken=next(tokens), skippedToken=b)
    time.sleep(.3)
    reply(b, True)
    time.sleep(2.4)
    got["older press's timeout during the newer one"] = said()
    a = arm()
    press(a)
    reply(a, True)
    b = arm()
    press(b)
    put(skipToken=next(tokens), skippedToken=a)  # the older item's receipt while the newer waits
    reply(b, True)
    time.sleep(2.4)
    got["older receipt while the newer waits"] = said()
    sent = browser.evaluate(page, "djdSkips.length")
    done, unsure = en["skipped"]["message"], en["skip_unconfirmed"]["message"]
    want = {
        "normal skip": [[done], True],
        "receipt before the reply, then True": [[done], True],
        "receipt before the reply, then False": [[done], True],
        "receipt before the reply, then lost": [[done], True],
        "receipt after the queue moved": [[done], True],
        "receipt with the player unloaded": [[done], True],
        "advance without a receipt before the reply": [[unsure], True],
        "disconnect before the reply": [[unsure], True],
        "session switch before the reply": [[unsure], True],
        "legacy desktop": [[unsure], True],
        "lost reply, then the receipt": [[unsure, done], True],
        "older reply False after the newer receipt": [[done], True],
        "older reply lost after the newer receipt": [[done], True],
        "older reply True after the newer receipt": [[done], True],
        "older press's timeout during the newer one": [[done], True],
        "older receipt while the newer waits": [[unsure], True],
    }
    assert {case: got[case] for case in want if got[case] != want[case]} == {}
    assert sent == 21  # one message per press, none repeated
