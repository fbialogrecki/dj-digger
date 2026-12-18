"""Chrome Web Store screenshots (1280x800) and small promo tile (440x280) of the dj-digger extension.

The real popup.html/welcome.html with a stubbed chrome.* API fed from the extension's own manifest and
English messages, and made-up sample state only, framed on a branded background and shot with headless
Chromium in a throwaway profile that cannot reach the network (PySide6 draws the sample artwork). A
--dump-dom pass first checks each page rendered without errors and measures the panel. Refresh them
when the panel or the welcome page changes:

    uv run --extra gui python scripts/store_screenshots.py dj_digger/webext/extension docs/store/screenshots
"""
import base64
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QBuffer, QByteArray, QPointF  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QRadialGradient  # noqa: E402

ext, out = Path(sys.argv[1]), Path(sys.argv[2])
work = Path(tempfile.mkdtemp(prefix='store-shots-'))
for name in ('popup.css', 'popup.js', 'welcome.js'):
    shutil.copy(ext / name, work / name)
shutil.copytree(ext / 'icons', work / 'icons')
out.mkdir(parents=True, exist_ok=True)
MANIFEST = json.loads((ext / 'manifest.json').read_text())
MESSAGES = {k: v['message'] for k, v in json.loads((ext / '_locales/en/messages.json').read_text()).items()}

app = QGuiApplication([])
image = QImage(400, 400, QImage.Format_RGB32)
p = QPainter(image)
g = QRadialGradient(QPointF(120, 110), 380)
g.setColorAt(0, QColor('#ffd166'))
g.setColorAt(.45, QColor('#ef476f'))
g.setColorAt(1, QColor('#26547c'))
p.fillRect(image.rect(), g)
p.setPen(QColor(255, 255, 255, 200))
for i in range(0, 400, 22):
    p.drawLine(0, i, 400, 400 - i)
p.end()
encoded = QByteArray()
buffer = QBuffer(encoded)
buffer.open(QBuffer.WriteOnly)
image.save(buffer, 'JPEG', 80)
art = 'data:image/jpeg;base64,' + base64.b64encode(bytes(encoded)).decode()

pairs = {True: ['#b8286a', '#3a5fd6', '#ff2fa8', '#1e9bff'], False: ['#ff2187', '#4d77ff', '#ff0094', '#42b1ff']}
# The desktop's operations.snapshot() with nothing running.
idle = dict(id='', name='', stage='', label='', done=0, total=0, unit='', state='idle', busy=False, cancelled=False,
            cancellable=False)


def track(dark, **extra):
    base = dict(title='Midnight Groove (Extended Mix)', artist='DJ Example', playing=True, position=83.0, duration=312.0,
                seed=926833366, artwork=art, colors=pairs[dark], dark=dark, jobs=idle, needs=0, skipToken='')
    return dict(base, **extra)


def page(name, source, session, replies=None, url='https://example.com/', approved=False):
    """source (popup.html or welcome.html) with a chrome.* stub loaded before its script. The stub keeps
    the page's errors and, a moment after load, its visible text and panel's height on <html> for check()."""
    stub = f"""const djdShot = [], djdOn = {{addListener() {{}}}}, djdManifest = {json.dumps(MANIFEST)};
const djdMessages = {json.dumps(MESSAGES)}, djdReplies = {json.dumps(replies or {})};
const djdSession = {json.dumps(session)};
addEventListener('error', (e) => djdShot.push(e.message));
addEventListener('unhandledrejection', (e) => djdShot.push(String(e.reason)));
for (const s of [djdSession.djdPlayer, djdReplies['browser-playing']]) if (s) s.at = Date.now() / 1000;
globalThis.chrome = {{
  i18n: {{getMessage: (key) => djdMessages[key] ?? ''}},
  runtime: {{getManifest: () => djdManifest, sendMessage: async (m) => djdReplies[m.op]}},
  tabs: {{query: async () => [{{url: {json.dumps(url)}}}], create: async () => {{}}}},
  // The install-time site access is granted; the optional SoundCloud approval is as the shot says.
  permissions: {{contains: async ({{origins}}) => {json.dumps(approved)} ||
                   !origins.some((o) => djdManifest.optional_host_permissions.includes(o)),
                 request: async () => false, onAdded: djdOn, onRemoved: djdOn}},
  storage: {{session: {{get: () => djdDecoded, set: async () => {{}}, onChanged: djdOn}}}},
}};
// The artwork is decoded before the page sees its state, else the shot can come before the picture.
const djdDecoded = Promise.all([djdSession.djdPlayer?.artwork, djdSession.djdPlayer?.defaultArtwork].filter(Boolean)
  .map((src) => Object.assign(new Image(), {{src}}).decode().catch(() => {{}}))).then(() => djdSession);
addEventListener('load', () => setTimeout(() => {{
  const root = document.documentElement, panel = document.getElementById('panel');
  root.dataset.shotErrors = djdShot.join(' | ');
  root.dataset.shotHeight = (panel || document.body).offsetHeight;
  root.dataset.shotText = document.body.innerText;
}}, 1000));
"""
    (work / f'{name}-stub.js').write_text(stub)
    script = source.replace('.html', '.js')
    markup = (ext / source).read_text()
    tag = f'<script src="{script}">'
    assert tag in markup, f'{source} no longer loads {script}'
    (work / f'{name}.html').write_text(markup.replace(tag, f'<script src="{name}-stub.js"></script>{tag}'))
    return f'{name}.html'


