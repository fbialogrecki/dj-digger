"""The real soundcloud.js footer waveform on SoundCloud-shaped offline pages, in sandboxed Chromium.

The two pages copy the structure captured signed in on 2026-12-02 (docs/soundcloud-waveform-findings.md):
a classic station hero in the top document, and the new track layout whose page is a same-origin iframe.
Their players are fixtures; this proves the script's behaviour on that structure, not on live SoundCloud.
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
STATION = "https://soundcloud.com/discover/sets/track-stations:1"
TRACK = "https://soundcloud.com/fixture/a"
FRAME = "https://soundcloud.com/n/fixture/a?embedded=true&v2_layout=true"

# A's ink sits left of 30 %, B's right of 70 %; the oracle samples 12/64 and 52/64 of the footer art.
INK = """const ink = (name, i, n) => (name === 'a' ? i < n * 0.3 : i >= n * 0.7);"""
FOOTER = """<div class="playControls" style="position:fixed;left:0;right:0;bottom:0;height:48px;background:#222">
 <section class="playControls__inner" role="contentinfo">
  <button class="playControl playing">Play</button>
  <div class="playbackTimeline is-scrubbable has-sound" style="display:inline-flex;align-items:center">
   <div class="playbackTimeline__timePassed"><span aria-hidden="true">0:00</span></div>
   <div class="playbackTimeline__progressWrapper" role="progressbar" tabindex="0" aria-valuenow="0" aria-valuemax="200"
        style="position:relative;width:520px;height:24px;color:#f50">
    <div class="playbackTimeline__progressBackground" style="position:absolute;top:11px;left:0;right:0;height:2px;background:#666"></div>
    <div class="playbackTimeline__progressBar" style="position:absolute;top:11px;left:0;width:0;height:2px;background:#f50"></div>
    <div class="playbackTimeline__progressHandle"></div>
   </div>
   <div class="playbackTimeline__duration"><span aria-hidden="true">3:20</span></div>
  </div>
  <div class="playbackSoundBadge"><a class="playbackSoundBadge__titleLink" href="/fixture/a">A</a></div>
 </section>
</div>
<script>
// The fixture's native seek: click, drag and arrow keys on the progressbar, as SoundCloud's own player.
const bar = document.querySelector('.playbackTimeline__progressWrapper');
const fmt = s => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
const seek = s => {
  const max = +bar.getAttribute('aria-valuemax');
  s = Math.max(0, Math.min(max, Math.round(s)));
  bar.setAttribute('aria-valuenow', s);
  bar.querySelector('.playbackTimeline__progressBar').style.width = `${s / max * 100}%`;
  document.querySelector('.playbackTimeline__timePassed span').textContent = fmt(s);
};
const at = e => { const r = bar.getBoundingClientRect(); return (e.clientX - r.left) / r.width * bar.getAttribute('aria-valuemax'); };
let dragging = false;
bar.addEventListener('mousedown', e => { dragging = true; bar.focus(); seek(at(e)); });
addEventListener('mousemove', e => dragging && seek(at(e)));
addEventListener('mouseup', () => { dragging = false; });
bar.addEventListener('keydown', e => e.key === 'ArrowRight' && seek(+bar.getAttribute('aria-valuenow') + 1));
const footer = (name, max) => {
  const link = document.querySelector('.playbackSoundBadge__titleLink');
  link.href = `/fixture/${name}`;
  bar.setAttribute('aria-valuemax', max);
  document.querySelector('.playbackTimeline__duration span').textContent = fmt(max);
  seek(0);
};
</script>"""

STATION_HTML = f"""<!doctype html><html><body style="margin:0;background:#000">
<header class="header" style="position:fixed;top:0;left:0;right:0;height:46px;background:#111;z-index:2"></header>
<style>.waveform {{ position: relative; height: 100px }} .sceneLayer {{ position: absolute; inset: 0 }}</style>
<div style="height:120px"></div>
<div class="systemPlaylistHero fullHero">
 <h2 class="fullHero__title"><a class="sc-link-primary fullHero__titleTextText" href="/fixture/a">A</a></h2>
 <div class="fullHero__waveform"><div class="waveformWrapper"><div class="waveformWrapper__waveform" id="holder"></div></div></div>
