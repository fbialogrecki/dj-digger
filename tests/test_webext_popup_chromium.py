"""The unpacked extension's real popup and welcome page in sandboxed, offline Chromium.

What only a browser can show: layout in every language of ``_locales``, both themes, the toolbar's own container
on a short screen, focus, real pointer and key events, and the real worker. What the panel decides is tested in
``js/popup_harness.js``. The stored player state is synthetic; ``chrome.i18n.getMessage`` is pointed at each
language's own messages before the page's scripts run, and neither page asks the network for anything.
"""

import json
import time
from contextlib import contextmanager

import pytest
from cdp import EXTENSION, Browser, launch_for_extension

LANGS = sorted(p.name for p in (EXTENSION / "_locales").iterdir())
SIZES = ["full", "medium", "mini", "tight"]  # the panel's own, as popup.js fit() tries them
MAX = 9007199254740991
SET = "https://soundcloud.com/someone/sets/a-set"
OVER_A_SET = f"chrome.tabs.query = async () => [{{url: '{SET}'}}];"  # the background still decides what the URL is
# Every card at once, with long names: gates with the approval offer, the page's import, a huge job, Skip track.
PLAYER = dict(
    title="Midnight Groove (Extended Club Mix) [Remastered 2026 Edition] feat. Somebody",
    artist="DJ Example & The Very Long Collective Name", playing=True, position=83.0, duration=312.0,
    seed=926833366, artwork="", colors=["#b8286a", "#3a5fd6", "#ff2fa8", "#1e9bff"], dark=True, needs=12, skipToken="a" * 32,
    jobs=dict(busy=True, state="running", id="e" * 32, name="Opening failed pages in the browser",
              stage="Opening failed pages in the browser", label="Opening failed pages in the browser",
              done=1234567, total=MAX, unit="links", cancelled=False, cancellable=True),
)
# A pair the app may send that is too pale to ring a focused control with.
PALE = ["#ffd6ea", "#d6e0ff", "#ffe0f4", "#e0f2ff"]
LINKS = ["https://djdigger.app/", "https://github.com/fbialogrecki/dj-digger", "https://www.instagram.com/peregrin.bonheur/"]
# The one name too long for three lines beside Cancel when the system's font is wide (DejaVu Sans, Verdana). Its end
# is cut there and the whole name stays in the label's tooltip.
CUT_IN_A_WIDE_FONT = {"de": {"job_downloading_or_adding_to_carts"}}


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
    browser.command("Emulation.setEmulatedMedia", page, features=[
        {"name": "prefers-color-scheme", "value": "dark" if dark else "light"},
        {"name": "prefers-reduced-motion", "value": "reduce"}])  # a turning record overflows its button now and then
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


@pytest.fixture(params=LANGS)
def lang(request):
    return request.param


def store_player(browser, worker, player, **status):
    """The app's player state, read just now, and the link's status (connected when not given), as the worker stores them."""
    state = json.dumps(dict(djdPlayer=player and dict(player, at=time.time()), djdStatus=status or dict(connected=True)))
    browser.evaluate(worker, f"djdTestSet({state}).then(() => true)")


def key(browser, page, name, *kinds, repeat=False):
    """A real key: down and up unless `kinds` say otherwise. Enter and Space come with their character."""
    text, code = {"Enter": ("\r", 13), " ": (" ", 32), "Tab": ("", 9), "Shift": ("", 16), "ArrowRight": ("", 39)}[name]
    for kind in kinds or ("down", "up"):
        for event in ["keyUp"] if kind == "up" else ["rawKeyDown", "char"] if text else ["rawKeyDown"]:
            browser.command("Input.dispatchKeyEvent", page, type=event, key=name, code="Space" if name == " " else name,
                            windowsVirtualKeyCode=code, autoRepeat=repeat, **({"text": text} if event == "char" else {}))


def mouse(browser, page, kind, x, y, count=1):
    browser.command("Input.dispatchMouseEvent", page, type=kind, x=x, y=y, button="left", clickCount=count,
                    buttons=0 if kind == "mouseReleased" else 1)


def tab_to(browser, page, wanted, tries=20):
    for _ in range(tries):
        if browser.evaluate(page, "document.activeElement.id") == wanted:
            return
        key(browser, page, "Tab")
    pytest.fail(f"Tab never reached {wanted}")


