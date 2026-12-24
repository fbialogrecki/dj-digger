"""The real extension's buttons, menu item, playlist waveform and "On disk" marks on SoundCloud-shaped offline pages.

The markup copies public pages read signed out on 2026-12-24. The app is a stand-in on the worker's native port, so the
messages between page, worker and app are the real ones; only the app's answers are made up.
"""

import json
import time

import pytest
from cdp import launch_for_extension
from test_webext_soundcloud_waveform import FOOTER, INK, Chromium, Page

HOME, SET, PROFILE = "https://soundcloud.com/discover", "https://soundcloud.com/fixture/sets/list", "https://soundcloud.com/fixture"
POLICY = "default-src 'none'; img-src data:; script-src 'unsafe-inline'; style-src 'unsafe-inline'"
CSS = """<style>
 body { margin: 0; background: #121212; color: #fff; --highlight-color: #303030; --font-primary-color: #fff; font: 14px/20px sans-serif }
 .header { position: fixed; top: 0; left: 0; right: 0; height: 46px; background: #181818; z-index: 2 }
 .sc-button { float: left; height: 32px; min-width: 40px; margin: 0 16px 0 0; border: 0; border-radius: 4px; background: #303030; color: #fff }
 .sc-button-group > :last-child.sc-button { margin: 0 }
 .dropdownMenu { background: #181818; border: 1px solid #333; border-radius: 4px; padding: 8px 0 }
 .moreActions__button { float: none; display: flex; gap: 8px; align-items: center; width: 100%; height: 32px; margin: 0; padding: 6px 12px; background: none }
 .playableTile { position: relative; float: left; width: 180px; height: 230px; margin: 12px }
 .trackItem { display: flex; align-items: center; height: 48px } .trackItem__content { flex: 1 } .trackItem__additional { display: flex }
 .soundTitle__titleContainer { display: flex } .soundTitle__usernameTitleContainer { flex: 1 }
 .waveform { position: relative; height: 100px } .sceneLayer { position: absolute; inset: 0 }
</style><header class="header"></header>"""
TILE = """<div class="playableTile"><a class="playableTile__artworkLink" href="{href}"><div style="height:180px;background:#444"></div></a>
 <div class="playableTile__actions">{more}</div></div>"""
MORE = """<button type="button" class="sc-button-more playableTile__actionButton sc-button sc-button-small" aria-haspopup="true"
 aria-owns="dropdown-button-{n}" title="More">…</button>"""


def tile(n, href, more=True):
    return TILE.format(href=href, more=MORE.format(n=n) if more else "")


# The menu is drawn under <body> when it opens, and a second click on More or a press elsewhere removes it.
MENU = """<script>
let owner = null;
const shut = () => { document.querySelector('.dropdownMenu')?.remove(); owner?.classList.remove('sc-button-selected'); owner = null; };
window.items = ['Repost', 'Share', 'Copy Link', 'Add to Next up'];
document.addEventListener('mousedown', e => { if (!e.target.closest('.dropdownMenu, .sc-button-more')) shut(); });
document.addEventListener('click', e => {
  const more = e.target.closest('.playableTile .sc-button-more');
  if (!more) return;
  const again = more === owner;
  shut();
  if (again) return;
  (owner = more).classList.add('sc-button-selected');
  const menu = document.createElement('div'), r = more.getBoundingClientRect(), up = r.bottom + 160 > innerHeight;
  menu.className = 'dropdownMenu g-z-index-overlay' + (up ? ' ui-flipped-top' : '');
  menu.id = more.getAttribute('aria-owns');
  menu.innerHTML = '<div class="moreActions moreActionsRounded"><div class="moreActions__group">' + items.map(name =>
    `<button type="button" class="sc-button-${name.split(' ')[0].toLowerCase()} sc-button moreActions__button sc-button-medium sc-button-tertiary"
      title="${name}" aria-label="${name}"><div></div><span class="sc-button-label">${name}</span></button>`).join('') + '</div></div>';
  menu.style.position = 'absolute';
  document.body.append(menu);
  menu.style.cssText = `position:absolute;left:${r.left}px;top:${scrollY + (up ? r.top - menu.offsetHeight : r.bottom)}px`;
});
</script>"""
HOME_HTML = f"""<!doctype html><html><head>{CSS}</head><body><div style="height:60px"></div>
{tile(1, "/fixture/sets/list")}{tile(2, "/fixture/a")}{tile(3, "/fixture/sets/none", more=False)}
<div class="trackItem">{tile(6, "/fixture/sets/nested", more=False)}</div>
<div class="playableTile"><a class="playableTile__artworkLink" href="/fixture/sets/one"></a><a class="playableTile__artworkLink" href="/fixture/sets/two"></a></div>
<div class="playableTile"><a class="playableTile__artworkLink" href="/fixture/a"></a><a href="/fixture/sets/list"></a></div>
<div style="clear:both;height:calc(100vh - 600px)"></div>{tile(4, "/fixture/sets/low")}{MENU}</body></html>"""