def chromium(*args, scale=1):
    browser = shutil.which('chromium-browser') or shutil.which('chromium')
    return subprocess.run([
        browser, '--headless', f'--user-data-dir={work / "profile"}', '--no-first-run', '--no-default-browser-check',
        '--disable-background-networking', '--disable-component-update', '--disable-sync', '--disable-extensions',
        # Nothing leaves this machine: every host, IP literals included, fails to resolve. Dark like the frame.
        '--host-resolver-rules=MAP * ~NOTFOUND', '--force-dark-mode', '--disable-gpu', '--hide-scrollbars',
        f'--force-device-scale-factor={scale}', '--allow-file-access-from-files', '--virtual-time-budget=3000',
        # Root here is an unshare -Urn namespace's (no network at all), where Chromium starts only unsandboxed.
        *(['--no-sandbox'] if os.geteuid() == 0 else []), *args],
        check=True, capture_output=True, text=True, timeout=90)


def check(src, *expect):
    """Render src alone; stop on a script error or text not shown, else return the panel's height."""
    dom = chromium('--dump-dom', (work / src).as_uri()).stdout
    errors = re.search(r'data-shot-errors="([^"]*)"', dom)
    height = re.search(r'data-shot-height="(\d+)"', dom)
    shown = re.search(r'data-shot-text="([^"]*)"', dom)
    if not errors or not height or not shown or errors.group(1):
        sys.exit(f'{src}: did not render cleanly: {html.unescape(errors.group(1)) if errors else "no report"}')
    for text in expect:  # innerText leaves hidden elements out and is in CSS capitals
        if text.casefold() not in html.unescape(shown.group(1)).casefold():
            sys.exit(f'{src}: does not show {text!r}')
    return int(height.group(1))


FRAME = """<!doctype html><meta charset="utf-8"><style>
html,body{{margin:0;width:{w}px;height:{h}px;overflow:hidden;font-family:system-ui,sans-serif;color:#fff}}
body{{background:radial-gradient(circle at 18% 22%,#ff2fa855,transparent 55%),radial-gradient(circle at 85% 80%,#1e9bff55,transparent 55%),#141418;
display:flex;align-items:center;justify-content:center;gap:{gap}px}}
.copy{{max-width:{copyw}px}} h1{{font-size:{h1}px;line-height:1.15;margin:0 0 18px}} p{{font-size:{ps}px;line-height:1.45;margin:0;color:#c9ccd3}}
.brand{{display:flex;align-items:center;gap:12px;font-size:{bs}px;font-weight:700;margin-bottom:24px}}
iframe{{border:0;border-radius:14px;box-shadow:0 24px 60px rgb(0 0 0/.55);transform:scale({scale});transform-origin:center;background:#fff}}
</style><div class="copy"><div class="brand"><img src="icons/icon-128.png" width="{icon}" height="{icon}">dj-digger</div>
<h1>{title}</h1><p>{text}</p></div>{frame}"""


def shoot(name, html, w, h):
    (work / f'{name}-frame.html').write_text(html)
    capture(name, f'{name}-frame.html', w, h)