# Where each visible control and the record sit, and the panel's size.
LAYOUT = """(() => ({size: document.getElementById("panel").dataset.size, room,
  at: Object.fromEntries([...document.querySelectorAll("#panel button, #panel input")].filter((e) => e.getClientRects().length)
    .map((e) => [e.id, Math.round(e.getBoundingClientRect().top)]))}))()"""


def test_the_popup_fits_with_every_card_in_every_language(extension, panel, lang):
    """At the size the panel picks for the reader's own font it is at most 320 x 600 px. Whatever that size is,
    nothing is clipped or left untranslated, and every job and stage name reads whole beside Cancel."""
    browser, worker, _ = extension
    texts = {k: v["message"] for k, v in messages(lang).items()}
    names = {k: v for k, v in texts.items() if k.startswith("job_")}
    longest = max(names, key=lambda k: len(names[k]))  # it wraps beside Cancel: the tallest job card
    stage = longest.removeprefix("job_")
    store_player(browser, worker, dict(PLAYER, jobs=dict(PLAYER["jobs"], stage=stage, label=stage)))
    page = panel(lang=lang, prelude=OVER_A_SET)
    browser.wait(page, "['gates', 'import', 'job', 'skipTrack', 'consentButton'].every(id => !document.getElementById(id)?.hidden)",
                 lambda: "not every card showed: " + json.dumps(browser.evaluate(page, "[...document.querySelectorAll('main > *, #consentButton')].filter(e => e.hidden).map(e => e.id)")))
    browser.evaluate(page, "(say(t('skip_unconfirmed')), true)")  # the longest skip notice, under every card
    result = browser.evaluate(page, f"""(() => {{
      const main = document.getElementById("panel"), label = document.getElementById("jobLabel"), shown = (e) => e.getClientRects().length > 0;
      const over = (e) => e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1;
      const notice = document.getElementById("notice").firstChild, at = notice.data.indexOf("dj-\u2060digger"), name = document.createRange();
      name.setStart(notice, at);
      name.setEnd(notice, at + 10);
      const result = {{
        height: main.getBoundingClientRect().height, width: document.documentElement.scrollWidth, lang: document.documentElement.lang,
        notice: notice.data.replaceAll("\u2060", ""),
        nameLines: new Set([...name.getClientRects()].map((box) => Math.round(box.top))).size,
        untranslated: [...document.querySelectorAll("[data-i18n]")].filter((e) => !e.textContent.trim()).map((e) => e.dataset.i18n),
        job: label.textContent, count: document.getElementById("jobCount").textContent, broken: [], cut: [],
      }};
      for (const size of {json.dumps(SIZES)}) {{
        main.dataset.size = size;
        label.textContent = result.job;
        for (const e of [...main.querySelectorAll("*")].filter(shown)) {{
          const box = e.getBoundingClientRect();
          if (box.right > 320.5 || box.left < -0.5 || (e.matches("button, #notice") && over(e))) result.broken.push([size, e.id || e.className || e.tagName]);
        }}
        for (const [key, text] of Object.entries({json.dumps(names)})) {{
          label.textContent = text;
          if (over(label)) result.cut.push(key);
        }}
      }}
      return result;
    }})()""")
    assert result["lang"] == texts["locale"]
    assert result["height"] <= 600 and result["width"] <= 320, result
    assert result["broken"] == [], result
    assert result["notice"] == texts["skip_unconfirmed"]
    assert result["nameLines"] == 1  # "dj-digger" never breaks at its hyphen
    assert result["untranslated"] == []
    assert result["job"] == names[longest]
    assert "9" in result["count"] and "/" in result["count"], result["count"]  # 2^53 - 1, grouped for the language
    assert len(names) > 30 and set(result["cut"]) <= CUT_IN_A_WIDE_FONT.get(lang, set()), result["cut"]


