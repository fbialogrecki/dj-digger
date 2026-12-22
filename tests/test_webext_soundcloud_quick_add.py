"""Quick add to the last playlist (t_f3728804): the real soundcloud.js in sandboxed offline Chromium.

The host page reconstructs SoundCloud's add-to-playlist panel from the 2026-12-02 signed-in reads (classic modal in
the top document, Polish row states, the new layout's "+" inside a same-origin iframe). Every row toggle the host
performs is a write and is counted; the panel and its server are fixtures, not SoundCloud.
"""

import json
import time

import pytest
from cdp import EXTENSION
from test_webext_soundcloud_waveform import PAGES, Page, with_and_without_extension
from test_webext_soundcloud_waveform import chromium as chromium


@pytest.fixture
def ui():
    """The browser's interface language, which picks the extension's catalogue. The notices here are Polish."""
    return "pl"


@pytest.fixture(autouse=True)
def interface_language(monkeypatch, ui):
    """Set before the chromium fixture starts the browser (autouse fixtures come first)."""
    monkeypatch.setenv("LANGUAGE", ui)
    monkeypatch.setenv("LANG", f"{ui}.UTF-8")
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)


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
ROUTE_CHANGE = "history.pushState(null, '', '/fixture-quick/elsewhere')"
ADDED = [["a", P1, "add"], ["b", P1, "add"]]
PARTIAL = "Dodano do „Druga”. Nie potwierdzono usunięcia z „Pierwsza”"
# A move that will not happen says only what the script will not remove (audit W26), by name under the add's account
# and page.
NO_MOVE = "Tym razem bez przeniesienia. Z „Pierwsza” nic nie zostanie usunięte."
NO_MOVE_PLAIN = "Tym razem bez przeniesienia. Nic nie zostanie usunięte."
PANEL = """(() => { const m = document.querySelector('.modal:not(.closing)'), r = m?.getBoundingClientRect();
  return !!m && getComputedStyle(m).opacity !== '0' && getComputedStyle(m).pointerEvents !== 'none'
    && r.right > 0 && r.left < innerWidth; })()"""
NOTICE = "(document.querySelector('.djd-notice span')?.textContent ?? null)"


def click(page, selector, frame=False):
    """A trusted mouse click on the element's centre (in the new layout's iframe when `frame`)."""
    root = "document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument" if frame else "document"
    offset = "document.getElementById('__WEBI_IFRAME_PRELOADED__').getBoundingClientRect()" if frame else "{left: 0, top: 0}"
    x, y = page.js(f"""(() => {{ const r = {root}.querySelector({selector!r}).getBoundingClientRect(), o = {offset};
        return [o.left + r.left + r.width / 2, o.top + r.top + r.height / 2]; }})()""")
    page.mouse("mousePressed", x, y)
    page.mouse("mouseReleased", x, y, 0)


def row(name):
    return f".modal:not(.closing) li:nth-child({1 if name == 'Pierwsza' else 2}) .addToPlaylistButton"


def settle(page, seconds=0.6):
    time.sleep(seconds)
    return page.js("host.writes")


@pytest.fixture
def stream(chromium):
    browser, extension = chromium
    page = Page(browser, STREAM)
    page.wait("!!window.host")
    return page, extension


def choose_first(page):
    """First use: SoundCloud's own panel; the user adds track a to Pierwsza and closes it."""
    click(page, '[data-track="a"]')
    assert page.js(PANEL)
    click(page, row("Pierwsza"))
    assert settle(page) == [["a", P1, "add"]]
    click(page, ".modal__closeButton")


@with_and_without_extension
def test_first_click_is_the_normal_panel_then_quick_add_with_change(stream):
    page, extension = stream
    choose_first(page)
    click(page, '[data-track="b"]')
    writes = settle(page, 1)
    if not extension:  # control: without the script the panel simply stays open and nothing is added
        assert writes == [["a", P1, "add"]] and page.js(PANEL)
        return
    assert writes == [["a", P1, "add"], ["b", P1, "add"]]
    assert page.js("document.querySelector('.modal')") is None
    assert page.js(NOTICE) == "Dodano do „Pierwsza”"
    click(page, ".djd-notice button")  # Zmień: only the panel again, nothing written before the user's choice
    assert settle(page, 1) == ADDED
    assert page.js(PANEL) and page.js("host.members.b") == [P1]
    click(page, row("Druga"))  # the user's own choice; once confirmed, this page's add to Pierwsza is undone
    assert settle(page, 1) == ADDED + [["b", P2, "add"], ["b", P1, "remove"]]
    assert page.js("host.members.b") == [P2] and page.js(NOTICE) == "Przeniesiono do „Druga”"
    click(page, ".modal__closeButton")
    click(page, '[data-track="c"]')
    assert settle(page, 1)[-1] == ["c", P2, "add"]
    assert page.js(NOTICE) == "Dodano do „Druga”"


@pytest.mark.parametrize("case", ["duplicate", "other-account", "unavailable", "server-failed", "unknown-state"])
def test_quick_add_doubt_leaves_the_normal_panel(stream, case):
    page, _ = stream
    choose_first(page)
    page.js({
        "duplicate": f"host.members.b = ['{P1}']",
        "other-account": "document.querySelector('.header__userNavUsernameButton').href = '/someone-else'",
        "unavailable": f"host.rows = host.rows.filter(([, href]) => href !== '{P1}')",
        "server-failed": "host.toggle = false",
        # Unselected but aria-pressed says pressed: a contradiction, never a click.
        "unknown-state": "host.button = () => `<button type=submit class='addToPlaylistButton sc-button' "
                         "aria-pressed=true><span class=sc-button-label>Add to playlist</span></button>`",
    }[case])
    click(page, '[data-track="b"]')
    writes = settle(page, 4.6)  # past the script's 4 s wait
    if case == "duplicate":  # already a member: nothing written, a notice, and Zmień never removes it
        assert writes == [["a", P1, "add"]]
        assert page.js(NOTICE) == "Już jest w „Pierwsza”"
        click(page, ".djd-notice button")
        assert settle(page, 1) == [["a", P1, "add"]] and page.js(PANEL)
        click(page, row("Druga"))  # b was in Pierwsza before: another choice adds and leaves it there
        assert settle(page, 1) == [["a", P1, "add"], ["b", P2, "add"]] and page.js("host.members.b") == [P1, P2]
        return
    if case == "server-failed":  # one click, never repeated; the panel shows what SoundCloud shows
        assert writes == [["a", P1, "add"], ["b", P1, "add"]]
    else:
        assert writes == [["a", P1, "add"]]
    assert page.js(PANEL) and page.js(NOTICE) is None


def test_untrusted_clicks_never_quick_add(stream):
    page, _ = stream
    choose_first(page)
    page.js("document.querySelector('[data-track=\"b\"]').click(); true")  # the page itself
    assert settle(page, 1) == [["a", P1, "add"]] and page.js(PANEL)


def test_quick_add_in_another_language(stream):
    page, _ = stream
    page.js("host.lang = 'en'; true")
    choose_first(page)
    click(page, '[data-track="b"]')
    assert settle(page, 1) == [["a", P1, "add"], ["b", P1, "add"]]
    assert page.js(NOTICE) == "Dodano do „Pierwsza”"


@pytest.mark.parametrize("lang", ["pl", "en"])
def test_new_layout_plus_in_the_frame_quick_adds(chromium, lang):
    browser, _ = chromium
    page = Page(browser, NEW)
    page.wait("!!window.host && !!document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument?.querySelector('button')")
    if lang == "en":
        page.js("host.lang = 'en'; document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument"
                ".querySelector('button').setAttribute('aria-label', 'Add to playlist'); true")
    page.js("host.members.x = []; host.open('x'); true")
    click(page, row("Pierwsza"))  # the user's own add in the panel
    settle(page)
    click(page, ".modal__closeButton")
    page.wait("!!document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument.readyState")
    time.sleep(.3)  # the script attaches to the frame on its next tick
    click(page, "button", frame=True)
    assert settle(page, 1) == [["x", P1, "add"], ["d", P1, "add"]]
    assert page.js(NOTICE) == "Dodano do „Pierwsza”"


