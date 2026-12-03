"""Quick add to the last playlist (t_f3728804): the real soundcloud.js in sandboxed offline Chromium.

The host page reconstructs SoundCloud's add-to-playlist panel from the 2026-12-02 signed-in reads (classic modal in
the top document, Polish row states, the new layout's "+" inside a same-origin iframe). Every row toggle the host
performs is a write and is counted; the panel and its server are fixtures, not SoundCloud.
"""

import time

import pytest
from test_webext_soundcloud_waveform import PAGES, Page
from test_webext_soundcloud_waveform import chromium as chromium

STREAM = "https://soundcloud.com/fixture-quick"
NEW = "https://soundcloud.com/fixture/d"
NEW_FRAME = "https://soundcloud.com/n/fixture/d?embedded=true"
ACCOUNT = "https://soundcloud.com/konto-testowe"
P1, P2 = f"{ACCOUNT}/sets/p1", f"{ACCOUNT}/sets/p2"

HOST = f"""<style>.modal{{position:fixed;left:0;right:0;bottom:0;z-index:10;background:#eee}}</style>
<header><a class="header__userNavUsernameButton" href="/konto-testowe">Konto</a></header>
<script>
const playlists = [['Pierwsza', '{P1}'], ['Druga', '{P2}']];
// Labels per interface language; the script must not depend on them (English stands in for any other one).
const labels = {{pl: ['Dodano', 'Usuń', 'Dodaj do playlisty'], en: ['Added', 'Remove', 'Add to playlist']}};
window.host = {{
  members: {{}}, writes: [], toggle: true, current: null, rows: playlists, lang: 'pl',
  // A track whose panel opens late, whether a newer open cancels it, the server's delay, removals that fail.
  slow: {{}}, queue: false, lag: 50, failRemove: false,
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
    document.querySelector('.modal')?.remove();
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
  const opener = event.target.closest('.sc-button-addtoset');
  if (opener) {{  // a newer opener click wins over a panel still loading
    if (!host.queue) clearTimeout(host.later);
    const track = opener.dataset.track;
    return host.slow[track] ? void (host.later = setTimeout(() => host.open(track), host.slow[track])) : host.open(track);
  }}
  if (event.target.closest('.modal__closeButton')) return document.querySelector('.modal').remove();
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
  }}, host.lag);
}});
</script>"""

PAGES[STREAM] = f"""<!doctype html><html><body style="margin:0;font:14px sans-serif">{HOST}
<ul style="list-style:none;padding:60px 20px">
{"".join(f'<li style="height:40px"><button class="sc-button sc-button-addtoset" data-track="{t}">+ {t}</button></li>'
         for t in "abc")}
</ul></body></html>"""
PAGES[NEW] = f"""<!doctype html><html><body style="margin:0">{HOST}
<iframe id="__WEBI_IFRAME_PRELOADED__" class="webiIframe" src="{NEW_FRAME}"
        style="position:fixed;top:46px;left:0;width:100%;height:400px;border:0"></iframe></body></html>"""
PAGES[NEW_FRAME] = """<!doctype html><html><body style="margin:0;padding:40px">
<button type="button" aria-label="Dodaj do playlisty" style="width:40px;height:40px"><svg viewBox="0 0 24 24"
  aria-hidden="true" width="24" height="24"><path d="M12 3.75V12M12 12V20.25M12 12H3.75M12 12H20.25"/></svg></button>
<script>document.querySelector('button').addEventListener('click', () => parent.host.open('d'));</script>
</body></html>"""

ACCOUNT_CHANGE = "document.querySelector('.header__userNavUsernameButton').href = '/someone-else'"
ROUTE_CHANGE = "history.pushState(null, '', '/fixture-quick/elsewhere')"
ADDED = [["a", P1, "add"], ["b", P1, "add"]]
PARTIAL = "Dodano do „Druga”; nie potwierdzono usunięcia z „Pierwsza”"
PANEL = """(() => { const m = document.querySelector('.modal');
  return !!m && getComputedStyle(m).opacity !== '0' && getComputedStyle(m).pointerEvents !== 'none'; })()"""
NOTICE = "document.querySelector('.djd-notice span')?.textContent ?? null"


def click(page, selector, frame=False):
    """A trusted mouse click on the element's centre (in the new layout's iframe when `frame`)."""
    root = "document.getElementById('__WEBI_IFRAME_PRELOADED__').contentDocument" if frame else "document"
    offset = "document.getElementById('__WEBI_IFRAME_PRELOADED__').getBoundingClientRect()" if frame else "{left: 0, top: 0}"
    x, y = page.js(f"""(() => {{ const r = {root}.querySelector({selector!r}).getBoundingClientRect(), o = {offset};
        return [o.left + r.left + r.width / 2, o.top + r.top + r.height / 2]; }})()""")
    page.mouse("mousePressed", x, y)
    page.mouse("mouseReleased", x, y, 0)