def track(name, extra=""):
    return f"""<li class="trackList__item"><div class="trackItem {extra}" data-name="{name}"><div class="trackItem__content sc-truncate">
 <a class="trackItem__username" href="/fixture">fixture</a> · <a class="trackItem__trackTitle" href="/fixture/{name}?in=fixture/sets/list">Title {name}</a>
 </div><div class="trackItem__additional"><span class="trackItem__playCount">18.2K</span></div></div></li>"""


BUTTONS = "".join(f'<button type="button" class="sc-button-{name} sc-button-secondary sc-button sc-button-medium">{name[0]}</button>'
                  for name in ("like", "repost", "share"))
SET_HTML = f"""<!doctype html><html><head>{CSS}</head><body><div style="height:120px"></div>
<div class="fullListenHero fullHero"><h1 class="fullHero__title"><span>List</span></h1>
 <div class="fullHero__waveform" style="height:100px"><div id="holder"></div></div></div>
<div class="listenEngagement"><div class="listenEngagement__actions"><div class="sc-button-group">{BUTTONS}</div></div></div>
<ul style="clear:both;padding:12px;list-style:none">{track("a")}{track("b")}{track("c")}</ul>
<div class="sound streamContext"><div class="soundTitle__titleContainer"><div class="soundTitle__usernameTitleContainer">
 <a class="soundTitle__title" href="/fixture/d"><span>Title d</span></a></div><div class="soundTitle__additionalContainer">1 month ago</div></div></div>
<div style="height:3000px"></div>{FOOTER}
<script>
{INK}
// As live: a new element for every track, drawn only once it is on screen, marked as playing only by Play or resume.
const eyes = new IntersectionObserver(seen => seen.forEach(({{ target, isIntersecting }}) => {{
  if (!isIntersecting || target.matches('.loaded') || window.asleep) return;
  target.innerHTML = '<div class="waveform__layer waveform__scene"><canvas class="g-box-full sceneLayer" width="784" height="100"></canvas></div>';
  const g = target.querySelector('canvas').getContext('2d');
  g.fillStyle = '#fff';
  for (let i = 0; i < 261; i++) if (ink(target.dataset.name, i, 261)) g.fillRect(i * 3, 20, 2, 60);
  target.classList.add('loaded');
}}));
const wave = name => {{
  const w = Object.assign(document.createElement('div'), {{ className: 'waveform' }});
  w.dataset.name = name;
  document.getElementById('holder').replaceChildren(w);
  eyes.observe(w);
}};
const row = name => document.querySelectorAll('.trackItem').forEach(r => r.classList.toggle('active', r.dataset.name === name));
document.querySelector('.playControl').classList.remove('playing');
window.hostPlayer = {{
  play(name) {{ row(name); footer(name + '?in=fixture/sets/list', 200); document.querySelector('.waveform').classList.add('playing'); }},
  next(name) {{ row(name); footer(name + '?in=fixture/sets/list', 200); wave(name); }},
  pause() {{ row(''); document.querySelector('.waveform').classList.remove('playing'); }},
}};
wave('a');
</script></body></html>"""
PROFILE_HTML = f"""<!doctype html><html><head>{CSS}</head><body><div style="height:60px"></div>
<div class="userInfoBar__buttons" style="float:right;padding:12px"><div class="sc-button-group">{BUTTONS}</div></div></body></html>"""
DOCUMENTS = {HOME: HOME_HTML, SET: SET_HTML, PROFILE: PROFILE_HTML}