def quick_add_b(page):
    choose_first(page)
    click(page, '[data-track="b"]')
    page.wait("!!document.querySelector('.djd-notice button')")
    assert page.js("host.writes") == ADDED


def change(page):
    """Track b quick-added to Pierwsza by this page, then the notice's Zmień."""
    quick_add_b(page)
    click(page, ".djd-notice button")


def test_change_never_writes_for_another_tracks_panel(stream):
    page, _ = stream
    page.js(f"host.members.c = ['{P1}']; host.slow.b = 600; true")  # b's panel loads late; c is already in Pierwsza
    change(page)
    click(page, '[data-track="c"]')  # meanwhile the user opens c's panel instead
    assert settle(page, 4.6) == ADDED  # past every wait: no write for c (nor b)
    assert page.js("host.current") == "c" and page.js(PANEL) and page.js(NOTICE) == NO_MOVE
    click(page, row("Druga"))  # the user's own choice in c's panel is c's add, and only that
    assert settle(page, 1) == ADDED + [["c", P2, "add"]]
    assert page.js("[host.members.b, host.members.c]") == [[P1], [P1, P2]]


def test_a_click_during_the_hidden_wait_shows_the_normal_panel(stream):
    page, _ = stream
    choose_first(page)
    page.js("host.slow.b = 1000; true")
    click(page, '[data-track="b"]')  # quick add waits for b's panel, hidden
    click(page, '[data-track="c"]')  # meanwhile the user opens c's panel: no script write for either
    assert settle(page, 4.6) == [["a", P1, "add"]]
    assert page.js("host.current") == "c" and page.js(PANEL) and page.js(NOTICE) is None


def test_change_ignores_a_panel_requested_before_it(stream):
    page, _ = stream
    quick_add_b(page)
    page.js(f"host.members.c = ['{P1}']; host.queue = true; host.slow.c = 400; host.slow.b = 3000; true")
    click(page, '[data-track="c"]')  # c's panel is still loading when the user clicks b's Zmień
    click(page, ".djd-notice button")
    page.wait("host.current === 'c'")
    click(page, row("Druga"))  # the user's own add for c, in c's panel; b's panel comes later
    assert settle(page, 4.6) == ADDED + [["c", P2, "add"]]
    assert page.js("[host.members.b, host.members.c]") == [[P1], [P1, P2]] and page.js(NOTICE) == NO_MOVE


@pytest.mark.parametrize("case", ["slow-panel", "close", "own-toggle", "unconfirmed", "remove-fails", "account", "route",
                                  "replaced", "account-while-loading", "route-while-loading", "replaced-while-loading"])
def test_change_moves_only_after_the_same_panels_confirmed_choice(stream, case):
    page, _ = stream
    page.js({"remove-fails": "host.failRemove = true", "slow-panel": "host.slow.b = 600"}
            .get(case, "host.slow.b = 600" if case.endswith("-while-loading") else "0") + "; true")
    change(page)
    if case in ("account", "route", "replaced"):  # room for the change between the row click and its confirmation
        page.js("host.lag = 1000; true")
    if case in ("account-while-loading", "route-while-loading"):  # while b's panel is still loading
        page.wait("host.asked === 3")  # a, b and Zmień's own request for b
        page.js((ACCOUNT_CHANGE if case.startswith("account") else ROUTE_CHANGE) + "; true")
    if case == "unconfirmed":  # the server takes no more writes after the quick add
        page.js("host.toggle = false")
    if case == "replaced-while-loading":  # the page itself shows c's panel first, then b's replaces it
        time.sleep(.15)
        page.js(f"host.members.c = ['{P1}']; host.open('c'); true")
        page.wait("host.current === 'b'")
    page.wait(PANEL)
    assert settle(page, .2) == ADDED
    if case == "close":
        click(page, ".modal__closeButton")  # the move is dropped, and the notice says nothing is removed
        assert settle(page, 4.6) == ADDED and page.js("host.members.b") == [P1] and page.js(NOTICE) == NO_MOVE
        return
    if case == "own-toggle":  # the user's own click on the selected row is SoundCloud's removal; the script adds none
        click(page, row("Pierwsza"))
        assert settle(page, 4.6) == ADDED + [["b", P1, "remove"]] and page.js(NOTICE) is None
        return
    click(page, row("Druga"))
    page.js({"account": ACCOUNT_CHANGE, "route": ROUTE_CHANGE, "replaced": "host.open('b')"}.get(case, "0") + "; true")
    writes = settle(page, 4.8)  # past every wait
    if case == "slow-panel":  # the panel b's Zmień opened, however late, carries the move
        assert writes == ADDED + [["b", P2, "add"], ["b", P1, "remove"]] and page.js(NOTICE) == "Przeniesiono do „Druga”"
        return
    if case == "remove-fails":  # one removal click, never repeated; Druga is kept and no full success is shown
        assert writes == ADDED + [["b", P2, "add"], ["b", P1, "remove"]]
        assert page.js("host.members.b") == [P1, P2] and page.js(NOTICE) == PARTIAL
        return
    assert writes == ADDED + [["b", P2, "add"]]
    # A route change after the choice keeps its partial notice. Another account sees no notice at all. An unconfirmed
    # choice or a replaced panel is a move that will not happen, and says nothing is removed.
    assert page.js(NOTICE) == (PARTIAL if case.startswith("route") else None if case.startswith("account") else NO_MOVE)


# Audit 2026-12-19: a choice made the moment Zmień's panel showed, before the script next looked at the page, left the
# track in both playlists (3/3, while 50 ms later moved 9/9). Here the host draws that panel with no box of its own
# (`display:contents`: its rows are there to click, yet no look at the page sees the panel) and gives it one in the
# user's click itself, at the window, before the script hears that click. So the script first sees the panel in the
# click, whatever the timing.
UNSEEN = """const open = host.open.bind(host);
host.open = (track) => {
  open(track);
  if (host.unseen) document.querySelector('.modal:not(.closing) .addToPlaylistTabs').style.display = 'contents';
};
addEventListener('click', (e) => {
  const tabs = document.querySelector('.modal:not(.closing) .addToPlaylistTabs');
  if (e.isTrusted && tabs?.style.display && tabs.contains(e.target)) tabs.style.display = '';
}, true); true"""


@pytest.mark.parametrize("case", ["move", "keyboard", "own-toggle", "already", "stray", "account", "route", "replaced",
                                  "two-panels", "close"])