def test_a_notice_moves_no_control_in_any_language(extension, panel, lang):
    """Skip track's outcomes and a changed tab's notice come and go below everything else, in room the panel
    keeps while one can come, so neither the size nor any control moves (also the job card's Cancel), from the
    player alone to every card."""
    browser, worker, _ = extension
    store_player(browser, worker, None)
    page = panel(lang=lang, prelude=OVER_A_SET)
    browser.wait(page, "!document.getElementById('import').hidden", "the import never showed")
    for name, changes in (("player", dict(needs=0, jobs=None)), ("job", dict(needs=0)), ("every card", {})):
        store_player(browser, worker, dict(PLAYER, title=name, **changes))
        browser.wait(page, f"document.getElementById('title').textContent === '{name}'", f"{name} never showed")
        moved = browser.evaluate(page, f"""(() => {{
          const layout = () => JSON.stringify({LAYOUT}), before = layout(), moved = [];
          for (const key of ["skipped", "skip_unconfirmed", "skip_failed", "tab_changed", ""]) {{
            if (key) say(t(key));
            else {{ notice = ""; render(state); }}
            const height = document.getElementById("panel").getBoundingClientRect().height;
            if (layout() !== before || height > 600) moved.push([key, before, layout(), height]);
          }}
          return moved;
        }})()""")
        assert moved == [], name


def test_the_welcome_page_reads_in_every_language_at_every_width(extension, panel, lang):
    """No sideways scrolling in either theme. In one column (Firefox's narrowest options tab is 510 px) the record
    sits below the status card, centred in the text column they share."""
    browser, worker, _ = extension
    texts = messages(lang)
    store_player(browser, worker, None, connected=False, missing=True)
    page = panel("welcome.html", lang=lang, width=1280, height=900)
    browser.wait(page, "document.readyState === 'complete' && !!document.getElementById('access').textContent", "the status never rendered")
    result = browser.evaluate(page, """(() => ({
      lang: document.documentElement.lang,
      links: [...document.querySelectorAll(".links a")].map((a) => [a.href, a.target, a.rel, a.textContent.trim()]),
      install: !document.getElementById("install").hidden, link: document.getElementById("link").textContent,
      untranslated: [...document.querySelectorAll("[data-i18n]")].filter((e) => !e.textContent.trim()).map((e) => e.dataset.i18n),
    }))()""")
    assert result["lang"] == texts["locale"]["message"]
    assert [link[0] for link in result["links"]] == LINKS
    assert all(link[1] == "_blank" and link[2] == "noopener noreferrer" and link[3] for link in result["links"])
    assert result["install"] and result["link"] == texts["w_link_missing"]["message"]
    assert result["untranslated"] == []
    for scheme, widths in (("dark", (1280, 360)), ("light", (510, 800))):
        browser.command("Emulation.setEmulatedMedia", page, features=[{"name": "prefers-color-scheme", "value": scheme}])
        for width in widths:
            browser.command("Emulation.setDeviceMetricsOverride", page, width=width, height=900, deviceScaleFactor=1, mobile=False)
            browser.wait(page, f"innerWidth === {width}", "the window never changed")
            box = browser.evaluate(page, """(() => { const r = (s) => document.querySelector(s).getBoundingClientRect();
              return {deck: [r(".deck").left, r(".deck").right], column: [r(".hero").left, r(".hero").right], status: r(".status").bottom,
                      top: r(".deck").top, scroll: document.documentElement.scrollWidth, color: getComputedStyle(document.body).color}; })()""")
            assert box["scroll"] <= width, box
            assert (box["color"] == "rgb(236, 236, 239)") == (scheme == "dark"), box
            if width <= 800:
                left, right = box["deck"][0] - box["column"][0], box["column"][1] - box["deck"][1]
                assert abs(left - right) <= 1 and box["top"] >= box["status"], box


def test_the_popup_reads_the_browsers_own_catalogue(extension, panel):
    """No stand-in: the packaged _locales through the real chrome.i18n, in the browser's language."""
    browser, worker, _ = extension
    store_player(browser, worker, PLAYER)
    page = panel(lang=None)
    browser.wait(page, "!document.getElementById('gates').hidden", "the gates never showed")
    ui = browser.evaluate(page, "chrome.i18n.getUILanguage()")
    result = browser.evaluate(page, """({lang: document.documentElement.lang, open: document.getElementById("gatesOpen").textContent,
      gates: document.getElementById("gatesText").textContent})""")
    lang = ui.split("-")[0] if ui.split("-")[0] in LANGS else "en"
    assert result["lang"] == lang
    assert result["open"] == messages(lang)["gates_open"]["message"]
    assert result["gates"] == messages(lang)["gates_waiting"]["message"].replace("{n}", "12")


