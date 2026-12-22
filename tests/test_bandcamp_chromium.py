"""Offline Bandcamp regressions against Chromium and the shipped DOM bridge."""

import asyncio
import json
from pathlib import Path

import pytest
from cdp import EXTENSION, Tab, launch
from test_cart import track
from test_cart_versions import ReleaseShop

from dj_digger.cart_models import StoreStructureError, UnsafeMatch
from dj_digger.stores import bandcamp
from dj_digger.webext.page import AsyncExtensionPage, PageError

FIXTURES = Path(__file__).parent / "fixtures" / "bandcamp"


class ChromiumPage(Tab):
    """Translate the production page adapter's commands to a blocked-network browser tab."""

    step = 120  # a fresh runner's first Chromium start can spend a minute building caches

    def __init__(self, process, html, url, rewritten_value=None):
        super().__init__(process)
        self.html, self.url, self.rewritten_value = html, url, rewritten_value
        self.dom = (EXTENSION / "dom.js").read_text(encoding="utf-8")
        self.deny = json.loads((EXTENSION / "allowlist.json").read_text(encoding="utf-8"))["clickDenylist"]
        self.command("Network.enable")
        self.command("Network.setBlockedURLs", urls=["*"])
        self.frame = self.command("Page.getFrameTree")["frameTree"]["frame"]["id"]

    async def _run(self, cmd):
        match cmd.cmd:
            case "tab.goto":
                target = cmd.args["url"]
                assert target in (self.url, bandcamp.BANDCAMP_CART_URL)
                self.command("Page.setDocumentContent", frameId=self.frame,
                             html=self.html if target == self.url else "<html></html>")
                self.evaluate(self.dom)
                if target == self.url:
                    self.evaluate(f"""
                        globalThis.added = [];
                        document.addEventListener("change", event => {{
                            const rewrite = {json.dumps(self.rewritten_value)};
                            if (rewrite !== null && event.target.id === "userPrice") {{
                                event.target.value = rewrite;
                            }}
                        }});
                        document.addEventListener("click", event => {{
                            const button = event.target.closest('button[data-bind="click: addToCart"]');
                            if (!button) return;
                            event.preventDefault();
                            const form = button.closest("form");
                            added.push([form.elements.item_id.value, form.querySelector("#userPrice").value]);
                        }});
                    """)
                result = {"url": target, "status": 200}
            case "tab.html":
                result = self.evaluate(f"globalThis.djDom.html({bandcamp.MAX_HTML_BYTES})")
            case "dom.call":
                result = self.evaluate(f"globalThis.djDom.main[{json.dumps(cmd.args['name'])}]()")
            case _:
                assert cmd.cmd.startswith("dom.")
                operation = cmd.cmd.removeprefix("dom.")
                spec = {**cmd.args, "op": operation, "deny": self.deny,
                        "timeoutMs": min(cmd.args.get("timeoutMs", 0), 2000)}
                reply = self.evaluate(f"globalThis.djDom.run({json.dumps(spec)})")
                if not reply["ok"]:
                    raise PageError(reply["code"], reply["message"])
                result = reply.get("result")
        return cmd.post(result) if cmd.post else result


@pytest.fixture(scope="module")
def browser_process(tmp_path_factory):
    """One browser for the file; every test opens a tab of its own."""

    with launch(tmp_path_factory.mktemp("chromium")) as process:
        yield process


@pytest.fixture
def chromium(browser_process, monkeypatch):
    async def no_banner(_page):
        pass

    monkeypatch.setattr(bandcamp, "_dismiss_bandcamp_cookie_banner", no_banner)
    return browser_process


def test_archived_bandcamp_track_adds_its_track_id(chromium):
    html = (FIXTURES / "track_page_buy_open.html").read_text(encoding="utf-8")
    url = (FIXTURES / "product_url.txt").read_text(encoding="utf-8").strip()
    context = ChromiumPage(chromium, html, url)
    page = AsyncExtensionPage(context, 1)

    async def add():
        cancel = asyncio.Event()
        item = await bandcamp._resolve_cart_item_async(page, track("The Truth Is Out There"), "bandcamp", url, cancel)
        assert item.product_id == "2440064101"
        ready = await bandcamp._refresh_item_async(page, item, cancel)
        await bandcamp._add_to_cart_async(page, ready, cancel)

    asyncio.run(add())
    assert context.evaluate("added") == [["2440064101", "1.99"]]


def test_bandcamp_still_rejects_a_second_track_id_at_the_same_url(chromium):
    html = (FIXTURES / "track_page_buy_open.html").read_text(encoding="utf-8")
    url = (FIXTURES / "product_url.txt").read_text(encoding="utf-8").strip()
    other = {
        "@type": "MusicRecording", "url": url, "name": "Another track",
        "additionalProperty": [
            {"name": "item_type", "value": "t"}, {"name": "item_id", "value": "123"},
        ],
    }
    html += f'<script type="application/ld+json">{json.dumps(other)}</script>'
    context = ChromiumPage(chromium, html, url)
    page = AsyncExtensionPage(context, 1)

    with pytest.raises(UnsafeMatch, match="product IDs disagree"):
        asyncio.run(bandcamp._resolve_cart_item_async(
            page, track("The Truth Is Out There"), "bandcamp", url, asyncio.Event()
        ))
    assert context.evaluate("added") == []


@pytest.mark.parametrize("rewritten_value", ["12.49", ""])
def test_bandcamp_change_handler_cannot_replace_the_approved_add_price(chromium, rewritten_value):
    shop = ReleaseShop("bandcamp")
    shop.dialog_open = True
    url = shop.tracks[1]
    context = ChromiumPage(chromium, shop.html(url), url, rewritten_value)
    page = AsyncExtensionPage(context, 1)

    async def add():
        cancel = asyncio.Event()
        item = await bandcamp._resolve_cart_item_async(page, track("Signal"), "bandcamp", url, cancel)
        ready = await bandcamp._refresh_item_async(page, item, cancel)
        with pytest.raises(StoreStructureError, match="approved amount"):
            await bandcamp._add_to_cart_async(page, ready, cancel)

    asyncio.run(add())
    assert context.evaluate("document.querySelector('#userPrice').value") == rewritten_value
    assert context.evaluate("added") == []