def test_a_choice_in_the_instant_zmien_s_panel_shows(stream, case):
    page, _ = stream
    page.js(UNSEEN)
    choose_first(page)
    if case == "already":  # b was in Pierwsza before: never this page's add, never removed
        page.js(f"host.members.b = ['{P1}']; true")
    click(page, '[data-track="b"]')
    page.wait("!!document.querySelector('.djd-notice button')")
    before = page.js("host.writes")
    assert before == ([["a", P1, "add"]] if case == "already" else ADDED)
    page.js("host.unseen = true")
    if case == "stray":  # another click since the notice, its own text included: Zmień can only open the panel
        click(page, ".djd-notice span")
    press_change(page, keyboard=case == "keyboard")
    page.wait("!!document.querySelector('.modal:not(.closing) .addToPlaylistTabs')")
    time.sleep(.3)  # several of the script's looks at the page, none of which can see this panel
    assert page.js("document.querySelector('.addToPlaylistTabs').getClientRects().length") == 0 and page.js(PANEL)
    assert page.js("host.writes") == before
    page.js({"account": ACCOUNT_CHANGE, "route": ROUTE_CHANGE, "replaced": "host.lag = 1000",
             "two-panels": "document.body.insertAdjacentHTML('beforeend', '<div class=\"addToPlaylistTabs\">x</div>')"}
            .get(case, "0") + "; true")
    if case == "close":  # closing it is no choice: nothing is removed, and the notice says so
        click(page, ".modal:not(.closing) .modal__closeButton")
        assert settle(page, 1) == ADDED and page.js("host.members.b") == [P1] and page.js(NOTICE) == NO_MOVE
        return
    click(page, row("Pierwsza" if case == "own-toggle" else "Druga"))
    if case == "replaced":  # SoundCloud draws the panel anew before the choice is confirmed
        page.js("host.open('b'); true")
    writes = settle(page, 1.6)
    if case in ("move", "keyboard"):  # the same panel, account, page, track and this page's own add: a move
        assert writes == ADDED + MOVED
        assert page.js("host.members.b") == [P2] and page.js(NOTICE) == "Przeniesiono do „Druga”"
        return
    if case == "own-toggle":  # the user's own removal from the source, with no notice
        assert writes == ADDED + [["b", P1, "remove"]] and page.js(NOTICE) is None
        return
    assert writes == before + [["b", P2, "add"]] and page.js("host.members.b") == [P1, P2]  # never a removal
    assert page.js(NOTICE) == {"account": None, "route": PARTIAL}.get(case, NO_MOVE)


# Audit 2026-12-19: Zmień's panel counts only within 4 s, yet a tab the browser or the machine stopped runs the script
# again later. A synchronous loop in the page holds the one thread the page and the script share, so no tick runs
# while the clock goes on: the script first sees the panel (by a tick, or by the user's click) past the limit.
STALL = "(() => { const t = Date.now() + 4300; while (Date.now() < t); })()"


@pytest.mark.parametrize("case", ["late-tick", "late-click", "bound-before"])
def test_zmien_s_panel_first_seen_past_4_s_removes_nothing(stream, case):
    page, _ = stream
    if case != "bound-before":
        page.js(UNSEEN)
    page.js(f"addEventListener('click', (e) => {{ if (e.isTrusted && host.stall) {{ host.stall = false; {STALL}; }} }}, true); true")
    quick_add_b(page)
    if case != "bound-before":
        page.js("host.unseen = true")
    press_change(page)
    page.wait("!!document.querySelector('.modal:not(.closing) .addToPlaylistTabs')")
    time.sleep(.3)
    assert page.js(NOTICE) is None and page.js("host.writes") == ADDED and page.js(PANEL)
    if case == "late-tick":  # the stall ends with the panel shown, and the next tick sees it past the 4 s
        page.js(STALL + "; document.querySelector('.addToPlaylistTabs').style.display = ''; true")
        time.sleep(.3)
    elif case == "late-click":  # the user's click in the panel is heard only past the 4 s, before any tick
        page.js("host.stall = true")
    else:  # seen by a tick within the 4 s, then the stall: that panel still carries the move
        page.js(STALL + "; true")
    click(page, row("Druga"))
    writes = settle(page, 1.6)
    if case == "bound-before":
        assert writes == ADDED + MOVED
        assert page.js("host.members.b") == [P2] and page.js(NOTICE) == "Przeniesiono do „Druga”"
        return
    assert writes == ADDED + [["b", P2, "add"]] and page.js("host.members.b") == [P1, P2]  # never a removal
    assert page.js(NOTICE) == (RECOVER if case == "late-tick" else NO_MOVE)


# Reported 2026-12-18. After a manual add, a quick add to the same playlist showed a notice whose Zmień did nothing,
# away from SoundCloud's own notices. The cases below turn on SoundCloud's timing from its shipped code.
REAL = "host.fade = true; host.outside = true; host.toastMs = 1500"
RECOVER = "Panel się nie otworzył. Utwór jest w „Pierwsza”. Zmienisz to przyciskiem dodawania do playlisty."
RECOVER_PLAIN = "Panel się nie otworzył. Użyj przycisku dodawania do playlisty przy utworze."
MOVED = [["b", P2, "add"], ["b", P1, "remove"]]


@pytest.fixture
def stream_more(chromium):
    browser, _ = chromium
    page = Page(browser, STREAM_MORE)
    page.wait("!!window.host")
    return page


def more(page, track):
    """The user's trusted clicks on the track's More and then on "Dodaj do playlisty" in the dropdown it owns."""
    click(page, f'[data-more="{track}"]')
    page.wait("!!document.querySelector('.dropdownMenu .moreActions__button')")
    click(page, ".dropdownMenu .moreActions__button")


def choose_first_in_more(page):
    more(page, "a")
    page.wait(PANEL)
    click(page, row("Pierwsza"))
    assert settle(page) == [["a", P1, "add"]]
    click(page, ".modal:not(.closing) .modal__closeButton")
    page.wait("!document.querySelector('.modal')")  # the user waits until SoundCloud's panel has gone


def press_change(page, keyboard=False):
    if not keyboard:
        return click(page, ".djd-notice button")
    page.js("document.querySelector('.djd-notice button').focus(); true")
    for kind in ("keyDown", "keyUp"):
        page.browser.command("Input.dispatchKeyEvent", page.session, type=kind, key="Enter", code="Enter",
                             windowsVirtualKeyCode=13, **({"text": "\r"} if kind == "keyDown" else {}))


@pytest.mark.parametrize("case", ["added", "already", "keyboard", "in-playlist", "track-page"])
def test_change_reopens_the_panel_after_a_more_menu_quick_add(stream_more, case):
    """The reported sequence in one tab, a manual add and a quick add from the stream's More menu, then Zmień."""
    page = stream_more
    page.js(REAL + (f"; host.members.b = ['{P1}']" if case == "already" else "") + {
        # b's row also links its artist, Statystyki and b once more as part of a playlist, all of them one track
        "in-playlist": "; document.querySelector('[data-more=\"b\"]').before(Object.assign(document.createElement('a'),"
                       " {href: '/fixture/b?in=fixture/sets/mix', textContent: 'mix'}),"
                       " Object.assign(document.createElement('a'), {href: '/fixture', textContent: 'fixture'}))",
        # b's own page, where the More sits in the track's toolbar and the page is the track
        "track-page": "; history.pushState(null, '', '/fixture/b');"
                      " document.querySelector('[data-more=\"b\"]').parentElement.classList.add('listenEngagement__actions')",
    }.get(case, "") + "; true")
    choose_first_in_more(page)
    more(page, "b")  # the dropdown, and with it the clicked opener, leaves the page
    page.wait("!!document.querySelector('.djd-notice button')")
    before = [["a", P1, "add"]] + ([] if case == "already" else [["b", P1, "add"]])
    assert page.js("host.writes") == before
    assert page.js(NOTICE) == ("Już jest w „Pierwsza”" if case == "already" else "Dodano do „Pierwsza”")
    press_change(page, keyboard=case == "keyboard")  # at once, while the closed panel still fades out
    page.wait(PANEL, 3)
    assert page.js("host.current") == "b" and settle(page, .3) == before  # b's own panel, visible, nothing written
    if case == "already":  # nothing this page added can move, and the notice says so before the choice
        assert page.js(NOTICE) == NO_MOVE
    click(page, row("Druga"))
    if case == "already":  # b was in Pierwsza before this page, so another choice adds and leaves it there
        assert settle(page, 1) == before + [["b", P2, "add"]] and page.js("host.members.b") == [P1, P2]
        return
    assert settle(page, 1) == before + MOVED
    assert page.js("host.members.b") == [P2] and page.js(NOTICE) == "Przeniesiono do „Druga”"


