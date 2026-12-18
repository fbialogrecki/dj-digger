"""Offline checks of the browser extension's static security surface (plan section 4)."""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import typing
from pathlib import Path
from urllib.parse import urlparse

import pytest

from dj_digger import links, store_urls
from dj_digger.cart_models import CartPhase, CartProgress
from dj_digger.webext.handoff import handoff_key

EXTENSION = Path(__file__).parents[1] / "dj_digger" / "webext" / "extension"
ALLOWLIST = json.loads((EXTENSION / "allowlist.json").read_text(encoding="utf-8"))
MANIFEST = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
JS_FILES = sorted(EXTENSION.glob("*.js"))
GROUPS = ALLOWLIST["groups"]


def _host_patterns() -> set[str]:
    patterns = set()
    for group in GROUPS.values():
        for host in group["hosts"]:
            patterns.add(f"https://{host}/*")
            if group["www"]:
                patterns.add(f"https://www.{host}/*")
            if group["subdomains"]:
                patterns.add(f"https://*.{host}/*")
    return patterns


def _allowed(url: str) -> bool:
    """The allowlist.json rule as background.js applies it (host part only)."""

    parsed = urlparse(url)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port:
        return False
    for group in GROUPS.values():
        for base in group["hosts"]:
            if (
                host == base
                or (group["www"] and host == "www." + base)
                or (group["subdomains"] and host.endswith("." + base))
            ):
                return True
    return False


def test_hypeddit_hosts_mirror_links_py():
    group = GROUPS["hypeddit"]
    assert set(group["hosts"]) == links.HYPEDDIT_HOSTS
    assert group["www"] is True  # host_of strips one www.
    assert group["subdomains"] is False


def test_droploud_and_gaterush_hosts_mirror_links_py():
    # links.browser_gate_site: host_of(url) is the bare host; the gates refuse framing, so no "frames"
    for name, host in (("droploud", "droploud.com"), ("gaterush", "gaterush.me")):
        group = GROUPS[name]
        assert group["hosts"] == [host] and links.browser_gate_site(f"https://{host}/x") is not None
        assert group["www"] is True and group["subdomains"] is False
        assert "allowedPaths" not in group and not group.get("frames")
    assert GROUPS["droploud"]["forbiddenPaths"] == ["/cart"]  # its shop's cart leads to the checkout
    assert GROUPS["gaterush"]["forbiddenPaths"] == []


def test_only_the_gates_run_in_offscreen_frames():
    assert {name for name, group in GROUPS.items() if group.get("frames")} == {"hypeddit"}


def test_store_hosts_mirror_store_urls_py():
    for store, domain in store_urls.STORE_HOSTS.items():
        assert GROUPS[store]["hosts"] == [domain]
        assert GROUPS[store]["subdomains"] is True
    assert set(GROUPS) == {"hypeddit", "droploud", "gaterush", "soundcloud", *store_urls.STORE_HOSTS}


def test_soundcloud_is_signin_only_and_never_scripted():
    group = GROUPS["soundcloud"]
    assert group["hosts"] == ["soundcloud.com"]
    assert group["allowedPaths"] == ["/signin"]
    assert group["dom"] is False
    assert not group["www"] and not group["subdomains"]  # so secure.soundcloud.com is not allowlisted


@pytest.mark.parametrize(
    "url",
    [
        "https://hypeddit.com/abc",
        "https://www.hypeddit.com/abc",
        "https://hypd.it/x",
        "https://sub.hypeddit.com/",
        "https://www.www.hypeddit.com/",
        "https://bandcamp.com/",
        "https://artist.bandcamp.com/track/x",
        "https://evil-bandcamp.com/",
        "https://bandcamp.com.evil.net/",
        "https://www.beatport.com/track/x/1",
        "https://beatport.com/",
        "https://notbeatport.com/",
        "https://soundcloud.com/signin",
        "https://toneden.io/a/post/b",
        "https://droploud.com/track/678f3aa8-8167-4b63-90a3-111f3a27fd8d",
        "https://www.droploud.com/track/x",
        "https://api.droploud.com/api/soundcloud/connect",
        "https://droploud.com.evil.net/",
        "https://gaterush.me/9w9HQB",
        "https://www.gaterush.me/auth/soundcloud",
        "https://cdn.gaterush.me/x",
        "https://example.com/",
        "https://secure.soundcloud.com/authorize",
        "https://user:pw@bandcamp.com/",
        "https://bandcamp.com:8443/",
        "http://bandcamp.com/",
    ],
)
def test_allowlist_agrees_with_the_python_url_checks(url):
    parsed = urlparse(url)
    plain = parsed.scheme == "https" and not (parsed.username or parsed.password or parsed.port)
    python_says = plain and (
        links.is_hypeddit_url(url)
        or links.browser_gate_site(url) is not None
        or store_urls.is_store_url(url, "bandcamp")
        or store_urls.is_store_url(url, "beatport")
        or links.host_of(url) == "soundcloud.com"
    )
    assert _allowed(url) == python_says


