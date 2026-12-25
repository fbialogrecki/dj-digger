# Chrome Web Store listing for dj-digger

Draft for extension **1.7.0** (unreleased), updated 2026-12-24.
[Polish publishing guide](docs/store/PUBLISHING-pl.md) · [Privacy policy](PRIVACY.md)

## Store listing

**Name** and English **short description** from the extension manifest and its English message catalog

```
dj-digger
```

```
Lets the dj-digger desktop app drive download gates and store carts in your own browser.
```

**Detailed description**

```text
Dig for tracks on SoundCloud and work through your DJ Digger playlists from the browser toolbar. Control a SoundCloud tab even when the desktop app is closed. To import music, work through download gates or prepare store carts, install and start the free DJ Digger desktop app on the same computer.

LISTEN AND SORT
• Play, pause, seek and move between tracks in the desktop app or a SoundCloud tab. The toolbar shows the source, track, artist, cover and timing. Available controls depend on the player.
• When desktop playback starts, playing SoundCloud tabs can pause. Starting playback on SoundCloud can pause the desktop. Turn off mutual pause in desktop preferences if you prefer.
• Next moves on. Skip track also marks the current desktop track skipped in its source playlist. You can undo that decision in the desktop app.

BRING IN MUSIC
• Import a SoundCloud playlist from its page, from the menu of its tile or from the toolbar, or a track from the context menu while connected. Opening the desktop or importing a playlist can start the app.
• Import a whole profile. The desktop lists its playlists and you tick the ones you want, with liked tracks as a separate choice.
• See which tracks on SoundCloud you already have on disk. This is off until you turn it on in desktop preferences, because SoundCloud could find out which tracks are marked.
• See the current job, follow progress, cancel supported jobs and respond to gates that need you.
• On SoundCloud, keep the waveform in view and reuse the last playlist you added to on the page. You can change that choice.
• Connect the desktop to your signed-in SoundCloud account. Choose whether to sync additions to playlists you own. The extension can use SoundCloud's playlist form for creation, additions and confirmed removals.

FIND AND GET TRACKS
• Search Bandcamp and Beatport in your browser. Review matches in the desktop and choose what goes into your carts. You handle checkout and payment.
• Complete Hypeddit, Droploud and GateRush steps in your browser and transfer downloads to your desktop crate folder.
• Gates can receive your configured name, email and comments. Allow social actions is on by default in the desktop. Gates can use signed-in accounts for follows, likes, reposts, saves or comments without asking each time. Turn it off to handle social steps yourself. Email-only submissions can still run.
• Optional SoundCloud approval lets the extension press Allow for GateRush and Droploud when social actions are enabled. This can grant the gate access to the SoundCloud account signed in to your browser.

GET STARTED
Install the desktop for Windows, macOS or Linux from https://djdigger.app/download/ and run it once. Check the connection and site access on the extension's options page. The welcome page opens on first installation. It and the toolbar support English, German, Spanish, French, Italian, Polish and Russian.

PRIVACY
The extension uses a local Native Messaging connection. It reads SoundCloud's sign-in cookie for desktop login, checks tabs for imports and playback, asks the desktop which tracks shown on SoundCloud are on disk if you turned that on, and reads pages, prices, cart status and download details for your tasks. Websites receive requests through your session. Browser playback details stay out of the desktop connection. The toolbar may fetch a public cover from SoundCloud's CDN. No extension analytics or ads.

Privacy policy https://github.com/fbialogrecki/dj-digger/blob/main/PRIVACY.md
Support https://github.com/fbialogrecki/dj-digger/issues
```

**Single purpose**

```text
Help DJs select and acquire tracks for their DJ Digger library by connecting browser playback, SoundCloud playlists, download gates and store carts to their local workflow.
```

## Graphics and assets

