"""Which links are allowed to reach the operating system, and which are not."""

import subprocess

import pytest

from dj_digger import browser, http


class RecordingController:
    """Stands in for a real browser, so a test never opens a tab."""

    def __init__(self) -> None:
        self.opened = []

    def open_new_tab(self, url):
        self.opened.append(url)
        return True


WEB_LINKS = [
    "http://example.com/",
    "https://example.com:8443/path?q=1#frag",
    "HTTPS://EXAMPLE.COM/shouting",
]

# Everything a purchase_url, a scraped anchor or a summary file might carry that
# is not a web page. Each one asks the OS for something it should not be asked.
NOT_WEB_LINKS = [
    "javascript:alert(1)",
    "data:text/html;base64,PHNjcmlwdD4=",
    "file:///etc/passwd",
    "file://bandcamp.com/etc/passwd",
    r"\\attacker\share\payload",
    "//evil.com/protocol-relative",
    "ftp://example.com/x",
    "C:/Windows/System32/calc.exe",
    "http:///etc/passwd",
    "",
    "   ",
]


def test_only_web_links_are_openable():
    assert [url for url in WEB_LINKS + NOT_WEB_LINKS if http.is_openable(url)] == WEB_LINKS


# Addresses inside the machine or inside its network. A dig reaches these by
# itself - nobody presses a key for a link hub - so a purchase_url pointed at one
# turns a playlist into a request issued from behind the user's firewall.
INSIDE_THE_NETWORK = [
    "http://127.0.0.1:8080/admin",
    "http://localhost/x",
    "http://api.localhost/x",
    "http://[::1]/x",
    "http://169.254.169.254/latest/meta-data/",  # cloud metadata
    "http://192.168.1.1/",
    "http://10.0.0.5/",
    "http://172.16.0.1/",
    "http://2130706433/",  # 127.0.0.1 written as one integer
]


def test_only_the_open_internet_is_fetched():
    public = ["https://bandcamp.com/a", "https://8.8.8.8/x"]
    # Embedded credentials are never sent along by a request nobody asked for.
    refused = [*INSIDE_THE_NETWORK, "https://user:secret@hypeddit.com/track/x", "file:///etc/passwd"]
    assert [url for url in public + refused if http.is_fetchable(url)] == public
    # Still openable: pressing `o` on one is the user's business, and refusing
    # there would break anyone digging a playlist about their own homelab.
    assert all(http.is_openable(url) for url in INSIDE_THE_NETWORK)


@pytest.mark.parametrize("choice", [browser.SYSTEM_DEFAULT, browser.WINDOWS])
def test_open_url_refuses_without_even_resolving_a_browser(monkeypatch, choice):
    def explode(*_args, **_kwargs):
        raise AssertionError("a refused link must not reach the browser layer")

    monkeypatch.setattr(browser, "resolve_choice", lambda _choice: choice)
    monkeypatch.setattr(browser, "resolve_controller", explode)
    monkeypatch.setattr(browser, "_open_on_windows", explode)
    assert browser.open_url("file:///etc/passwd", choice) is False


def test_open_urls_skips_the_bad_ones_and_still_opens_the_rest(monkeypatch, caplog):
    controller = RecordingController()
    monkeypatch.setattr(browser, "resolve_controller", lambda choice: controller)
    urls = [
        "https://bandcamp.com/a",
        "file:///etc/passwd",
        "https://beatport.com/b",
        r"\\attacker\share",
    ]

    opened = browser.open_urls(urls, pause=0)
    errors = [record.getMessage() for record in caplog.records if record.name == browser.LOGGER.name]

    assert controller.opened == ["https://bandcamp.com/a", "https://beatport.com/b"]
    assert opened == 2
    assert len(errors) == 2
    assert "/etc/passwd" in errors[0]