def test_manifest_host_permissions_match_allowlist():
    assert set(MANIFEST["host_permissions"]) == _host_patterns()
    assert len(MANIFEST["host_permissions"]) == len(_host_patterns())


def test_manifest_permissions_and_entry_points():
    assert MANIFEST["manifest_version"] == 3
    # activeTab and contextMenus: the owner's approval of 2026-10-14 (plan F13), nothing more
    assert sorted(MANIFEST["permissions"]) == sorted([
        "nativeMessaging", "tabs", "scripting", "downloads", "cookies",
        "webRequest", "webNavigation", "storage", "alarms", "offscreen",
        "activeTab", "contextMenus",
    ])  # fmt: skip
    assert "externally_connectable" not in MANIFEST
    assert "web_accessible_resources" not in MANIFEST
    popup = (EXTENSION / "popup.html").read_text(encoding="utf-8")
    assert re.findall(r"<script[^>]*>", popup) == ['<script src="popup.js">']  # MV3 CSP: no inline code
    welcome = (EXTENSION / "welcome.html").read_text(encoding="utf-8")
    assert re.findall(r"<script[^>]*>", welcome) == ['<script src="welcome.js">']
    # The pages' words come from _locales; English is the fallback for a missing message.
    assert MANIFEST["default_locale"] == "en"
    assert (EXTENSION / "_locales" / "en" / "messages.json").is_file()
    # soundcloud.js only, on a host the extension already has (its import button, below)
    assert MANIFEST["content_scripts"] == [{"matches": ["https://soundcloud.com/*"], "js": ["soundcloud.js"]}]
    assert set(MANIFEST["content_scripts"][0]["matches"]) <= set(MANIFEST["host_permissions"])
    assert "optional_permissions" not in MANIFEST
    # SoundCloud approval (the owner's approval of 2026-12-03): optional, so an update never disables the
    # extension until accepted; only tab.approveSoundCloud uses it, the allowlist stays without the host
    assert MANIFEST["optional_host_permissions"] == ["https://secure.soundcloud.com/*"]
    assert not set(MANIFEST["optional_host_permissions"]) & _host_patterns()
    assert MANIFEST["version"] == "1.6.0"
    assert MANIFEST["name"] == "dj-digger"
    # The stores' and about:addons' summary, in the browser's language
    assert MANIFEST["description"] == "__MSG_ext_description__"
    assert MANIFEST["minimum_chrome_version"] == "121"
    assert MANIFEST["browser_specific_settings"]["gecko"] == {
        "id": "dj-digger@fbialogrecki.github.io",
        "strict_min_version": "128.0",
    }
    background = MANIFEST["background"]
    assert background["service_worker"] == "background.js"
    assert background["scripts"] == ["dom.js", "playlist-write.js", "background.js"]
    for name in (
        background["service_worker"],
        *background["scripts"],
        MANIFEST["options_ui"]["page"],
        MANIFEST["action"]["default_popup"],
        *MANIFEST["action"]["default_icon"].values(),
    ):
        assert (EXTENSION / name).is_file()


def test_manifest_key_is_a_public_rsa_2048_key():
    der = base64.b64decode(MANIFEST["key"], validate=True)
    assert der.startswith(bytes.fromhex("30820122300d06092a864886f70d01010105000382010f00"))
    assert len(der) == 294


def test_native_host_name_is_pinned():
    assert (
        'const HOST = "com.github.fbialogrecki.djdigger"'
        in (EXTENSION / "background.js").read_text()
    )


