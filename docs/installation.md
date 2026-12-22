# Install dj-digger on Windows, Mac or Linux

Windows and Mac installers include the components needed to run the app.
On Linux, one terminal command installs the desktop and checks for system dependencies on supported distributions.

**Choose your computer** [Windows](#windows) · [Mac](#mac) · [Linux](#linux)

### Updating an installed desktop app

Open **Help → Check for updates** to check now. Daily checks are enabled by default and can be switched off in **Settings → Preferences**. The installed version is shown in the bottom-right corner. When a newer stable release is available, a **Desktop update available** download icon appears beside it. Choose **Update** to install or **Later** to keep working. You can reopen the update prompt from that icon. Finish running operations and pause playback first.

On Windows, run the app as your regular user from its registered installation
folder. Otherwise the app gives manual instructions. The desktop checks the
installer size and SHA-256 against the release, closes and hands over to Setup.
Setup reopens dj-digger once after a successful interactive update started
from the app. Manual and silent upgrades leave it closed. After cancellation
or failure, open dj-digger from Start. The app checks the requested version at
next launch. The installer writes `setup.log` in the update download folder.

On Mac the app opens the verified disk image, where you can drag the app to Applications. On Linux, a matching uv installation updates to the displayed version and reopens once the package is available on PyPI. If you installed with pipx or from a development checkout, the app displays instructions for that installation.

> **Before you start**
>
> dj-digger is a free, open-source hobby project. Its desktop downloads are
> currently **preview versions** and may contain bugs.
> They do not currently have a verified publisher signature, and the Mac app has
> not been submitted to Apple's notarization service for automated checks.
> Your computer may therefore warn that the app is unrecognized, cannot be
> verified, or might be unsafe, and may block it from opening.
>
> A verified publisher signature is a digital proof of who published an app.
> Obtaining and maintaining signing credentials involves costs and administration
> that this hobby project has not taken on for these previews. Being open source
> means the code is available to inspect. It does **not** guarantee that a download
> is safe. Only continue if you trust the project and the source of your download.

## Find the right download

1. Open the [official dj-digger downloads](https://djdigger.app/download/).
   For older builds, see [GitHub Releases](https://github.com/fbialogrecki/dj-digger/releases).
2. Choose the installer for your computer. On GitHub, find a release with
   **desktop preview** downloads and expand **Assets**.

| Your computer | What to download |
| --- | --- |
| Windows 10 (version 1809 or newer) or Windows 11, 64-bit Intel or AMD | File ending in `windows-x64-test.exe` |
| Mac with an Apple M-series chip, macOS 15 or newer | File ending in `macos-arm64-test.dmg` |
| Mac with an Intel processor, macOS 15 or newer | File ending in `macos-x86_64-test.dmg` |

The version number at the beginning of the filename can change. The word `test`
is expected for these previews. You do not need **Source code**, `.whl`,
`.sha256`, or `.json` files to install the desktop app.

Use downloads from **github.com/fbialogrecki/dj-digger**. Avoid copies on
third-party download sites or files forwarded by someone else.

## Windows

### 1. Check your computer

You need **Windows 10 (version 1809 or newer) or Windows 11 on a 64-bit Intel or
AMD PC**. Older Windows 10 versions and Windows on ARM are not supported by this
installer.

If you are unsure, open **Settings → System → About** and look at **System type**
and **Windows specifications** (on Windows 10 the **Version** there must be 1809 or
a later one, such as 1903, 20H2 or 22H2). The system type should mention an x64-based
processor.

### 2. Run the installer

1. Download the file ending in `windows-x64-test.exe` using the steps above.
2. Open your **Downloads** folder and double-click the downloaded file.
3. If Windows shows a warning, read the next section before continuing.
4. On first install, setup follows your Windows display language (Polish or
   English, with English as the fallback). Choose the folder and whether to
   create a desktop shortcut. You can start dj-digger from the finish screen
   or the **Start menu**.

Setup recognizes an upgrade from your Windows account’s installation record
and the existing application. It skips the setup questions and keeps your
folder, language and shortcut choice. In the interactive installer, **Show more**
opens the stage log for preparation, stopping the browser host, copying files,
creating shortcuts and completion. Only copying shows a measured percentage.
The browser extension can briefly disconnect while its host is replaced.

To try the latest code from your Git checkout, use the
[local PowerShell build and install command](implementation/qt-quick-desktop.md#update-and-install-on-your-windows-pc).

### If Windows blocks the installer

You may see **“Windows protected your PC”**, a message about an unrecognized app,
or **“Unknown publisher”**. These previews are not signed with a verified
publisher certificate, so Windows cannot confirm their publisher and may not
have enough download history to recognize them.

For the **SmartScreen unrecognized-app warning**, if you downloaded the file
from the official project and choose to proceed:

1. Select **More info**.
2. Check that the app name matches the dj-digger installer you downloaded.
3. Select **Run anyway**, if that option is available.

This lets that installer run without turning off SmartScreen for your computer.

**No “Run anyway” button?** Windows Smart App Control or rules set by your
workplace or school may prevent this unsigned preview from running. Do not turn
off those protections to install it. On a managed computer, ask your IT team.
Otherwise, report the message using the help link below. This preview may not
work with your current security settings.

**If your browser blocks the download, or antivirus reports a named threat,**
pause and report the exact message. Do not assume every warning is caused by
the missing signature, disable antivirus, or add an exclusion.

For more detail, see Microsoft's explanations of
[SmartScreen warnings](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation)
and [Smart App Control](https://support.microsoft.com/en-us/windows/security/threat-malware-protection/smart-app-control-frequently-asked-questions).

## Mac

### 1. Check your Mac

You need **macOS 15 (Sequoia) or newer**.

Open the **Apple menu → About This Mac** to check your macOS version and processor:

- If you see **Chip: Apple M1, M2, M3**, or another Apple M-series chip, choose
  the download with **`arm64`** in its name.
- If you see **Processor: Intel**, choose the download with **`x86_64`** in its name.

### 2. Install the app

1. Download the matching `.dmg` file using the steps above.
2. Double-click it in your **Downloads** folder. A window will open with the
   dj-digger app and an **Applications** shortcut.
3. Drag **dj-digger** onto **Applications** and wait for the copy to finish.
4. Eject the dj-digger disk image using the eject button beside it in Finder.
5. Open **Finder → Applications** and double-click **dj-digger**.

### If your Mac blocks the first launch

macOS may say that the developer cannot be verified or that Apple cannot check
the app for malicious software. The preview does not have an Apple Developer ID
signature or Apple notarization. Its local build signature does not verify the
publisher's identity with Apple.

If you downloaded the app from the official project and choose to proceed:

1. Dismiss the warning after trying to open **dj-digger** from **Applications**.
2. Open **System Settings → Privacy & Security**.
3. Scroll to the security section and find the message about **dj-digger**.
4. Click **Open Anyway** and confirm when prompted. Your Mac may ask you to
   authenticate with your password or Touch ID.

This creates an exception for this app. You do not need to disable Gatekeeper
or change security settings for every app on your Mac.

**No approval option?** Try opening dj-digger from Applications once more, then
return to Privacy & Security. If it is still unavailable, report the message
below. A workplace or school may restrict which apps can run; ask your IT team
on a managed Mac.

**If macOS says the app will damage your computer, contains malware, or is
damaged, stop.** That is different from an unidentified-developer warning.
Report the exact message instead of using commands to remove security checks.

Apple's [guide to opening apps safely](https://support.apple.com/en-gb/102445)
includes screenshots and explains the different warnings.

## Linux

Run this command as your regular user. Running it again updates dj-digger.

### 1. Run the install script

```bash
wget -qO- https://djdigger.app/install.sh | sh
```

No `wget`? Use `curl -fsSL https://djdigger.app/install.sh | sh` instead.
You can read the [hosted script](https://djdigger.app/install.sh) before running
it. The [source is on GitHub](https://github.com/fbialogrecki/dj-digger/blob/main/site/public/install.sh).

The script performs these steps.

- Uses [uv](https://docs.astral.sh/uv/) if available or installs it in your
  home folder. uv keeps dj-digger in a separate tool environment.
- Checks for FFmpeg and the system libraries the app's window needs. If any are
  missing, it shows the exact `apt-get`, `dnf`, `pacman` or `zypper` command and
  asks before running it with `sudo`. This is the only step that needs your password.
- Installs dj-digger from [PyPI](https://pypi.org/project/dj-sc-digger/) and adds
  it to your applications menu.
- Ends with a list of what it did and what it did not do.

Apart from that one package command, nothing outside your home folder is changed.

To see what the script would do without changing anything, or to skip its question:

```bash
wget -qO- https://djdigger.app/install.sh | sh -s -- --dry-run
wget -qO- https://djdigger.app/install.sh | sh -s -- --yes
```

The script is tested on clean installations of Ubuntu 24.04, Debian 12, Fedora 45,
Arch Linux and openSUSE Tumbleweed (64-bit Intel or AMD). On another distribution
it still installs dj-digger, but tells you that it could not check the system
packages. On Arch Linux, update your system first (`sudo pacman -Syu`).

### 2. Start dj-digger

Open **dj-digger** from your applications menu. From a terminal, open a new
terminal window first and run `dj-digger-gui`.

### Install it yourself instead

Install FFmpeg (including `ffprobe`) and your distribution's Qt runtime
dependencies. Choose one tool manager and use Python 3.12 or newer.
The hosted script uses the same package and extras as this uv command.

```bash
uv tool install --upgrade 'dj-sc-digger[gui,analyze]'
```

With pipx, use `pipx install 'dj-sc-digger[gui,analyze]'` for a fresh install.
Open a new terminal and run `dj-digger-gui`. If you switch installations,
start the intended one to refresh the browser host path.

## Connect your browser

Use a browser profile signed into the accounts you want to use for gates,
store search and carts. The extension also supports SoundCloud sign-in and
playlist imports. The features below describe extension **1.6.0** in this
checkout. Store and release versions may differ.

1. Start the browser once, then start dj-digger to register its Native Messaging
   host. Open **Settings → Preferences… → Accounts → Connect browser…** for
   the extension folder and **Check connection**. With the app closed,
   `dj-digger browser register` registers the host and prints the folder path.
2. In Chrome, Edge, Brave or Chromium, install
   [dj-digger from the Chrome Web Store](https://chromewebstore.google.com/detail/dj-digger/ndimmdooibgcajgnoncdnckolhlmnnkb).
   For an unpacked copy, open `chrome://extensions`, enable **Developer mode**,
   choose **Load unpacked** and select the extension folder. Reload that copy
   after an update. For Firefox 128 or later, use a signed extension if supplied
   or select its `manifest.json` through **Load Temporary Add-on** in
   `about:debugging#/runtime/this-firefox`. Temporary add-ons expire at restart.
3. Review site access and choose **Check connection** in dj-digger. On Linux,
   Flatpak and Snap browsers cannot start the host. Registration covers both
   the legacy and XDG Firefox host directories for detected Firefox profiles.

If the toolbar offers **Download dj-digger**, it could not find a working host.
If you already installed the app, start it once and check the connection again.

The toolbar can control SoundCloud playback with the app closed. With the host
registered it can launch the desktop for imports. With the app running, the
two players can pause each other. You can disable mutual pause in Preferences.
See [browser playback controls](workflows.md#browser-playback).

For private playlists and account-only artist downloads, choose **Sign in…**
beside SoundCloud in **Accounts**. Check the displayed account before changes.
Gate social actions are enabled by default. Allowing automatic SoundCloud
approval for Droploud or GateRush requires separate, optional access to
`secure.soundcloud.com`. Review [what each permission allows](../PRIVACY.md).

Use **Disconnect…** in Accounts or close the desktop and run
`dj-digger browser unregister` to remove host registration. Starting the app
registers it again. Disable or remove the extension in your browser to stop
browser-only controls.

### Old browser profiles

Earlier versions kept private browser profiles in the data folder. They are no
longer used and the app never deletes them. To free the space, close dj-digger and
delete the `store-browser` and `soundcloud-browser` folders from the data folder
by hand.

### Firefox signing for maintainers

These manual steps require Node.js. Run them from
`dj_digger/webext/extension`. Signing requires an AMO account and API keys.

```bash
npx web-ext lint
npx web-ext sign --channel=unlisted
```

Provide the keys through the `WEB_EXT_API_KEY` and `WEB_EXT_API_SECRET` environment
variables, never in the repository or on the command line.

## Playlist import requirements

- The desktop import service reads user-supplied Spotify, Tidal, YouTube and
  YouTube Music CSV files offline (UTF-8, up to 8 MiB and 20,000 tracks).
  Spotify and Tidal playlist imports are file-only. They require no account
  login and provide no streams.
- YouTube and YouTube Music links work when a desktop client is configured
  and your account has access to it. Otherwise use your own CSV. The browser
  handles optional read-only consent and returns to `127.0.0.1`. Public and
  unlisted playlists are limited to 5,000 entries and subject to the project’s
  quota. Reconnect and refresh after session expiry. These imports provide
  metadata only. See [retention and access](../PRIVACY.md#playlist-files-and-youtube-links).

### Preparing YouTube link imports for distribution

In a configured build the user signs in and grants read-only access in the
system browser. Both YouTube and YouTube Music links use the same permission.

1. In the DJ Digger Google Cloud project, enable YouTube Data API v3, configure
   the consent screen, audience and test accounts, and register a dedicated
   [Desktop app OAuth client](https://developers.google.com/identity/protocols/oauth2/native-app).
   Declare only `https://www.googleapis.com/auth/youtube.readonly`. Before
   public use, check the scope classification in Google Auth Platform, set
   the production audience and complete any required [verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification).
   Check project quota and test consent and revocation with an authorized account.
2. Set the GitHub Actions repository variable `DJD_YOUTUBE_DESKTOP_CLIENT_ID`
   to the public Desktop client ID alone. The Windows, macOS and PyPI release
   builds use this variable. Do not supply JSON, a client secret or tokens.
   Recipients and Actions users can see the ID. Follow
   [Google's OAuth policies](https://developers.google.com/identity/protocols/oauth2/policies).
   The distributed client uses PKCE S256 and sends no client secret. Confirm
   that Google accepts this exchange with the registered Desktop ID before
   releasing a configured build. Offline tests simulate the token endpoint.
3. For an offline local build, set the same environment variable and use a
   clean disposable checkout with cached dependencies. Stop on any failure.

   ```sh
   uv run --offline --no-project --python 3.12 python -m scripts.prepare_youtube_client &&
     uv build --offline --sdist &&
     uv build --offline --wheel
   ```

   The script creates the ignored `dj_digger/services/youtube-desktop-id.json`
   containing only `client_id`. For native packaging run the preparation
   step before building `packaging/desktop.spec`. Build the wheel directly
   from the checkout because the source distribution excludes the resource.
   Verify its presence in the wheel or frozen bundle, then discard the
   staging checkout. An unset or empty variable leaves clean builds
   unconfigured. Invalid IDs and existing staged files stop preparation.

**Local maintainer override.** For development, place the private Desktop
JSON as `youtube-client.json` in
`$XDG_CONFIG_HOME/dj-digger` (default `~/.config/dj-digger`). Use a regular
file up to 64 KiB. On Linux and Mac the account running the app must own it
and group and other access must be disabled (mode `0600`). An invalid override
blocks sign-in even if the build includes a client.

## Updating manually or removing the app

The app can [check for updates](#updating-an-installed-desktop-app). To update
manually, close dj-digger and open the [official downloads page](https://djdigger.app/download/).

- **Windows:** download and run the new installer. It keeps the installation folder,
  language and desktop shortcut choice. Open dj-digger from Start when it finishes.
- **Mac:** download the new DMG for your processor and drag the app into
  Applications again. Choose **Replace** when asked.
- **Linux:** run the install script again.

To remove the application:

- **Windows:** open **Settings → Apps → Installed apps**, find **dj-digger**,
  and choose **Uninstall**.
- **Mac:** close dj-digger, then move it from **Applications** to the **Trash**.
- **Linux:** run `uv tool uninstall dj-sc-digger`, then delete
  `~/.local/share/applications/dj-digger.desktop` and
  `~/.local/share/icons/hicolor/256x256/apps/dj-digger.png`.

Removing the app does not automatically remove its separately stored library,
settings, or account data, or your downloaded music.

## Need a hand?

[Report an installation problem](https://github.com/fbialogrecki/dj-digger/issues).
Include your Windows or macOS version or your Linux distribution, the downloaded filename, and the exact
message you saw. A screenshot can help. Hide personal information before sharing
it. Never include passwords or sign-in codes.
