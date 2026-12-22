"""Quick add to the last playlist (t_f3728804): the real soundcloud.js in sandboxed offline Chromium.

The host page reconstructs SoundCloud's add-to-playlist panel from the 2026-12-02 signed-in reads (classic modal in
the top document, Polish row states, the new layout's "+" inside a same-origin iframe). Every row toggle the host
performs is a write and is counted; the panel and its server are fixtures, not SoundCloud.

Each page's clock stands still and moves only by ``page.sleep``, so a wait of the script costs no real time and a
click lands exactly between two of its looks at the page.
"""

import json
import time

import pytest
from cdp import EXTENSION, launch_for_extension
from test_webext_soundcloud_waveform import PAGES, Chromium, Page
from test_webext_soundcloud_waveform import chromium as chromium


@pytest.fixture(scope="module")
def shared():
    """One browser whose interface language, and so the extension's catalogue, is Polish."""
    with launch_for_extension("djd-quick-", "--window-size=1280,900", LANGUAGE="pl", LANG="pl.UTF-8", LC_ALL="",
                              LC_MESSAGES="") as process:
        yield Chromium(process)


STREAM = "https://soundcloud.com/fixture-quick"
NEW = "https://soundcloud.com/fixture/d"
NEW_FRAME = "https://soundcloud.com/n/fixture/d?embedded=true"
ACCOUNT = "https://soundcloud.com/konto-testowe"
P1, P2 = f"{ACCOUNT}/sets/p1", f"{ACCOUNT}/sets/p2"

HOST = f"""<style>.modal{{position:fixed;left:0;right:0;bottom:0;z-index:10;background:#eee}}.modal.invisible{{opacity:0}}
/* SoundCloud's own notices, from its shipped CSS (gritter, position "top-right", 2026-12-18) */
#gritter-notice-wrapper{{position:fixed;top:60px;right:30px;width:301px;z-index:9999}}
.gritter-item-wrapper{{box-sizing:border-box;position:relative;margin:0 0 10px;width:300px;height:66px;padding:8px;
  border-radius:4px;border:1px solid rgba(18,18,18,.15);background:#f3f3f3}}</style>
<header><a class="header__userNavUsernameButton" href="/konto-testowe">Konto</a></header>
<script>
const playlists = [['Pierwsza', '{P1}'], ['Druga', '{P2}']];
// Labels per interface language; the script must not depend on them (English stands in for any other one).
const labels = {{pl: ['Dodano', 'Usuń', 'Dodaj do playlisty'], en: ['Added', 'Remove', 'Add to playlist']}};
window.host = {{
  members: {{}}, writes: [], toggle: true, current: null, rows: playlists, lang: 'pl',
  // A track whose panel opens late, whether a newer open cancels it, the server's delay, removals that fail.
  slow: {{}}, queue: false, lag: 50, failRemove: false,
  // SoundCloud's timing, which stays off unless a test asks. A closing modal fades for 500 ms before it leaves the
  // DOM, a click outside the open modal closes it, each confirmed add shows a native notice for `toastMs`, and
  // `after(track)` runs after each confirmed change (a remount of the track's controls).
  // A More dropdown may also open `menuDelay` ms late, and `onMore(more)` runs at each More click.
  fade: false, outside: false, toastMs: 0, after: null, serial: 0, opening: null, menuDelay: 0, onMore: null, asked: 0,
  close() {{
    const modal = document.querySelector('.modal:not(.closing)');
    if (!modal || !this.fade) return modal?.remove();
    modal.classList.add('closing', 'invisible');
    setTimeout(() => modal.remove(), 500);
  }},
  closeMenu() {{
    document.querySelector('.dropdownMenu')?.remove();
    for (const more of document.querySelectorAll('.sc-button-more[aria-owns]')) {{
      more.removeAttribute('aria-owns');
      more.classList.remove('sc-button-selected');
    }}
  }},
  toast(text) {{  // gritter appends items to its wrapper and removes the wrapper with its last item
    let wrapper = document.getElementById('gritter-notice-wrapper');
    if (!wrapper) wrapper = Object.assign(document.body.appendChild(document.createElement('div')), {{id: 'gritter-notice-wrapper', className: 'top-right'}});
    const item = Object.assign(wrapper.appendChild(document.createElement('div')), {{className: 'gritter-item-wrapper', textContent: text}});
    setTimeout(() => {{ item.remove(); wrapper.children.length || wrapper.remove(); }}, this.toastMs);
  }},
  state(track, href) {{ return (this.members[track] ?? []).includes(href); }},
  button(track, href) {{
    const [added, remove, add] = labels[this.lang];
    return this.state(track, href)
      ? `<button type="submit" class="addToPlaylistButton sc-button sc-button-selected" title="${{remove}}" aria-label="${{remove}}">` +
        `<span class="sc-button-label">${{added}}</span></button>`
      : '<button type="submit" class="addToPlaylistButton sc-button" title="" aria-label="">' +
        `<span class="sc-button-label">${{add}}</span></button>`;
  }},
  open(track) {{
    document.querySelector('.modal:not(.closing)')?.remove();
    this.current = track;
    const rows = this.rows.map(([name, href]) => `<li class="addToPlaylistList__item">
      <a class="addToPlaylistItem__titleLink" href="${{href}}" title="${{name}}">${{name}}</a>
      <div class="addToPlaylistItem__actions">${{this.button(track, href)}}</div></li>`).join('');
    document.body.insertAdjacentHTML('beforeend', `<div class="modal"><button type="button" class="modal__closeButton"
      title="Close">x</button><div class="addToPlaylist"><div class="addToPlaylistTabs"><ul>${{rows}}</ul></div></div></div>`);
  }},
}};
// Bubble phase and a delayed redraw, like a server round trip: the script's capture listener sees the old state.
document.addEventListener('click', (event) => {{
  // The stream's More opens a dropdown appended to the body that it owns through aria-owns. Any click closes it.
  const more = event.target.closest('.sc-button-more');
  if (more) {{
    const open = more.classList.contains('sc-button-selected');
    host.closeMenu();
    if (open) return;
    host.opening = event;
    host.onMore?.(more);
    const id = `dropdown-button-${{++host.serial}}`, r = more.getBoundingClientRect();
    more.setAttribute('aria-owns', id);
    more.classList.add('sc-button-selected');
    const menu = () => more.getAttribute('aria-owns') === id && document.body.insertAdjacentHTML('beforeend', `<div id="${{id}}"
      class="dropdownMenu" style="position:absolute;left:${{r.left}}px;top:${{r.bottom + scrollY}}px;background:#fff"><div class="moreActions">
      <button type="button" class="sc-button sc-button-addtoset moreActions__button" data-track="${{more.dataset.more}}">Dodaj do playlisty</button>
      </div></div>`);
    return void (host.menuDelay ? setTimeout(menu, host.menuDelay) : menu());
  }}
  const opener = event.target.closest('.sc-button-addtoset');
  if (opener) {{  // a newer opener click wins over a panel still loading
    host.opening = event;
    host.asked++;
    host.closeMenu();
    if (!host.queue) clearTimeout(host.later);
    const track = opener.dataset.track;
    return host.slow[track] ? void (host.later = setTimeout(() => host.open(track), host.slow[track])) : host.open(track);
  }}
  if (event.target.closest('.modal__closeButton')) return host.close();
  const row = event.target.closest('.addToPlaylistButton');
  if (!row) return;
  event.preventDefault();
  const href = row.closest('li').querySelector('a').getAttribute('href'), track = host.current;
  host.writes.push([track, href, host.state(track, href) ? 'remove' : 'add']);
  if (!host.toggle || (host.failRemove && host.state(track, href))) return;
  setTimeout(() => {{
    const list = host.members[track] ??= [];
    host.state(track, href) ? list.splice(list.indexOf(href), 1) : list.push(href);
    row.closest('.addToPlaylistItem__actions').innerHTML = host.button(track, href);
    if (host.toastMs && host.state(track, href)) host.toast(`${{track}} was added to ${{href}}`);
    host.after?.(track);
  }}, host.lag);
}});
// SoundCloud closes an open modal or dropdown on a click outside it (the click that opened it excepted).
document.addEventListener('click', (event) => {{
  if (event === host.opening) return;
  if (!event.target.closest('.dropdownMenu')) host.closeMenu();
  if (host.outside && !event.target.closest('.modal, .dropdownMenu, #gritter-notice-wrapper')) host.close();
}});
</script>"""