def test_a_missing_app_is_offered_from_its_latest_release_only():
    latest = "https://github.com/fbialogrecki/dj-digger/releases/latest"
    # The welcome page also links the product website, its repository and the author's Instagram; nothing else.
    welcome = {latest, "https://djdigger.app/", "https://github.com/fbialogrecki/dj-digger", "https://www.instagram.com/peregrin.bonheur/"}
    for name, expected in (("popup.js", {latest}), ("popup.html", set()), ("popup.css", set()), ("welcome.html", welcome),
                           ("welcome.js", set())):
        source = (EXTENSION / name).read_text(encoding="utf-8")
        assert set(re.findall(r"https://[^\s\"<>)]+", source)) == expected, name
    # ...only as plain links in a new tab, never as a script, style, font, frame or image
    page = (EXTENSION / "welcome.html").read_text(encoding="utf-8")
    assert sorted(re.findall(r'<a [^>]*href="(https://[^"]+)"[^>]*>', page)) == sorted([latest, latest, *welcome - {latest}])
    assert all('target="_blank" rel="noopener noreferrer"' in a for a in re.findall(r'<a [^>]*href="https://[^>]+>', page))
    for name in ("popup.html", "popup.css", "welcome.html"):
        source = (EXTENSION / name).read_text(encoding="utf-8")
        for remote in ("@import", "@font-face", "<iframe", "<link rel=\"preconnect", "http://", "//fonts.", "url(http"):
            assert remote not in source, (name, remote)
        assert all("://" not in src for src in re.findall(r'\ssrc="([^"]*)"', source)), name


def test_locales_are_complete_plain_and_cover_the_pages():
    """Seven languages with English's keys, no links, no Chrome placeholders, and every key the pages use."""
    locales = {p.name: json.loads((p / "messages.json").read_text(encoding="utf-8")) for p in (EXTENSION / "_locales").iterdir()}
    assert sorted(locales) == ["de", "en", "es", "fr", "it", "pl", "ru"]
    english = locales["en"]
    listing = (EXTENSION.parents[2] / "CHROMEWEBSTORE.md").read_text(encoding="utf-8")
    assert f"\n{english['ext_description']['message']}\n" in listing  # the listing's short description
    for lang, messages in locales.items():
        assert messages.keys() == english.keys(), lang
        assert messages["locale"]["message"] == lang
        assert len(messages["ext_description"]["message"]) <= 132, lang  # the stores' limit
        for key, entry in messages.items():
            assert set(entry) == {"message"} and entry["message"].strip(), (lang, key)
            assert "$" not in entry["message"] and "://" not in entry["message"] and "<" not in entry["message"], (lang, key)
            # the same {placeholders} as English, so no value is dropped or invented
            assert re.findall(r"\{\w+\}", entry["message"]) == re.findall(r"\{\w+\}", english[key]["message"]), (lang, key)
    used = set()
    for name in ("popup.html", "welcome.html"):
        used |= set(re.findall(r'data-i18n(?:-\w+)?="(\w+)"', (EXTENSION / name).read_text(encoding="utf-8")))
    for name in ("popup.js", "welcome.js", "soundcloud.js"):
        used |= set(re.findall(r'\bt\("(\w+)"[,)]', (EXTENSION / name).read_text(encoding="utf-8")))
    assert {key for key in english if key.startswith("quick_")} <= used  # soundcloud.js's quick add uses each one
    assert not [(lang, key) for lang, messages in locales.items() for key, entry in messages.items()
                if key.startswith("quick_") and ";" in entry["message"]]  # plain sentences
    # and the keys the panel composes: the background's reply codes and job units
    popup = (EXTENSION / "popup.js").read_text(encoding="utf-8")
    codes = json.loads(re.search(r"const ACTION_CODES = (\[[^\]]+\]);", popup).group(1))
    used |= {"action_" + code.replace("-", "_") for code in codes}
    background = (EXTENSION / "background.js").read_text(encoding="utf-8")
    units = json.loads(re.search(r'unit: (\["tracks"[^\]]+\])\.includes', background).group(1))
    used |= {"unit_" + unit for unit in units if unit != "bytes"}  # bytes are formatted, not named
    assert len(used) > 70 and used - english.keys() == set()