@pytest.mark.parametrize("case", ["button", "frame"])
def test_change_reopens_the_new_layouts_plus_after_it_is_redrawn(chromium, case):
    """The "+" drawn anew in its frame, or the frame element itself replaced by a fresh document of the same page."""
    browser, _ = chromium
    page = Page(browser, NEW)
    page.wait("!!window.host && !!document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument?.querySelector('button')")
    page.js(REAL + "; host.after = (track) => { const f = document.getElementById('__WEBI_IFRAME_PRELOADED__');"
            + (" f.contentWindow.remount(); }; true" if case == "button" else " if (track === 'd') f.replaceWith(f.cloneNode()); }; true"))
    page.js("host.members.x = []; host.open('x'); true")
    click(page, row("Pierwsza"))
    settle(page)
    click(page, ".modal__closeButton")
    page.wait("!document.querySelector('.modal')")
    click(page, "button", frame=True)
    page.wait("!!document.querySelector('.djd-notice button')")
    before = [["x", P1, "add"], ["d", P1, "add"]]
    assert page.js("host.writes") == before and page.js(NOTICE) == "Dodano do „Pierwsza”"
    if case == "frame":
        page.wait("document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument?.readyState === 'complete'")
    press_change(page)
    page.wait(PANEL, 3)
    assert page.js("host.current") == "d" and settle(page, .3) == before
    click(page, row("Druga"))
    assert settle(page, 1) == before + [["d", P2, "add"], ["d", P1, "remove"]]
    assert page.js(NOTICE) == "Przeniesiono do „Druga”"


@pytest.mark.parametrize("case", ["outside-click", "still-closing"])
def test_change_survives_soundclouds_modal_timing(stream, case):
    """SoundCloud closes its modal on any click outside it, and a closed modal stays in the DOM for 500 ms."""
    page, _ = stream
    page.js(("host.outside = true" if case == "outside-click" else "host.fade = true") + "; true")
    choose_first(page)
    page.wait("!document.querySelector('.modal')")  # a's panel has gone, so b's quick add may start
    click(page, '[data-track="b"]')
    page.wait("!!document.querySelector('.djd-notice button')")
    click(page, ".djd-notice button")  # at once, while the quick add's own panel still fades
    page.wait(PANEL, 3)
    time.sleep(.3)  # the panel Zmień opened stays open
    assert page.js(PANEL) and page.js("host.current") == "b" and page.js("host.writes") == ADDED
    click(page, row("Druga"))
    assert settle(page, 1) == ADDED + MOVED and page.js(NOTICE) == "Przeniesiono do „Druga”"


@pytest.mark.parametrize("case", ["redrawn", "reused"])
def test_change_says_so_when_the_tracks_opener_cannot_be_proven(stream_more, case):
    """After the add the stream draws b's row anew, or reuses its elements for another track. No element is provably
    b's any more, so nothing is clicked."""
    page = stream_more
    redraw = {"redrawn": "row.replaceWith(row.cloneNode(true));",
              "reused": "row.querySelector('a').href = '/fixture/x'; row.querySelector('button').dataset.more = 'x';"}[case]
    page.js(REAL + "; host.after = (track) => { if (track !== 'b') return;"
            f" const row = document.querySelector('[data-more=\"b\"]').closest('li'); {redraw} }}; true")
    choose_first_in_more(page)
    more(page, "b")
    page.wait("!!document.querySelector('.djd-notice button')")
    press_change(page)
    page.wait(f"document.querySelector('.djd-notice span')?.textContent === {RECOVER!r}", 3)
    assert settle(page, .5) == ADDED and not page.js(PANEL) and not page.js("document.querySelector('.dropdownMenu')")
    assert page.js("document.querySelector('.djd-notice button')") is None


GEOMETRY = """(() => { const n = document.querySelector('.djd-notice'), g = document.getElementById('gritter-notice-wrapper');
  if (!n) return null;
  const r = n.getBoundingClientRect(), q = g?.getBoundingClientRect();
  return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: innerWidth,
    native: q && q.height ? [q.top, q.bottom] : null,
    shown: n.contains(document.elementFromPoint(r.left + 8, r.top + r.height / 2))}; })()"""


def test_notice_joins_soundclouds_notification_column(stream):
    """Top right under the header, right-aligned with SoundCloud's notices, below them while they show."""
    page, _ = stream
    page.js("host.toastMs = 2500; true")
    quick_add_b(page)
    page.wait("!!document.getElementById('gritter-notice-wrapper')")
    time.sleep(.3)
    at = page.js(GEOMETRY)
    assert at["shown"] and abs(at["right"] - (at["width"] - 30)) <= 1
    assert at["native"] and at["top"] >= at["native"][1] - 0.5  # never over SoundCloud's own notice
    page.wait("!document.getElementById('gritter-notice-wrapper')", 4)
    page.wait(f"Math.abs(({GEOMETRY}).top - 60) <= 1", 2)  # it moves up into their place and stays
    assert page.js(GEOMETRY)["shown"]
    page.browser.command("Emulation.setDeviceMetricsOverride", page.session, width=340, height=640,
                         deviceScaleFactor=1, mobile=False)
    time.sleep(.3)
    at = page.js(GEOMETRY)
    assert at["shown"] and at["left"] >= 0 and at["right"] <= at["width"] and at["width"] == 340


# Review of 2026-12-18. A kept element proves no track, a panel already in the page belongs to no click, and a
# panel Zmień requested is still pending when the user moves on.
@pytest.mark.parametrize("case", ["before-zmien", "delayed-menu"])
def test_change_never_acts_on_a_row_reused_for_another_track(stream_more, case):
    """The stream keeps b's row and More but shows x in it. X was in Pierwsza before and must stay there."""
    page = stream_more
    reuse = ("const row = document.querySelector('[data-more=\"b\"]').closest('li');"
             " row.querySelector('a').href = '/fixture/x'; row.querySelector('.sc-button-more').dataset.more = 'x';")
    page.js(REAL + f"; host.members.x = ['{P1}']; true")
    choose_first_in_more(page)
    more(page, "b")
    page.wait("!!document.querySelector('.djd-notice button')")
    if case == "before-zmien":
        page.js(reuse + " true")
    else:  # the row changes after the script's More click, while the dropdown is still loading
        page.js("host.menuDelay = 300; host.onMore = () => { %s host.onMore = null; }; true" % reuse)
    press_change(page)
    page.wait(f"({PANEL}) || document.querySelector('.djd-notice span')?.textContent === {RECOVER!r}", 3)
    if page.js(PANEL):  # a panel for x, where the user's choice must not cost x its place in Pierwsza
        click(page, row("Druga"))
        settle(page, 1)
    assert page.js("host.members.x") == [P1] and page.js("host.writes") == ADDED
    assert page.js(NOTICE) == RECOVER and not page.js(PANEL)