PAGES[STREAM] = f"""<!doctype html><html><body style="margin:0;font:14px sans-serif">{HOST}
<ul style="list-style:none;padding:60px 20px">
{"".join(f'<li style="height:40px"><a href="/fixture/{t}">{t}</a> '
         f'<button class="sc-button sc-button-addtoset" data-track="{t}">+ {t}</button></li>' for t in "abc")}
</ul></body></html>"""
PAGES[NEW] = f"""<!doctype html><html><body style="margin:0">{HOST}
<iframe id="__WEBI_IFRAME_PRELOADED__" class="webiIframe" src="{NEW_FRAME}"
        style="position:fixed;top:46px;left:0;width:100%;height:400px;border:0"></iframe></body></html>"""
PAGES[NEW_FRAME] = """<!doctype html><html><body style="margin:0;padding:40px">
<button type="button" aria-label="Dodaj do playlisty" style="width:40px;height:40px"><svg viewBox="0 0 24 24"
  aria-hidden="true" width="24" height="24"><path d="M12 3.75V12M12 12V20.25M12 12H3.75M12 12H20.25"/></svg></button>
<!-- another control, and a "+" out of sight: neither is the one that adds -->
<button type="button" aria-label="Repost" tabindex="-1"><svg viewBox="0 0 24 24" width="24" height="24"><path d="M3 12H21"/></svg></button>
<button type="button" aria-label="Add to playlist" style="display:none"><svg><path
  d="M12 3.75V12M12 12V20.25M12 12H3.75M12 12H20.25"/></svg></button>
<script>
const wire = (button) => button.addEventListener('click', () => parent.host.open('d'));
wire(document.querySelector('button'));
// React may draw the "+" anew after an add, in the same place with the same label as another element.
window.remount = () => {
  const old = document.querySelector('button'), fresh = old.cloneNode(true);
  wire(fresh);
  old.replaceWith(fresh);
};
</script>
</body></html>"""
# In the classic stream "Dodaj do playlisty" sits in the dropdown of each track's More (the surface playlist-write.js uses).
STREAM_MORE = "https://soundcloud.com/fixture-more"
PAGES[STREAM_MORE] = f"""<!doctype html><html><body style="margin:0;font:14px sans-serif">{HOST}
<ul style="list-style:none;padding:60px 20px">
{"".join(f'<li class="soundList__item" style="height:40px"><a href="/fixture/{t}">{t}</a> <div class="sound__soundActions">'
         f'<a href="/you/insights">Statystyki</a> '
         f'<button type="button" class="sc-button sc-button-more" aria-haspopup="true" data-more="{t}">Więcej {t}</button></div></li>'
         for t in "abc")}
</ul></body></html>"""

ACCOUNT_CHANGE = "document.querySelector('.header__userNavUsernameButton').href = '/someone-else'"
SIGN_OUT = "document.querySelector('.header__userNavUsernameButton').remove()"
ROUTE_CHANGE = "history.pushState(null, '', '/fixture-quick/elsewhere')"
FIRST = [["a", P1, "add"]]
ADDED = [*FIRST, ["b", P1, "add"]]
KEPT = [["b", P2, "add"]]
MOVED = [*KEPT, ["b", P1, "remove"]]
QUICK = "Dodano do „Pierwsza”"
ALREADY = "Już jest w „Pierwsza”"
MOVE = "Przeniesiono do „Druga”"
PARTIAL = "Dodano do „Druga”. Nie potwierdzono usunięcia z „Pierwsza”"
# A move that will not happen says only what the script will not remove (audit W26), by name under the add's account
# and page.
NO_MOVE = "Tym razem bez przeniesienia. Z „Pierwsza” nic nie zostanie usunięte."
NO_MOVE_PLAIN = "Tym razem bez przeniesienia. Nic nie zostanie usunięte."
RECOVER = "Panel się nie otworzył. Utwór jest w „Pierwsza”. Zmienisz to przyciskiem dodawania do playlisty."
RECOVER_PLAIN = "Panel się nie otworzył. Użyj przycisku dodawania do playlisty przy utworze."
# SoundCloud's timing from its shipped code: a closing modal fades, a click outside closes it, an add shows a notice.
REAL = "host.fade = true; host.outside = true; host.toastMs = 1500"
PANEL = """(() => { const m = document.querySelector('.modal:not(.closing)'), r = m?.getBoundingClientRect();
  return !!m && getComputedStyle(m).opacity !== '0' && getComputedStyle(m).pointerEvents !== 'none'
    && r.right > 0 && r.left < innerWidth; })()"""
NOTICE = "(document.querySelector('.djd-notice span')?.textContent ?? null)"
ZMIEN = ".djd-notice button"
HAS_ZMIEN = f"!!document.querySelector('{ZMIEN}')"
FRAME = "document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument"