| Asset | Dimensions | File |
|---|---|---|
| Icon | 128×128 | `dj_digger/webext/extension/icons/icon-128.png` |
| Desktop playback and Skip track | 1280×800 | `docs/store/screenshots/1-player.png` |
| SoundCloud playback and playlist import | 1280×800 | `docs/store/screenshots/2-import.png` |
| Download progress and three pending gates | 1280×800 | `docs/store/screenshots/3-jobs-gates.png` |
| Welcome, connection and optional approval | 1280×800 | `docs/store/screenshots/4-welcome.png` |
| Small promo tile | 440×280 | `docs/store/screenshots/promo-small-440x280.png` |

The screenshots use the packaged pages with synthetic state and generated
artwork. The SoundCloud example uses a sample desktop fallback cover.
Regenerate with `uv run --extra gui python scripts/store_screenshots.py dj_digger/webext/extension docs/store/screenshots`.

## Permissions justification

| Permission | Purpose |
|---|---|
| nativeMessaging | The local host `com.github.fbialogrecki.djdigger` relays browser tasks, sign-in, imports, results, commands and desktop state. Open and Import can start the installed desktop. |
| tabs | Manage work tabs, windows and provider popups, hand over carts and capture a visible work tab for local cart diagnostics. Identify eligible SoundCloud tabs, including paused ones, to select and verify the player and coordinate pauses. Tell open SoundCloud tabs what the running desktop supports. |
| scripting | Run bundled functions for gates, search, carts, SoundCloud playlist forms and opt-in gate approval. Read and operate top-frame SoundCloud players outside work tabs. Register Hypeddit frame scripts during hidden sessions. |
| downloads | Compare download URLs and referrers with work tabs, report attributed file paths and safety status locally, then remove the browser copy and history entry after transfer. |
| cookies | Read SoundCloud's `oauth_token` for desktop sign-in and remove Hypeddit's `filedownloading` flag between downloads. These are the only direct cookie operations. |
| webRequest | Observe response status and redirects for work tabs and associate downloads with the correct task. No request modification. |
| webNavigation | Detect work tab loads, failures, popups and download navigations, verify gate authorization origins and close work tabs headed to known forbidden checkout or payment routes. |
| storage | Session storage keeps work tab, window and download identifiers, connection state, desktop player and job snapshots, the last controlled tab ID and the selected player source. |
| alarms | A 30-second alarm retries the local connection when the app or background worker stops. |
| offscreen | Run muted Hypeddit steps in hidden frames of an extension document on Chromium, and play a DRM-protected track in SoundCloud's own embeddable player when the desktop app asks for it. |
| activeTab | Check the active URL when the toolbar opens to offer a SoundCloud playlist or profile import. |
| contextMenus | Offer import on SoundCloud pages and links while connected to the desktop, including individual tracks. |

**Required HTTPS hosts**

```text
On hypeddit.com, hypd.it, droploud.com, gaterush.me and their www hosts, the extension completes supported gate forms, social steps when enabled and file downloads.
On bandcamp.com, *.bandcamp.com, beatport.com and *.beatport.com, the extension searches by artist and title, inspects product details, validates prices and adds selected items to the signed-in cart. Checkout stays with the user.
On soundcloud.com, the extension connects desktop sign-in, imports playlists and profiles, marks tracks that have a file on this computer, shows the footer waveform, reuses a playlist choice, reports playlist changes and controls playback. Separate temporary tabs handle authorized playlist edits. General gate and store commands cannot operate SoundCloud pages.
```

**Optional HTTPS host**

```text
On secure.soundcloud.com, the extension can approve GateRush or Droploud on the signed-in SoundCloud account only with this permission and while desktop social actions are allowed. The extension checks the work tab's navigation, client, callback and authorization form before pressing Allow once.
```

**Remote code** — No. Extension scripts ship in the package. Public artwork
is image data. The `i1.sndcdn.com` thumbnail request, gate provider popups,
download hosts and user-opened links to djdigger.app, GitHub or Instagram
do not require additional host permissions.

## Privacy and data use