# The app's end of the native port. `disk` holds the tracks with a file; `mute` leaves questions unanswered.
APP = """(() => {
  if (!missing || port !== null) return false;
  connect = () => {};
  globalThis.app = { got: [], disk: [], code: 'accepted', mute: false };
  port = { disconnect() {}, postMessage(m) {
    app.got.push(m);
    if (app.mute) return;
    if (m.event === 'library.request') setTimeout(() => onMessage({ event: 'library.result', request: m.request, onDisk: m.urls.map(u => app.disk.includes(u)) }), 30);
    if (m.event === 'import.request') setTimeout(() => onMessage({ event: 'import.result', request: m.request, code: app.code }), 30);
  } };
  missing = false;
  helloSent = true;
  return true;
})()"""


class Site(Chromium):
    documents = DOCUMENTS

    def paused(self, request, url):
        if url in DOCUMENTS and request["resourceType"] == "Document":
            self.requests.append(url)
            self.fulfill(request, DOCUMENTS[url].encode(), POLICY)
        else:
            super().paused(request, url)

    def install(self):
        super().install()
        self.worker = self.attach_worker(self.extension_id)
        self.wait(self.worker, APP, "the isolated browser did not report a missing native host")

    def app(self, *abilities, **values):
        """The running app's state: what it can do, `disk`, `code`, `mute`. An app of before stage 5 names no abilities."""
        args = {"abilities": list(abilities)} if abilities != (None,) else {}
        self.evaluate(self.worker, f"Object.assign(app, {json.dumps({'disk': [], 'code': 'accepted', 'mute': False, **values})}, {{ got: [] }});"
                      f"onMessage({json.dumps({'cmd': 'player.state', 'importInstance': 'a' * 32, 'args': args})}); true")

    def quit(self):
        self.evaluate(self.worker, "onMessage({ event: 'app-offline', canLaunch: true }); true")

    def got(self, event):
        return self.evaluate(self.worker, f"app.got.filter(m => m.event === {json.dumps(event)})")


@pytest.fixture(scope="module")
def shared():
    with launch_for_extension("djd-site-", "--window-size=1280,900", "--lang=en", LANGUAGE="en") as process:
        yield Site(process)


@pytest.fixture
def site(shared):
    shared.app()
    yield shared
    shared.close_pages()


def middle(page, selector):
    return page.js(f"(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                   " return [r.left + r.width / 2, r.top + r.height / 2]; })()")


def click(page, selector):
    x, y = middle(page, selector)
    for kind, buttons in (("mouseMoved", 0), ("mousePressed", 1), ("mouseReleased", 0)):
        page.mouse(kind, x, y, buttons)


def eventually(read, expected):
    deadline = time.monotonic() + 5
    while (actual := read()) != expected:
        assert time.monotonic() < deadline, f"expected {expected!r}, saw {actual!r}"
        time.sleep(.05)


NOTICE = "document.querySelector('.djd-notice')?.textContent"