def test_a_browser_named_in_the_config_file_is_never_executed_unchecked(monkeypatch):
    """webbrowser.get takes a command line, not just a name.

    `webbrowser.get("/bin/sh -c evil %s")` returns something that runs it, so a
    config file - a plain text file anyone can edit or sync - must not be able
    to name the program we launch. Only a value this machine reported gets by.
    """

    monkeypatch.setattr(browser, "available_browsers", lambda: [("", "System default")])

    for hostile in ("/bin/sh -c 'touch /tmp/pwned' %s", "/bin/echo PWNED %s", "netscape"):
        assert browser.resolve_choice(hostile) == browser.SYSTEM_DEFAULT


def test_a_browser_the_machine_reported_is_kept(monkeypatch):
    monkeypatch.setattr(
        browser, "available_browsers", lambda: [("", "System default"), ("firefox", "Firefox")]
    )

    assert browser.resolve_choice("firefox") == "firefox"
    # The old default spelling still means the system default.
    assert browser.resolve_choice("default") == browser.resolve_choice("") == browser.SYSTEM_DEFAULT


def test_the_system_default_is_always_offered_and_comes_first():
    offered = browser.available_browsers()

    assert offered[0] == ("", "System default")
    assert len({value for value, _ in offered}) == len(offered), "no duplicates"


def test_wsl_is_recognised_from_the_environment_or_proc_version(monkeypatch, tmp_path):
    monkeypatch.setenv("WSL_DISTRO_NAME", "Debian")
    assert browser.is_wsl() is True

    monkeypatch.delenv("WSL_DISTRO_NAME")
    version = tmp_path / "version"
    monkeypatch.setattr(browser, "Path", lambda _p: version)
    for text, wsl in (("6.6-microsoft-standard-WSL2", True), ("6.6.0-generic", False)):
        version.write_text(f"Linux version {text}", encoding="utf-8")
        assert browser.is_wsl() is wsl


def test_under_wsl_the_windows_browser_is_offered(monkeypatch):
    monkeypatch.setattr(browser, "is_wsl", lambda: True)
    monkeypatch.setattr(browser.shutil, "which", lambda name: "/usr/bin/wslview" if name == "wslview" else None)

    offered = dict((value, label) for value, label in browser.available_browsers())

    assert browser.WINDOWS in offered
    assert "wslview" in offered[browser.WINDOWS]


def test_handing_a_link_to_windows_never_goes_through_a_shell(monkeypatch):
    """A URL is attacker-controlled text; a shell would make that a command."""

    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        seen["shell"] = kwargs.get("shell")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(browser, "_windows_opener", lambda: ["wslview"])
    monkeypatch.setattr(browser.subprocess, "run", fake_run)

    assert browser._open_on_windows("https://bandcamp.com/a") is True
    assert seen["command"] == ["wslview", "https://bandcamp.com/a"]
    assert seen["shell"] is False


def test_powershell_never_receives_the_url_as_part_of_its_script(monkeypatch):
    """shell=False does not help when the interpreter is PowerShell itself.

    Everything after -Command is parsed as code, so a URL carrying `;` or `$(...)`
    would run. The URL goes through the environment, which is read and not parsed.
    """

    hostile = "https://ok.example/a;$(Start-Process calc.exe)"
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        seen["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(
        browser,
        "_windows_opener",
        lambda: ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"],
    )
    monkeypatch.setattr(browser.subprocess, "run", fake_run)

    assert browser._open_on_windows(hostile) is True
    assert hostile not in seen["command"]
    assert not any(hostile in part for part in seen["command"])
    assert seen["env"][browser.URL_ENV_VAR] == hostile
    # And the link is still a legitimate one to open - the defence belongs here,
    # not in is_openable, which is right to accept it.
    assert http.is_openable(hostile)


def test_browser_refusal_is_not_reported_as_success(monkeypatch):
    controller = RecordingController()
    controller.open_new_tab = lambda url: False
    monkeypatch.setattr(browser, 'resolve_controller', lambda choice: controller)
    assert browser.open_url('https://example.com/') is False
    assert browser.open_urls(['https://example.com/'], pause=0) == 0