class Clocked(Page):
    """Dates, timers, frames and CSS animations move only by `sleep`, whatever the speed of the machine."""

    def __init__(self, browser, url, ready="!!window.host"):
        super().__init__(browser, url)
        super().wait(ready)
        browser.command("Emulation.setVirtualTimePolicy", self.session, policy="pause")
        browser.command("Runtime.enable", self.session)  # announces the content script's world
        self.sleep(.1)  # the script's first look at the page

    def sleep(self, seconds):
        self.browser.expired.discard(self.session)
        self.browser.command("Emulation.setVirtualTimePolicy", self.session, policy="advance", budget=round(seconds * 1000))
        deadline = time.monotonic() + 60
        while self.session not in self.browser.expired:
            self.browser.event(self.browser.receive(30, deadline, "the page's clock"))

    def wait(self, expression, timeout=3):
        for _ in range(round(timeout / .02)):
            if self.js(expression):
                return
            self.sleep(.02)
        raise AssertionError(expression)

    def script(self, expression):
        """Evaluate in the content script's own world, which shares the page's DOM and nothing else."""
        reply = self.browser.command("Runtime.evaluate", self.session, contextId=self.browser.worlds[self.session],
                                     expression=expression, returnByValue=True)
        assert "exceptionDetails" not in reply, reply
        return reply["result"].get("value")

    def narrow(self, width=340):
        self.browser.command("Emulation.setDeviceMetricsOverride", self.session, width=width, height=640,
                             deviceScaleFactor=1, mobile=False)

    def key(self, name, vk, modifiers=0, text=None):
        """A real key press through the browser's input pipeline, as the person's keyboard sends it."""
        for kind in ("keyDown", "keyUp"):
            self.browser.command("Input.dispatchKeyEvent", self.session, type=kind, key=name, code=name,
                                 windowsVirtualKeyCode=vk, modifiers=modifiers,
                                 **({"text": text} if text and kind == "keyDown" else {}))

    def tab(self, shift=False):
        self.key("Tab", 9, modifiers=8 if shift else 0)

    def enter(self):
        self.key("Enter", 13, text="\r")


def click(page, selector, frame=False):
    """A trusted mouse click on the element's centre (in the new layout's iframe when `frame`)."""
    root = FRAME if frame else "document"
    offset = "document.getElementById('__WEBI_IFRAME_PRELOADED__').getBoundingClientRect()" if frame else "{left: 0, top: 0}"
    x, y = page.js(f"""(() => {{ const r = {root}.querySelector({selector!r}).getBoundingClientRect(), o = {offset};
        return [o.left + r.left + r.width / 2, o.top + r.top + r.height / 2]; }})()""")
    page.mouse("mousePressed", x, y)
    page.mouse("mouseReleased", x, y, 0)


def opener(track):
    return f'[data-track="{track}"]'


def row(name):
    return f".modal:not(.closing) li:nth-child({1 if name == 'Pierwsza' else 2}) .addToPlaylistButton"


def settle(page, seconds=.6):
    page.sleep(seconds)
    return page.js("host.writes")


def close_panel(page):
    click(page, ".modal:not(.closing) .modal__closeButton")
    page.wait("!document.querySelector('.modal')")


@pytest.fixture
def stream(chromium):
    return Clocked(chromium, STREAM)


@pytest.fixture
def stream_more(chromium):
    return Clocked(chromium, STREAM_MORE)


def choose_first(page):
    """First use: SoundCloud's own panel; the user adds track a to Pierwsza and closes it."""
    click(page, opener("a"))
    assert page.js(PANEL)
    click(page, row("Pierwsza"))
    assert settle(page) == FIRST
    close_panel(page)


def quick_add_b(page):
    choose_first(page)
    click(page, opener("b"))
    page.wait(HAS_ZMIEN)
    assert page.js("host.writes") == ADDED


def change(page):
    """Track b quick-added to Pierwsza by this page, then the notice's Zmień and its panel."""
    quick_add_b(page)
    click(page, ZMIEN)
    page.wait(PANEL)
    assert settle(page, .2) == ADDED


def more(page, track):
    """The user's trusted clicks on the track's More and then on "Dodaj do playlisty" in the dropdown it owns."""
    click(page, f'[data-more="{track}"]')
    page.wait("!!document.querySelector('.dropdownMenu .moreActions__button')")
    click(page, ".dropdownMenu .moreActions__button")


def choose_first_in_more(page):
    more(page, "a")
    page.wait(PANEL)
    click(page, row("Pierwsza"))
    assert settle(page) == FIRST
    close_panel(page)


def new_layout(chromium):
    """The track page d in its frame, after the user's own add of another track x to Pierwsza."""
    page = Clocked(chromium, NEW, f"!!window.host && !!{FRAME}?.querySelector('button')")
    page.js("host.open('x'); true")
    click(page, row("Pierwsza"))
    assert settle(page) == [["x", P1, "add"]]
    close_panel(page)
    return page


def test_first_click_is_the_normal_panel_then_quick_add_with_change(stream):
    page = stream
    page.js("host.outside = true; true")  # SoundCloud closes its modal on any click outside it, Zmień's own included
    choose_first(page)
    click(page, opener("b"))
    assert page.js("!!document.querySelector('.modal')") and not page.js(PANEL)  # out of sight while the script works
    assert settle(page) == ADDED
    assert page.js("document.querySelector('.modal')") is None and page.js(NOTICE) == QUICK
    click(page, ZMIEN)  # only the panel again, nothing written before the user's choice
    assert settle(page, 1) == ADDED and page.js(PANEL) and page.js("host.current") == "b"
    click(page, row("Druga"))  # the user's own choice; once confirmed, this page's add to Pierwsza is undone
    assert settle(page, 1) == ADDED + MOVED and page.js(NOTICE) == MOVE
    close_panel(page)
    click(page, opener("c"))
    assert settle(page, 1) == ADDED + MOVED + [["c", P2, "add"]] and page.js(NOTICE) == "Dodano do „Druga”"


@pytest.mark.parametrize("doubt", [
    pytest.param(ACCOUNT_CHANGE, id="other-account"),
    pytest.param(f"host.slow.b = 500; setTimeout(() => {{ {ACCOUNT_CHANGE} }}, 200)", id="other-account-meanwhile"),
    pytest.param(f"host.slow.b = 500; setTimeout(() => {{ {ROUTE_CHANGE} }}, 200)", id="other-page-meanwhile"),
    # Unselected but aria-pressed says pressed: a contradiction, never a click.
    pytest.param("host.button = () => `<button type=submit class='addToPlaylistButton sc-button' aria-pressed=true>"
                 "<span class=sc-button-label>Add to playlist</span></button>`", id="unknown-state"),
    pytest.param("host.button = () => `<button type=submit class='addToPlaylistButton sc-button sc-button-selected'"
                 " aria-pressed=false><span class=sc-button-label>Added</span></button>`", id="unknown-selected-state"),
    pytest.param("host.rows = [playlists[0], playlists[0]]", id="two-rows"),
])
def test_quick_add_doubt_leaves_the_normal_panel(stream, doubt):
    page = stream
    choose_first(page)
    page.js(doubt + "; true")
    click(page, opener("b"))
    assert settle(page, 4.6) == FIRST and page.js(PANEL) and page.js(NOTICE) is None  # past the script's 4 s wait


def test_quick_add_never_writes_past_its_4_s(stream):
    """The playlist's row is missing, and comes only after the script stopped waiting for it."""
    page = stream
    choose_first(page)
    page.js("host.rows = playlists.slice(1); true")
    click(page, opener("b"))
    assert settle(page, 4.6) == FIRST and page.js(PANEL) and page.js(NOTICE) is None
    page.js("host.rows = playlists; host.open('b'); true")
    assert settle(page, 1) == FIRST and page.js(PANEL)