def test_the_import_is_the_last_item_of_a_tiles_own_menu(site):
    page = Page(site, HOME)
    page.wait("!!document.querySelector('.djd-import')")
    # Only the tile that has no menu keeps a button of its own, and only when its one artwork link names a playlist.
    assert page.js("[...document.querySelectorAll('.djd-import')].map(b => b.closest('.playableTile').querySelector('a').pathname)") == \
        ["/fixture/sets/none"]
    more = "[aria-owns=dropdown-button-1]"
    click(page, more)
    page.wait("!!document.querySelector('.djd-item')")
    assert page.js("[...document.querySelectorAll('.moreActions__button')].map(b => b.textContent)") == \
        ["Repost", "Share", "Copy Link", "Add to Next up", "Import to DJ Digger"]
    page.js("document.querySelector('.djd-item').click(); true")  # the page's own click starts nothing
    click(page, ".djd-item")
    page.wait("!document.querySelector('.dropdownMenu')")
    assert page.js(f"document.activeElement === document.querySelector('{more}')")
    eventually(lambda: page.js(NOTICE), "Importing in dj-digger…")
    sent = site.got("import.request")
    assert [m["url"] for m in sent] == [SET]
    # A link the page swapped while the menu was open is not the one that was offered.
    click(page, more)
    page.wait("!!document.querySelector('.djd-item')")
    page.js("document.querySelector('.playableTile a').setAttribute('href', '/other/sets/list'); true")
    click(page, ".djd-item")
    page.wait("!document.querySelector('.dropdownMenu')")
    click(page, "[aria-owns=dropdown-button-2]")  # a track's tile gets no item
    page.wait("!!document.querySelector('.dropdownMenu')")
    time.sleep(.2)
    assert not page.js("!!document.querySelector('.djd-item')") and len(site.got("import.request")) == 1


def test_a_menu_that_opened_upwards_still_ends_at_its_button(site):
    page = Page(site, HOME)
    page.wait("!!document.querySelector('.djd-import')")
    click(page, "[aria-owns=dropdown-button-4]")
    page.wait("!!document.querySelector('.ui-flipped-top .djd-item')")
    menu, more = (page.js(f"document.querySelector({json.dumps(s)}).getBoundingClientRect().toJSON()") for s in (".dropdownMenu", "[aria-owns=dropdown-button-4]"))
    assert abs(menu["bottom"] - more["top"]) <= 1


def test_a_menu_without_known_items_brings_the_tile_buttons_back(site):
    page = Page(site, HOME)
    page.js("items = []; true")
    click(page, "[aria-owns=dropdown-button-1]")
    page.wait("document.querySelectorAll('.playableTile > .djd-import').length === 3", 5)


def test_a_tile_button_acts_only_on_the_page_and_link_it_was_made_for(site):
    page = Page(site, HOME)
    page.wait("!!document.querySelector('.djd-import')")
    page.js("document.querySelector('.djd-import').click(); true")  # not the person's click
    page.js("addEventListener('mousedown', () => history.pushState(null, '', '/fixture/sets/elsewhere'), { once: true }); true")
    click(page, ".djd-import")
    page.js("history.back(); true")
    page.wait("location.pathname === '/discover'")
    page.wait("!!document.querySelector('.djd-import')")
    time.sleep(.2)
    assert not site.got("import.request")
    click(page, ".djd-import")
    eventually(lambda: [m["url"] for m in site.got("import.request")], [PROFILE + "/sets/none"])