def test_the_desktop_wins_and_the_panel_works_from_the_keyboard_with_the_real_worker(extension, panel):
    """The MV3 worker woken without the relay's replay (its desktop is null) still reads the stored player
    as playing: it hides a playing SoundCloud tab, and the panel shows the app even over a remembered
    SoundCloud source. The controls take Tab in reading order, and Enter on Skip track goes through the
    worker, which refuses it here (no app behind it): the panel says so and keeps the focus on the button,
    which comes back. Once the app pauses, the playing tab takes the panel."""
    browser, worker, _ = extension
    state = dict(PLAYER, at=time.time())
    assert browser.evaluate(worker, "desktop") is None
    # A playing SoundCloud tab without loading SoundCloud: the worker's own tab scan answers with it.
    tab = dict(source="soundcloud", target="sc:1", startedAt=1, title="Tab Track", artist="Tab Artist", artwork="",
               playing=True, duration=200.0, seekable=True, position=10.0, at=time.time(), canToggle=True,
               canPrev=True, canNext=True)
    browser.evaluate(worker, f"(globalThis.djdPlayers = players, players = async () => [{{tab: {{id: 7, active: true}},"
                             f" state: {json.dumps(tab)}}}], true)")
    browser.evaluate(worker, f"djdTestSet({{djdPlayer: {json.dumps(state)}, djdStatus: {{connected: true}},"
                             " djdPanelSource: 'soundcloud'}).then(() => true)")
    page = panel(prelude=OVER_A_SET)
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


def luminance(color):
    channels = [int(c) / 255 for c in color[color.index("(") + 1:color.index(")")].split(",")[:3]]
    r, g, b = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in channels]
    return .2126 * r + .7152 * g + .0722 * b


def contrast(a, b):
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + .05) / (low + .05)


@pytest.mark.parametrize("dark", [True, False], ids=["dark", "light"])
def test_the_focus_ring_stands_out_on_the_panel_and_its_cards(extension, panel, dark):
    """WCAG 2.2 SC 1.4.11: a keyboard's focus ring keeps 3:1 against what is around it, on the panel and on a card,
    even with the palest colour pair, in the app's theme (here the opposite of the browser's)."""
    browser, worker, _ = extension
    store_player(browser, worker, dict(PLAYER, colors=PALE, dark=dark))
    page = panel(dark=not dark)
    browser.wait(page, "!document.getElementById('gates').hidden && !document.getElementById('job').hidden", "the cards never showed")
    assert browser.evaluate(page, "document.documentElement.dataset.theme") == ("dark" if dark else "light")
    browser.command("Page.bringToFront", page)
    for wanted in ("gatesOpen", "seek", "toggle", "skipTrack", "cancel"):
        tab_to(browser, page, wanted)
        visible, style, width, ring, under = browser.evaluate(page, """(() => { const e = document.activeElement, ring = getComputedStyle(e);
          const under = e.closest(".card") ?? document.body;
          return [e.matches(":focus-visible"), ring.outlineStyle, parseFloat(ring.outlineWidth), ring.outlineColor,
                  getComputedStyle(under).backgroundColor]; })()""")
        assert visible and style == "solid" and width >= 2, wanted
        assert contrast(ring, under) >= 3, (wanted, ring, under, round(contrast(ring, under), 2))