def test_the_desktops_job_names_are_translated_in_the_panel():
    """The app sends its own job and stage names (popup.js jobName): English words, shown in English as
    they are, and machine keys such as unshare_read, which every locale, English included, puts into words.
    Constructed keys the scan cannot see are listed: both carts' stages, one per CartPhase."""
    root = Path(__file__).parents[1] / "dj_digger"
    # Every literal first argument of a job, a stage report or a progress callback, in either quote style.
    call = re.compile(r"""(?:\.job|\.report|\breport_progress|\bself\.progress|\bupdate)\(\s*(['"])([^'"\n]+)\1""")
    names = {m.group(2) for path in root.rglob("*.py") for m in call.finditer(path.read_text(encoding="utf-8"))}
    names |= set(re.findall(r'^STAGE_\w+ = "([^"]+)"', (root / "services" / "collection.py").read_text(encoding="utf-8"), re.M))
    # The scan reaches the sources that use double quotes, machine keys and export's callbacks.
    assert {"unshare", "unshare_read", "unshare_review", "unshare_remove", "unshare_open", "store_search", "checking",
            "writing", "Sign out", "Collecting tracks", "Downloading gates in the background", "Reading the link"} <= names
    cart = {f"cart_{phase}" for phase in typing.get_args(CartPhase)}
    assert cart == {CartProgress(phase, 0, 0).stage for phase in typing.get_args(CartPhase)}
    assert len(cart) == 7 and "cart_login" in cart and "cart_" not in names
    names |= cart
    locales = {p.name: json.loads((p / "messages.json").read_text(encoding="utf-8")) for p in (EXTENSION / "_locales").iterdir()}
    for name in names:
        key = "job_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        for lang, messages in locales.items():
            text = messages.get(key, {}).get("message", "")
            assert text, f"add {key} to the seven _locales: {name}"
            assert not re.fullmatch(r"[a-z0-9_]+", text), (lang, key, "a machine key is never shown")
        if re.fullmatch(r"[a-z0-9_]+", name):
            assert locales["en"][key]["message"] != name, name
        else:
            assert locales["en"][key]["message"] == name, (name, "English keeps the app's words")
    # No phantom: the bare prefix is no stage, and no cart label exists for a phase the app does not have.
    for lang, messages in locales.items():
        assert "job_cart" not in messages, lang
        assert {k for k in messages if k.startswith("job_cart_")} == {f"job_{c}" for c in cart}, lang


def test_the_popup_fetches_only_the_canonical_soundcloud_thumbnail():
    source = (EXTENSION / "popup.js").read_text(encoding="utf-8")
    assert source.count("fetch(") == 1
    assert r"/^https:\/\/i1\.sndcdn\.com\/artworks-[a-zA-Z0-9_-]{1,200}-t200x200\.jpg$/.test(src)" in source
    assert 'credentials: "omit", cache: "no-store", referrerPolicy: "no-referrer", redirect: "error"' in source
    assert "if (size > 48 * 1024)" in source
    assert "innerHTML" not in source and "insertAdjacentHTML" not in source
    assert "innerHTML" not in (EXTENSION / "welcome.js").read_text(encoding="utf-8")


def test_forbidden_paths_cover_checkout_for_both_stores():
    for store in store_urls.STORE_HOSTS:
        assert {"/checkout", "/cart/checkout", "/payment"} <= set(GROUPS[store]["forbiddenPaths"])


def test_click_denylist():
    deny = ALLOWLIST["clickDenylist"]
    pattern = re.compile(deny["pattern"], re.IGNORECASE if "i" in deny["flags"] else 0)
    for name in (
        "Checkout",
        "check out",
        "Pay now",
        "Payment",
        "Purchase",
        "Place order",
        "Buy now",
        "Complete order",
    ):
        assert pattern.search(name), name
    for name in ("Add to cart", "Download", "Next", "Buy Digital Track", "Playlist"):
        assert not pattern.search(name), name
    assert [e["host"] for e in deny["exceptions"]] == ["bandcamp.com"]
    assert re.fullmatch(deny["exceptions"][0]["pattern"], "buy digital track", re.IGNORECASE)


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: p.name)
def test_no_remote_code_and_one_input_channel(path):
    source = path.read_text(encoding="utf-8")
    assert "eval(" not in source
    assert "new Function" not in source
    assert "importScripts(" not in source or path.name == "background.js"
    for forbidden in (
        "onMessageExternal", "onConnectExternal", "externally_connectable",
        'addEventListener("message"', "executeScript({ target, code",
    ):  # fmt: skip
        assert forbidden not in source, forbidden
    # The toolbar panel: popup.js sends {op}, the background's one onMessage hears only popup.html.
    assert ("runtime.onMessage" in source) == (path.name == "background.js")
    assert source.count("runtime.onMessage") <= 1
    assert ("sendMessage(" in source) == (path.name in {"popup.js", "soundcloud.js"})
    if path.name == "background.js":
        assert 'sender.url !== api.runtime.getURL("popup.html")' in source
        assert "sender.id !== api.runtime.id" in source
        # soundcloud.js is heard only from a soundcloud.com top frame, for an import, a playback hint or a pull-only playlist hint
        # that reaches only an already connected app
        assert 'sender.frameId === 0 && parse(sender.url)?.origin === "https://soundcloud.com"' in source
        assert 'const target = m.op === "import" ? importTarget(m.url) : null;' in source
        assert ('if (desktop && set?.kind === "set" && set.url === m.url) send({ event: "playlist.changed", url: set.url });'
                in source)
        assert 'target?.url === importTarget(sender.url)?.url' in source
        assert 'm.tilePage === parse(sender.url).pathname' in source
    if path.name == "soundcloud.js":
        assert source.count("sendMessage(") == 3 and 'sendMessage({ op: "import", url,' in source
        assert 'sendMessage({ op: "playlist-changed", url: destination })' in source
        assert 'sendMessage({ op: "playback-started" })' in source
        assert 'if (!e.isTrusted) return;' in source
    # plan F13: the context menu is the background's, and only the popup reads the active tab (activeTab)
    assert ("contextMenus." in source) == (path.name == "background.js")
    assert source.count("contextMenus.onClicked") <= 1
    assert ("tabs.query(" in source) == (path.name in {"background.js", "popup.js"})
    if path.name == "popup.js":
        assert source.count("tabs.query(") == 1 and "tabs.query({ active: true, currentWindow: true })" in source
    # plan F4b: the offscreen document and the frame content script each open one port to
    # the background, which has the one runtime.onConnect (it admits only those two, see
    # the harness); nothing else listens for or opens a runtime channel.
    assert ("runtime.onConnect" in source) == (path.name == "background.js")
    assert ("runtime.connect(" in source) == (path.name in {"offscreen.js", "frame.js"})
    assert source.count("runtime.onConnect") <= 1