def test_an_unconfirmed_quick_add_is_clicked_once(stream):
    page = stream
    choose_first(page)
    page.js("host.toggle = false; true")
    click(page, opener("b"))
    assert settle(page, 4.6) == ADDED and page.js(PANEL) and page.js(NOTICE) is None


def test_a_track_already_in_the_playlist_is_never_written_or_removed(stream):
    page = stream
    choose_first(page)
    page.js(f"host.members.b = ['{P1}']; true")
    click(page, opener("b"))
    assert settle(page) == FIRST and page.js(NOTICE) == ALREADY
    click(page, ZMIEN)
    assert settle(page) == FIRST and page.js(PANEL) and page.js(NOTICE) == NO_MOVE  # said before the choice
    click(page, row("Druga"))  # b was in Pierwsza before: another choice adds and leaves it there
    assert settle(page, 1) == FIRST + KEPT


def test_untrusted_clicks_never_quick_add(stream):
    page = stream
    quick_add_b(page)
    page.js(f"document.querySelector('{ZMIEN}').click(); true")  # the page itself
    assert settle(page) == ADDED and not page.js(PANEL) and page.js(NOTICE) == QUICK
    page.js(f"document.querySelector('{opener('c')}').click(); true")
    assert settle(page, 1) == ADDED and page.js(PANEL)


@pytest.mark.parametrize("first", [f"host.rows = [['Pierwsza', '{P1.replace('konto-testowe', 'someone-else')}']]",
                                   f"host.members.a = ['{P1}']"], ids=["foreign-playlist", "removal"])
def test_only_an_add_to_the_accounts_own_playlist_makes_the_quick_target(stream, first):
    page = stream
    page.js(first + "; true")
    click(page, opener("a"))
    click(page, row("Pierwsza"))
    writes = settle(page)
    assert len(writes) == 1
    close_panel(page)
    click(page, opener("b"))
    assert settle(page, 1) == writes and page.js(PANEL) and page.js(NOTICE) is None


@pytest.mark.parametrize("lang, redraw", [("pl", "button"), ("en", "frame")])
def test_new_layout_plus_quick_adds_and_zmien_finds_it_drawn_anew(chromium, lang, redraw):
    """The add draws the "+" anew in its frame, or replaces the frame itself by a fresh document of the same page. No
    row state or "+" is read from its label, and English stands in for every other language."""
    page = new_layout(chromium)
    if lang == "en":
        page.js(f"host.lang = 'en'; {FRAME}.querySelector('button').setAttribute('aria-label', 'Add to playlist'); true")
    page.js(REAL + "; host.after = () => { host.after = null; const f = document.getElementById('__WEBI_IFRAME_PRELOADED__');"
            + (" f.contentWindow.remount(); }; true" if redraw == "button" else " f.replaceWith(f.cloneNode()); }; true"))
    click(page, "button", frame=True)
    page.wait(HAS_ZMIEN)
    before = [["x", P1, "add"], ["d", P1, "add"]]
    assert page.js("host.writes") == before and page.js(NOTICE) == QUICK
    Page.wait(page, f"{FRAME}?.readyState === 'complete' && !!{FRAME}.querySelector('button')")  # it loads in real time
    click(page, ZMIEN)
    page.wait(PANEL)
    assert page.js("host.current") == "d" and settle(page, .3) == before
    click(page, row("Druga"))
    assert settle(page, 1) == before + [["d", P2, "add"], ["d", P1, "remove"]] and page.js(NOTICE) == MOVE


@pytest.mark.parametrize("asked", [False, True])
def test_change_never_writes_for_another_tracks_panel(stream, asked):
    """The user opens c's panel right after Zmień, before or after the script's own click asked for b's."""
    page = stream
    quick_add_b(page)
    page.js(f"host.members.c = ['{P1}']; host.slow.b = 600; true")  # b's panel loads late; c is already in Pierwsza
    click(page, ZMIEN)
    if asked:
        page.sleep(.1)
    click(page, opener("c"))
    assert settle(page, 4.6) == ADDED  # past every wait: no write for c (nor b)
    assert page.js("host.current") == "c" and page.js(PANEL) and page.js(NOTICE) == NO_MOVE
    assert page.js("host.asked") == 3 + asked  # a, b and c by the user, and b's again by Zmień
    click(page, row("Druga"))  # the user's own choice in c's panel is c's add, and only that
    assert settle(page, 1) == ADDED + [["c", P2, "add"]]


def test_a_plus_in_a_frame_of_another_track_never_quick_adds(chromium):
    page = new_layout(chromium)
    page.js("document.getElementById('__WEBI_IFRAME_PRELOADED__').contentWindow.history.replaceState(null, '', '/n/fixture/e'); true")
    click(page, "button", frame=True)
    assert settle(page, 1) == [["x", P1, "add"]] and page.js(PANEL) and page.js(NOTICE) is None


def test_change_ignores_a_panel_requested_before_it(stream):
    page = stream
    quick_add_b(page)
    page.js(f"host.members.c = ['{P1}']; host.queue = true; host.slow.c = 400; host.slow.b = 3000; true")
    click(page, opener("c"))  # c's panel is still loading when the user clicks b's Zmień
    click(page, ZMIEN)
    page.wait("host.current === 'c'")
    click(page, row("Druga"))  # the user's own add for c, in c's panel; b's panel comes later
    assert settle(page, 4.6) == ADDED + [["c", P2, "add"]] and page.js(NOTICE) == NO_MOVE


def test_a_click_during_the_hidden_wait_shows_the_normal_panel(stream):
    page = stream
    choose_first(page)
    page.js("host.slow.b = 1000; true")
    click(page, opener("b"))  # quick add waits for b's panel, hidden
    click(page, opener("c"))  # meanwhile the user opens c's panel: no script write for either
    assert settle(page, 4.6) == FIRST
    assert page.js("host.current") == "c" and page.js(PANEL) and page.js(NOTICE) is None


def test_quick_add_leaves_a_panel_already_in_the_page_alone(stream):
    """A's panel is still fading out when the user clicks b. Its rows say nothing about b."""
    page = stream
    page.js("host.fade = true; host.slow.b = 300; true")
    click(page, opener("a"))
    for _ in range(2):  # the user puts a in Pierwsza and takes it out again
        click(page, row("Pierwsza"))
        page.sleep(.6)
    click(page, ".modal__closeButton")
    click(page, opener("b"))  # at once, while a's panel fades
    assert settle(page, 1.5) == FIRST + [["a", P1, "remove"]] and page.js(NOTICE) is None
    assert page.js(PANEL) and page.js("host.current") == "b"  # b's ordinary panel, for the user