def capture(name, src, w, h, scale=1):
    """src at a window of w x h CSS pixels, saved at scale times that."""
    path = out / f'{name}.png'
    chromium(f'--window-size={w},{h}', f'--screenshot={path}', (work / src).as_uri(), scale=scale)
    w, h = round(w * scale), round(h * scale)
    # The store takes 24-bit PNGs of the exact size.
    shot_image = QImage(str(path))
    assert (shot_image.width(), shot_image.height()) == (w, h), f'{path}: {shot_image.width()}x{shot_image.height()}'
    shot_image.convertToFormat(QImage.Format_RGB888).save(str(path))
    print(path)


def shot(name, title, text, src, fw, fh, scale):
    scale = min(scale, 740 / fh)  # the scaled frame keeps a margin inside the 800 px height
    frame = f'<iframe src="{src}" width="{fw}" height="{fh}" style="margin:0 {int(fw * (scale - 1) / 2)}px"></iframe>'
    shoot(name, FRAME.format(w=1280, h=800, gap=90, copyw=420, h1=44, ps=20, bs=26, icon=48, scale=scale,
                             title=title.replace('-', '\u2011'), text=text, frame=frame), 1280, 800)


def popup_shot(name, title, text, scale, expect, session, **page_args):
    src = page(name, 'popup.html', session, **page_args)
    shot(name, title, text, src, 320, check(src, *expect), scale)


# Ids and tokens are 32 lowercase hex digits, as the worker's playerState() keeps them.
# 1. The desktop's track playing, from a playlist that can mark it Skipped.
popup_shot('1-player', 'Control the desktop player from your toolbar',
           'Play, pause, skip and seek the track playing in the dj-digger desktop app without leaving the browser.',
           1.25, ['Connected', 'Skip track', 'Midnight Groove'],
           {'djdPlayer': track(True, skipToken='5a' * 16), 'djdStatus': {'connected': True}})
# 2. Over a SoundCloud playlist whose tab plays while the desktop's track is paused: the panel controls the
# tab and offers the import. The tab's artwork is never fetched here, so the desktop's default artwork shows.
web = dict(source='soundcloud', title='Night Bus Home', artist='Sample Collective', playing=True, position=146.0,
           duration=274.0, seekable=True, canPrev=True, canToggle=True, canNext=True, target='sample-target',
           artwork='')
popup_shot('2-import', 'Import a SoundCloud playlist in one click',
           'Open the panel on a SoundCloud playlist or profile and send it to dj-digger for digging. It also controls '
           'the SoundCloud tab you play.',
           1.3, ['Import this playlist into dj-digger', 'Night Bus Home', 'SoundCloud'],
           {'djdPlayer': track(False, playing=False, defaultArtwork=art), 'djdStatus': {'connected': True}},
           replies={'page': {'kind': 'set'}, 'browser-playing': web},
           url='https://soundcloud.com/sample-dj/sets/deep-cuts')
# 3. A download's "Gates need you" question: its job waits on the gates the hidden pass deferred (browser.py
# counts the downloaded ones), and Cancel is its Stop download. Both cards shrink the record to a thumbnail, beside
# which a short title fits.
gates_job = dict(idle, id='5f0c' * 8, name='Downloading', stage='Downloading gates in the background',
                 label='Downloading gates in the background', done=9, total=12, unit='gates', state='running',
                 busy=True, cancellable=True)
popup_shot('3-jobs-gates', 'See jobs and gates waiting for you',
           'Follow import and download progress, cancel a job, and decide what to do with download gates that need you.',
           1.15, ['Gates waiting for you: 3', 'Downloading gates in the background', 'Gates: 9 / 12', 'Cancel'],
           {'djdPlayer': track(True, title='Low Tide Dub', seed=318840121, jobs=gates_job, needs=3,
                               skipToken='6b' * 16), 'djdStatus': {'connected': True}},
           approved=True)
# 4. The status page itself right after installing, the desktop app running and the optional SoundCloud approval
# still off. Its hero is taller than 800 px, so a 1408 x 880 window is shot at 1280 x 800.
welcome = page('welcome-shot', 'welcome.html', {'djdPlayer': track(True), 'djdStatus': {'connected': True}})
check(welcome, 'Connected, dj-digger is running', 'Granted', 'Off (optional)', 'Turn on SoundCloud approval')
capture('4-welcome', welcome, 1408, 880, scale=1280 / 1408)
shoot('promo-small-440x280', FRAME.format(w=440, h=280, gap=0, copyw=380, h1=24, ps=14, bs=22, icon=40, scale=1,
                                          title='Crate digging, wired into your browser',
                                          text='Companion extension for the dj-digger desktop app.', frame=''), 440, 280)