</div>
<div style="height:3000px"></div>
{FOOTER}
<script>
{INK}
const wave = (name, playing) => {{
  const w = document.createElement('div');
  w.className = 'waveform loaded' + (playing ? ' playing' : '');
  w.innerHTML = '<div class="waveform__layer waveform__scene">' +
    ['', ' waveformCommentsNode loaded', ''].map(c => `<canvas class="g-box-full sceneLayer${{c}}" width="784" height="100"></canvas>`).join('') + '</div>';
  const g = w.querySelector('canvas').getContext('2d');
  g.fillStyle = '#fff';
  for (let i = 0; i < 261; i++) if (ink(name, i, 261)) g.fillRect(i * 3, 20, 2, 60);
  document.getElementById('holder').replaceChildren(w);
}};
wave('a', true);
window.hostPlayer = {{
  pause(paused) {{ document.querySelector('.fullHero .waveform').classList.toggle('playing', !paused); }},
  next() {{ footer('c', 240); wave('a', false); }},  // after Next the hero keeps its seed, unplayed
}};
</script></body></html>"""

TRACK_HTML = f"""<!doctype html><html><body style="margin:0;background:#000">
<header class="header" style="position:fixed;top:0;left:0;right:0;height:46px;background:#111"></header>
<iframe id="__WEBI_IFRAME_PRELOADED__" class="webiIframe webiIframeV2Layout playerVisible" src="{FRAME}"
        style="position:fixed;top:46px;left:0;width:100%;height:calc(100% - 94px);border:0"></iframe>
{FOOTER}
<script>
const page = () => document.getElementById('__WEBI_IFRAME_PRELOADED__').contentWindow;
window.hostPlayer = {{
  navigate(name) {{  // an SPA change: both URLs move, the old slider stays mounted
    history.pushState(null, '', `/fixture/${{name}}`);
    page().history.pushState(null, '', `/n/fixture/${{name}}?embedded=true`);
  }},
  play: footer,
  swap(name, ms) {{ page().slider(name, ms); }},
  drop() {{ page().document.querySelector('[role=slider]').remove(); }},
}};
</script></body></html>"""

FRAME_HTML = f"""<!doctype html><html><body style="margin:0;height:100%;background:#000">
<div id="navigation-shell-right-side-container" style="position:absolute;inset:0;overflow-y:auto">
 <main id="main"><div style="height:93px"></div><div style="width:784px;height:130px" id="holder"></div>
 <div style="height:3000px"></div></main>