def test_the_frame_script_is_inert_outside_the_offscreen_document():
    source = (EXTENSION / "frame.js").read_text(encoding="utf-8")
    assert "window.top === window" in source
    assert "location.ancestorOrigins?.[0] !== new URL(api.runtime.getURL(\"\")).origin" in source
    assert source.index("ancestorOrigins") < source.index("runtime.connect(")


def test_the_frame_script_is_registered_dynamically_for_the_gate_hosts_only():
    background = (EXTENSION / "background.js").read_text(encoding="utf-8")
    assert [script["js"] for script in MANIFEST["content_scripts"]] == [["soundcloud.js"]]
    assert background.count("scripting.registerContentScripts(") == 1
    start = background.index("async function startOffscreen")
    registering = background[start : background.index("scripting.registerContentScripts(")]
    assert "filter((g) => g.frames)" in registering  # see test_only_the_gates_run_in_offscreen_frames
    assert 'js: ["dom.js", "frame.js"]' in background
    assert 'js: ["frame-main.js"]' in background  # page world: no popups, no sound


def test_the_soundcloud_button_shows_the_app_icon():
    source = (EXTENSION / "soundcloud.js").read_text(encoding="utf-8")
    icon = base64.b64encode((EXTENSION / "icons" / "icon-32.png").read_bytes()).decode()
    assert f'const DJD_ICON = "data:image/png;base64,{icon}";' in source  # re-inline it when the icon changes
    assert "window.top === window" in source  # top frames only, like the manifest's default


def test_the_page_world_frame_script_is_inert_outside_an_extension_frame():
    source = (EXTENSION / "frame-main.js").read_text(encoding="utf-8")
    assert source.index('ancestorOrigins?.[0]?.startsWith("chrome-extension://")') < source.index("window.open =")
    assert (EXTENSION / "offscreen.html").is_file()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: p.name)
def test_javascript_parses(path):
    subprocess.run(["node", "--check", str(path)], check=True, capture_output=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_background_keeps_one_work_window_per_session():
    """The real background.js on a fake browser: sessions never touch each other's window."""

    harness = Path(__file__).parent / "js" / "background_harness.js"
    result = subprocess.run(
        ["node", str(harness), str(EXTENSION)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_popup_offers_open_only_without_the_app_and_its_record_shows_the_app():
    """The real popup.js on a stub DOM: Open hides while the app runs, the record button asks it to show."""

    harness = Path(__file__).parent / "js" / "popup_harness.js"
    result = subprocess.run(["node", str(harness), str(EXTENSION)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_handoff_url_rules_match_fixtures_shared_with_background_harness():
    cases = json.loads((Path(__file__).parent / "fixtures" / "handoff_urls.json").read_text())
    assert all(handoff_key(url) for url in cases["accepted"])
    assert not any(handoff_key(url) for url in cases["refused"])
    assert not handoff_key("https://hypeddit.com/track/" + "x" * 512)