def test_the_focus_stays_in_the_panel_when_its_control_goes_away(extension, panel):
    """A focused control the app's state hides (a finished job's Cancel, answered gates, Skip track at the
    queue's end) hands the keyboard to the seek bar, never to the page: a held or second Enter or Space
    meant for the control that went neither skips, cancels, answers the gates nor changes the track."""
    browser, worker, _ = extension
    def store(**changes):
        store_player(browser, worker, {**PLAYER, **changes})
    store()
    record = """const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime); globalThis.djdSent = [];
      chrome.runtime.sendMessage = (m) => (["browser-playing", "page"].includes(m?.op) || djdSent.push(m.op), djdSend(m));"""
    page = panel(prelude=record)
    focus = lambda: browser.evaluate(page, "document.activeElement.id || document.activeElement.tagName")  # noqa: E731
    browser.wait(page, "!document.getElementById('job').hidden && !document.getElementById('gates').hidden", "the cards never showed")
    browser.command("Page.bringToFront", page)
    tab_to(browser, page, "cancel")
    store(jobs=dict(PLAYER["jobs"], busy=False, state="finished"))
    browser.wait(page, "document.getElementById('job').hidden", "the job never ended")
    after_job = focus()
    key(browser, page, "Enter", "down", repeat=True)
    key(browser, page, "Enter")
    key(browser, page, "Enter")
    key(browser, page, " ")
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


# Records what the panel sends for these messages and answers it here, so only the panel is under test.
RECORD = """globalThis.djdSent = []; const djdSend = chrome.runtime.sendMessage.bind(chrome.runtime);
  chrome.runtime.sendMessage = (m) => ["skip-track", "cancel", "launch", "seek"].includes(m?.op)
    ? (djdSent.push(m), Promise.resolve(m.op === "launch" ? {code: "timeout"} : true)) : djdSend(m);"""


def test_a_press_acts_once_on_what_it_began_on(extension, panel):
    """The browser's own order of pointer, key and click events, against Skip track's queue position and Cancel's
    job changing while a press is held. js/popup_harness.js has every combination."""
    browser, worker, _ = extension
    store_player(browser, worker, None)
    page = panel(prelude=RECORD)
    browser.command("Page.bringToFront", page)
    ids = iter(f"{n:032x}" for n in range(1, 99))
    control = "skipTrack"

    def store(**changes):
        """The next queue position or job."""
        new = next(ids)
        player = dict(skipToken=new, jobs=None) if control == "skipTrack" else dict(skipToken="", jobs=dict(PLAYER["jobs"], id=new))
        store_player(browser, worker, {**PLAYER, "needs": 0, **player, **changes})
        browser.wait(page, f"(state?.jobs?.id ?? state?.skipToken) === '{new}' && !document.getElementById('{control}').hidden", f"{new} never showed")
        return new

    def pointer(kind, count=1):
        x, y = browser.evaluate(page, "(({x, y, width, height}) => [x + width / 2, y + height / 2])"
                                      f"(document.getElementById('{control}').getBoundingClientRect())")
        mouse(browser, page, kind, x, y, count)

    def click(count=1):
        pointer("mousePressed", count)
        pointer("mouseReleased", count)

    def held(name):  # the key's repeats, flagged and (Firefox on X11) not
        for repeat in (True, False, True):
            key(browser, page, name, "down", repeat=repeat)

    def sent():
        return [m.get("token") or m.get("operationId") or m["op"] for m in browser.evaluate(page, "djdSent.splice(0)")]

    for control in ("skipTrack", "cancel"):
        store()
        pointer("mousePressed")
        key(browser, page, "Shift")  # a release of something else ends no press
        store()
        pointer("mouseReleased")
        assert sent() == [], "a pointer released over another"
        browser.evaluate(page, f"(document.getElementById('{control}').focus(), true)")
        key(browser, page, " ", "down")
        third = store()
        held(" ")
        key(browser, page, " ", "up")
        assert sent() == [], "Space held over another"
        key(browser, page, "Enter", "down")
        fourth = store()
        held("Enter")
        key(browser, page, "Enter", "up")
        assert sent() == [third], "Enter held over another"
        click()
        click()
        assert sent() == [fourth], "two clicks on the same one"
        fifth = store()
        browser.evaluate(page, f"(document.getElementById('{control}').click(), true)")
        assert sent() == [fifth], "an assistive click"
    control = "skipTrack"
    sixth = store()
    click()
    store()
    click(2)
    assert sent() == [sixth], "a double click over the queue's move"
    # Nothing to seek, so with its Cancel gone a held Enter is on the record, which would open the app.
    control = "cancel"
    last = store(title="", duration=0)
    browser.evaluate(page, "(document.getElementById('cancel').focus(), true)")
    key(browser, page, "Enter", "down")
    store_player(browser, worker, dict(PLAYER, needs=0, jobs=None, skipToken="", title="", duration=0))
    browser.wait(page, "document.activeElement.id === 'record'", "the record never took the focus")
    held("Enter")
    key(browser, page, "Enter", "up")
    assert sent() == [last]