# Reproduced 2026-12-18 from da3a4ae. Without its title link b's row kept SoundCloud's /you/insights link, which bound
# Zmień to the row, so after the row turned into x's Zmień opened x's panel and the tester's Druga added x there.
@pytest.mark.parametrize("case", ["insights-only", "artist", "likes", "off-site", "feed", "toolbar-elsewhere"])
def test_a_row_without_its_own_track_link_offers_no_change(stream_more, case):
    """Only a link to one track on soundcloud.com in the row binds it. Other links prove nothing, nor does a feed
    holding other tracks' links, so the notice has no Zmień and the row's own control works as before."""
    page = stream_more
    title = {"insights-only": "document.createElement('span')", "feed": "document.createElement('span')",
             "artist": "Object.assign(document.createElement('a'), {href: '/fixture'})",
             "likes": "Object.assign(document.createElement('a'), {href: '/fixture/likes'})",
             "off-site": "Object.assign(document.createElement('a'), {href: 'https://example.com/fixture/' + a.textContent})"}
    page.js("const a = document.querySelector('[data-more=\"b\"]').closest('li').querySelector('a');" + (
        f" a.replaceWith(Object.assign({title[case]}, {{textContent: a.textContent}}));" if case in title
        # a track's toolbar on a page that is no track, where the row's link is no proof either
        else " a.nextElementSibling.classList.add('listenEngagement__actions');")
        + REAL + f"; host.members.x = ['{P1}']; true")
    choose_first_in_more(page)
    if case == "feed":  # b's More is the list's last, and a's track link the only one in it
        page.js("document.querySelector('[data-more=\"c\"]').closest('li').remove();"
                " document.querySelector('[data-more=\"a\"]').remove(); true")
    more(page, "b")
    page.wait(f"{NOTICE} === 'Dodano do „Pierwsza”'")
    page.js("const row = document.querySelector('[data-more=\"b\"]').closest('li');"
            " row.firstElementChild.textContent = 'x'; row.querySelector('.sc-button-more').dataset.more = 'x'; true")
    if page.js("!!document.querySelector('.djd-notice button')"):  # e1e9ab4 offered Zmień and opened x's panel
        press_change(page)
        page.wait(PANEL, 3)
        if page.js(PANEL):
            click(page, row("Druga"))
            settle(page, 1)
    assert page.js("host.members.x") == [P1] and page.js("host.writes") == ADDED
    assert page.js("document.querySelector('.djd-notice button')") is None and not page.js(PANEL)
    page.wait("!document.querySelector('.modal')")
    more(page, "x")  # the user's own control in the row, for the track it now shows
    page.wait(f"{NOTICE} === 'Już jest w „Pierwsza”'", 3)
    assert page.js("host.current") == "x" and settle(page, .3) == ADDED and page.js("host.members.x") == [P1]
    assert page.js("document.querySelector('.djd-notice button')") is None


def test_quick_add_leaves_a_panel_already_in_the_page_alone(stream):
    """A's panel is still fading out when the user clicks b. Its rows say nothing about b."""
    page, _ = stream
    page.js("host.fade = true; host.slow.b = 300; true")
    click(page, '[data-track="a"]')
    click(page, row("Pierwsza"))
    assert settle(page) == [["a", P1, "add"]]
    click(page, row("Pierwsza"))  # the user takes a out of Pierwsza again
    assert settle(page) == [["a", P1, "add"], ["a", P1, "remove"]]
    click(page, ".modal:not(.closing) .modal__closeButton")
    click(page, '[data-track="b"]')  # at once, while a's panel fades
    assert settle(page, 1.5) == [["a", P1, "add"], ["a", P1, "remove"]]
    assert page.js("host.members.a") == [] and page.js(NOTICE) is None
    assert page.js(PANEL) and page.js("host.current") == "b"  # b's ordinary panel, for the user


def test_a_click_while_zmien_s_panel_is_pending_starts_no_quick_add(stream):
    """b was already in Pierwsza. Its panel takes 500 ms, and the user clicks c meanwhile (c's panel takes 1.6 s)."""
    page, _ = stream
    page.js(f"host.members.b = ['{P1}']; true")
    choose_first(page)
    click(page, '[data-track="b"]')
    page.wait("document.querySelector('.djd-notice span')?.textContent === 'Już jest w „Pierwsza”'")
    page.js("host.queue = true; host.slow.b = 500; host.slow.c = 1600; true")
    click(page, ".djd-notice button")
    time.sleep(.15)
    click(page, '[data-track="c"]')
    page.wait("host.current === 'c'", 3)
    # Zmień for b, which was in Pierwsza already, could only open the panel, and said so
    assert settle(page, .5) == [["a", P1, "add"]] and page.js(NOTICE) == NO_MOVE and page.js(PANEL)
    click(page, row("Druga"))  # the user's own choice in c's panel, and only that
    assert settle(page, 1) == [["a", P1, "add"], ["c", P2, "add"]]
    assert page.js("[host.members.b, host.members.c]") == [[P1], [P2]]


def test_clicks_while_panels_are_still_opening_start_no_quick_add(stream):
    """The user clicks b, then c during b's hidden wait, then a. Three panels are on their way and none is a's yet."""
    page, _ = stream
    choose_first(page)
    page.js("host.queue = true; host.slow.b = 800; host.slow.c = 1200; host.slow.a = 1600; true")
    for track in "bca":
        click(page, f'[data-track="{track}"]')
    page.wait("host.current === 'c'", 3)
    page.wait("host.current === 'a'", 3)  # the last panel, a's own
    assert settle(page, .5) == [["a", P1, "add"]] and page.js(NOTICE) is None and page.js(PANEL)
    assert page.js("[host.members.a, host.members.b, host.members.c]") == [[P1], None, None]


@pytest.mark.parametrize("context", ["account", "route"])
def test_change_names_no_playlist_once_account_or_page_changed(stream, context):
    """Nothing is clicked, and the notice no longer says where the track is."""
    page, _ = stream
    quick_add_b(page)
    page.js((ACCOUNT_CHANGE if context == "account" else ROUTE_CHANGE) + "; true")
    if context == "account":  # the notice leaves with its account, so another one never sees its playlist
        page.wait(f"{NOTICE} === null", 1)
        assert settle(page, .3) == ADDED and not page.js(PANEL) and page.js("host.members.b") == [P1]
        return
    press_change(page)
    page.wait(f"document.querySelector('.djd-notice span')?.textContent === {RECOVER_PLAIN!r}", 3)
    assert settle(page, .3) == ADDED and not page.js(PANEL) and page.js("host.members.b") == [P1]


LONG = "{source} $& $1 <b>x</b> " + "bardzo długi tytuł playlisty " * 8


@pytest.mark.parametrize("ui", ["de", "en", "es", "fr", "it", "pl", "ru"])
def test_notice_speaks_the_browsers_language_on_a_narrow_screen(stream, ui):
    """Each catalogue's notice and Zmień, with a long title kept as plain text, inside a 340 px window."""
    page, _ = stream
    messages = json.loads((EXTENSION / "_locales" / ui / "messages.json").read_text(encoding="utf-8"))
    page.browser.command("Emulation.setDeviceMetricsOverride", page.session, width=340, height=640,
                         deviceScaleFactor=1, mobile=False)
    page.js(f"host.rows = [[{LONG!r}, '{P1}'], ['Druga', '{P2}']]; true")
    quick_add_b(page)
    title = LONG.strip()[:200]
    assert page.js(NOTICE) == messages["quick_added"]["message"].replace("{title}", title)
    assert page.js("document.querySelector('.djd-notice button').textContent") == messages["quick_change"]["message"]
    assert page.js("document.querySelector('.djd-notice b')") is None
    box = page.js("""(() => { const r = document.querySelector('.djd-notice').getBoundingClientRect(),
        b = document.querySelector('.djd-notice button').getBoundingClientRect();
        return [r.left, r.right, r.top, r.bottom, b.left, b.right, b.bottom, innerWidth, innerHeight]; })()""")
    assert 0 <= box[0] and box[1] <= box[7] and box[3] <= box[8]  # the whole notice on screen
    assert box[0] <= box[4] and box[5] <= box[1] and box[6] <= box[3]  # and its button inside it
    press_change(page)
    page.wait(PANEL, 3)
    assert page.js("host.current") == "b" and settle(page, .3) == ADDED