</div>
<script>
{INK}
let serial = 0;
window.slider = (name, ms) => {{
  const id = `_r_${{++serial}}_`;
  const rects = Array.from({{length: 261}}, (_, i) =>
    `<rect width="2" height="${{ink(name, i, 261) ? 46 : 0}}" x="${{i * 3}}" y="${{ink(name, i, 261) ? 19 : 65}}"></rect>`).join('');
  const holder = document.getElementById('holder');
  // Live, the previous page stays mounted under display: none after an SPA change.
  if (holder.firstChild) {{
    const kept = document.getElementById('main').appendChild(document.createElement('div'));
    kept.style.display = 'none';
    kept.append(...holder.childNodes);
  }}
  holder.innerHTML = `<div><div role="slider" tabindex="0" aria-valuemin="0"
    aria-valuemax="${{ms}}" aria-valuenow="0" style="width:100%;height:100%">
    <svg aria-hidden="true" viewBox="0 0 784 130" preserveAspectRatio="none" style="display:block;width:100%;height:100%">
     <defs><clipPath id="waveform-progress-${{id}}-played"><rect width="0" height="130" x="0" y="0"></rect></clipPath>
      <clipPath id="waveform-progress-${{id}}-unplayed"><rect width="784" height="130" x="0" y="0"></rect></clipPath></defs>
     <g style="opacity:.75"><g fill="var(--mui-palette-contrast-light)" clip-path="url(#waveform-progress-${{id}}-unplayed)">${{rects}}</g>
      <g fill="var(--mui-palette-contrast-contrastText)" clip-path="url(#waveform-progress-${{id}}-played)">${{rects}}</g></g>
    </svg></div></div>`;
}};
slider('a', 200000);
</script></body></html>"""

PAGES = {STATION: STATION_HTML, TRACK: TRACK_HTML, FRAME: FRAME_HTML}
ART = """(() => {
  const all = [...document.querySelectorAll('.playControls canvas')].filter(c => c.checkVisibility() && c.clientWidth);
  if (!all.length) return null;
  if (all.length !== 1) return 'ambiguous';
  const c = all[0], g = c.getContext('2d');
  const r = c.getBoundingClientRect(), bar = document.querySelector('.playbackTimeline__progressWrapper').getBoundingClientRect();
  if (Math.abs(r.left - bar.left) > 1 || Math.abs(r.width - bar.width) > 1 || getComputedStyle(c).pointerEvents !== 'none') return 'misplaced';
  const alpha = x => Math.max(...g.getImageData(Math.floor(x * c.width), 0, 1, c.height).data.filter((_, i) => i % 4 === 3));
  const [a, b] = [alpha(12 / 64), alpha(52 / 64)];
  return a && !b ? 'A' : b && !a ? 'B' : 'unrecognized bitmap';
})()"""


class Chromium:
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
            if message.get("method") == "Fetch.requestPaused":
                request = message["params"]
                url = request["request"]["url"]
                if not url.startswith("chrome-extension://"):
                    self.requests.append(url)
                if url in PAGES and request["resourceType"] in ("Document", "SubFrame"):
                    self.send("Fetch.fulfillRequest", requestId=request["requestId"], responseCode=200, responseHeaders=[
                        {"name": "Content-Type", "value": "text/html; charset=utf-8"},
                        {"name": "Content-Security-Policy", "value": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-src https://soundcloud.com"}],
                        body=base64.b64encode(PAGES[url].encode()).decode())
                else:
                    self.send("Fetch.failRequest", requestId=request["requestId"], errorReason="BlockedByClient")
            elif message.get("id") == wanted:
                assert "error" not in message, (method, message["error"])
                return message["result"]


class Page:
    def __init__(self, browser, url):
        self.browser = browser
        target = browser.command("Target.createTarget", url="about:blank")["targetId"]
        self.session = browser.command("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        browser.command("Page.navigate", self.session, url=url)
        self.wait("document.readyState === 'complete'")

    def js(self, expression):
        reply = self.browser.command("Runtime.evaluate", self.session, expression=expression, awaitPromise=True,
                                     returnByValue=True)
        assert "exceptionDetails" not in reply, reply["exceptionDetails"]
        return reply["result"].get("value")

    def wait(self, expression, timeout=10):
        deadline = time.monotonic() + timeout
        while not self.js(expression):
            assert time.monotonic() < deadline, expression
            time.sleep(.05)

    def art(self):
        self.js("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")
        return self.js(ART)

    def expect(self, expected):
        deadline = time.monotonic() + 3
        while (actual := self.art()) != expected:
            assert time.monotonic() < deadline, f"footer art: expected {expected!r}, saw {actual!r}"
            time.sleep(.05)
        return True

    def mouse(self, kind, x, y, buttons=1):
        self.browser.command("Input.dispatchMouseEvent", self.session, type=kind, x=x, y=y, button="left",
                             buttons=buttons, clickCount=1)

    def native_seek(self):
        """Click at 50 %, off centre, drag and keys still drive the native bar under the decoration."""
        x, y, width = self.js("""(() => { const r = document.querySelector('.playbackTimeline__progressWrapper')
            .getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2, r.width]; })()""")
        now = "+document.querySelector('.playbackTimeline__progressWrapper').getAttribute('aria-valuenow')"
        maximum = self.js("+document.querySelector('.playbackTimeline__progressWrapper').getAttribute('aria-valuemax')")
        self.mouse("mousePressed", x, y)
        self.mouse("mouseReleased", x, y, 0)
        assert abs(self.js(now) / maximum - 0.5) <= 0.01
        assert self.js("document.activeElement === document.querySelector('.playbackTimeline__progressWrapper')")
        for kind in ("keyDown", "keyUp"):
            self.browser.command("Input.dispatchKeyEvent", self.session, type=kind, key="ArrowRight", code="ArrowRight",
                                 windowsVirtualKeyCode=39)
        position = self.js(now)
        assert position == round(maximum / 2) + 1
        assert self.js("document.querySelector('.playbackTimeline__timePassed span').textContent") == \
            f"{position // 60}:{position % 60:02}"
        self.mouse("mousePressed", x - width / 4, y)
        assert abs(self.js(now) / maximum - 0.25) <= 0.01
        self.mouse("mouseMoved", x + width / 4, y)
        self.mouse("mouseReleased", x + width / 4, y, 0)
        assert abs(self.js(now) / maximum - 0.75) <= 0.01


# Only the control scenarios also run against a browser without the extension.
with_and_without_extension = pytest.mark.parametrize(
    "chromium", [True, False], indirect=True, ids=["extension", "no-extension"],
)


@pytest.fixture
def chromium(request):
    if not CHROMIUM or os.name != "posix":
        pytest.skip("requires Chromium with a POSIX debugging pipe")
    extension = getattr(request, "param", True)
    profile = tempfile.mkdtemp(prefix="djd-wave-")  # short: Chromium's singleton socket path is length limited
    env = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "DBUS_SESSION_BUS_ADDRESS")}
    env.update(HOME=profile, XDG_CONFIG_HOME=f"{profile}/config", XDG_CACHE_HOME=f"{profile}/cache",
               XDG_DATA_HOME=f"{profile}/data")
    with subprocess.Popen(
        ["sh", "-c", 'exec "$@" 3<&0 4>&1 </dev/null >/dev/null', "cdp", CHROMIUM,
         "--headless", "--remote-debugging-pipe", "--enable-unsafe-extension-debugging", "--no-first-run",
         "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND",
         "--proxy-server=http://127.0.0.1:9", "--window-size=1280,900", f"--user-data-dir={profile}", "about:blank"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0, env=env,
    ) as process:
        browser = Chromium(process)
        try:
            if extension:
                try:
                    browser.extension_id = browser.command("Extensions.loadUnpacked", path=str(EXTENSION))["id"]
                except AssertionError as error:
                    pytest.skip(f"this Chromium cannot load an unpacked extension over CDP: {error}")
                # The install opens welcome.html in front, which would leave the fixture tab hidden.
                for _ in range(100):
                    welcome = [t for t in browser.command("Target.getTargets")["targetInfos"]
                               if t["type"] == "page" and t["url"].endswith("/welcome.html")]
                    if welcome:
                        browser.command("Target.closeTarget", targetId=welcome[0]["targetId"])
                        break
                    time.sleep(.05)
            browser.command("Fetch.enable", patterns=[{"urlPattern": "*"}])
            yield browser, extension
        finally:
            if process.poll() is None:
                process.kill()
            shutil.rmtree(profile, ignore_errors=True)


def scroll_station(page, y):
    page.js(f"scrollTo(0, {y}); true")


def scroll_track(page, y):
    page.js(f"document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument"
            f".getElementById('navigation-shell-right-side-container').scrollTop = {y}; true")


@with_and_without_extension
def test_station_hero_waveform_follows_only_its_own_playing_sound(chromium):
    browser, extension = chromium
    page = Page(browser, STATION)
    on = (lambda art: art) if extension else (lambda art: None)
    scroll_station(page, 0)
    assert page.expect(None)  # hero in view
    scroll_station(page, page.js("document.querySelector('.waveform').getBoundingClientRect().top") - 20)
    assert page.expect(None)  # half under the header is still in view
    scroll_station(page, 400)
    assert page.expect(on("A"))
    page.js("history.replaceState(null, '', location.pathname + '?si=share'); true")  # same page, new query
    assert page.expect(on("A"))
    page.native_seek()
    assert page.expect(on("A"))
    scroll_station(page, 0)
    assert page.expect(None)
    scroll_station(page, 400)
    assert page.expect(on("A"))
    page.js("hostPlayer.pause(true)")  # the hero is no longer the playing sound
    assert page.expect(None)
    page.js("hostPlayer.pause(false)")
    assert page.expect(on("A"))
    page.js("hostPlayer.next()")  # footer C, hero still the seed A
    assert page.expect(None)
    page.native_seek()
    assert browser.requests == [STATION]  # no request beyond the document, with or without the extension


@with_and_without_extension
def test_new_layout_waveform_never_outlives_an_spa_change(chromium):
    browser, extension = chromium
    page = Page(browser, TRACK)
    page.wait("!!document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument?.querySelector('[role=slider]')")
    on = (lambda art: art) if extension else (lambda art: None)
    scroll_track(page, 0)
    assert page.expect(None)
    scroll_track(page, 93 + 60)  # the slider's top 60 px scrolled out, the rest still visible
    assert page.expect(None)
    scroll_track(page, 400)
    assert page.expect(on("A"))
    page.native_seek()
    scroll_track(page, 0)
    assert page.expect(None)
    scroll_track(page, 400)
    assert page.expect(on("A"))
    page.js("hostPlayer.navigate('b')")  # footer still plays A
    assert page.expect(None)
    page.js("hostPlayer.play('b', 200)")  # B plays, same duration, A's slider still mounted
    assert page.expect(None)
    time.sleep(.3)
    assert page.art() is None
    page.js("hostPlayer.swap('b', 200000)")
    assert page.expect(on("B"))
    page.js("hostPlayer.drop()")  # no data: plain native bar
    assert page.expect(None)
    page.native_seek()
    assert browser.requests == [TRACK, FRAME]


def calls(page, seconds, action="0"):
    """How often the content script's named functions ran over `seconds` after `action` (V8 precise coverage)."""
    page.browser.command("Profiler.enable", page.session)
    page.browser.command("Profiler.startPreciseCoverage", page.session, callCount=True, detailed=False)
    page.browser.command("Profiler.takePreciseCoverage", page.session)  # counting starts here
    page.js(action)
    time.sleep(seconds)
    scripts = page.browser.command("Profiler.takePreciseCoverage", page.session)["result"]
    page.browser.command("Profiler.stopPreciseCoverage", page.session)
    [script] = [s for s in scripts if s["url"].endswith("/soundcloud.js")]
    return {f["functionName"]: f["ranges"][0]["count"] for f in script["functions"] if f["functionName"]}