def test_a_seek_gesture_stays_with_its_playback_occurrence(extension, panel):
    """A real mouse on the bar: Chromium sends no input for a press on the thumb itself until the pointer moves, and
    no change for a drag released where it began. Neither may reach the next occurrence or leave the bar dragged."""
    browser, worker, _ = extension
    ids = iter(f"{n:032x}" for n in range(1, 99))

    def store():
        new = next(ids)
        store_player(browser, worker, dict(PLAYER, needs=0, jobs=None, playing=False, position=60.0, duration=300.0, playbackId=new))
        browser.wait(page, f"state?.playbackId === '{new}'", "the occurrence never showed")
        return new

    def pointer(kind, value, dx=0):  # popup.css makes the thumb 16 px, so its centre travels the bar's width less 16
        x, y = browser.evaluate(page, f"""(() => {{ const r = document.getElementById('seek').getBoundingClientRect();
          return [r.left + 8 + (r.width - 16) * {value} / 1000, r.top + r.height / 2]; }})()""")
        mouse(browser, page, kind, x + dx, y)

    def sent():  # after the drag's own end, which waits for the change event
        messages = browser.evaluate(page, "new Promise((r) => setTimeout(() => r(djdSent.splice(0)), 50))")
        return [(round(m["fraction"] * 300), m["playbackId"]) for m in messages]

    store_player(browser, worker, None)
    page = panel(prelude=RECORD)
    browser.command("Page.bringToFront", page)
    for start in (200, 500):  # on the thumb, and beside it
        store()
        pointer("mousePressed", start)
        now = store()
        pointer("mouseMoved", 800)
        pointer("mouseReleased", 800)
        assert sent() == [], "a drag across occurrences"
        assert browser.evaluate(page, "document.getElementById('elapsed').textContent") == "1:00"
    pointer("mousePressed", 200)
    pointer("mouseMoved", 200, 60)
    pointer("mouseMoved", 200)
    pointer("mouseReleased", 200)
    assert sent() == [], "released where it began"
    key(browser, page, "ArrowRight")
    assert sent() == [(65, now)], "a key after it"
    now = store()
    pointer("mousePressed", 800)
    pointer("mouseReleased", 800)
    assert sent() == [(240, now)], "a click on the bar"
    pointer("mousePressed", 800)
    pointer("mouseMoved", 300)
    pointer("mouseReleased", 300)
    assert sent() == [(90, now)], "a drag"


def test_a_held_enter_opens_one_tab_from_the_welcome_page(extension, panel):
    """The welcome page's links and keys open or ask once per press of Enter, with the held key's keydowns
    flagged or not (Firefox on X11). Clicks are counted and kept from navigating."""
    browser, worker, _ = extension
    store_player(browser, worker, None)
    count = """globalThis.djdClicks = [];
      document.addEventListener("click", (e) => { const a = e.target.closest("a"); if (a) { djdClicks.push(a.href); e.preventDefault(); } }, true);"""
    page = panel("welcome.html", width=1280, height=900, prelude=count)
    browser.command("Page.bringToFront", page)
    browser.wait(page, "document.readyState === 'complete'", "the page never loaded")
    browser.evaluate(page, "(document.querySelectorAll('.links a')[1].focus(), true)")
    for repeat in (False, False, True):
        key(browser, page, "Enter", "down", repeat=repeat)
    key(browser, page, "Enter", "up")
    key(browser, page, "Enter")
    assert browser.evaluate(page, "djdClicks") == [LINKS[1], LINKS[1]]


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


