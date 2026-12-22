"""Exercise the SoundCloud removal classifier and step with real offline Chromium DOM."""

import json
import math

import pytest
from cdp import EXTENSION, Tab, launch

TRACK = "https://soundcloud.com/test-artist/test-track"
ACCOUNT = "https://soundcloud.com/konto-testowe"
DESTINATION = f"{ACCOUNT}/sets/test-set"
REQUEST = {"track": TRACK, "account": ACCOUNT, "destination": DESTINATION}
# The new track layout seen signed in on 2026-12-02: the page is a same-origin iframe at /n + the track path,
# whose "+" opens the classic modal in the top document. Reconstructed shape, not a capture.
FRAME = "https://soundcloud.com/n/test-artist/test-track?embedded=true"
PLUS_ICON = "M12 3.75V12M12 12V20.25M12 12H3.75M12 12H20.25"  # the "+" path read live on 2026-12-02
FRAME_HTML = (f'<!doctype html><button type="button" aria-label="Dodaj do playlisty"><svg viewBox="0 0 24 24" '
              f'aria-hidden="true" width="24" height="24"><path d="{PLUS_ICON}"/></svg></button>').encode()
# Any other interface language: only labels change (English stands in for all of them).
ENGLISH = """(() => {
    const buttons = ['selected', 'unselected'].map(id => document.getElementById(id).content.querySelector('button'));
    for (const button of [...buttons, ...document.querySelectorAll('.addToPlaylistButton')]) {
        const selected = button.classList.contains('sc-button-selected');
        button.querySelector('.sc-button-label').textContent = selected ? 'Added' : 'Add to playlist';
        button.title = selected ? 'Remove' : '';
        button.setAttribute('aria-label', button.title);
    }
    document.querySelector('iframe.webiIframe')?.contentDocument.querySelector('button').setAttribute('aria-label', 'Add to playlist');
})()"""
FRAME_BUTTON = "$('iframe.webiIframe').contentDocument.querySelector('button')"
NEW_LAYOUT = f'<iframe id="__WEBI_IFRAME_PRELOADED__" class="webiIframe" src="{FRAME}"></iframe>'.encode()


class FixtureTab(Tab):
    """One tab for a whole module: each case loads its own document, and with it a fresh page and isolated world."""

    step = 120  # a fresh runner's first Chromium start can spend a minute building caches

    def __init__(self, process):
        super().__init__(process)
        self.command("Network.enable")
        self.command("Network.setBlockedURLs", urls=["*"])
        self.frame = self.command("Page.getFrameTree")["frameTree"]["frame"]["id"]

    def isolated(self, source):
        """Evaluate `source` in a world of its own, as the extension injects it, and return how to go on there."""
        world = self.command("Page.createIsolatedWorld", frameId=self.frame, worldName="djd-test")["executionContextId"]

        def run(expression):
            reply = self.command("Runtime.evaluate", contextId=world, awaitPromise=True, returnByValue=True,
                                 expression=expression)
            assert "exceptionDetails" not in reply, reply.get("exceptionDetails")
            return reply["result"].get("value")

        run(source)
        return run


@pytest.fixture(scope="module")
def tab(tmp_path_factory):
    with launch(tmp_path_factory.mktemp("chromium")) as process:
        yield FixtureTab(process)


def load_fixture(page, url, html, frames=None):
    """Fulfill only the fixture navigation (and its listed frames) in CDP; no request is sent to the origin."""
    frames = frames or {}
    policy = "default-src 'none'; style-src 'unsafe-inline'" + ("; frame-src 'self'" if frames else "")
    page.command("Page.enable")
    page.command("Network.setBlockedURLs", urls=[])
    page.command("Fetch.enable", patterns=[{"urlPattern": "*"}])

    page.send("Page.navigate", url=url)
    fulfilled, pending = False, set(frames)
    while True:
        event = page.receive(10, math.inf, "offline fixture navigation")
        assert "error" not in event, event
        if event.get("method") == "Fetch.requestPaused":
            params = event["params"]
            asked, document = params["request"]["url"], params["resourceType"] == "Document"
            body = html if document and not fulfilled and asked == url else (
                frames[asked] if document and asked in pending else None)
            if body is not None:
                page.fulfill(params, body, policy)
                if asked == url:
                    fulfilled = True
                else:
                    pending.discard(asked)
            else:
                page.refuse(params)
        elif fulfilled and not pending and event.get("method") == "Page.loadEventFired":
            break
    page.command("Network.setBlockedURLs", urls=["*"])
    page.command("Fetch.disable")
    assert page.evaluate("location.href") == url