def shown_track(chromium):
    browser, _ = chromium
    page = Page(browser, TRACK)
    page.wait("!!document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument?.querySelector('[role=slider]')")
    scroll_track(page, 400)
    assert page.expect("A")
    return page


def test_freshness_recheck_does_not_rescan_the_import_buttons(chromium):
    page = shown_track(chromium)
    counts = calls(page, .6)  # the copy is up and nothing changes: only the 100 ms recheck runs
    assert counts.get("wave", 0) >= 4 and counts.get("scan", 0) == 0, counts
    counts = calls(page, .4, "hostPlayer.navigate('b')")  # pushState changes no DOM: the recheck alone sees it
    assert counts.get("scan", 0) >= 1, counts  # a changed route still rescans the import buttons
    assert page.expect(None)  # and A's copy is gone


@pytest.mark.parametrize("ms, s", [(None, None), ("0", "0"), ("-200000", "-200"), ("x", "x"), (None, "200"),
                                   ("200000", None)])
def test_new_layout_needs_a_known_positive_duration(chromium, ms, s):
    page = shown_track(chromium)
    set_max = """(([ms, s]) => {
      const slider = document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument.querySelector('[role=slider]');
      const bar = document.querySelector('.playbackTimeline__progressWrapper');
      for (const [e, v] of [[slider, ms], [bar, s]]) v === null ? e.removeAttribute('aria-valuemax') : e.setAttribute('aria-valuemax', v);
      return true; })"""
    page.js(f"{set_max}({json.dumps([ms, s])})")
    assert page.expect(None)
    page.js(f"{set_max}(['200000', '200'])")  # the same elements with a valid duration decorate again
    assert page.expect("A")