def test_the_header_shows_a_logo_that_grows_words_without_moving_the_page(site):
    page = Page(site, SET)
    page.wait("!!document.querySelector('.djd-logo')")
    size = "(() => { const r = document.querySelector('.djd-logo > span').getBoundingClientRect(); return [r.width, r.height]; })()"
    layout = "[...document.querySelectorAll('.listenEngagement, .listenEngagement *:not(.djd-logo *)')].map(e => JSON.stringify(e.getBoundingClientRect())).join()"
    assert page.js(size) == [40, 32]
    assert page.js("document.querySelector('.sc-button-group').lastElementChild.className") == "djd-import djd-logo"
    assert page.js("document.querySelector('.djd-logo').getAttribute('aria-label')") == "Import to DJ Digger"
    assert page.js("document.querySelector('.djd-logo').offsetLeft - document.querySelector('.sc-button-share').offsetLeft") == 56
    before = page.js(layout)
    page.mouse("mouseMoved", *middle(page, ".djd-logo"), 0)
    page.wait(size + "[0] > 150")
    assert page.js(layout) == before
    page.mouse("mouseMoved", 600, 600, 0)
    page.wait(size + "[0] === 40")
    # By keyboard, and at once for a person who wants less motion.
    site.command("Emulation.setEmulatedMedia", page.session, features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
    page.js("document.querySelector('.sc-button-share').focus(); true")
    for kind in ("keyDown", "keyUp"):
        site.command("Input.dispatchKeyEvent", page.session, type=kind, key="Tab", code="Tab", windowsVirtualKeyCode=9)
    assert page.js("document.activeElement.className") == "djd-import djd-logo"
    assert page.js(size)[0] > 150
    click(page, ".djd-logo")
    eventually(lambda: [m["url"] for m in site.got("import.request")], [SET])
    eventually(lambda: page.js(NOTICE), "Importing in dj-digger…")


def test_the_profile_button_needs_an_app_with_the_panel(site):
    site.app(None, code="accepted")  # an app of before this change: it would import the whole profile at once
    page = Page(site, PROFILE)
    time.sleep(.4)
    assert not page.js("!!document.querySelector('.djd-logo')")
    site.app("profile-panel", "something-newer")
    page.wait("!!document.querySelector('.djd-logo.djd-end')")
    right = "document.querySelector('.djd-logo > span').getBoundingClientRect().right"
    at_rest = page.js(right)
    click(page, ".djd-logo")
    eventually(lambda: page.js(NOTICE), "Choose what to import in dj-digger.")
    assert [m["url"] for m in site.got("import.request")] == [PROFILE]
    assert abs(page.js(right) - at_rest) < 1  # the words grow away from the window's edge
    site.quit()
    page.wait("!document.querySelector('.djd-logo')")


def test_the_footer_shows_the_playing_rows_waveform_on_a_playlist(site):
    page = Page(site, SET)
    page.wait("!!document.querySelector('.waveform.loaded')")
    page.js("scrollTo(0, 700); true")
    assert page.stays_plain()  # nothing plays yet
    page.js("hostPlayer.play('a'); true")
    assert page.expect("A")
    page.js("hostPlayer.pause(); true")
    assert page.expect(None)
    page.js("hostPlayer.play('a'); true")
    assert page.expect("A")
    # The next track's waveform is a new element that SoundCloud does not draw off screen, nor mark as playing.
    height = page.js("document.documentElement.scrollHeight")
    page.js("hostPlayer.next('b'); true")
    assert page.expect("B")
    assert page.js("[document.documentElement.scrollHeight, scrollY, document.querySelector('.fullHero__waveform').getAttribute('style')]") == \
        [height, 700, "height:100px"]
    page.js("scrollTo(0, 0); true")
    assert page.expect(None)
    page.js("scrollTo(0, 700); true")
    assert page.expect("B")
    page.js("footer('c', 200); true")  # the footer moved on and the row did not: no longer proven
    assert page.stays_plain()
    page.js("row('c'); true")  # nor is a waveform that belonged to another row
    assert page.stays_plain()


def test_a_waveform_soundcloud_will_not_draw_leaves_the_page_as_it_was(site):
    page = Page(site, SET)
    page.wait("!!document.querySelector('.waveform.loaded')")
    page.js("scrollTo(0, 700); hostPlayer.play('a'); true")
    assert page.expect("A")
    page.js("asleep = true; true")
    style = "document.querySelector('.fullHero__waveform').getAttribute('style')"
    place = "[document.documentElement.scrollHeight, scrollY, document.querySelector('.listenEngagement').getBoundingClientRect().top]"
    before = page.js(place)
    page.js("hostPlayer.next('b'); true")
    page.wait(style + ".includes('fixed')")
    assert page.js(place) == before  # nothing below moves meanwhile
    page.wait(style + " === 'height:100px'", 4)
    time.sleep(.3)
    assert page.js(style) == "height:100px" and page.art() is None  # tried once
    assert page.js("document.querySelector('.fullHero').getAttribute('style')") is None and page.js(place) == before


def shown(site, page):
    """What the closed shadow roots hold, read with the debugger as no page can: title of each mark by track."""
    root = site.command("DOM.getDocument", page.session, depth=-1, pierce=True)["root"]
    found = {}

    def walk(node, row=""):
        attributes = dict(zip(*[iter(node.get("attributes", []))] * 2))
        row = attributes.get("data-name", row)
        for shadow in node.get("shadowRoots", []):
            assert shadow["shadowRootType"] == "closed"
            box = shadow["children"][-1]
            title = dict(zip(*[iter(box["attributes"])] * 2)).get("title", "")
            found[row or "d"] = (title, "--ink: 0.98" in " ".join(box["children"][0]["attributes"]))
        for child in node.get("children", []):
            walk(child, row)
    walk(root)
    return found


OFF, ON = ("", False), ("On disk", True)


def test_marks_follow_the_files_and_the_app(site):
    page = Page(site, SET)
    time.sleep(.3)
    assert not page.js("!!document.querySelector('.djd-mark')")  # an app that cannot tell: no marks, no question
    site.app("on-disk", disk=[PROFILE + "/b", PROFILE + "/d"])
    page.wait("document.querySelectorAll('.djd-mark').length === 4")
    eventually(lambda: shown(site, page), {"a": OFF, "b": ON, "c": OFF, "d": ON})
    asked = site.got("library.request")
    assert [m["urls"] for m in asked] == [[f"{PROFILE}/{name}" for name in "abcd"]]
    # Back in the window: the files may have changed. A row SoundCloud reuses gets the mark of its new track.
    site.evaluate(site.worker, f"app.disk = ['{PROFILE}/a', '{PROFILE}/e']; true")
    page.js("dispatchEvent(new Event('focus')); true")
    eventually(lambda: shown(site, page), {"a": ON, "b": OFF, "c": OFF, "d": OFF})
    page.js("document.querySelector('[data-name=c] .trackItem__trackTitle').href = '/fixture/e'; true")
    eventually(lambda: shown(site, page), {"a": ON, "b": OFF, "c": ON, "d": OFF})
    site.app("profile-panel")  # switched off in the app
    page.wait("!document.querySelector('.djd-mark')")
    site.app("on-disk")
    page.wait("!!document.querySelector('.djd-mark')")
    site.quit()
    page.wait("!document.querySelector('.djd-mark')")


def test_questions_carry_at_most_fifty_links_one_at_a_time(site):
    page = Page(site, SET)
    rows = "".join(track(f"t{i}") for i in range(118))
    page.js(f"document.querySelector('ul').innerHTML = {json.dumps(rows)}; true")
    site.app("on-disk", mute=True)
    page.wait("document.querySelectorAll('.djd-mark').length === 119")
    other = Page(site, SET)
    other.wait("document.querySelectorAll('.djd-mark').length === 4")
    time.sleep(.5)
    assert len(site.got("library.request")) == 1  # two tabs, one question under way
    site.evaluate(site.worker, "app.mute = false; app.got = []; library.done(null); true")
    eventually(lambda: sum(len(m["urls"]) for m in site.got("library.request")) >= 73, True)
    assert max(len(m["urls"]) for m in site.got("library.request")) <= 50


# Everything a page can ask about the marks and what is around them. The host's own world runs this, never the extension's.
SPY = """(() => {
  const hosts = [...document.querySelectorAll('.djd-mark')], out = {};
  out.roots = hosts.map(h => [h.shadowRoot, h.attachInternals ? 'n' : '', h.childNodes.length, h.assignedSlot, h.isConnected]);
  out.markup = [document.documentElement.outerHTML, new XMLSerializer().serializeToString(document),
    document.documentElement.getHTML?.({ serializableShadowRoots: true }) ?? ''];
  out.text = [document.body.innerText, document.body.textContent];
  getSelection().selectAllChildren(document.body); out.selection = getSelection().toString(); getSelection().removeAllRanges();
  out.found = ['On disk', 'Title a'].map(text => { const hit = find(text); getSelection().removeAllRanges(); return hit; });
  const boxes = e => [e.getBoundingClientRect(), ...e.getClientRects()].map(r => JSON.stringify(r)).join() +
    [e.offsetWidth, e.offsetHeight, e.scrollWidth, e.scrollHeight, e.clientWidth, e.clientHeight];
  out.boxes = [...document.body.querySelectorAll('*')].map(boxes);
  const style = (e, pseudo) => { const s = getComputedStyle(e, pseudo); return [...s].map(p => p + ':' + s.getPropertyValue(p)).join(';'); };
  out.styles = hosts.flatMap(h => [style(h), style(h, '::before'), style(h, '::part(x)'), style(h.parentElement), h.checkVisibility({ opacityProperty: true })]);
  out.points = hosts.map(h => { const r = h.getBoundingClientRect(), x = r.x + 8, y = r.y + 8;
    const caret = document.caretPositionFromPoint?.(x, y);
    return [document.elementsFromPoint(x, y).map(e => e.className), caret?.offsetNode?.nodeName, caret?.offset]; });
  out.accessible = hosts.map(h => [h.title, h.ariaLabel, h.role, h.computedRole, h.computedName, h.tabIndex, ...h.getAttributeNames()]);
  out.animations = document.getAnimations({ subtree: true }).length + document.documentElement.getAnimations({ subtree: true }).length;
  out.sheets = [document.styleSheets.length, document.adoptedStyleSheets.length, document.fonts.size];
  out.entries = performance.getEntries().filter(e => !['navigation', 'visibility-state'].includes(e.entryType)).map(e => e.entryType + e.name);
  out.globals = Object.keys(window).filter(k => k !== 'log').sort();
  return JSON.stringify(out);
})()"""
WATCH = """(() => {
  window.log = [];
  const say = (...what) => log.push(what.map(String).join(' '));
  new MutationObserver(all => all.forEach(m => say('mutation', m.type, m.target.className, m.attributeName))).observe(document,
    { subtree: true, childList: true, attributes: true, characterData: true });
  const size = new ResizeObserver(all => all.forEach(e => say('resize', e.target.className)));
  const seen = new IntersectionObserver(all => all.forEach(e => say('intersection', e.target.className, e.isIntersecting, e.isVisible)),
    { trackVisibility: true, delay: 100 });
  document.querySelectorAll('.djd-mark, .trackItem, .trackItem__additional').forEach(e => { size.observe(e); seen.observe(e); });
  for (const type of PerformanceObserver.supportedEntryTypes)
    new PerformanceObserver(list => list.getEntries().forEach(e => say('entry', e.entryType, e.name))).observe({ type });
  for (const name of ['pointerover', 'mouseover', 'mousemove', 'mouseenter', 'focusin', 'load', 'error', 'slotchange', 'transitionrun',
    'animationstart', 'contentvisibilityautostatechange', 'securitypolicyviolation'])
    document.addEventListener(name, e => say(name, e.target.className, e.composedPath().length, e.offsetX, e.offsetY, e.relatedTarget?.className), true);
  for (const [type, name] of [[Element, 'attachShadow'], [Element, 'setAttribute'], [Node, 'appendChild'], [CSSStyleDeclaration, 'setProperty']]) {
    const real = type.prototype[name];
    type.prototype[name] = function (...args) { say('called', name); return real.apply(this, args); };
  }
  return true;
})()"""


def test_the_page_cannot_tell_which_tracks_are_on_disk(site):
    """The page looks at everything around the marks, while the answer changes and the pointer crosses them."""
    site.app("on-disk")
    page = Page(site, SET)
    page.wait("document.querySelectorAll('.djd-mark').length === 4")
    eventually(lambda: shown(site, page), dict.fromkeys("abcd", OFF))
    page.js(WATCH)
    time.sleep(.5)

    def observed(disk):
        """The page's view of one refresh that ends with `disk`: what it can read, and what it was told meanwhile."""
        site.evaluate(site.worker, f"app.disk = {json.dumps(disk)}; app.got = []; true")
        page.js("log.length = 0; dispatchEvent(new Event('focus')); true")
        eventually(lambda: len(site.got("library.request")), 1)
        eventually(lambda: [name for name, state in shown(site, page).items() if state == ON], [url[-1] for url in disk])
        for name in "ab":  # over both a mark that is drawn and one that is not
            x, y = middle(page, f"[data-name={name}] .djd-mark")
            for step in range(-12, 13, 3):
                page.mouse("mouseMoved", x + step, y, 0)
        time.sleep(1.2)  # a tooltip's delay
        log = [line for line in page.js("log") if not line.startswith("entry")]
        return json.loads(page.js(SPY)), log, sorted({line for line in page.js("log") if line.startswith("entry")})

    observed([])  # the first look creates its own entries (event timing)
    nothing, quiet, entries = observed([])
    something, told, after = observed([PROFILE + "/a", PROFILE + "/d"])
    assert nothing["found"] == [False, True] and quiet, "the spy itself works"
    for name in nothing:
        assert something[name] == nothing[name], name
    assert told == quiet
    assert set(after) <= set(entries) | {line for line in after if "event" in line}
    # Two rows side by side differ in nothing but their own words.
    marks = "[...document.querySelectorAll('.trackItem .djd-mark')].map(h => h.outerHTML + JSON.stringify([h.offsetWidth, h.offsetHeight, h.offsetLeft]))"
    assert len(set(page.js(marks))) == 1


# A page that fights over the mark's style, looks what it covers and has the row copied.
RESTYLE = """(() => {
  const css = 'user-select: text !important; position: relative !important; z-index: 5 !important; width: 0 !important; height: 0 !important; ' +
    'contain: none !important; opacity: .5 !important; transition: opacity 9s !important';
  document.head.append(Object.assign(document.createElement('style'), { textContent: `@layer x { .djd-mark { ${css} } } .trackItem * { user-select: text !important }` }));
  document.querySelectorAll('.djd-mark').forEach(h => { h.style.cssText = css; h.animate({ opacity: [.2, .3] }, 1e6); });
  window.covered = {};
  const seen = new IntersectionObserver(all => all.forEach(e => { covered[e.target.className] = !e.isVisible; }), { trackVisibility: true, delay: 100 });
  document.querySelectorAll('.trackItem').forEach(row => {
    const under = Object.assign(document.createElement('div'), { className: 'under-' + row.dataset.name });
    const r = row.querySelector('.djd-mark').getBoundingClientRect();
    under.style.cssText = `position:absolute;left:${r.left}px;top:${r.top}px;width:16px;height:16px`;
    document.body.prepend(under);
    seen.observe(under);
  });
  const box = Object.assign(document.createElement('div'), { contentEditable: true, id: 'box' });
  box.addEventListener('paste', e => { window.pasted = e.clipboardData.getData('text/html'); e.preventDefault(); });
  document.body.append(box);
  return true;
})()"""
COPY = """(() => {
  window.pasted = '';
  document.activeElement.blur();
  getSelection().selectAllChildren(document.querySelector('ul'));
  return document.execCommand('copy') && (document.getElementById('box').focus({ preventScroll: true }), true);
})()"""


def test_the_page_cannot_copy_or_restyle_a_mark(site):
    site.app("on-disk")
    page = Page(site, SET)
    page.wait("document.querySelectorAll('.djd-mark').length === 4")
    page.js(RESTYLE)
    seen = []
    for disk in ([], [PROFILE + "/a"]):
        site.evaluate(site.worker, f"app.disk = {json.dumps(disk)}; true")
        page.js("dispatchEvent(new Event('focus')); true")
        eventually(lambda: shown(site, page)["a"], ON if disk else OFF)
        style = page.js("(() => { const s = getComputedStyle(document.querySelector('.trackItem .djd-mark'));"
                        " return [s.width, s.height, s.opacity, s.userSelect, s.contain]; })()")
        page.js("scrollTo(0, 0); true")
        time.sleep(.5)  # longer than the observer's delay
        covered = page.js("covered")
        assert style == ["16px", "16px", "1", "none", "strict"]
        assert site.command("Runtime.evaluate", page.session, expression=COPY, userGesture=True)["result"]["value"]
        site.command("Input.dispatchKeyEvent", page.session, type="keyDown", key="v", code="KeyV", modifiers=2, commands=["paste"])
        page.wait("!!window.pasted")
        seen.append((covered, page.js("pasted")))
    assert "Title a" in seen[1][1] and "On disk" not in seen[1][1]
    assert seen[0] == seen[1] and seen[0][0] == dict.fromkeys(("under-a", "under-b", "under-c"), True)
