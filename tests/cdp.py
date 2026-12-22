"""A headless, offline Chromium over its debugging pipe, for the suites that need a real browser."""

import base64
import json
import math
import os
import select
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "dj_digger" / "webext" / "extension"
CHROMIUM = shutil.which("chromium") or shutil.which("chromium-browser")


class Browser:
    """Sends commands and answers what the browser asks meanwhile. A request paused by Fetch goes to ``paused``,
    which refuses it unless a suite serves a synthetic document: nothing leaves this browser."""

    step, limit = 5, 30  # seconds: the longest silence, and the longest command

    def __init__(self, process):
        self.process, self.pending, self.serial, self.session, self.requests = process, b"", 0, None, []

    def send(self, method, session=None, **params):
        self.serial += 1
        message = {"id": self.serial, "method": method, "params": params}
        if session or self.session:
            message["sessionId"] = session or self.session
        self.process.stdin.write(json.dumps(message).encode() + b"\0")
        return self.serial

    def receive(self, step, deadline, what):
        while b"\0" not in self.pending:
            assert select.select([self.process.stdout], [], [], step)[0] and time.monotonic() < deadline, what
            chunk = os.read(self.process.stdout.fileno(), 65536)
            assert chunk, f"Chromium exited during {what}"
            self.pending += chunk
        frame, self.pending = self.pending.split(b"\0", 1)
        return json.loads(frame)

    def command(self, method, session=None, **params):
        wanted = self.send(method, session, **params)
        deadline = time.monotonic() + self.limit
        while True:
            message = self.receive(self.step, deadline, method)
            if message.get("id") == wanted:
                assert "error" not in message, (method, message["error"])
                return message["result"]
            self.event(message)

    def event(self, message):
        if message.get("method") == "Fetch.requestPaused":
            self.paused(message["params"], message["params"]["request"]["url"])

    def paused(self, request, url):
        self.refuse(request)

    def refuse(self, request):
        self.send("Fetch.failRequest", requestId=request["requestId"], errorReason="BlockedByClient")

    def fulfill(self, request, html, policy=None):
        headers = {"Content-Type": "text/html; charset=utf-8"} | ({"Content-Security-Policy": policy} if policy else {})
        self.send("Fetch.fulfillRequest", requestId=request["requestId"], responseCode=200,
                  responseHeaders=[{"name": name, "value": value} for name, value in headers.items()],
                  body=base64.b64encode(html).decode())

    def evaluate(self, session, expression):
        reply = self.command("Runtime.evaluate", session, expression=expression, awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in reply, reply["exceptionDetails"]
        return reply["result"].get("value")

    def wait(self, session, expression, what):
        for _ in range(200):
            if self.evaluate(session, expression):
                return
            time.sleep(.025)
        pytest.fail(what() if callable(what) else what)

    def attach(self, target):
        return self.command("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]

    def load_extension(self):
        try:
            return self.command("Extensions.loadUnpacked", path=str(EXTENSION))["id"]
        except AssertionError as error:
            pytest.skip(f"this Chromium cannot load an unpacked extension over CDP: {error}")

    def attach_worker(self, identifier):
        """The extension worker's session, once background.js has run."""
        for _ in range(100):
            worker = next((t for t in self.command("Target.getTargets")["targetInfos"]
                           if t["type"] == "service_worker" and identifier in t["url"]), None)
            if worker:
                break
            time.sleep(.05)
        assert worker, "extension worker did not start"
        session = self.attach(worker["targetId"])
        self.wait(session, "typeof ready !== 'undefined'", "the extension worker did not initialize")
        self.evaluate(session, "ready.then(() => true)")
        return session


class Tab(Browser):
    """A browser driven through one tab of its own: every command and expression goes there."""

    limit = math.inf

    def __init__(self, process):
        super().__init__(process)
        self.session = self.attach(self.command("Target.createTarget", url="about:blank")["targetId"])

    def evaluate(self, expression):
        return super().evaluate(None, expression)


@contextmanager
def launch(profile, *flags, env=None):
    if not CHROMIUM or os.name != "posix":
        pytest.skip("requires Chromium with a POSIX debugging pipe")
    with subprocess.Popen(
        ["sh", "-c", 'exec "$@" 3<&0 4>&1 </dev/null >/dev/null', "cdp", CHROMIUM,
         "--headless", "--remote-debugging-pipe", "--no-first-run", "--disable-background-networking",
         "--host-resolver-rules=MAP * ~NOTFOUND", "--proxy-server=http://127.0.0.1:9", *flags,
         f"--user-data-dir={profile}", "about:blank"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0, env=env,
    ) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()


@contextmanager
def launch_for_extension(prefix, *flags, **variables):
    """No user native-host manifests or browser state: a private HOME and XDG tree under a new profile."""
    profile = tempfile.mkdtemp(prefix=prefix)  # short: Chromium's singleton socket path is length limited
    env = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "DBUS_SESSION_BUS_ADDRESS")}
    env.update(HOME=profile, XDG_CONFIG_HOME=f"{profile}/config", XDG_CACHE_HOME=f"{profile}/cache",
               XDG_DATA_HOME=f"{profile}/data", **variables)
    try:
        with launch(profile, "--enable-unsafe-extension-debugging", *flags, env=env) as process:
            yield process
    finally:
        shutil.rmtree(profile, ignore_errors=True)