# Audit W26 (audit/clients/RAPORT.md, P2). Zmień stays where the pointer, a press or the focus found it, even as
# SoundCloud's own notices expire or grow above it, and its time stands still meanwhile.
TOP = "(document.querySelector('.djd-notice')?.getBoundingClientRect().top ?? null)"
BUTTON_CENTRE = """(() => { const r = document.querySelector('.djd-notice button').getBoundingClientRect();
  return [r.left + r.width / 2, r.top + r.height / 2]; })()"""


def key(page, name, code, vk, text=None, modifiers=0, up=True):
    """A real key press through the browser's input pipeline, as the person's keyboard sends it."""
    page.browser.command("Input.dispatchKeyEvent", page.session, type="keyDown", key=name, code=code,
                         windowsVirtualKeyCode=vk, modifiers=modifiers, **({"text": text} if text else {}))
    if up:
        page.browser.command("Input.dispatchKeyEvent", page.session, type="keyUp", key=name, code=code,
                             windowsVirtualKeyCode=vk, modifiers=modifiers)


def tab(page, shift=False):
    key(page, "Tab", "Tab", 9, modifiers=8 if shift else 0)


@pytest.mark.parametrize("width", [1280, 340])
@pytest.mark.parametrize("hold", ["hover", "press", "focus"])
def test_zmien_stays_put_while_pointed_at_pressed_or_focused(stream, width, hold):
    """SoundCloud's own notice above ours expires while the person aims at Zmień. Ours stays where it is, inside the
    window, and joins the column again once let go."""
    page, _ = stream
    page.browser.command("Emulation.setDeviceMetricsOverride", page.session, width=width, height=640,
                         deviceScaleFactor=1, mobile=False)
    page.js("host.toastMs = 1500; true")
    quick_add_b(page)
    page.wait("!!document.getElementById('gritter-notice-wrapper')")
    top = page.js(TOP)
    assert top > 100  # below SoundCloud's notice
    x, y = page.js(BUTTON_CENTRE)
    if hold == "focus":
        page.js("document.querySelector('.djd-notice button').focus(); true")
    else:
        page.mouse("mouseMoved", x, y, 0)
        if hold == "press":
            page.mouse("mousePressed", x, y)
    page.wait("!document.getElementById('gritter-notice-wrapper')", 4)
    time.sleep(.5)
    assert page.js(TOP) == top and page.js(f"document.elementFromPoint({x}, {y})?.closest('.djd-notice button') !== null")
    box = page.js("(() => { const r = document.querySelector('.djd-notice').getBoundingClientRect();"
                  " return r.left >= 0 && r.right <= innerWidth && r.bottom <= innerHeight; })()")
    assert box
    if hold == "press":  # the press ends on Zmień, which makes it a click that opens the panel
        page.mouse("mouseReleased", x, y, 0)
        page.wait(PANEL, 3)
        assert settle(page, .3) == ADDED and page.js("host.current") == "b"
        return
    if hold == "focus":
        page.js("document.querySelector('.djd-notice button').blur(); true")
    else:
        page.mouse("mouseMoved", 5, 600, 0)
    page.wait(f"Math.abs({TOP} - 60) <= 1", 2)  # let go, it moves up into the column again



def test_zmien_stays_put_while_the_native_column_grows(stream):
    """A second native notice arrives under a hovering pointer: ours does not move away from it."""
    page, _ = stream
    page.js("host.toastMs = 3000; true")
    quick_add_b(page)
    page.wait("!!document.getElementById('gritter-notice-wrapper')")
    top = page.js(TOP)
    x, y = page.js(BUTTON_CENTRE)
    page.mouse("mouseMoved", x, y, 0)
    page.js("host.toast('another native notice'); true")
    time.sleep(.5)
    assert page.js(TOP) == top and page.js(f"document.elementFromPoint({x}, {y})?.closest('.djd-notice button') !== null")
    page.mouse("mouseMoved", 5, 600, 0)
    page.wait(f"({TOP}) >= document.getElementById('gritter-notice-wrapper').getBoundingClientRect().bottom - 0.5", 2)


# Each drawn frame from the first one with Zmień, recorded in the page: the notice's top, where the native column puts
# it, whether Zmień is what a pointer at its centre hits, and whether the person holds it there.
FRAMES = """(() => { window.djdFrames = []; const step = () => {
  const n = document.querySelector('.djd-notice'), b = n?.querySelector('button');
  if (b) {
    const r = n.getBoundingClientRect(), c = b.getBoundingClientRect();
    const w = document.getElementById('gritter-notice-wrapper')?.getBoundingClientRect();
    djdFrames.push([r.top, Math.min(Math.max(60, w?.height ? w.bottom : 0), innerHeight - r.height - 8),
      document.elementFromPoint(c.left + c.width / 2, c.top + c.height / 2) === b, n.matches(':hover, :focus-within, :active')]);
  }
  requestAnimationFrame(step); }; requestAnimationFrame(step); return true; })()"""


@pytest.mark.parametrize("width", [1280, 340])
def test_zmien_is_in_its_place_in_every_frame_and_takes_a_real_click(stream, width):
    """The native column gets a notice before ours, grows while the person aims and empties while they hover. Ours is in
    its place from its first frame on and moves only between frames, so the pointer aimed during the change hits Zmień
    and the press opens the panel."""
    page, _ = stream
    page.browser.command("Emulation.setDeviceMetricsOverride", page.session, width=width, height=640,
                         deviceScaleFactor=1, mobile=False)
    page.js("host.toastMs = 1500; true")
    page.js(FRAMES)
    quick_add_b(page)  # SoundCloud's notice for b comes with the add, ahead of ours
    page.mouse("mouseMoved", 5, 600, 0)
    page.js("host.toast('another native notice'); true")
    x, y = page.js(BUTTON_CENTRE)  # aimed in the frame the column grew
    page.mouse("mouseMoved", x, y, 0)
    hit = f"document.elementFromPoint({x}, {y})?.closest('.djd-notice button') !== null"
    assert page.js(hit)
    page.wait("!document.getElementById('gritter-notice-wrapper')", 4)
    assert page.js(hit)  # held under the pointer while the column empties
    frames = page.js("djdFrames")
    assert frames and all(on for _, _, on, _ in frames), frames
    assert all(abs(top - place) < .5 for top, place, _, held in frames if not held), frames
    page.mouse("mousePressed", x, y)
    page.mouse("mouseReleased", x, y, 0)
    page.wait(PANEL, 3)
    assert settle(page, .3) == ADDED and page.js("host.current") == "b"


def test_a_notice_leaves_after_8_s_where_the_page_stops_animations(stream):
    page, _ = stream
    page.js("document.head.insertAdjacentHTML('beforeend', '<style>*{animation:none!important}</style>'); true")
    quick_add_b(page)
    page.mouse("mouseMoved", 5, 600, 0)
    shown = time.monotonic()
    page.wait(f"{NOTICE} === null", 10)
    assert time.monotonic() - shown > 7 and settle(page, .3) == ADDED


def test_a_held_notice_outlives_its_8_s_and_leaves_once_let_go(stream):
    page, _ = stream
    quick_add_b(page)
    x, y = page.js(BUTTON_CENTRE)
    page.mouse("mouseMoved", x, y, 0)
    time.sleep(9)
    assert page.js(NOTICE) == "Dodano do „Pierwsza”"
    page.mouse("mouseMoved", 5, 600, 0)
    page.wait(f"{NOTICE} === null", 9.5)