def test_the_real_toolbar_panel_fits_a_short_screen(extension):
    """The browser's own toolbar container (action.openPopup over a SoundCloud set) on headless Chromium's
    800 x 600 screen is shorter than 600 px. The panel takes a size that fits it, the same at every opening; only
    past the tightest one, which a wide font can need for every card, does the page scroll to the rest."""
    browser, worker, _ = extension
    notice = max((messages(lang)["skip_unconfirmed"]["message"] for lang in LANGS), key=len)
    few, seen = dict(PLAYER, needs=0, jobs=None), []
    with toolbar_panel(extension) as open_popup:
        for player, cards in ((few, 2), (few, 2), (few, 2), (PLAYER, 4)):
            store_player(browser, worker, player)
            page = open_popup()
            browser.wait(page, "document.readyState === 'complete' && ['gates', 'import', 'job', 'skipTrack']"
                               f".filter((id) => !document.getElementById(id).hidden).length === {cards}",
                         lambda: "cards: " + json.dumps(browser.evaluate(page, "[...document.querySelectorAll('main > *')].filter(e => !e.hidden).map(e => e.id || e.tagName)")))
            if cards == 4:  # with the longest skip notice of any language under them
                browser.evaluate(page, f"(say({json.dumps(notice)}), true)")
            box = browser.evaluate(page, f"""(async () => {{
              // the container has settled once nothing moved for twice the time the panel takes to learn its height
              for (let last, now, since = 0; since < 2 * SETTLE; last = now) {{
                now = JSON.stringify([innerHeight, {LAYOUT}]);
                since = now === last ? since + 50 : 0;
                await new Promise((r) => setTimeout(r, 50));
              }}
              const layout = {LAYOUT}, page = document.documentElement;
              const out = [...document.querySelectorAll("#panel button, #panel input")].filter((e) => e.getClientRects().length).filter((e) => {{
                e.scrollIntoView({{ block: "nearest", behavior: "instant" }});
                const box = e.getBoundingClientRect();
                return box.top < -1 || box.bottom > innerHeight + 1 || box.left < 0 || box.right > page.clientWidth;
              }}).map((e) => e.id);
              const held = [page, document.body].some((e) => /hidden|clip/.test(getComputedStyle(e).overflowY));
              return {{ layout, out, held, inner: innerHeight, width: page.clientWidth, scroll: page.scrollHeight }};
            }})()""")
            assert box["inner"] < 600 and box["width"] == 320, box
            assert box["scroll"] <= box["inner"] + 1 or box["layout"]["size"] == "tight", box  # 1 px of rounding
            assert box["out"] == [] and not box["held"], box  # scrollIntoView also moves a page its reader cannot scroll
            seen.append(box["layout"])
    assert seen[0] == seen[1] == seen[2], seen
    assert browser.requests == []


def test_a_passing_height_is_no_limit_and_a_lasting_one_is(extension, panel):
    """Firefox passes through low heights while it opens or grows the panel (8 px, or the height before its
    content grew) for well under 100 ms. Such a height never becomes the panel's limit, while one that lasts
    (a short screen's toolbar container) does, and a taller window later lifts it again. The panel's timers of
    200 ms and more run when the test says so."""
    browser, worker, _ = extension
    store_player(browser, worker, dict(PLAYER, needs=0, jobs=None))
    page = panel(prelude="""(() => {
      const set = setTimeout, clear = clearTimeout, timers = new Map();
      let id = 0;
      globalThis.setTimeout = (run, ms = 0) => ms < 200 ? set(run, ms) : (timers.set(--id, run), id);
      globalThis.clearTimeout = (id) => timers.delete(id) || clear(id);
      globalThis.djdPassTime = () => { const due = [...timers.values()]; timers.clear(); due.forEach((run) => run()); };
    })();""")

    def height(h):
        browser.command("Emulation.setDeviceMetricsOverride", page, width=320, height=h, deviceScaleFactor=1, mobile=False)
        browser.wait(page, f"seen === {h}", "the panel never noticed the window's height")

    def layout(expression="0"):
        return browser.evaluate(page, f"({expression}, new Promise((r) => setTimeout(() => r({LAYOUT}), 50)))")

    browser.wait(page, "!document.getElementById('skipTrack').hidden", "Skip track never showed")
    opened = layout()
    for passing in (8, 300):
        height(passing)
        assert layout()["room"] == opened["room"]
        height(600)
        assert layout("djdPassTime()") == opened
    height(380)
    lasting = layout("djdPassTime()")
    assert lasting["room"] == 380 and lasting["size"] in ("mini", "tight"), lasting
    height(600)
    assert layout() == opened