def test_a_click_while_zmien_s_panel_is_pending_starts_no_quick_add(stream):
    """b was already in Pierwsza. Its panel takes 500 ms, and the user clicks c meanwhile (c's panel takes 1.6 s)."""
    page = stream
    page.js(f"host.members.b = ['{P1}']; true")
    choose_first(page)
    click(page, opener("b"))
    page.wait(HAS_ZMIEN)
    page.js("host.queue = true; host.slow.b = 500; host.slow.c = 1600; true")
    click(page, ZMIEN)
    page.sleep(.15)
    click(page, opener("c"))
    page.wait("host.current === 'c'")
    assert settle(page, .5) == FIRST and page.js(NOTICE) == NO_MOVE and page.js(PANEL)
    click(page, row("Druga"))  # the user's own choice in c's panel, and only that
    assert settle(page, 1) == FIRST + [["c", P2, "add"]]


def test_clicks_while_panels_are_still_opening_start_no_quick_add(stream):
    """The user clicks b, then c during b's hidden wait, then a. Three panels are on their way and none is a's yet."""
    page = stream
    choose_first(page)
    page.js("host.queue = true; host.slow.b = 800; host.slow.c = 1200; host.slow.a = 1600; true")
    for track in "bca":
        click(page, opener(track))
    page.wait("host.current === 'c'")
    page.wait("host.current === 'a'")  # the last panel, a's own
    assert settle(page, .5) == FIRST and page.js(NOTICE) is None and page.js(PANEL)


def test_an_unconfirmed_manual_choice_is_never_confirmed_by_another_panel(stream):
    """a's add to Pierwsza never shows in its panel. b's panel, already in Pierwsza, confirms nothing for a, so c's
    opener later shows SoundCloud's own panel and writes nothing."""
    page = stream
    page.js(f"host.toggle = false; host.members.b = ['{P1}']; true")
    click(page, opener("a"))
    click(page, row("Pierwsza"))
    page.sleep(.3)
    close_panel(page)
    page.js("host.toggle = true; true")
    click(page, opener("b"))
    assert settle(page, .35) == FIRST and page.js(PANEL)
    close_panel(page)
    click(page, opener("c"))
    assert settle(page, 4.4) == FIRST and page.js(PANEL) and page.js(NOTICE) is None


# `before` runs ahead of Zmień, `loading` while its panel is on the way, `shown` once the panel is there and `chosen`
# right after the user's click on a row. `seen` is whether the script looked at the page between panel and click: without
# it the click itself is the script's first sight of the panel (audit 2026-12-19).
@pytest.mark.parametrize("case, writes, says", [
    pytest.param(dict(before="host.slow.b = 600"), MOVED, MOVE, id="slow-panel"),  # however late, it carries the move
    pytest.param(dict(seen=False), MOVED, MOVE, id="at-once"),
    pytest.param(dict(seen=False, shown="document.body.insertAdjacentHTML('beforeend', '<div class=\"addToPlaylistTabs\">x</div>')"),
                 KEPT, NO_MOVE, id="two-panels"),
    # The user's own click on the selected row is SoundCloud's removal; the script adds none and says nothing.
    pytest.param(dict(row="Pierwsza"), [["b", P1, "remove"]], None, id="own-toggle"),
    # So is taking b out of Druga, where it was as well: no choice of another playlist.
    pytest.param(dict(before=f"host.members.b.push('{P2}')"), [["b", P2, "remove"]], NO_MOVE, id="removal-elsewhere"),
    pytest.param(dict(before="host.toggle = false"), KEPT, NO_MOVE, id="unconfirmed"),
    pytest.param(dict(before="host.failRemove = true"), MOVED, PARTIAL, id="remove-fails"),  # one click, never repeated
    # Pierwsza's row is free by the time Druga is confirmed, so a click there would add the track again.
    pytest.param(dict(shown=f"host.after = () => {{ host.members.b = ['{P2}'];"
                            f" document.querySelector('.modal .addToPlaylistItem__actions').innerHTML = host.button('b', '{P1}') }}"),
                 KEPT, PARTIAL, id="source-gone"),
    pytest.param(dict(before="host.lag = 1000", chosen=ACCOUNT_CHANGE), KEPT, None, id="account"),
    pytest.param(dict(before="host.slow.b = 600", loading=ACCOUNT_CHANGE), KEPT, None, id="account-while-loading"),
    pytest.param(dict(before="host.lag = 1000", chosen=ROUTE_CHANGE), KEPT, PARTIAL, id="route"),
    pytest.param(dict(before="host.lag = 1000", chosen="host.open('b')"), KEPT, NO_MOVE, id="replaced"),
    # The page itself shows c's panel first, then b's replaces it.
    pytest.param(dict(before=f"host.slow.b = 600; host.members.c = ['{P1}']", loading="host.open('c')"), KEPT, NO_MOVE,
                 id="replaced-while-loading"),
])
def test_change_moves_only_after_the_same_panels_confirmed_choice(stream, case, writes, says):
    page = stream
    quick_add_b(page)
    page.js(case.get("before", "0") + "; true")
    click(page, ZMIEN)
    if "loading" in case:
        page.sleep(.15)
        page.js(case["loading"] + "; true")
    page.wait(f"host.current === 'b' && {PANEL}")
    if case.get("seen", True):
        page.sleep(.2)
    assert page.js("host.writes") == ADDED
    page.js(case.get("shown", "0") + "; true")
    click(page, row(case.get("row", "Druga")))
    page.js(case.get("chosen", "0") + "; true")
    assert settle(page, 4.8) == ADDED + writes and page.js(NOTICE) == says  # past every wait


# Audit 2026-12-19: Zmień's panel counts only within 4 s, yet a tab the browser or the machine stopped runs the script
# again later. Here the script's clock jumps while none of its timers ran.
JUMP = "(() => { const now = Date.now; Date.now = () => now() + 4300; })()"


@pytest.mark.parametrize("case, writes, says", [("late-tick", KEPT, RECOVER), ("late-click", KEPT, NO_MOVE),
                                                ("bound-before", MOVED, MOVE)],
                         ids=["late-tick", "late-click", "bound-before"])
def test_zmien_s_panel_first_seen_past_4_s_removes_nothing(stream, case, writes, says):
    page = stream
    quick_add_b(page)
    click(page, ZMIEN)
    page.wait(PANEL)
    if case == "bound-before":  # seen by a tick within the 4 s: that panel still carries the move
        page.sleep(.2)
    page.script(JUMP)
    if case == "late-tick":
        page.sleep(.2)
    assert page.js(NOTICE) == (RECOVER if case == "late-tick" else None)
    click(page, row("Druga"))
    assert settle(page, 1.6) == ADDED + writes and page.js(NOTICE) == says