@pytest.mark.parametrize("width", [1280, 340])
@pytest.mark.parametrize("press", ["mouse", "enter", "escape"])
def test_zmien_answers_mouse_enter_and_escape_after_the_column_moved(stream, width, press):
    page, _ = stream
    page.browser.command("Emulation.setDeviceMetricsOverride", page.session, width=width, height=640,
                         deviceScaleFactor=1, mobile=False)
    page.js("host.toastMs = 1500; true")
    quick_add_b(page)
    page.wait("!!document.getElementById('gritter-notice-wrapper')")
    if press == "mouse":
        x, y = page.js(BUTTON_CENTRE)
        page.mouse("mouseMoved", x, y, 0)
        page.wait("!document.getElementById('gritter-notice-wrapper')", 4)
        time.sleep(.3)
        page.mouse("mousePressed", x, y)
        page.mouse("mouseReleased", x, y, 0)
    else:
        page.js("document.querySelector('.djd-notice button').focus(); true")
        page.wait("!document.getElementById('gritter-notice-wrapper')", 4)
        time.sleep(.3)
        if press == "enter":
            key(page, "Enter", "Enter", 13, text="\r")
        else:
            key(page, "Escape", "Escape", 27)
            assert page.js(NOTICE) is None and settle(page, .5) == ADDED and not page.js(PANEL)
            return
    page.wait(PANEL, 3)
    assert settle(page, .3) == ADDED and page.js("host.current") == "b"
    click(page, row("Druga"))
    assert settle(page, 1) == ADDED + MOVED and page.js(NOTICE) == "Przeniesiono do „Druga”"


# Audit W26 (P3). The notice ends the page's Tab order, behind every link the page has after the track. Real keys only,
# and nothing in these tests calls focus().
STREAM_KEYS = "https://soundcloud.com/fixture-keys"
PAGES[STREAM_KEYS] = PAGES[STREAM].replace("</ul>", "</ul><nav>" + "".join(
    f'<a href="/fixture/more-{i}">more {i}</a> ' for i in range(25)) + "</nav>")
LINKS_AFTER = ("document.body.insertAdjacentHTML('beforeend', '<nav style=\"position:fixed;bottom:0\">" +
               "".join(f'<a href=\"/fixture/more-{i}\">more {i}</a> ' for i in range(25)) + "</nav>'); true")
FOCUS_ON_ZMIEN = "document.activeElement === document.querySelector('.djd-notice button')"


def tab_to(page, expression, limit=40, shift=False):
    """Tab (or Shift+Tab) until `expression` holds and return the number of presses."""
    for presses in range(limit + 1):
        if page.js(expression):
            return presses
        tab(page, shift)
    raise AssertionError(expression)


@pytest.fixture
def keys(chromium):
    browser, _ = chromium
    page = Page(browser, STREAM_KEYS)
    page.wait("!!window.host")
    browser.command("Page.bringToFront", page.session)
    choose_first(page)
    page.js("document.activeElement?.blur(); true")
    tab_to(page, "document.activeElement?.dataset?.track === 'b'", 12)
    key(page, "Enter", "Enter", 13, text="\r")
    page.wait("!!document.querySelector('.djd-notice button')")
    assert page.js("host.writes") == ADDED
    assert page.js("document.activeElement?.dataset?.track") == "b"  # the focus stays where the person put it
    return page


def test_zmien_is_one_tab_press_from_the_opener(keys):
    """Tab from + b reaches Zmień, Tab from Zmień goes on to what follows + b, Shift+Tab steps back over Zmień, and
    Enter on Zmień opens the panel again."""
    page = keys
    assert tab_to(page, FOCUS_ON_ZMIEN) == 1
    tab(page)  # past Zmień the page's own order goes on after + b
    assert page.js("document.activeElement?.getAttribute('href')") == "/fixture/c"
    tab(page, shift=True)
    assert page.js("document.activeElement?.dataset?.track") == "b"
    tab(page)
    assert page.js(FOCUS_ON_ZMIEN)
    tab(page, shift=True)  # Shift+Tab from Zmień goes back to + b
    assert page.js("document.activeElement?.dataset?.track") == "b"
    tab(page)
    key(page, "Enter", "Enter", 13, text="\r")  # the one trusted click since the notice, so the move is armed
    page.wait(PANEL, 3)
    assert settle(page, .3) == ADDED and page.js("host.current") == "b"
    click(page, row("Druga"))
    assert settle(page, 1) == ADDED + MOVED and page.js(NOTICE) == "Przeniesiono do „Druga”"


def test_escape_on_zmien_hands_the_focus_back_to_the_opener(keys):
    page = keys
    tab(page)
    assert page.js(FOCUS_ON_ZMIEN)
    key(page, "Escape", "Escape", 27)
    assert page.js(NOTICE) is None and page.js("document.activeElement?.dataset?.track") == "b"
    tab(page)  # the notice has gone, and so has its place in the order
    assert page.js("document.activeElement?.getAttribute('href')") == "/fixture/c"
    assert settle(page, .3) == ADDED and not page.js(PANEL)


def test_tab_elsewhere_and_other_keys_keep_the_page_s_order(keys):
    """Shift+Tab, Ctrl+Tab and a Tab from any other control are the page's own, and the notice moves no focus."""
    page = keys
    tab(page, shift=True)
    assert page.js("document.activeElement?.getAttribute('href')") == "/fixture/b"
    tab(page)
    assert page.js("document.activeElement?.dataset?.track") == "b"
    key(page, "Tab", "Tab", 9, modifiers=2)  # Ctrl+Tab is the browser's
    assert not page.js(FOCUS_ON_ZMIEN)
    assert settle(page, .3) == ADDED and not page.js(PANEL)


def test_zmien_is_one_tab_press_from_the_new_layouts_plus(chromium):
    browser, _ = chromium
    page = Page(browser, NEW)
    frame = "document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument"
    page.wait(f"!!window.host && !!{frame}?.querySelector('button')")
    browser.command("Page.bringToFront", page.session)
    page.js("host.members.x = []; host.open('x'); true")
    click(page, row("Pierwsza"))
    settle(page)
    click(page, ".modal__closeButton")
    page.wait("!document.querySelector('.modal')")
    time.sleep(.3)  # the script attaches to the frame on its next tick
    page.js(LINKS_AFTER)  # the track page goes on after its frame
    tab_to(page, f"{frame}.activeElement === {frame}.querySelector('button')", 12, shift=True)
    key(page, "Enter", "Enter", 13, text="\r")
    page.wait("!!document.querySelector('.djd-notice button')")
    assert settle(page, .3) == [["x", P1, "add"], ["d", P1, "add"]]
    assert page.js(f"{frame}.activeElement === {frame}.querySelector('button')")
    assert tab_to(page, FOCUS_ON_ZMIEN) == 1
    tab(page)  # past Zmień the order goes on after the frame
    assert page.js("document.activeElement?.getAttribute('href')") == "/fixture/more-0"
    tab(page, shift=True)
    tab(page)
    assert page.js(FOCUS_ON_ZMIEN)
    tab(page, shift=True)
    assert page.js(f"{frame}.activeElement === {frame}.querySelector('button')")
    tab(page)
    key(page, "Enter", "Enter", 13, text="\r")
    page.wait(PANEL, 3)
    assert settle(page, .3) == [["x", P1, "add"], ["d", P1, "add"]] and page.js("host.current") == "d"


def test_zmien_after_a_more_menu_quick_add_by_keyboard(chromium):
    """The dropdown item that made the add leaves with its dropdown. Zmień is then where the page's order puts it."""
    browser, _ = chromium
    page = Page(browser, STREAM_MORE)
    page.wait("!!window.host")
    browser.command("Page.bringToFront", page.session)
    choose_first_in_more(page)
    page.js("document.activeElement?.blur(); true")
    tab_to(page, "document.activeElement?.dataset?.more === 'b'", 20)
    key(page, "Enter", "Enter", 13, text="\r")
    page.wait("!!document.querySelector('.dropdownMenu .moreActions__button')")
    tab_to(page, "!!document.activeElement?.closest('.dropdownMenu')", 20)
    key(page, "Enter", "Enter", 13, text="\r")
    page.wait("!!document.querySelector('.djd-notice button')")
    assert settle(page, .3) == ADDED
    presses = tab_to(page, FOCUS_ON_ZMIEN)
    assert presses == 1
    key(page, "Enter", "Enter", 13, text="\r")
    page.wait(PANEL, 3)
    assert settle(page, .3) == ADDED and page.js("host.current") == "b"



