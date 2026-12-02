"""Exercise the SoundCloud removal classifier and step with real offline Chromium DOM."""

import base64
import json
import os
import select

import pytest
from test_bandcamp_chromium import EXTENSION, ChromiumPage
from test_bandcamp_chromium import chromium as chromium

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
NEW_LAYOUT = f'<iframe id="__WEBI_IFRAME_PRELOADED__" class="webiIframe" src="{FRAME}"></iframe>'.encode()


def load_fixture(page, url, html, frames=None):
    """Fulfill only the fixture navigation (and its listed frames) in CDP; no request is sent to the origin."""
    frames = frames or {}
    policy = "default-src 'none'; style-src 'unsafe-inline'" + ("; frame-src 'self'" if frames else "")
    page.command("Page.enable")
    page.command("Network.setBlockedURLs", urls=[])
    page.command("Fetch.enable", patterns=[{"urlPattern": "*"}])

    def send(method, **params):
        page.command_id += 1
        page.browser.stdin.write(json.dumps({
            "id": page.command_id, "sessionId": page.session, "method": method, "params": params,
        }).encode() + b"\0")

    send("Page.navigate", url=url)
    fulfilled, pending = False, set(frames)
    while True:
        if b"\0" not in page.pending:
            assert select.select([page.browser.stdout], [], [], 10)[0], "Chromium did not load the offline fixture"
            chunk = os.read(page.browser.stdout.fileno(), 65536)
            assert chunk, "Chromium exited during offline fixture navigation"
            page.pending += chunk
            continue
        frame, page.pending = page.pending.split(b"\0", 1)
        event = json.loads(frame)
        assert "error" not in event, event
        if event.get("method") == "Fetch.requestPaused":
            params = event["params"]
            asked, document = params["request"]["url"], params["resourceType"] == "Document"
            body = html if document and not fulfilled and asked == url else (
                frames[asked] if document and asked in pending else None)
            if body is not None:
                send("Fetch.fulfillRequest", requestId=params["requestId"], responseCode=200, responseHeaders=[
                    {"name": "Content-Type", "value": "text/html; charset=utf-8"},
                    {"name": "Content-Security-Policy", "value": policy},
                ], body=base64.b64encode(body).decode())
                if asked == url:
                    fulfilled = True
                else:
                    pending.discard(asked)
            else:
                send("Fetch.failRequest", requestId=params["requestId"], errorReason="BlockedByClient")
        elif fulfilled and not pending and event.get("method") == "Page.loadEventFired":
            break
    page.command("Network.setBlockedURLs", urls=["*"])
    page.command("Fetch.disable")
    assert page.evaluate("location.href") == url


@pytest.fixture(scope="module")
def source():
    return (EXTENSION / "playlist-write.js").read_text()