def row(name):
    return f".modal li:nth-child({1 if name == 'Pierwsza' else 2}) .addToPlaylistButton"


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
    page, extension = stream
    if not extension:
        pytest.skip("needs the extension")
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
    page, extension = stream
    if not extension:
        pytest.skip("needs the extension")
    choose_first(page)
    page.js("document.querySelector('[data-track=\"b\"]').click(); true")  # the page itself
    assert settle(page, 1) == [["a", P1, "add"]] and page.js(PANEL)


def test_quick_add_in_another_language(stream):
    page, extension = stream
    if not extension:
        pytest.skip("needs the extension")
    page.js("host.lang = 'en'; true")
    choose_first(page)
    click(page, '[data-track="b"]')
    assert settle(page, 1) == [["a", P1, "add"], ["b", P1, "add"]]
    assert page.js(NOTICE) == "Dodano do „Pierwsza”"


@pytest.mark.parametrize("lang", ["pl", "en"])
def test_new_layout_plus_in_the_frame_quick_adds(chromium, lang):
    browser, extension = chromium
    if not extension:
        pytest.skip("needs the extension")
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


def change(page):
    """Track b quick-added to Pierwsza by this page, then the notice's Zmień."""
    choose_first(page)
    click(page, '[data-track="b"]')
    assert settle(page, 1) == ADDED
    click(page, ".djd-notice button")


def test_change_never_writes_for_another_tracks_panel(stream):
    page, extension = stream
    if not extension:
        pytest.skip("needs the extension")
    page.js(f"host.members.c = ['{P1}']; host.slow.b = 600; true")  # b's panel loads late; c is already in Pierwsza
    change(page)
    click(page, '[data-track="c"]')  # meanwhile the user opens c's panel instead
    assert settle(page, 4.6) == ADDED  # past every wait: no write for c (nor b)
    assert page.js("host.current") == "c" and page.js(PANEL) and page.js(NOTICE) is None
    click(page, row("Druga"))  # the user's own choice in c's panel is c's add, and only that
    assert settle(page, 1) == ADDED + [["c", P2, "add"]]
    assert page.js("[host.members.b, host.members.c]") == [[P1], [P1, P2]]


def test_a_click_during_the_hidden_wait_shows_the_normal_panel(stream):
    page, extension = stream
    if not extension:
        pytest.skip("needs the extension")
    choose_first(page)
    page.js("host.slow.b = 1000; true")
    click(page, '[data-track="b"]')  # quick add waits for b's panel, hidden
    click(page, '[data-track="c"]')  # meanwhile the user opens c's panel: no script write for either
    assert settle(page, 4.6) == [["a", P1, "add"]]
    assert page.js("host.current") == "c" and page.js(PANEL) and page.js(NOTICE) is None


def test_change_ignores_a_panel_requested_before_it(stream):
    page, extension = stream
    if not extension:
        pytest.skip("needs the extension")
    choose_first(page)
    click(page, '[data-track="b"]')
    assert settle(page, 1) == ADDED
    page.js(f"host.members.c = ['{P1}']; host.queue = true; host.slow.c = 400; host.slow.b = 3000; true")
    click(page, '[data-track="c"]')  # c's panel is still loading when the user clicks b's Zmień
    click(page, ".djd-notice button")
    page.wait("host.current === 'c'")
    click(page, row("Druga"))  # the user's own add for c, in c's panel; b's panel comes later
    assert settle(page, 4.6) == ADDED + [["c", P2, "add"]]
    assert page.js("[host.members.b, host.members.c]") == [[P1], [P1, P2]] and page.js(NOTICE) is None


@pytest.mark.parametrize("case", ["slow-panel", "close", "own-toggle", "unconfirmed", "remove-fails", "account", "route",
                                  "replaced", "account-while-loading", "route-while-loading", "replaced-while-loading"])
def test_change_moves_only_after_the_same_panels_confirmed_choice(stream, case):
    page, extension = stream
    if not extension:
        pytest.skip("needs the extension")
    page.js({"remove-fails": "host.failRemove = true", "slow-panel": "host.slow.b = 600"}
            .get(case, "host.slow.b = 600" if case.endswith("-while-loading") else "0") + "; true")
    change(page)
    if case in ("account", "route", "replaced"):  # room for the change between the row click and its confirmation
        page.js("host.lag = 1000; true")
    if case in ("account-while-loading", "route-while-loading"):  # while b's panel is still loading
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
        click(page, ".modal__closeButton")
        assert settle(page, 4.6) == ADDED and page.js("host.members.b") == [P1] and page.js(NOTICE) is None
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
    assert page.js(NOTICE) == (PARTIAL if case.startswith("route") else None)