def test_isolated_footer_transport_and_generation_checks(chromium, monkeypatch):
    browser, _ = chromium
    url = "https://soundcloud.com/fixture/player"
    html = FOOTER.replace('<button class="playControl playing">Play</button>', """
        <button class="skipControl skipControl__previous" onclick="footer('a', 200)"></button>
        <button class="playControl playing" onclick="this.classList.toggle('playing')">Play</button>
        <button class="skipControl skipControl__next" onclick="footer('b', 200)"></button>
    """).replace('<div class="playbackSoundBadge">', """
        <div class="playbackSoundBadge">
        <a class="playbackSoundBadge__lightLink">DJ</a>
        <div class="playbackSoundBadge__avatar"><div class="sc-artwork">
        <span class="sc-artwork" style="background-image:url(https://i3.sndcdn.com/artworks-abc-large.jpg)"></span></div></div>
    """)
    monkeypatch.setitem(PAGES, url, "<!doctype html>" + html)
    page = Page(browser, url)
    target = next(t for t in browser.command("Target.getTargets")["targetInfos"]
                  if t["type"] == "service_worker" and browser.extension_id in t["url"])
    worker = browser.command("Target.attachToTarget", targetId=target["targetId"], flatten=True)["sessionId"]

    def player(request=None):
        reply = browser.command("Runtime.evaluate", worker, expression=f"browserPlaying({json.dumps(request)})",
                                awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in reply, reply
        return reply["result"]["value"]

    page.wait("document.readyState === 'complete' && !!document.querySelector('.playControls')")
    assert page.js("typeof djdPlayback") == "undefined"
    state = player()
    assert state["title"] == "A" and state["artist"] == "DJ"
    assert state["artwork"] == "https://i1.sndcdn.com/artworks-abc-t200x200.jpg"
    assert state["playing"] and state["seekable"] and state["duration"] == 200
    assert state["canToggle"] and state["canNext"] and state["canPrev"]
    assert player(dict(action="seek", target=state["target"], fraction=.75))
    assert player()["position"] == 150
    assert player(dict(action="toggle", target=state["target"]))
    paused = player()
    assert not paused["playing"] and paused["startedAt"] == state["startedAt"]
    assert not player(dict(action="toggle", target=state["target"]))
    assert not player(dict(action="pause", target=paused["target"]))
    assert player(dict(action="next", target=paused["target"]))
    assert page.js("document.querySelector('.playbackSoundBadge__titleLink').pathname") == "/fixture/b"
    assert player(dict(action="prev", target=player()["target"]))
    assert page.js("document.querySelector('.playbackSoundBadge__titleLink').pathname") == "/fixture/a"
    page.js("document.querySelector('.playbackTimeline').classList.remove('is-scrubbable')")
    assert not player()["seekable"]
    assert not player(dict(action="seek", target=player()["target"], fraction=.25))
    assert player()["position"] == 0
    # A new start beats focus. Backgrounded documents retain their start through
    # a pause. A stale popup cannot retarget even on an identical path.
    first_target = player()["target"]
    second = Page(browser, url)
    latest = player()
    assert latest["playing"] and latest["target"] != first_target
    assert not player(dict(action="next", target=first_target))
    assert player(dict(action="toggle", target=latest["target"]))
    assert not player()["playing"] and player()["startedAt"] == latest["startedAt"]
    second.js("document.querySelector('.playControls').remove()")
    assert player()["startedAt"] == state["startedAt"]
    page.js("document.querySelector('.playControls').remove()")
    assert player() is None
