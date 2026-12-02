"""Native baseline for the SoundCloud seek scenarios; this is not an extension acceptance test."""

import base64
import json
import os
import select
import shutil
import subprocess
from pathlib import Path

import pytest
from seek_scenarios import exercise, footer_canvas_art

FIXTURE = Path(__file__).parent / 'fixtures' / 'soundcloud_seek'
CHROMIUM = shutil.which('chromium') or shutil.which('chromium-browser')


class OfflinePage:
    """CDP pipe, one in-memory document response, no server or browser profile reuse."""

    def __init__(self, browser, url):
        self.browser = browser
        self.url = url
        self.pending = b''
        self.serial = 0
        self.session = None
        self.requests = []
        tab = self.command('Target.createTarget', url='about:blank')['targetId']
        self.session = self.command('Target.attachToTarget', targetId=tab, flatten=True)['sessionId']
        self.command('Fetch.enable', patterns=[{'urlPattern': '*'}])
        self.command('Page.navigate', url=url)
        self.evaluate("document.readyState !== 'loading' || new Promise(r => "
                      "addEventListener('DOMContentLoaded', () => r(true), {once:true}))")

    def send(self, method, params):
        self.serial += 1
        message = {'id': self.serial, 'method': method, 'params': params}
        if self.session:
            message['sessionId'] = self.session
        self.browser.stdin.write(json.dumps(message).encode() + b'\0')
        self.browser.stdin.flush()
        return self.serial

    def command(self, method, **params):
        wanted = self.send(method, params)
        while True:
            while b'\0' not in self.pending:
                assert select.select([self.browser.stdout], [], [], 10)[0], method
                chunk = os.read(self.browser.stdout.fileno(), 65536)
                assert chunk, f'Chromium exited during {method}'
                self.pending += chunk
            frame, self.pending = self.pending.split(b'\0', 1)
            msg = json.loads(frame)
            if msg.get('method') == 'Fetch.requestPaused':
                req = msg['params']
                url = req['request']['url']
                self.requests.append(url)
                if self.requests == [self.url] and req['resourceType'] == 'Document':
                    self.send('Fetch.fulfillRequest', {'requestId': req['requestId'], 'responseCode': 200,
                              'responseHeaders': [{'name': 'Content-Type', 'value': 'text/html; charset=utf-8'}],
                              'body': base64.b64encode((FIXTURE / 'player.html').read_bytes()).decode()})
                else:
                    self.send('Fetch.failRequest', {'requestId': req['requestId'], 'errorReason': 'BlockedByClient'})
            elif msg.get('id') == wanted:
                assert 'error' not in msg, msg
                return msg['result']

    def evaluate(self, expression):
        reply = self.command('Runtime.evaluate', expression=expression, awaitPromise=True, returnByValue=True)
        assert 'exceptionDetails' not in reply, reply.get('exceptionDetails')
        return reply['result'].get('value')


@pytest.fixture
def seek_page(tmp_path, request):
    if os.name != 'posix' or not CHROMIUM:
        pytest.skip('requires Chromium with a POSIX debugging pipe')
    with subprocess.Popen(
        ['sh', '-c', 'exec "$@" 3<&0 4>&1 </dev/null >/dev/null', 'cdp', CHROMIUM,
         '--headless', '--remote-debugging-pipe', '--disable-background-networking', '--no-first-run',
         '--host-resolver-rules=MAP * ~NOTFOUND', '--proxy-server=http://127.0.0.1:9',
         f'--user-data-dir={tmp_path / "chromium"}', 'about:blank'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
    ) as browser:
        try:
            yield OfflinePage(browser, 'https://soundcloud.com' + request.param)
        finally:
            browser.stdin.close()
            try:
                browser.wait(timeout=5)
            except subprocess.TimeoutExpired:
                browser.kill()


@pytest.mark.parametrize('seek_page', ['/fixture/a', '/stations/track/fixture/a'], indirect=True)
def test_native_seek_fixture(seek_page):
    exercise(seek_page)
    assert seek_page.requests == [seek_page.url]


@pytest.mark.parametrize('seek_page', ['/stations/track/fixture/a'], indirect=True)
def test_visual_contract_rejects_an_undecorated_footer(seek_page):
    with pytest.raises(AssertionError, match="footer: expected 'A', saw None"):
        exercise(seek_page, footer_canvas_art)