@pytest.mark.parametrize("case", ["in-playlist", "track-page"])
def test_change_reopens_the_panel_after_a_more_menu_quick_add(stream_more, case):
    """Reported 2026-12-18: a manual add and a quick add from the stream's More menu, then a Zmień that did nothing."""
    page = stream_more
    page.js(REAL + "; " + {
        # b's row also links its artist, Statystyki and b once more as part of a playlist, all of them one track
        "in-playlist": "document.querySelector('[data-more=\"b\"]').before(Object.assign(document.createElement('a'),"
                       " {href: '/fixture/b?in=fixture/sets/mix', textContent: 'mix'}),"
                       " Object.assign(document.createElement('a'), {href: '/fixture', textContent: 'fixture'}))",
        # b's own page, where the More sits in the track's toolbar and the page is the track
        "track-page": "history.pushState(null, '', '/fixture/b');"
                      " document.querySelector('[data-more=\"b\"]').parentElement.classList.add('listenEngagement__actions')",
    }[case] + "; true")
    choose_first_in_more(page)
    more(page, "b")  # the dropdown, and with it the clicked opener, leaves the page
    page.wait(HAS_ZMIEN)
    assert page.js("host.writes") == ADDED and page.js(NOTICE) == QUICK
    click(page, ZMIEN)  # at once, while the closed panel still fades out
    page.wait(PANEL)
    assert page.js("host.current") == "b" and settle(page, .3) == ADDED  # b's own panel, visible, nothing written
    click(page, row("Druga"))
    assert settle(page, 1) == ADDED + MOVED and page.js(NOTICE) == MOVE


# Review of 2026-12-18. A kept element proves no track. X was in Pierwsza before and must stay there.
@pytest.mark.parametrize("case", ["redrawn", "reused", "reused-while-the-menu-loads"])
def test_change_says_so_when_the_tracks_opener_cannot_be_proven(stream_more, case):
    """After the add the stream draws b's row anew, or shows x in the same elements."""
    page = stream_more
    b = "const row = document.querySelector('[data-more=\"b\"]').closest('li');"
    reuse = b + " row.querySelector('a').href = '/fixture/x'; row.querySelector('.sc-button-more').dataset.more = 'x';"
    page.js(REAL + f"; host.members.x = ['{P1}']; true")
    choose_first_in_more(page)
    more(page, "b")
    page.wait(HAS_ZMIEN)
    page.js({"redrawn": f"(() => {{ {b} row.replaceWith(row.cloneNode(true)); }})()", "reused": f"(() => {{ {reuse} }})()",
             # the row changes after the script's More click, while the dropdown is still loading
             "reused-while-the-menu-loads": f"host.menuDelay = 300; host.onMore = () => {{ {reuse} host.onMore = null; }}"}[case]
            + "; true")
    click(page, ZMIEN)
    page.wait(f"{NOTICE} === {RECOVER!r}")
    assert settle(page, .5) == ADDED and not page.js(PANEL) and not page.js(HAS_ZMIEN)


# Reproduced 2026-12-18 from da3a4ae. Without its title link b's row kept SoundCloud's /you/insights link, which bound
# Zmień to the row, so after the row turned into x's Zmień opened x's panel and the tester's Druga added x there.
@pytest.mark.parametrize("case", ["other-links", "two-tracks", "feed", "toolbar-elsewhere"])
def test_a_row_without_its_own_track_link_offers_no_change(stream_more, case):
    """Only links to one track on soundcloud.com in the row bind it. Statystyki, the artist, their likes and links off
    the site prove nothing, nor do links to two tracks, a feed holding other tracks' links or a track toolbar on a page
    that is no track."""
    page = stream_more
    choose_first_in_more(page)
    page.js("const item = (track) => document.querySelector(`[data-more=\"${track}\"]`).closest('li'), b = item('b'), " + {
        "other-links": "title = b.querySelector('a'); title.replaceWith(...['/fixture', '/fixture/likes',"
                       " 'https://example.com/fixture/b'].map((href) => Object.assign(document.createElement('a'), {href})))",
        "two-tracks": "title = b.querySelector('a'); title.before(Object.assign(document.createElement('a'), {href: '/fixture/x'}))",
        # b's More is the list's last, and a's track link the only one in it
        "feed": "title = b.querySelector('a'); title.remove(); item('c').remove(); document.querySelector('[data-more=\"a\"]').remove()",
        "toolbar-elsewhere": "actions = b.querySelector('.sound__soundActions'); actions.classList.add('listenEngagement__actions')",
    }[case] + f"; host.members.x = ['{P1}']; true")
    more(page, "b")
    page.wait(f"{NOTICE} === {QUICK!r}")
    assert not page.js(HAS_ZMIEN)
    page.js("b.querySelector('.sc-button-more').dataset.more = 'x'; true")
    more(page, "x")  # the user's own control in the row, for the track it now shows
    page.wait(f"{NOTICE} === {ALREADY!r}")
    assert page.js("host.current") == "x" and settle(page, .3) == ADDED and not page.js(HAS_ZMIEN)


@pytest.mark.parametrize("context", [ACCOUNT_CHANGE, ROUTE_CHANGE], ids=["account", "route"])
def test_change_clicks_nothing_and_names_no_playlist_once_account_or_page_changed(stream, context):
    page = stream
    quick_add_b(page)
    page.js(context + "; true")
    click(page, ZMIEN)
    page.wait(f"{NOTICE} === {RECOVER_PLAIN!r}")
    assert settle(page, .3) == ADDED and not page.js(PANEL)


def test_a_zmien_after_a_stray_click_can_only_open_the_panel_and_says_so(stream):
    """Audit W26. Every trusted click before Zmień counts, since anything in the page may have handled it. The notice's
    own text is no exception."""
    page = stream
    quick_add_b(page)
    click(page, ".djd-notice span")
    click(page, ZMIEN)
    page.wait(PANEL)
    assert page.js(NOTICE) == NO_MOVE and not page.js(HAS_ZMIEN) and settle(page, .3) == ADDED
    click(page, row("Druga"))
    assert settle(page, 1) == ADDED + KEPT


@pytest.mark.parametrize("context, says", [("0", NO_MOVE), (ROUTE_CHANGE, NO_MOVE_PLAIN)], ids=["same", "route"])
def test_a_move_dropped_by_another_click_says_nothing_is_removed(stream, context, says):
    """Zmień armed the move, then a click in the panel's window outside its list (the panel stays open) drops it. The
    person's choice still adds. After a route change the notice names no playlist."""
    page = stream
    change(page)
    page.js("document.querySelector('.modal').insertAdjacentHTML('afterbegin', '<h2 class=\"heading\">Dodaj</h2>');"
            + context + "; true")
    click(page, ".modal .heading")
    assert page.js(NOTICE) == says
    click(page, row("Druga"))
    assert settle(page, 1) == ADDED + KEPT


@pytest.mark.parametrize("leave", [ACCOUNT_CHANGE, SIGN_OUT + "; host.close()"], ids=["account", "sign-out-and-close"])
def test_an_account_change_after_the_source_removal_hears_nothing(stream, leave):
    """The source row is undone and the account changes (or signs out) before the script reads the outcome."""
    page = stream
    change(page)
    page.js(f"host.after = (t) => {{ if (!host.state(t, '{P1}')) {{ {leave}; }} }}; true")
    click(page, row("Druga"))
    assert settle(page, 1) == ADDED + MOVED and page.js(NOTICE) is None  # one removal, no other write


