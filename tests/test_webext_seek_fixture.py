"""Native baseline for the SoundCloud seek scenarios; this is not an extension acceptance test."""

from pathlib import Path

import pytest
from cdp import Tab, launch
from seek_scenarios import exercise, footer_canvas_art

FIXTURE = Path(__file__).parent / 'fixtures' / 'soundcloud_seek'


class OfflinePage(Tab):
    """One in-memory document response, no server or browser profile reuse."""

    step = 10

    def __init__(self, process, url):
        super().__init__(process)
        self.url = url
        self.command('Fetch.enable', patterns=[{'urlPattern': '*'}])
        self.command('Page.navigate', url=url)
        self.evaluate("document.readyState !== 'loading' || new Promise(r => "
                      "addEventListener('DOMContentLoaded', () => r(true), {once:true}))")

    def paused(self, request, url):
        self.requests.append(url)
        if self.requests == [self.url] and request['resourceType'] == 'Document':
            self.fulfill(request, (FIXTURE / 'player.html').read_bytes())
        else:
            self.refuse(request)


@pytest.fixture
def seek_page(tmp_path, request):
    with launch(tmp_path / 'chromium') as process:
        yield OfflinePage(process, 'https://soundcloud.com' + request.param)


@pytest.mark.parametrize('seek_page', ['/fixture/a', '/stations/track/fixture/a'], indirect=True)
def test_native_seek_fixture(seek_page):
    exercise(seek_page)
    assert seek_page.requests == [seek_page.url]


@pytest.mark.parametrize('seek_page', ['/stations/track/fixture/a'], indirect=True)
def test_visual_contract_rejects_an_undecorated_footer(seek_page):
    with pytest.raises(AssertionError, match="footer: expected 'A', saw None"):
        exercise(seek_page, footer_canvas_art)