Draft disclosures for publisher review include local processing. See the
[Chrome user data FAQ](https://developer.chrome.com/docs/webstore/program-policies/user-data-faq)
and [Privacy practices guidance](https://developer.chrome.com/docs/webstore/cws-dashboard-privacy).

| Category | Handled | Use and recipients |
|---|---|---|
| Personally identifiable information | Yes | Signed-in identity checks and configured name and email. Gates can receive form details and share them with artists. |
| Health information | No | No health feature. |
| Financial and payment information | Yes | Product prices, currencies, cart contents and previous purchase indicators are processed locally. Stores receive cart actions and applicable prices. No payment credentials or checkout automation. |
| Authentication information | Yes | The local desktop receives the SoundCloud cookie and uses it with SoundCloud. Optional authorization lets SoundCloud return a code to the gate. |
| Personal communications | Yes | Configured comments can go to gates for posting on the signed-in account. |
| Location | No location feature | No geolocation request or location inference by the extension. Network destinations see the connecting IP address. |
| Web history | Yes | Current tab, import, playlist, navigation, redirect and download URLs. Addresses of tracks shown on SoundCloud go to the desktop on the same computer for the "On disk" marks, if you turned them on, and are not stored. Selected links reach the desktop and the relevant services. No history database is queried. |
| User activity | Yes | Player starts and state, playlist interactions, commands and download activity. The app can receive a pause or playlist refresh hint. Browser listening metadata stays out of that channel. |
| Website content | Yes | Track data, artwork, gate forms, products and page content. The artwork CDN receives a thumbnail request. The desktop can retain local cart diagnostics including page copies and screenshots. |

Before certifying, the publisher should verify the final package and policy
against each dashboard statement, including restrictions on sales, unrelated
uses or transfers, and credit or lending decisions.

**Policy URL** https://github.com/fbialogrecki/dj-digger/blob/main/PRIVACY.md

Check that the public URL serves the matching policy without sign-in before
submission.

## Proposed listing settings

- English listing, Productivity → Tools, unlisted, all regions, free.
- Publisher Filip Białogrecki. Confirm the public contact address in the dashboard.
- Homepage https://github.com/fbialogrecki/dj-digger
- Support https://github.com/fbialogrecki/dj-digger/issues

**Reviewer instructions**

```text
With site access enabled, play a public track on soundcloud.com and open the toolbar. Try pausing and resuming it with the desktop closed. For desktop features, install a compatible DJ Digger build from https://djdigger.app/download/ and start it once to register the local host. Check the link on the options page. Open a public SoundCloud playlist and choose Import from the toolbar. Try desktop playback and check which source the toolbar controls. Account changes, gate authorization and purchases are unnecessary for these checks.
```

## Version History

| Version | Package notes | Status |
|---|---|---|
| 1.7.0 | Import in the tile menu and as a logo button, profile import with a choice of playlists and likes, "On disk" marks, footer waveform on playlist pages | Unreleased draft |
| 1.6.0 | SoundCloud tab controls, mutual pause, desktop Skip track, job progress, store search, optional SoundCloud gate approval and localized toolbar and welcome pages | Unreleased draft |

Earlier 1.4.x draft notes are preserved in Git history. Check the dashboard
for actual submission and publication history.

## Review risk notes

- Social actions are enabled by default. Comments may be posted without
  individual confirmation of recipient and text. Review this behavior and
  the separate, optional SoundCloud grant before submission.
- The Chrome archive omits the development key. The desktop already includes
  store ID `ndimmdooibgcajgnoncdnckolhlmnnkb` in `dj_digger/webext/register.py`.
  Verify the existing item and availability of a compatible desktop build.
- Build with `python3 scripts/package_extension.py`. The candidate is
  `dist/extension/dj-digger-chrome-1.7.0.zip`. The release workflow can submit
  packages. Listing text, privacy answers and screenshots require separate
  dashboard updates.

## Rejection History

Record confirmed dashboard decisions here.