# Audit W26 (P1). Reloading, updating or removing the extension leaves this script running in the open tab without
# chrome.runtime. It then starts no add, clicks no removal or reopening, shows any panel it hid and drops its notice.
def lose_extension(page):
    """The extension leaves under the open tab, as a reload, an update or a removal leaves its old content script."""
    identifier, page.browser.extension_id = page.browser.extension_id, None  # the next case installs it again
    try:
        page.browser.command("Extensions.uninstall", id=identifier)
    except AssertionError as error:
        pytest.skip(f"this Chromium cannot remove an unpacked extension over CDP: {error}")
    for _ in range(200):
        if page.script("!chrome.runtime?.id"):
            return
        time.sleep(.025)
    raise AssertionError("the content script still has its extension")


@pytest.mark.parametrize("case", ["opener", "hidden-wait", "armed-move", "armed-choice", "zmien", "zmien-pressed"])
def test_a_script_whose_extension_went_away_acts_no_more(stream, case):
    page, writes = stream, ADDED + KEPT
    if case == "opener":  # the next add-to-playlist click is SoundCloud's own
        choose_first(page)
        lose_extension(page)
        click(page, opener("b"))
        assert page.js(PANEL)  # at once, never hidden
        writes = FIRST
    elif case == "hidden-wait":  # b's panel arrives after the loss: shown, untouched
        choose_first(page)
        page.js("host.slow.b = 1200; true")
        click(page, opener("b"))
        page.sleep(.2)
        lose_extension(page)
        writes = FIRST
    elif case == "armed-move":  # the person's choice adds, and nothing removes the earlier entry
        change(page)
        lose_extension(page)
        click(page, row("Druga"))
    elif case == "armed-choice":  # the loss comes between the person's choice and its confirmation
        change(page)
        click(page, row("Druga"))
        lose_extension(page)
    else:  # the notice leaves with its Zmień, and nothing reopens the panel
        quick_add_b(page)
        if case == "zmien-pressed":
            click(page, ZMIEN)
        lose_extension(page)
        writes = ADDED
    assert settle(page, 2) == writes
    assert page.js(PANEL) == (not case.startswith("zmien"))  # SoundCloud's own panel, visible to the person
    assert page.js("!document.querySelector('.djd-notice') &&"
                   " ![...document.querySelectorAll('style')].some((s) => s.textContent.includes('djd-hide'))")


GEOMETRY = """(() => { const n = document.querySelector('.djd-notice'), g = document.getElementById('gritter-notice-wrapper');
  if (!n) return null;
  const r = n.getBoundingClientRect(), q = g?.getBoundingClientRect();
  return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: innerWidth,
    native: q && q.height ? [q.top, q.bottom] : null,
    shown: n.contains(document.elementFromPoint(r.left + 8, r.top + r.height / 2))}; })()"""
TOP = "document.querySelector('.djd-notice').getBoundingClientRect().top"
IN_PLACE = """(() => { const w = document.getElementById('gritter-notice-wrapper')?.getBoundingClientRect();
  return Math.abs(document.querySelector('.djd-notice').getBoundingClientRect().top - Math.max(60, w?.height ? w.bottom : 0)) < .5; })()"""
NATIVE_GONE = "!document.getElementById('gritter-notice-wrapper')"


