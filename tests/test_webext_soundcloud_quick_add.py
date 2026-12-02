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
  if (opener) return host.open(opener.dataset.track);
  if (event.target.closest('.modal__closeButton')) return document.querySelector('.modal').remove();
  const row = event.target.closest('.addToPlaylistButton');
  if (!row) return;
  event.preventDefault();
  const href = row.closest('li').querySelector('a').getAttribute('href'), track = host.current;
  host.writes.push([track, href, host.state(track, href) ? 'remove' : 'add']);
  if (!host.toggle) return;
  setTimeout(() => {{
    const list = host.members[track] ??= [];
    host.state(track, href) ? list.splice(list.indexOf(href), 1) : list.push(href);
    row.closest('.addToPlaylistItem__actions').innerHTML = host.button(track, href);
  }}, 50);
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
    click(page, ".djd-notice button")  # Zmień: the panel again, and this page's add undone
    assert settle(page, 1)[-1] == ["b", P1, "remove"]
    assert page.js(PANEL) and page.js("host.members.b") == []
    click(page, row("Druga"))  # the user's own choice becomes the next quick target
    assert settle(page)[-1] == ["b", P2, "add"]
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