@pytest.fixture
def prepare(tab, pytestconfig):
    html = (pytestconfig.rootpath / "tests/fixtures/soundcloud_playlist_removal_modal.html").read_bytes()
    source = (EXTENSION / "playlist-write.js").read_text(encoding="utf-8")

    def start(url=TRACK, state="selected", layout="classic", lang="pl"):
        if layout == "new":
            load_fixture(tab, url, html + NEW_LAYOUT, {FRAME: FRAME_HTML})
        else:
            load_fixture(tab, url, html)
        tab.evaluate(f"""
            globalThis.$ = selector => document.querySelector(selector);
            globalThis.insert = (name, container = document.body) =>
                container.append(document.getElementById(name).content.cloneNode(true));
            insert({json.dumps(state)}, $('.addToPlaylistItem__actions'));
            globalThis.clicks = [];
            document.addEventListener('click', event => {{
                clicks.push(event.target.className);
                event.preventDefault();
            }}, true);
        """)
        if lang == "en":
            tab.evaluate(ENGLISH)
        isolated = tab.isolated(source)  # what executeScript({files: ["playlist-write.js"]}) does

        def classify(request=REQUEST, surface="row", expected=True):
            before = tab.evaluate("document.body.innerHTML")
            result = isolated(f"classifySoundCloudPlaylistRemoval({json.dumps(request)}, {json.dumps(surface)})")
            assert tab.evaluate("clicks") == []
            assert tab.evaluate("document.body.innerHTML") == before
            assert result is expected

        return tab, classify, isolated

    return start


def test_row_reads_the_selected_state_and_no_label(prepare):
    """Labels are never read (decision 2026-12-02: any interface language); the selected state alone decides."""
    page, classify, _ = prepare(lang="en")
    classify()
    page.evaluate("$('.addToPlaylistButton').setAttribute('aria-pressed', 'true')")
    classify()


@pytest.mark.parametrize("change", [
    pytest.param("$('.sc-button-label').textContent = ' '", id="empty-label"),
    pytest.param("$('.sc-button-label').style.visibility = 'hidden'", id="hidden-label"),
    pytest.param("$('.addToPlaylistButton').append($('.sc-button-label').cloneNode(true))", id="duplicate-label"),
    pytest.param("$('.addToPlaylistButton').setAttribute('aria-pressed', 'false')", id="aria-unpressed"),
    pytest.param("$('.addToPlaylistButton').setAttribute('aria-pressed', '')", id="aria-pressed-empty"),
    pytest.param("$('.addToPlaylistTabs').style.opacity = '0'", id="hidden-modal"),
    pytest.param("document.body.append($('.addToPlaylistTabs').cloneNode(true))", id="two-modals"),
    pytest.param("$('.header__userNavUsernameButton').href = '/someone-else'", id="other-account"),
    pytest.param("$('header').hidden = true", id="hidden-account"),
    pytest.param("$('header').append($('.header__userNavUsernameButton').cloneNode(true))", id="two-accounts"),
    pytest.param("$('.addToPlaylistItem__titleLink').href += '?secret=fictional'", id="query-in-title-link"),
    pytest.param("$('ul').append($('li').cloneNode(true))", id="two-rows"),
    pytest.param("$('li').append($('.addToPlaylistItem__titleLink').cloneNode(true)),"
                 " $('li').lastElementChild.href = '/konto-testowe/sets/other'", id="two-titles"),
    pytest.param("$('li').append($('.addToPlaylistButton').cloneNode(true))", id="two-buttons"),
    pytest.param("$('li').append($('.addToPlaylistButton'))", id="outside-actions"),
    pytest.param("$('.addToPlaylistButton').disabled = true", id="disabled"),
    pytest.param("$('.addToPlaylistButton').setAttribute('aria-disabled', 'true')", id="aria-disabled"),
    pytest.param("$('.addToPlaylistItem__actions').inert = true", id="inert"),
    pytest.param("$('.addToPlaylistButton').style.visibility = 'hidden'", id="css-hidden"),
    pytest.param("$('.addToPlaylistButton').style.pointerEvents = 'none'", id="non-interactive"),
])
def test_row_refuses_dom_changes(prepare, change):
    page, classify, _ = prepare()
    page.evaluate(f"void ({change})")
    classify(expected=False)


def test_row_ignores_other_playlist_and_unrelated_button(prepare):
    page, classify, _ = prepare()
    page.evaluate("""(() => {
        const decoy = $('li').cloneNode(true);
        decoy.querySelector('a').href = '/konto-testowe/sets/other';
        $('ul').prepend(decoy);
        document.body.prepend($('.addToPlaylistButton').cloneNode(true));
    })()""")
    classify()
    page.evaluate("$('.addToPlaylistButton.sc-button-selected').remove()")  # unrelated button
    page.evaluate("$('li:nth-child(2) button').classList.remove('sc-button-selected')")
    classify(expected=False)  # there's a selected row, but for the other playlist