def aim(page):
    """Zmień's centre, and whether it is still what a pointer there hits."""
    x, y = page.js("(() => { const r = document.querySelector('.djd-notice button').getBoundingClientRect();"
                   " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    return x, y, f"!!document.elementFromPoint({x}, {y})?.closest('.djd-notice button')"


def test_notice_joins_soundclouds_notification_column(stream):
    """Top right under the header, right-aligned with SoundCloud's notices, below them while they show."""
    page = stream
    page.js("host.toastMs = 2500; true")
    quick_add_b(page)
    at = page.js(GEOMETRY)
    assert at["shown"] and abs(at["right"] - (at["width"] - 30)) <= 1
    assert at["native"] and at["top"] >= at["native"][1] - 0.5  # never over SoundCloud's own notice
    page.wait(NATIVE_GONE)
    assert page.js(IN_PLACE)  # it moves up into their place and stays
    page.narrow()
    page.sleep(.2)
    at = page.js(GEOMETRY)
    assert at["shown"] and at["left"] >= 0 and at["right"] <= at["width"] == 340


def test_zmien_is_in_its_place_at_once_and_never_leaves_the_pointer(stream):
    """The native column gets a notice before ours, grows while the person aims and again while they hover, then empties.
    The clock stands still between a change and the look at it, so ours is in its place before any frame is drawn."""
    page = stream
    page.js("host.toastMs = 1500; true")
    quick_add_b(page)  # SoundCloud's notice for b comes with the add, ahead of ours
    assert page.js(IN_PLACE) and not page.js(NATIVE_GONE)
    page.js("host.toast('another native notice'); true")
    assert page.js(IN_PLACE)
    x, y, hit = aim(page)
    page.mouse("mouseMoved", x, y, 0)
    page.js("host.toast('a third native notice'); true")
    assert page.js(hit)
    page.sleep(.3)
    assert page.js(hit)
    page.wait(NATIVE_GONE)
    page.sleep(.3)
    assert page.js(hit)  # held under the pointer while the column empties
    page.mouse("mousePressed", x, y)
    page.mouse("mouseReleased", x, y, 0)
    page.wait(PANEL)
    assert settle(page, .3) == ADDED and page.js("host.current") == "b"


def test_zmien_stays_put_while_focused(stream):
    page = stream
    page.js("host.toastMs = 1500; true")
    quick_add_b(page)
    top = page.js(TOP)
    assert top > 100  # below SoundCloud's notice
    page.js(f"document.querySelector('{ZMIEN}').focus(); true")
    page.wait(NATIVE_GONE)
    page.sleep(.5)
    assert page.js(TOP) == top
    page.js(f"document.querySelector('{ZMIEN}').blur(); true")
    page.wait(IN_PLACE, .3)  # let go, it moves up into the column again


@pytest.mark.parametrize("animated", [True, False])
def test_a_notice_leaves_after_8_s_and_a_held_one_once_let_go(stream, animated):
    """Its 8 s run in CSS and in the script, so page styles that stop animations cannot keep it."""
    page = stream
    if not animated:
        page.js("document.head.insertAdjacentHTML('beforeend', '<style>*{animation:none!important}</style>'); true")
    quick_add_b(page)
    x, y, _ = aim(page)
    page.mouse("mouseMoved", x, y, 0)
    page.sleep(9)
    assert page.js(NOTICE) == QUICK
    page.mouse("mouseMoved", 5, 600, 0)
    page.sleep(7)
    assert page.js(NOTICE) == QUICK
    page.wait(f"{NOTICE} === null", 2)
    assert page.js("host.writes") == ADDED


def test_a_held_notice_leaves_when_the_account_changes(stream):
    page = stream
    quick_add_b(page)
    x, y, _ = aim(page)
    page.mouse("mouseMoved", x, y, 0)
    page.js(ACCOUNT_CHANGE + "; true")
    page.wait(f"{NOTICE} === null", .3)
    assert settle(page, .3) == ADDED and not page.js(PANEL)


LONG = "{source} $& $1 <b>x</b> " + "bardzo długi tytuł playlisty " * 8


def test_notice_keeps_a_long_title_as_text_and_fits_every_language_on_a_narrow_screen(stream):
    page = stream
    page.narrow()
    page.js(f"host.rows = [[{LONG!r}, '{P1}'], ['Druga', '{P2}']]; true")
    quick_add_b(page)
    title = LONG.strip()[:200]
    assert page.js(NOTICE) == QUICK.replace("Pierwsza", title)
    assert page.js("document.querySelector('.djd-notice b')") is None
    for catalogue in sorted((EXTENSION / "_locales").glob("*/messages.json")):
        messages = json.loads(catalogue.read_text(encoding="utf-8"))
        texts = [messages["quick_added"]["message"].replace("{title}", title), messages["quick_change"]["message"]]
        page.js(f"""(([text, change]) => {{ document.querySelector('.djd-notice span').textContent = text;
            document.querySelector('.djd-notice button').textContent = change; }})({json.dumps(texts)})""")
        box = page.js("""(() => { const r = document.querySelector('.djd-notice').getBoundingClientRect(),
            b = document.querySelector('.djd-notice button').getBoundingClientRect();
            return [r.left, r.right, r.top, r.bottom, b.left, b.right, b.bottom, innerWidth, innerHeight]; })()""")
        assert 0 <= box[0] and box[1] <= box[7] and box[3] <= box[8], catalogue  # the whole notice on screen
        assert box[0] <= box[4] and box[5] <= box[1] and box[6] <= box[3], catalogue  # and its button inside it


# Audit W26 (P3). The notice ends the page's Tab order, behind every link the page has after the track. Real keys only.
STREAM_KEYS = "https://soundcloud.com/fixture-keys"
LINKS_AFTER = "<nav>" + "".join(f'<a href="/fixture/more-{i}">more {i}</a> ' for i in range(25)) + "</nav>"
PAGES[STREAM_KEYS] = PAGES[STREAM].replace("</ul>", "</ul>" + LINKS_AFTER)
FOCUS_ON_ZMIEN = f"document.activeElement === document.querySelector('{ZMIEN}')"
FOCUSED_TRACK, FOCUSED_LINK = "document.activeElement?.dataset?.track", "document.activeElement?.getAttribute('href')"


def tab_to(page, expression, limit=20, shift=False):
    """Tab (or Shift+Tab) until `expression` holds and return the number of presses."""
    for presses in range(limit + 1):
        if page.js(expression):
            return presses
        page.tab(shift)
    raise AssertionError(expression)


@pytest.fixture
def keys(chromium):
    page = Clocked(chromium, STREAM_KEYS)
    chromium.command("Page.bringToFront", page.session)
    choose_first(page)
    page.js("document.activeElement?.blur(); true")
    tab_to(page, f"{FOCUSED_TRACK} === 'b'")
    page.enter()
    page.wait(HAS_ZMIEN)
    assert page.js("host.writes") == ADDED and page.js(FOCUSED_TRACK) == "b"  # the focus stays where the person put it
    return page


def test_zmien_is_one_tab_press_from_the_opener(keys):
    """Tab from + b reaches Zmień and goes on to what follows + b, Shift+Tab goes back to + b, and Enter on Zmień opens
    the panel. Shift+Tab from + b and Ctrl+Tab stay the page's and the browser's own."""
    page = keys
    page.tab(shift=True)
    assert page.js(FOCUSED_LINK) == "/fixture/b"
    page.tab()
    page.key("Tab", 9, modifiers=2)
    assert not page.js(FOCUS_ON_ZMIEN)
    assert page.js(FOCUSED_TRACK) == "b"
    page.tab()
    assert page.js(FOCUS_ON_ZMIEN)
    page.tab()  # past Zmień the page's own order goes on after + b
    assert page.js(FOCUSED_LINK) == "/fixture/c"
    page.tab(shift=True)
    page.tab()
    assert page.js(FOCUS_ON_ZMIEN)
    page.tab(shift=True)
    assert page.js(FOCUSED_TRACK) == "b"
    page.tab()
    page.enter()  # the one trusted click since the notice, so the move is armed
    page.wait(PANEL)
    assert settle(page, .3) == ADDED and page.js("host.current") == "b"
    click(page, row("Druga"))
    assert settle(page, 1) == ADDED + MOVED and page.js(NOTICE) == MOVE


def test_escape_on_zmien_hands_the_focus_back_to_the_opener(keys):
    page = keys
    page.tab()
    assert page.js(FOCUS_ON_ZMIEN)
    page.key("Escape", 27)
    assert page.js(NOTICE) is None and page.js(FOCUSED_TRACK) == "b"
    page.tab()  # the notice has gone, and so has its place in the order
    assert page.js(FOCUSED_LINK) == "/fixture/c"
    assert settle(page, .3) == ADDED and not page.js(PANEL)


def test_zmien_is_one_tab_press_from_the_new_layouts_plus(chromium):
    page = new_layout(chromium)
    chromium.command("Page.bringToFront", page.session)
    on_plus = f"{FRAME}.activeElement === {FRAME}.querySelector('button')"
    page.js(f"document.body.insertAdjacentHTML('beforeend', '{LINKS_AFTER}'); true")  # the page goes on after its frame
    tab_to(page, on_plus, shift=True)
    page.enter()
    page.wait(HAS_ZMIEN)
    assert page.js(on_plus)
    page.tab()
    assert page.js(FOCUS_ON_ZMIEN)
    page.tab()  # past Zmień the order goes on after the frame
    assert page.js(FOCUSED_LINK) == "/fixture/more-0"
    page.tab(shift=True)
    page.tab()
    page.tab(shift=True)
    assert page.js(on_plus)
    page.tab()
    page.enter()
    page.wait(PANEL)
    assert settle(page, .3) == [["x", P1, "add"], ["d", P1, "add"]] and page.js("host.current") == "d"


def test_zmien_after_a_more_menu_quick_add_by_keyboard(stream_more):
    """The dropdown item that made the add leaves with its dropdown. Zmień is then where the page's order puts it."""
    page = stream_more
    page.browser.command("Page.bringToFront", page.session)
    choose_first_in_more(page)
    page.js("document.activeElement?.blur(); true")
    tab_to(page, "document.activeElement?.dataset?.more === 'b'")
    page.enter()
    page.wait("!!document.querySelector('.dropdownMenu .moreActions__button')")
    tab_to(page, "!!document.activeElement?.closest('.dropdownMenu')")
    page.enter()
    page.wait(HAS_ZMIEN)
    assert tab_to(page, FOCUS_ON_ZMIEN) == 1
    page.enter()
    page.wait(PANEL)
    assert settle(page, .3) == ADDED and page.js("host.current") == "b"