@pytest.fixture
def prepare(chromium, pytestconfig, source):
    html = (pytestconfig.rootpath / "tests/fixtures/soundcloud_playlist_removal_modal.html").read_bytes()

    def start(url=TRACK, state="selected", layout="classic", lang="pl"):
        page = ChromiumPage(chromium, "", url)
        if layout == "new":
            load_fixture(page, url, html + NEW_LAYOUT, {FRAME: FRAME_HTML})
        else:
            load_fixture(page, url, html)
        page.evaluate(f"""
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
            page.evaluate(ENGLISH)
        isolated = page.command("Page.createIsolatedWorld", frameId=page.frame,
                                worldName="playlist-removal-test")["executionContextId"]

        def evaluate_isolated(expression):
            reply = page.command("Runtime.evaluate", contextId=isolated, returnByValue=True, expression=expression)
            assert "exceptionDetails" not in reply, reply.get("exceptionDetails")
            return reply["result"]["value"]

        def classify(request=REQUEST, surface="row", expected=True):
            before = page.evaluate("document.body.innerHTML")
            function = evaluate_isolated(f"""(() => {{
                {source}
                return typeof classifySoundCloudPlaylistRemoval === 'function'
                    ? classifySoundCloudPlaylistRemoval.toString() : '';
            }})()""")
            assert function, "production classifier is missing"
            result = evaluate_isolated(f"({function})({json.dumps(request)}, {json.dumps(surface)})")
            assert page.evaluate("clicks") == []
            assert page.evaluate("document.body.innerHTML") == before
            assert result is expected

        return page, classify

    return start


@pytest.mark.parametrize("state,eligible", [("selected", True), ("unselected", False)])
def test_observed_row_controls(prepare, state, eligible):
    _, classify = prepare(state=state)
    classify(expected=eligible)


@pytest.mark.parametrize("change,eligible", [
    # Labels are never read (decision 2026-12-02: any interface language); the selected state alone decides.
    pytest.param("label.textContent = 'Dodaj do playlisty'", True, id="label-text-ignored"),
    pytest.param("button.title = label.textContent = 'Dodaj do playlisty'; "
                 "button.setAttribute('aria-label', button.title)", True, id="all-labels-ignored"),
    pytest.param("button.title = 'Remove'; label.textContent = 'Added'; "
                 "button.setAttribute('aria-label', button.title)", True, id="english"),
    pytest.param("label.remove()", False, id="missing-label"),
    pytest.param("label.textContent = ' '", False, id="empty-label"),
    pytest.param("label.style.visibility = 'hidden'", False, id="hidden-label"),
    pytest.param("button.append(label.cloneNode(true))", False, id="duplicate-label"),
    pytest.param("button.setAttribute('aria-pressed', 'false')", False, id="aria-unpressed"),
    pytest.param("button.setAttribute('aria-pressed', 'mixed')", False, id="aria-mixed"),
    pytest.param("button.setAttribute('aria-pressed', '')", False, id="aria-pressed-empty"),
    pytest.param("button.setAttribute('aria-pressed', 'true')", True, id="aria-pressed-compatible"),
])
def test_row_requires_the_selected_state_not_its_labels(prepare, change, eligible):
    page, classify = prepare()
    page.evaluate(f"""(() => {{
        const button = $('button.addToPlaylistButton');
        const label = button.querySelector('.sc-button-label');
        {change};
    }})()""")
    classify(expected=eligible)


@pytest.mark.parametrize("change", [
    "$('.addToPlaylistTabs').remove()",
    "$('.addToPlaylistTabs').style.opacity = '0'",
    "document.body.append($('.addToPlaylistTabs').cloneNode(true))",
    "$('.header__userNavUsernameButton').href = '/someone-else'",
    "$('header').hidden = true",
    "$('header').append($('.header__userNavUsernameButton').cloneNode(true))",
    "$('.addToPlaylistItem__titleLink').href += '?secret=fictional'",
    "$('.addToPlaylistItem__titleLink').href = '/someone-else/sets/test-set'",
    "$('ul').append($('li').cloneNode(true))",
    "$('li').append($('.addToPlaylistItem__titleLink').cloneNode(true))",
    "$('li').append($('.addToPlaylistButton').cloneNode(true))",
    "$('li').append($('.addToPlaylistButton'))",
    "$('.addToPlaylistButton').disabled = true",
    "$('.addToPlaylistButton').setAttribute('aria-disabled', 'true')",
    "$('.addToPlaylistItem__actions').inert = true",
    "$('.addToPlaylistButton').style.visibility = 'hidden'",
    "$('.addToPlaylistButton').style.pointerEvents = 'none'",
    "$('.addToPlaylistButton').setAttribute('aria-pressed', 'false')",  # labels are not read; aria-pressed can contradict
], ids=[
    "no-modal", "hidden-modal", "two-modals", "other-account", "hidden-account", "two-accounts",
    "query-in-title-link", "foreign-title-link", "two-rows", "two-titles", "two-buttons", "outside-actions",
    "disabled", "aria-disabled", "inert", "css-hidden", "non-interactive", "contradictory-selected",
])
def test_row_refuses_dom_changes(prepare, change):
    page, classify = prepare()
    page.evaluate(f"void ({change})")
    classify(expected=False)


def test_row_ignores_other_playlist_and_unrelated_button(prepare):
    page, classify = prepare()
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
    page, classify = prepare()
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
    page, classify = prepare()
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
    page, classify = prepare()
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
    page, classify = prepare(url=DESTINATION)
    page.evaluate("insert('track-more')")  # synthetic matching ancestor and aria-owns on the wrong page
    page.evaluate("$('#track-dropdown').remove(); insert('foreign-playlist-more')")
    page.evaluate("$('.sc-button-more').setAttribute('aria-owns', 'playlist-dropdown')")
    classify({**REQUEST, "track": DESTINATION}, surface="more-opener", expected=False)
    classify({**REQUEST, "track": DESTINATION}, expected=False)


@pytest.fixture
def removal(prepare, source):
    """Drive the production removal step like background.js does, against a synthetic host flow.

    The host transitions (More opens its dropdown, the opener shows the modal, the selected
    row turns into the observed unselected state) are reconstructed, not captured.
    """
    def start(url=TRACK, state="selected", toggles=True, layout="classic", lang="pl"):
        page, _ = prepare(url=url, state=state, layout=layout, lang=lang)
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
        world = page.command("Page.createIsolatedWorld", frameId=page.frame,
                             worldName="playlist-removal-flow")["executionContextId"]

        def isolated(expression):
            reply = page.command("Runtime.evaluate", contextId=world, returnByValue=True, expression=expression)
            assert "exceptionDetails" not in reply, reply.get("exceptionDetails")
            return reply["result"].get("value")

        isolated(source)  # what executeScript({files: ["playlist-write.js"]}) does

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


def test_removal_in_english_classic_layout(removal):
    page, run = removal(lang="en")
    state, phases = run()
    assert state == {"destination": DESTINATION} and phases == ["more", "menu", "row", "confirm"]
    assert page.evaluate("rowClicks") == 1


FRAME_BUTTON = "$('iframe.webiIframe').contentDocument.querySelector('button')"


@pytest.mark.parametrize("case", ["other-frame-path", "two-frames", "hidden-frame", "two-plus-icons", "hidden-plus-only",
                                  "other-icon", "unlabelled-plus", "contradictory-aria-pressed"])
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
        # The opener is fine here; the selected row contradicts itself, so the row is never clicked.
        "contradictory-aria-pressed": "new MutationObserver(() => $('.addToPlaylistTabs .addToPlaylistButton')"
                                      "?.setAttribute('aria-pressed', 'false')).observe(document.body, {childList: true})",
    }[case])
    state, _ = run(steps=4)
    assert state is None and page.evaluate("rowClicks") == 0
    if case == "contradictory-aria-pressed":
        assert page.evaluate("clicks") == ["frame:Add to playlist"]  # only the opener
    else:
        assert page.evaluate("clicks") == []


@pytest.mark.parametrize("case", ["not-a-member", "other-account", "other-playlist", "playlist-page", "two-rows"])
def test_removal_refusals_never_click_the_row(removal, case):
    request = REQUEST
    if case == "not-a-member":
        page, run = removal(state="unselected")
    elif case == "playlist-page":
        page, run = removal(url=DESTINATION)
    else:
        page, run = removal()
        if case == "other-account":
            page.evaluate("$('.header__userNavUsernameButton').href = '/someone-else'")
        elif case == "other-playlist":
            request = {**REQUEST, "destination": f"{ACCOUNT}/sets/other-set"}
    if case == "two-rows":
        # The modal is detached until the opener is clicked; duplicate its row now.
        page.evaluate("""document.addEventListener('click', () => {
            const ul = $('.addToPlaylistTabs ul');
            if (ul && ul.children.length === 1) ul.append(ul.firstElementChild.cloneNode(true));
        })""")
    state, _ = run(request)
    assert state is None or "error" in state
    assert page.evaluate("rowClicks") == 0
    if case in ("other-account", "playlist-page"):
        assert page.evaluate("clicks") == []