def test_row_refuses_mismatched_canonical_identity(prepare):
    page, classify, _ = prepare()
    for request in (
        {**REQUEST, "track": TRACK + "-other"},
        {**REQUEST, "account": ACCOUNT + "-other"},
        {**REQUEST, "destination": DESTINATION + "-other"},
        {**REQUEST, "destination": "https://soundcloud.com/someone-else/sets/test-set"},
        None,
    ):
        classify(request, expected=False)
    page.evaluate("history.replaceState(null, '', '?in=fixture')")
    classify(expected=False)
    classify({**REQUEST, "track": TRACK + "?in=fixture"}, expected=False)


def test_more_opener_uses_only_unique_owned_track_dropdown(prepare):
    page, classify, _ = prepare()
    page.evaluate("$('.addToPlaylistTabs').remove(); insert('foreign-playlist-more')")
    classify(surface="more-opener", expected=False)
    page.evaluate("insert('track-more')")
    classify(surface="more-opener")  # unrelated playlist option does not make the owned menu ambiguous
    page.evaluate("$('#track-dropdown').append($('#playlist-dropdown .moreActions').cloneNode(true))")
    classify(surface="more-opener", expected=False)
    page.evaluate("$('#track-dropdown > .moreActions:last-child').remove()")
    page.evaluate("$('#track-dropdown').id = 'unrelated-id'")
    classify(surface="more-opener", expected=False)  # never look globally for Add to Playlist
    page.evaluate("$('#unrelated-id').id = 'track-dropdown'")
    page.evaluate("$('#track-dropdown button').disabled = true")
    classify(surface="more-opener", expected=False)
    page.evaluate("$('#track-dropdown button').disabled = false")
    page.evaluate("document.body.append($('#track-dropdown').cloneNode(true))")
    classify(surface="more-opener", expected=False)
    page.evaluate("document.querySelectorAll('#track-dropdown')[1].remove()")
    page.evaluate("$('.listenEngagement__actions').append($('.sc-button-more').cloneNode(true))")
    classify(surface="more-opener", expected=False)


def test_more_opener_requires_one_aria_owns_claim_on_exact_id(prepare):
    page, classify, _ = prepare()
    page.evaluate("""(() => {
        $('.addToPlaylistTabs').remove();
        insert('track-more');
        const other = $('.sc-button-more').cloneNode(true);
        document.body.append(other); // Controller outside the track toolbar.
    })()""")
    classify(surface="more-opener", expected=False)
    page.evaluate("document.body.lastElementChild.hidden = true")
    page.evaluate("document.body.lastElementChild.setAttribute('aria-owns', 'other-id\\ttrack-dropdown\\nthird-id')")
    classify(surface="more-opener", expected=False)
    page.evaluate("document.body.lastElementChild.setAttribute('aria-owns', 'track-dropdown-extra other-id')")
    page.evaluate("document.body.lastElementChild.setAttribute('aria-controls', 'track-dropdown')")
    classify(surface="more-opener")  # Substrings and aria-controls do not claim ownership.
    page.evaluate("$('.listenEngagement__actions button').setAttribute('aria-owns', ' \\ttrack-dropdown\\n ')")
    classify(surface="more-opener")  # A single ID token can be surrounded by ASCII whitespace.


def test_playlist_more_is_not_track_opener_even_with_matching_button(prepare):
    page, classify, _ = prepare(url=DESTINATION)
    page.evaluate("insert('track-more')")  # synthetic matching ancestor and aria-owns on the wrong page
    page.evaluate("$('#track-dropdown').remove(); insert('foreign-playlist-more')")
    page.evaluate("$('.sc-button-more').setAttribute('aria-owns', 'playlist-dropdown')")
    classify({**REQUEST, "track": DESTINATION}, surface="more-opener", expected=False)
    classify({**REQUEST, "track": DESTINATION}, expected=False)


