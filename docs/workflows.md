# Working with dj-digger

## Import and organize playlists

Press `A` in the desktop app to import a SoundCloud link. The command is **Library → Import playlist from link…**. Opening a profile this way collects that artist’s uploaded tracks. Choose **Import profile playlists…** to collect the sets they created. You can import public sets without signing in. To include your private sets, sign in as their owner.

During import, tracks appear in playlist order. The playlist is saved when collection succeeds. Refresh a saved SoundCloud playlist to bring new tracks to the top with a **NEW** marker. A refresh preserves your decisions and the tracks you removed locally.

### Quick add on SoundCloud

After updating the extension, finish any work in progress, then refresh each open SoundCloud tab or replace it with a new one. Tabs left open from version 1.5.2 can still add a track without showing confirmation. **Check the playlist before trying again** if you see no confirmation.

In each tab, add the first track to one of your playlists manually. Until you reload the page, **Add to playlist** on another track in that tab can reuse your last choice.

To move a newly added track, click **Change** in the top-right notice before clicking anywhere else. Choose another playlist. The extension waits for SoundCloud to confirm the new addition before undoing its quick add. Closing the panel without choosing changes nothing.

If you saw **Already in** or clicked elsewhere before **Change**, the panel works as usual. Adding to another playlist keeps the original entry. If **Change** is unavailable, use **Add to playlist** on the track itself.

### Other playlist sources