# Audit W26, account review. The account that made a move is the only one that hears how it ended, and only a choice
# confirmed in its own panel makes the next quick target.
SIGN_OUT = "document.querySelector('.header__userNavUsernameButton').remove()"


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("leave", ["account", "sign-out"])
def test_an_account_change_after_the_source_removal_hears_nothing(stream, leave, closed):
    """The source row is undone and the account changes (or signs out) before the script reads the outcome."""
    page, _ = stream
    change(page)
    page.wait(PANEL, 3)
    assert settle(page, .25) == ADDED
    swap = ACCOUNT_CHANGE if leave == "account" else SIGN_OUT
    page.js(f"host.after = (t) => {{ if (t === 'b' && !host.state(t, '{P1}')) {{ {swap}; {'host.close()' if closed else ''} }} }};"
            " true")
    click(page, row("Druga"))
    page.wait("!document.querySelector('.header__userNavUsernameButton') ||"
              " document.querySelector('.header__userNavUsernameButton').pathname === '/someone-else'")
    assert settle(page, .6) == ADDED + MOVED and page.js("host.members.b") == [P2]  # one removal, no other write
    assert page.js(NOTICE) is None


def test_an_unconfirmed_manual_choice_is_never_confirmed_by_another_panel(stream):
    """a's add to Pierwsza never shows in its panel. b's panel, already in Pierwsza, confirms nothing for a, so c's
    opener later shows SoundCloud's own panel and writes nothing."""
    page, _ = stream
    page.js(f"host.toggle = false; host.members.b = ['{P1}']; true")
    click(page, '[data-track="a"]')
    click(page, row("Pierwsza"))
    assert settle(page, .3) == [["a", P1, "add"]] and not page.js(f"host.state('a', '{P1}')")
    click(page, ".modal__closeButton")
    page.js("host.toggle = true; true")
    click(page, '[data-track="b"]')
    assert settle(page, .35) == [["a", P1, "add"]] and page.js(PANEL)
    click(page, ".modal__closeButton")
    click(page, '[data-track="c"]')
    assert settle(page, 4.4) == [["a", P1, "add"]] and page.js(PANEL) and page.js(NOTICE) is None


# Audit W26 (P1). Reloading, updating or removing the extension leaves this script running in the open tab without
# chrome.runtime. It then starts no add, clicks no removal or reopening, shows any panel it hid and drops its notice.
def lose_extension(page):
    """The extension leaves under the open tab, as a reload, an update or a removal leaves its old content script."""
    try:
        page.browser.command("Extensions.uninstall", id=page.browser.extension_id)
    except AssertionError as error:
        pytest.skip(f"this Chromium cannot remove an unpacked extension over CDP: {error}")
    time.sleep(.3)


GONE = "!document.querySelector('.djd-notice') && ![...document.querySelectorAll('style')].some((s) => s.textContent.includes('djd-hide'))"


@pytest.mark.parametrize("case", ["opener", "hidden-wait", "row-clicked", "armed-move", "armed-choice", "zmien"])
def test_a_script_whose_extension_went_away_acts_no_more(stream, case):
    page, _ = stream
    if case == "opener":  # the next add-to-playlist click is SoundCloud's own
        choose_first(page)
        lose_extension(page)
        click(page, '[data-track="b"]')
        assert settle(page, 1) == [["a", P1, "add"]]
    elif case == "hidden-wait":  # b's panel arrives after the loss: shown, untouched
        choose_first(page)
        page.js("host.slow.b = 1200; true")
        click(page, '[data-track="b"]')
        time.sleep(.2)
        lose_extension(page)
        assert settle(page, 2) == [["a", P1, "add"]]
    elif case == "row-clicked":  # the quick add's one click went out before the loss: nothing more, panel shown
        choose_first(page)
        page.js("host.lag = 1000; true")
        click(page, '[data-track="b"]')
        page.wait("host.writes.length === 2")
        lose_extension(page)
        assert settle(page, 2) == ADDED
    elif case == "armed-move":  # a move was armed: the person's choice adds, and nothing removes the earlier entry
        change(page)
        page.wait(PANEL, 3)
        lose_extension(page)
        click(page, row("Druga"))
        assert settle(page, 1.5) == ADDED + [["b", P2, "add"]] and page.js("host.members.b") == [P1, P2]
    elif case == "armed-choice":  # the loss comes between the person's choice and its confirmation
        change(page)
        page.wait(PANEL, 3)
        page.js("host.lag = 1000; true")
        click(page, row("Druga"))
        lose_extension(page)
        assert settle(page, 2) == ADDED + [["b", P2, "add"]] and page.js("host.members.b") == [P1, P2]
    else:  # the notice leaves with its Zmień, and nothing reopens the panel
        quick_add_b(page)
        lose_extension(page)
        assert settle(page, 1) == ADDED
        assert page.js(GONE) and not page.js(PANEL)
        return
    assert page.js(PANEL) and page.js("host.current") == "b"  # SoundCloud's own panel, visible to the person
    assert page.js(GONE)


# Audit W26 (P2). Every trusted click before Zmień counts, wherever it was, since anything in the page may have handled
# it. Zmień then only opens the panel, and a move dropped later the same way removes nothing. Both say so.
@pytest.mark.parametrize("stray", ["page", "notice-text"])
def test_a_zmien_that_can_only_open_the_panel_says_so(stream, stray):
    page, _ = stream
    quick_add_b(page)
    if stray == "page":
        page.mouse("mousePressed", 700, 300)
        page.mouse("mouseReleased", 700, 300, 0)
    else:  # the notice's own text is no exception
        click(page, ".djd-notice span")
    click(page, ".djd-notice button")
    page.wait(PANEL, 3)
    assert page.js(NOTICE) == NO_MOVE and page.js("document.querySelector('.djd-notice button')") is None
    assert settle(page, .3) == ADDED
    click(page, row("Druga"))
    assert settle(page, 1) == ADDED + [["b", P2, "add"]] and page.js("host.members.b") == [P1, P2]


HEADING = "document.querySelector('.modal').insertAdjacentHTML('afterbegin', '<h2 class=\"heading\">Dodaj</h2>'); true"


@pytest.mark.parametrize("context", ["same", "route"])
def test_a_move_dropped_by_another_click_says_nothing_is_removed(stream, context):
    """Zmień armed the move, then a click in the panel's window outside its list (the panel stays open) drops it. The
    person's choice still adds. After a route change the notice names no playlist."""
    page, _ = stream
    change(page)
    page.wait(PANEL, 3)
    page.js(HEADING)
    if context == "route":
        page.js(ROUTE_CHANGE + "; true")
    click(page, ".modal .heading")
    assert page.js(NOTICE) == (NO_MOVE if context == "same" else NO_MOVE_PLAIN)
    click(page, row("Druga"))
    assert settle(page, 1) == ADDED + [["b", P2, "add"]] and page.js("host.members.b") == [P1, P2]


def test_a_held_notice_leaves_when_the_account_changes(stream):
    page, _ = stream
    quick_add_b(page)
    x, y = page.js(BUTTON_CENTRE)
    page.mouse("mouseMoved", x, y, 0)
    page.js(ACCOUNT_CHANGE + "; true")
    page.wait(f"{NOTICE} === null", 1)
    assert settle(page, .3) == ADDED and not page.js(PANEL)