@pytest.fixture
def removal(prepare):
    """Drive the production removal step like background.js does, against a synthetic host flow.

    The host transitions (More opens its dropdown, the opener shows the modal, the selected
    row turns into the observed unselected state) are reconstructed, not captured.
    """
    def start(url=TRACK, state="selected", toggles=True, layout="classic", lang="pl"):
        page, _, isolated = prepare(url=url, state=state, layout=layout, lang=lang)
        page.evaluate(f"""(() => {{
            const modal = $('.addToPlaylistTabs');
            modal.remove();
            insert('track-more');
            const more = $('.listenEngagement__actions .sc-button-more');
            const dropdown = $('#track-dropdown');
            more.classList.remove('sc-button-selected');
            dropdown.hidden = true;
            globalThis.rowClicks = 0;
            document.addEventListener('click', event => {{
                const target = event.target.closest('button');
                if (target === more) {{
                    more.classList.add('sc-button-selected');
                    dropdown.hidden = false;
                }} else if (target === dropdown.querySelector('button')) {{
                    document.body.append(modal);
                }} else if (target?.matches('.addToPlaylistButton')) {{
                    rowClicks++;
                    if ({json.dumps(toggles)}) {{
                        const actions = target.parentElement;
                        target.remove();
                        insert('unselected', actions);
                    }}
                }}
            }}, true);
            if ({json.dumps(layout)} !== "new") return;
            // No More menu in the new layout; the frame's "+" opens the same top-document modal.
            $('.listenEngagement__actions').remove();
            const frame = $('iframe.webiIframe').contentDocument;
            frame.addEventListener('click', event => {{
                clicks.push('frame:' + event.target.getAttribute('aria-label'));
                event.preventDefault();
                document.body.append(modal);
            }}, true);
        }})()""")
        def run(request=REQUEST, steps=12):
            phase, phases = "more", []
            for _ in range(steps):
                phases.append(phase)
                state = isolated(f"soundcloudPlaylistRemoveStep({json.dumps(request)}, {json.dumps(phase)})")
                if state and ("error" in state or "destination" in state):
                    return state, phases
                if state:
                    phase = state["next"]
            return None, phases

        return page, run

    return start


def test_removal_clicks_only_the_exact_selected_row_once(removal):
    page, run = removal()
    state, phases = run()
    assert state == {"destination": DESTINATION}
    assert phases == ["more", "menu", "row", "confirm"]
    assert page.evaluate("rowClicks") == 1
    assert page.evaluate("clicks.length") == 3  # More, its Add to Playlist, the row
    assert page.evaluate("$('.addToPlaylistButton').classList.contains('sc-button-selected')") is False


def test_removal_without_server_toggle_never_clicks_again(removal):
    page, run = removal(toggles=False)
    state, phases = run()
    assert state is None and phases[-1] == "confirm" and phases.count("row") == 1
    assert page.evaluate("rowClicks") == 1


@pytest.mark.parametrize("lang,label", [("pl", "Dodaj do playlisty"), ("en", "Add to playlist")])
def test_removal_in_new_layout_opens_the_modal_from_the_frame(removal, lang, label):
    page, run = removal(layout="new", lang=lang)
    state, phases = run()
    assert state == {"destination": DESTINATION}
    assert phases == ["more", "row", "confirm"]
    assert page.evaluate("rowClicks") == 1
    clicks = page.evaluate("clicks")
    assert clicks[0] == f"frame:{label}" and len(clicks) == 2 and "addToPlaylistButton" in clicks[1]


@pytest.mark.parametrize("case", ["other-frame-path", "two-frames", "hidden-frame", "two-plus-icons", "hidden-plus-only",
                                  "other-icon", "unlabelled-plus"])
def test_new_layout_opener_refusals_never_click(removal, case):
    page, run = removal(layout="new", lang="pl" if case in ("other-frame-path", "two-frames", "hidden-frame") else "en")
    page.evaluate({
        "other-frame-path": "$('iframe.webiIframe').contentWindow.history.replaceState(null, '', '/n/test-artist/other')",
        "two-frames": "document.body.append(Object.assign(document.createElement('iframe'), {className: 'webiIframe'}))",
        "hidden-frame": "$('iframe.webiIframe').style.display = 'none'",
        # Without the Polish label only one visible labelled plus-icon button counts.
        "two-plus-icons": f"{FRAME_BUTTON}.after({FRAME_BUTTON}.cloneNode(true))",
        "hidden-plus-only": f"{FRAME_BUTTON}.style.display = 'none'",
        "other-icon": f"{FRAME_BUTTON}.querySelector('path').setAttribute('d', 'M3 12H21')",
        "unlabelled-plus": f"{FRAME_BUTTON}.setAttribute('aria-label', ' ')",
    }[case])
    state, _ = run(steps=4)
    assert state is None and page.evaluate("clicks") == []


@pytest.mark.parametrize("case", ["not-a-member", "other-account", "playlist-page"])
def test_removal_refusals_never_click_the_row(removal, case):
    page, run = removal(url=DESTINATION if case == "playlist-page" else TRACK,
                        state="unselected" if case == "not-a-member" else "selected")
    if case == "other-account":
        page.evaluate("$('.header__userNavUsernameButton').href = '/someone-else'")
    state, _ = run()
    assert page.evaluate("rowClicks") == 0
    if case == "not-a-member":
        assert state is None
    else:
        assert "error" in state and page.evaluate("clicks") == []