- **Drag and drop** works both ways: drop a playlist link or a folder on the window, or drag tracks that have a file out of it to copy them into another program. The originals stay where they are.
- **Spotify and TIDAL** accept your own CSV files only. Use `Shift+A`, or paste the playlist link with `A`, and follow the three steps. **Open** takes you to a site that makes the file: [Exportify](https://exportify.app/) for Spotify or [Tune My Music](https://www.tunemymusic.com/transfer/tidal-to-file) for TIDAL. Neither is part of DJ Digger, and you sign in there yourself. You can also drop one local CSV onto the window and choose its service. A Spotify Exportify track list works after unzipping. Use UTF-8 with commas, semicolons or tabs, up to 8 MiB and 20,000 tracks. Include the title, artist and a catalog track link or ID. A Spotify local URI cannot identify a catalog track.
- **YouTube and YouTube Music** also accept CSV. Only YouTube checks the optional Description or Video Description column for product links. The file import works offline without an account. A separate store search can send track details to shops.
- **YouTube playlist links** on either site need a [configured desktop client](installation.md#playlist-import-requirements). Use `A` for a public or unlisted playlist of up to 5,000 entries. A `youtu.be` share link works when it contains the playlist (`list=`). Review the [privacy notice](../PRIVACY.md#playlist-files-and-youtube-links) before choosing whether to grant read-only access in the browser. The session lasts up to an hour. Use **Library → Disconnect YouTube** to end it early. To see titles, channels and links again, reconnect and refresh the playlist. Your playlist link, custom names, decisions and file associations stay in the library. YouTube checks descriptions for product links, Music skips them. Store searches and summary exports are unavailable for these API tracks.

These four services supply metadata only. Link your own file for playback. To update a CSV playlist, refresh it with a new file or select it under **Import into**. The update uses file order and preserves the name, decisions, linked files and local removals. **A new playlist** keeps imports separate. A new import leaves out rows it cannot read and lists their line numbers. An update asks first, because the tracks in those rows would leave the playlist. If the file matches the last saved track list of a deleted CSV playlist, review the marked positions and choose explicitly whether to recover its Skip marks. The default starts fresh.

### Working with saved playlists

- **Keep a recommendation mix.** Import Daily Drops or Weekly Wave from its SoundCloud page or paste its playlist link. Reopening the same day’s import returns that copy. Importing on a different day creates another dated entry.
- **Save a shortlist.** Select tracks in the table, right-click and choose **Add to playlist → Create playlist from selection…**. A local playlist keeps the selected order and accepts both SoundCloud tracks and files. Drag a selection onto an editable playlist, or choose it under **Add to playlist**, to append tracks. Existing entries are skipped.
- **Add to an imported playlist.** Drop tracks onto a saved SoundCloud import or choose it under **Add to playlist**. The first time you add SoundCloud tracks to a set, choose whether to sync automatically, ask each time or keep additions local. Change this under **Preferences → Accounts**. Sync requires a signed-in account that owns the destination.
- **Create a SoundCloud playlist.** When every selected track has a confirmed SoundCloud identity, **Create playlist from selection…** also offers to create a private or public set on your SoundCloud account.
- **Look up a track.** Select one track and pick Beatport, Bandcamp, YouTube, YouTube Music or Spotify under **Find in stores** to search there for its artist and title. **More → Open track in SoundCloud** opens a known permalink. Both leave the track’s status as it was.

## Preview and mark decisions

Double-click a row or press `Enter` to play the selected track. When a local file is available, the player uses it. Otherwise it streams an available SoundCloud preview in memory. A region or account restriction can prevent playback even when the track page opens. Some tracks are protected by SoundCloud (DRM). With the [extension](installation.md#connect-your-browser) connected in Chrome or Edge, SoundCloud’s own player plays them hidden in that browser while you control them here, without a waveform, pulse or BPM. In Brave, turn on Widevine in the browser’s settings first. Otherwise DJ Digger offers to open the track on SoundCloud. Click the waveform to seek, use `[` and `]` for ten-second jumps, and press `Space` to pause or resume.

During a preview session, media Play and Pause control the current preview even if a different row is selected. The media keys, player buttons, and keyboard shortcuts for Next and Previous follow the table order captured when playback starts. Use `N` and `P` to step through that queue even after filtering, sorting or switching views. Selection follows a step when the playing row alone was selected and the next row is visible in the same view. A separate selection stays put. Stop cancels preparation or ends the preview. Media keys leave an idle window alone.

On Linux with QtDBus, an MPRIS-aware desktop can route media controls to a playing or paused preview while DJ Digger is in the background or minimized. The desktop chooses among open players. If DJ Digger cannot own the MPRIS name, it handles media keys delivered to its active window by Qt. On Windows, DJ Digger joins the System Media Transport Controls of its window, and on macOS it joins Now Playing and the remote command center, both while a preview session lasts. Windows or macOS then decides which open player receives a media key, including when DJ Digger is in the background. The system session shows the app name only, not the track. When the session ends, DJ Digger removes its handlers and marks the system session closed (Windows) or stopped (macOS). If the platform bindings are missing or a system call fails, DJ Digger falls back to the foreground path.

| Action | Result |
| --- | --- |
| Play a new track | The status becomes **Played**. It stays in the **Unhandled** filter. |
| Open its saved link (`O`) | A new or played track becomes **Opened**. |
| Mark owned (`G`) | **Owned**, **Played** and **Opened** follow the same track across playlists. Marking owned also clears Skip here. |
| Skip (`K`) | Hides the underlying status for every copy on this playlist. `H` toggles **Unhandled**, hiding owned and skipped rows. |
| Reset status (`U`) | Removes this playlist’s Skip and reveals the underlying status. Without a Skip, resets the track to **New**. |
| Reset status in all playlists (`Shift+U`) | Resets the shared status to **New**, keeping Skip marks and file links. |

### Music you already own

Press `G` on a playlist track. If the track has no file, select **Choose file…** or **Mark without file**. For several tracks, **Choose folder…** shows matches, ambiguous files and missing files before you commit. Confirming marks the whole selection owned, including unmatched tracks. Only unambiguous matches get new links. **Mark without files** skips the scan.

Use `F` to choose or change one file. **Detach file…** (`Shift+F`) leaves the status and audio on disk intact. **Tracks → Undo status or file change** (`Ctrl+Z`) reverses the last manual change. If you rename an indexed file in the library after detaching or replacing it, Undo follows the original file even if another recording now has its old name. Linked files work for playback, analysis, export and reveal in the file manager. Open the file in a folder view to edit BPM or key.

### Import from the browser

With the [extension](installation.md#connect-your-browser) connected, choose **Import to DJ Digger** at the end of a playlist tile’s **⋯** menu on SoundCloud, or the logo button on a playlist page. The logo on a profile opens a panel in the app: tick the playlists you want and, separately, **Liked tracks**. A green tick marks tracks whose file is in your library. Turn the marks off under **Preferences → Accounts**.

### Browser playback

Check the source name in the extension panel. Previous, Play/Pause, Next and seeking work on a supported SoundCloud player even with the desktop closed. When both players are active the panel favors the desktop. **Preferences → Accounts → Mutual pause with SoundCloud in the browser** lets starting one pause the other. Neither resumes automatically.

Focus the seek slider in the panel. Each arrow press moves five seconds. Page Up and Page Down move 10% of the track, Home jumps to the start and End jumps to one second before the end. If desktop playback switches tracks during a drag, release the slider and start a new drag to seek in the new track.

**Next** advances without a Skip mark. **Skip track** marks the playing track in its original saved desktop playlist and advances when possible, even if another playlist is open. Undo restores the status and leaves the queue in place. The panel also shows job progress and offers cancellation while available.

### Narrow the table

Use search and status filters together with **Stores**. Tick any number of stores to see matches for any of them. The button shows up to three logos and a count for the rest. Clear every tick to show all stores. A right-click or **More actions** opens commands for the selection. Bulk commands under **Tracks** show how many visible tracks they cover. **Help → Keyboard shortcuts** lists the controls for the running version.

Columns fit the filtered tracks, including rows outside the viewport. Drag a divider to keep a custom width across moves and restarts. Choose **Reset column widths** in the header menu to restore automatic sizing.

### Media key verification

Offline tests cover the foreground Qt event path, the playback session lifecycle, and the Linux MPRIS interface on a private D-Bus session. Adapter tests drive the Windows SMTC and macOS MediaPlayer adapters through fake platform modules. They prove the session lifecycle, the command mapping, and that a press seen by both the system and Qt runs once, but they cannot show how the operating system routes keys. Physical key, headset, and lock-screen routing have yet to be verified on Linux, Windows, and macOS.

## Downloads and gates

Select tracks and press `D`, or choose the main button above the table. Without a selection the button takes every visible track you do not own or skip and shows how many. DJ Digger saves files in a playlist-named folder under your configured download directory and marks them **Owned** when it updates the library. A preview stream alone does not supply a downloadable file.

DJ Digger checks your scan folders in the background at startup and after imports, playlist changes and downloads. **Library → Scan local library** checks the open view again. A match links the file and marks the track Owned. Conflicting versions and uncertain matches stay unlinked. Use **Assign file** for a recording you recognize yourself. If you detach or reset a track, the scanner respects that decision. The first pass can take several minutes. Later scans reuse unchanged files’ metadata and fingerprints.

Matching works offline. Windows and Mac builds include Chromaprint. On Linux or when running from source, install `fpcalc` alongside FFmpeg to enable local audio fingerprints. To opt in to online identification for files without ISRCs, register an [AcoustID application](https://acoustid.org/new-application) and set `DJ_DIGGER_ACOUSTID_KEY` in the environment before launching the desktop. This sends a fingerprint and duration to AcoustID and can look up a recording ID on MusicBrainz. Remove the variable to disable future requests. The free AcoustID service is for non-commercial use.

Hypeddit, GateRush and Droploud each have a supported download flow. ToneDen has been decommissioned together with its fanlink and streamlink pages, so their links are ignored: a track whose only link leads there shows as a track without a link. Before the first gate the desktop asks once for your agreement: gates get the name and email you enter there, and they may like, follow, repost or comment from the accounts in your browser. No gate opens without it. Review **Allow social actions** in Settings. When enabled, an already-authorized gate app can follow, repost or save through the account signed into your browser. Turn it off to handle required social steps yourself.

When everything else is done, **Some gates need you** lists the gates that want a sign-in, provider approval or CAPTCHA. **Open gates** shows them in your browser. DJ Digger looks these tracks up in the stores first, so **Add to cart** can buy the ones that are sold there. **Not now** leaves them in the report. Site names and messages from the page may stay in their original language. See the [browser setup guide](installation.md#connect-your-browser).

The report lists what failed and why. **Before you try an unconfirmed track again**, check your download folder and the account you used for the gate. If the gate stopped responding after submission, it may already have completed the action. DJ Digger won’t repeat an unconfirmed submission automatically. If Hypeddit returns an unclear email check result, DJ Digger also stops before opening the form in a browser. If the file was saved but the library update failed, use `F` to link the saved file.

### SoundCloud sign-in

Some artist downloads require a SoundCloud login even for public tracks. Use the desktop account controls, or close the desktop and run:

```bash
dj-digger auth login
dj-digger auth status
dj-digger auth logout
```

Login checks for a valid existing credential, then a readable Firefox session, then the connected browser. With no connected browser the CLI can prompt for a token using hidden input. Verified credentials live in the system keyring when available, with an owner-only configuration file as fallback. An explicitly set `SOUNDCLOUD_OAUTH_TOKEN` takes precedence. Unset or update it if SoundCloud rejects it.

### Undo SoundCloud reposts

Sign in to SoundCloud in the desktop app. When the app is idle, select only SoundCloud tracks with public track links, then right-click the selection or open **More actions**. Choose **More → Undo reposts (12)**. The number is how many tracks you selected. The command starts at once, so check it before you click: DJ Digger cannot bring a repost back, and a repost you made on purpose goes too.

DJ Digger removes only the selected tracks that your account has reposted, one per second, and shows the progress. **Cancel** stops the next removal. At the end it reads your reposts again and says how many are gone. **Help → Messages** lists every track with its link. **Sent 12, could not confirm** means the last check failed: look at your profile on SoundCloud before doing anything else. DJ Digger never retries a removal by itself.

### Download / add to cart

One button gets your tracks. Its name follows the store filter or the selection: **Download** for gates and SoundCloud, **Add to cart** for Beatport and Bandcamp, **Download / add to cart** for a mix. The command can change accounts and carts.

**Preferences → Carts and stores → When a track is both free and in a store** sets the order. **Free first** is the default. The other way follows when the first one ends without a result and nothing was sent: the gate is gone, refuses, has changed or does not load, or the store link is dead or does not certainly sell the track. Gates that failed because a page did not load or a server was overloaded get a second try first. If no known link is left, DJ Digger looks the track up in the stores. When a Bandcamp page gives the track away, **Free first** downloads the file in the best format instead of adding it to the cart. If Bandcamp emails the link, the report says so and **Open page** takes you there. A sign-in, a changed price, a full disk or an unclear result stops that track and goes in the report.

The report opens at the end, also after **Cancel** or a lost browser. It lists **Downloaded**, **In the cart** and **Failed** with a reason, then **Skipped** and **Unconfirmed** folded below. **Try again** continues what never started. **Choose…** opens the store results when several tracks match. **Show carts** opens the carts.

For **Unconfirmed**, check the account, files and cart before taking any further action. A gate may already have run, and an addition may have gone through. DJ Digger keeps these tracks back, also after a restart, together with other tracks that share the gate or product. **Try unconfirmed again** checks the cart first and then runs them once more. An email, follow or repost may go out a second time.

## Store links and carts

The **Stores** column distinguishes Bandcamp, Beatport, Traxsource, Juno Download, Apple, record shops and download gates. Smart links and link-in-bio pages show as one **Hub** badge, and only when the track has no store, gate or SoundCloud download; they are never treated as download gates. A store filter can surface several tracks sold at the same shop. Link hubs and short links expand into the stores they lead to, when you import a playlist and when a saved SoundCloud playlist brings new tracks. Use **Open saved link** to visit a destination directly.

**Find in stores → Search automatically** uses the connected browser to look up selected tracks. Under **Preferences → Carts and stores**, choose **Ask each time** (default), **Always** or **Never** for searches after import. **Not now** declines an offer. Use **Resume** to continue an interrupted search.

Open **Review…** or **Store results…** and compare artist, version, duration and ISRC. A match is saved automatically when the title, version and length agree and the seller is the artist, the label or the uploader; on Bandcamp the page itself has to be theirs, not just the artist name on the track. The same ISRC and length count too. When two sellers offer the track, or the store also has the version you prefer in Preferences, you choose. If a name in the title matches the store artist but conflicts with the artist credited in your CSV, review the result even when the ISRC matches. Use **This one** or **None of these** for uncertain matches, **Not this track** for an incorrect match and **Forget result** to remove a saved choice. Rejections and no matches last 30 days. **Search again** checks now. A blocked or incomplete page stays unverified. **Find in** a store opens a manual search. Saved choices stay separate from the artist’s links. Searching and reviewing leave carts untouched.

1. Tick Beatport, Bandcamp or both under **Stores**, select the tracks and choose **Add to cart** (`D`). Unless store search is set to **Never**, tracks without a store link are looked up first. The browser extension checks the product and version on Bandcamp or Beatport, then verifies each addition. A Bandcamp guest cart works. Beatport requires a signed-in browser and an exact track match.
2. Read the result for each track. Album-only tracks, ambiguous matches and changed prices are reported. For an unconfirmed result, check the cart yourself. Avoid repeating a possible addition. Checkout and payment take place in the browser under your control.
3. For remaining Beatport tracks, **Send playlist to Soundiiz** saves `Beatport playlist.txt` and prepares a transfer for your review. A Soundiiz import takes up to 200 tracks. The local text file is available even when a transfer cannot be prepared.

The JSON and CSV exports use the category names `soundcloud`, `no-link`, `bandcamp`, `beatport`, `traxsource`, `junodownload`, `apple`, `shop`, `gate`, `smartlink`, `streaming` and `others`. For example, `dj-digger open playlist.json --category bandcamp --limit 5` opens up to five saved Bandcamp links. Use `--no-open` to inspect a JSON or CSV summary. On the desktop, **Library → Import saved summary…** opens either format as a temporary view. Use `Shift+A` for provider playlists instead.

Choose JSON if a summary will exceed 20,000 link rows, 4,096 characters in any decoded cell or 8 MiB. A single track can have several links. See [CSV input limits in §8.2](../PROJECT_SPECIFICATION.md#82-json-and-csv-summary-input).

## Analyze files and export for decks

Open a folder to browse its files. Names appear first and audio tags fill in afterward. Opening a folder does not start BPM or key analysis.

- **Analyze BPM / key** (`J`) analyzes the selected local files. **Analyze folder** (`Shift+J`) includes all audio files directly in that folder across every page. Subfolders are excluded.
- Choose a BPM range and Camelot or classic notation before starting. **Don’t ask again** saves the choice to skip this prompt. Re-enable it under **Preferences → BPM and key**. Changing the range can halve or double automatic estimates immediately, leaving manual and tagged values intact.
- **Edit BPM / key…** lets you correct an estimate. Manual values take precedence over analysis and file tags. These edits stay in the library. A file with no clear key can legitimately have an empty result.
- For source or Python package installs, local playback and export need FFmpeg and ffprobe on PATH. BPM and key estimation also needs the `analyze` extra.

To prepare files for a gig:

1. Select local or linked files and press `Ctrl+E`. For a whole local playlist, use its sidebar menu. Skipped playlist tracks are excluded. From a folder with no selection, the export can include files beyond the current page. Choose **Include subfolders** if needed.
2. Choose your decks and a destination, leaving **Copy** selected to preserve the originals. The **Auto** format picks FLAC when all selected decks support it and WAV otherwise. You can also choose WAV, AIFF, FLAC or 320 kb/s MP3 for lossless source files. Creating a playback copy from incompatible MP3 or AAC, or encoding lossless audio as MP3, requires **Copy** mode.
3. Review the counts by format, problems, deck compatibility and drive warnings. Expand **Show details** for individual files. **Copy** creates a new folder and adds a number if the name is taken. The compatibility rules come from player manuals. A copied folder contains audio files. To create a rekordbox library on a USB device, import those files into rekordbox and use its export workflow. [SoundCloud to rekordbox guide](https://djdigger.app/guides/soundcloud-to-rekordbox/)
4. Check the final counts and choose **Open folder** to inspect the copy. If interrupted, choose **Resume** when offered, or make sure the destination folder is available and choose **Library → Resume interrupted export…**. The app verifies previously written files and reports conflicts with any files that have changed. The report includes copies completed on earlier attempts.

**Replace originals** is a separate, in-place operation. After verification and a successful update it removes the temporary original. It requires a separate acknowledgement. Select it only when you intend to replace the source file.

## Python installs and upgrades

For the desktop with playback and analysis on Python 3.12+, install the package in an isolated environment:

```bash
uv tool install 'dj-sc-digger[gui,analyze]'
dj-digger-gui
```

`pipx install 'dj-sc-digger[gui,analyze]'` installs the same desktop command. Use `dj-sc-digger` without extras for the headless CLI. Playback is part of the base package.

### Upgrade from the old package name

Close dj-digger and uninstall `dj-soundcloud-digger` with the package manager that installed it. Both distributions own the same Python module and commands. Then install `dj-sc-digger` with the same manager.

| Installed with | Remove old package | Install current desktop |
| --- | --- | --- |
| uv | `uv tool uninstall dj-soundcloud-digger` | `uv tool install 'dj-sc-digger[gui,analyze]'` |
| pipx | `pipx uninstall dj-soundcloud-digger` | `pipx install 'dj-sc-digger[gui,analyze]'` |
| pip in a virtual environment | `python -m pip uninstall dj-soundcloud-digger` | `python -m pip install 'dj-sc-digger[gui,analyze]'` |

The command names and data directories stay the same. Recognized 1.0 databases get a verified backup before the schema upgrade. See the [1.1 migration record](implementation/release-1.1.md) for rollback details.

## Diagnostics and verification

Use **Help** in the desktop to open the log folder. The default location is `$XDG_STATE_HOME/dj-digger` (usually `~/.local/state/dj-digger`) on Linux, `~/Library/Logs/dj-digger` on macOS and `%LOCALAPPDATA%\dj-digger\Logs` on Windows. Default logs stay on your computer in the `daily/` subdirectory, in dated 2 MiB segments with 14 days of retention and a 32 MiB shared limit. Diagnostics opens the current segment, including after midnight. Native fault dumps write directly to the open log and can exceed these limits. The most recent per-file analysis report is `last-analysis.jsonl` in that directory. In the desktop, **Settings → Preferences → Diagnostics → Log level** sets the log level for the current and later sessions (DEBUG adds dependency details); the CLI keeps its own `--log-level`. For a specific CLI run, pass `--log-level DEBUG --log-file PATH` to write to that path with four rotating backups. Ordinary explicit files can also live in `daily/`, including files with dated names. Default rotation skips a name taken by an explicit or other unowned file. Choosing the daily coordination file or an application-owned segment makes file logging unavailable for the run.

From a checkout, run the default offline checks with:

```bash
python3 scripts/spec_section_map.py --check
uv run --frozen --extra dev ruff check .
uv run --frozen --extra dev pytest
```

For a repeatable analysis benchmark, run `uv run --extra analyze python scripts/benchmark_analysis.py --output /tmp/digger-benchmark` with a fresh output directory. Optional `--corpus` and `--references` arguments evaluate local files against verified BPM and key annotations.
