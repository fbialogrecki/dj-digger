# Privacy policy for the dj-digger browser extension

Updated 2026-12-18 for extension 1.6.0 (unreleased).

The extension connects your browser to DJ Digger on the same computer. It can
also control SoundCloud playback without the desktop app. This policy covers
the extension and explains what the desktop does with the data they exchange.

The extension has no analytics, advertising or developer-operated backend.
It does not sell personal data or use it for profiling, credit decisions or
lending. Websites you visit and services you use receive requests as described
below. They can see your IP address and ordinary request information and may
associate actions with your signed-in account. Their own privacy policies apply.

## SoundCloud pages and the toolbar

- **Playback.** A bundled script on `https://soundcloud.com` observes the
  player, including track changes and playback starts. It can copy the page's
  waveform to the footer on that page. The toolbar checks eligible SoundCloud
  tabs, including paused ones, for the current player, title, artist, artwork,
  timing and available controls. It can operate previous, play/pause, next and
  seek directly on the selected page. These actions affect SoundCloud playback.
  The extension excludes its automation tabs from these controls.
- **Cover art.** When showing a browser track, the toolbar may request its
  public thumbnail from `i1.sndcdn.com`. This reveals the artwork identifier
  to SoundCloud's CDN. The request omits cookies and referrer, bypasses the
  browser cache and refuses redirects. The desktop supplies its own player
  thumbnail and can supply a fallback from the picture you chose locally.
- **Mutual pause.** Enabled by default in desktop preferences, this works
  even with the toolbar closed. A playback-start signal prompts the extension
  to check the tab and player. A newer audible start can pause the desktop,
  and a desktop start can pause older playback in SoundCloud tabs. Neither
  source resumes automatically. The extension sends the desktop a pause command
  tied to its own playback session, without the browser track or tab details.
  It keeps no listening history.
- **Desktop controls.** The app shares current player and appearance settings,
  job progress and pending gate counts locally. You can control playback,
  cancel a job or answer a gate prompt in the toolbar. Next advances playback.
  Skip track uses a one-time queue token to mark the current track skipped in
  the source playlist on this computer and advance. You can undo that mark in
  the app. A SoundCloud page cannot issue Skip or arbitrary desktop commands.
- **Import.** Opening the toolbar checks your active tab's URL for a supported
  playlist or profile. You can also import from a playlist header or tile, or
  use the SoundCloud page or link context menu, which also supports tracks.
  Import sends the canonical SoundCloud URL without query or fragment to
  the app, with a local date and request ID for imports through the toolbar or page button. Open and Import can start the
  registered app. Collection and refresh send requests to SoundCloud.
- **Quick add.** After you add a track through SoundCloud's playlist panel,
  the script remembers the playlist name and address in that page until
  reload or close. It can reuse that choice on your next add and offers a
  way to change it. A playlist change can send its URL to an already running
  app to refresh that saved playlist.

## Sign-in and changes to your account

For desktop SoundCloud sign-in, the extension reads the `oauth_token` cookie
and passes it through Native Messaging to the local app. The app stores the
token in the system keyring or a private file and uses it with SoundCloud.
The only other direct cookie operation removes Hypeddit's `filedownloading`
flag between downloads. The extension does not fill passwords.

You can keep additions local, ask each time or sync to owned SoundCloud
playlists automatically. For a remote addition or confirmed removal the app
can send the ordered track IDs to SoundCloud. For creation or a supported
fallback, the extension checks the browser account against the app's account
and uses SoundCloud's playlist form in a temporary track tab. Creation sends
the chosen name and visibility. Local audio files stay local.

Repost review is a separate desktop function. The app checks the account and
complete repost list with SoundCloud. It rechecks consent and the account
before each selected removal and verifies the result. It stops on an incomplete
list and never automatically repeats an uncertain removal. Batch comparisons
stay in memory. Even with **Always**, newly observed reposts require your
choice because current gates cannot prove which ones they caused.

## Downloads and store activity

The app can open temporary tabs, windows or hidden frames. The extension
reads page content, navigation and response information to carry out the
following steps and return results to the app. Provider sign-in windows and
file hosts can have different addresses from the gate itself.

- **Download gates.** Hypeddit (including hypd.it), Droploud and GateRush
  may receive your configured name, email and comments. A gate may share
  submitted details with the artist. Turning off social actions still allows
  email-only steps. With **Allow social actions** enabled (the desktop
  default), steps can include follows, likes, reposts, saves, comments and
  account connections. A comment may be selected from the app's list and
  posted without a separate prompt for each message or recipient. Some steps
  simply register a click with the gate. Others use your signed-in accounts,
  including SoundCloud, Spotify, Deezer, Apple Music or Threads. Previous
  authorization can let a gate act without a new prompt.
- **Optional SoundCloud approval.** Granting separate access to
  `secure.soundcloud.com` in the toolbar or welcome page lets the extension
  press Allow for GateRush or Droploud while social actions are enabled.
  It verifies the gate's navigation, authorization request and form in its
  own tab. SoundCloud can then send the gate an authorization code for the
  account signed in to the browser. Leave this permission off for manual
  approval. You can revoke site access in extension settings. To withdraw
  an existing grant to a gate, review connected applications at the provider.
- **Downloads.** The extension compares new download URLs and referrers with
  its work tabs. It reports attributed downloads, including safety status and
  completed file paths, to the app. After the app copies the file to your
  crate folder, the extension attempts to remove the browser copy and its
  download history entry. Unmatched downloads are ignored.
- **Store search.** Manual searches and searches after import can send
  artist, title and version to Bandcamp and Beatport in your browser. The
  desktop asks by default and lets you change that preference. Search reads
  product details and artwork links. When you review results, the desktop
  can request covers directly from f4.bcbits.com or geo-media.beatport.com.
  The image host receives your IP address and the requested image path.
  The desktop sends no cookies or account credentials and keeps the image
  bytes in memory only. Adding to a cart is a separate action.
- **Carts.** The extension handles product IDs, prices, currencies, cart
  contents and indicators such as Beatport's previous purchase warning.
  A requested addition sends the product and applicable price to the store
  using your browser session. The app checks the product, price and cart,
  and does not retry an uncertain addition automatically. Automation blocks
  known checkout and payment routes and does not enter payment details or
  place orders. Once a cart is handed over, you control it.

## Other connections

Native Messaging uses an installed local relay and an authenticated connection
to the app. The relay does not upload data. The desktop makes its own network
requests, including for SoundCloud media, linked sites and downloads.
Desktop update checks contact GitHub. They run daily by default and can be
disabled in Preferences.

**Playlist files.** The desktop reads Spotify, Tidal, YouTube and YouTube
Music CSV files locally without signing in to those providers. A separate
store search can use information from these files.

**YouTube links.** For YouTube and YouTube Music, the desktop opens Google
sign-in in your browser and requests read-only access. It sends the playlist
ID and video IDs to the YouTube Data API. The access token, API playlist
membership, titles, channels and extracted shop links stay in memory for the
session (at most one hour). YouTube mode checks descriptions for links.
Music mode omits descriptions. API tracks are excluded from store search
and summary exports. Signing out clears the session and requests revocation
once. You can also [review or revoke access at Google](https://myaccount.google.com/permissions).

The desktop can retain the normalized playlist reference you supplied, import
mode, timestamps, custom names, local decisions and file assignments. It uses
SHA-256 hashes of video IDs to match decisions after you reconnect and refresh.
Neither import method needs extension access to those providers.

Links to [the project website](https://djdigger.app/), GitHub releases and
repository, or Instagram open those sites when you choose them. The website
has its own privacy notice.

## Retention and deletion

- The extension keeps temporary player lookups in memory. Browser session
  storage holds work tab, window and download IDs, connection status, desktop
  player and job snapshots, the last controlled tab ID and the selected player
  source. This ends with the browser session. The extension does not sync these
  records. Browser history, cookies, site permissions and provider records are
  separate.
- The desktop retains its library, status decisions, search results, preferences,
  credentials and downloads locally across sessions. A negative store decision
  suppresses automatic search for 30 days and can remain stored afterward.
  An uncertain download or cart action can leave a local hold without expiry
  to prevent unintended repetition.
- Removing a playlist can leave global decisions, file links and playlist
  skips in the library. For a deleted CSV playlist with skips, the recovery
  table stores its random source ID and a hash of the provider and ordered
  track keys. The skip records retain the skipped keys. Restoring those skips
  requires your choice. Restoration or clearing the last skip removes the
  recovery entry. Local database backups from upgrades can retain older data.
- For a failed cart check or unexpected page structure, the desktop keeps up
  to ten diagnostic sets under `cart-diagnostics` in its data folder. They can
  include a note, a page copy stripped of scripts' contents, URL queries and
  email addresses, and a screenshot when available. A screenshot may show
  account or transaction details. Review diagnostics before sharing them.
- To stop browser features, disable or remove the extension. Choosing
  **Disconnect…** in Accounts removes the host registration until the next
  desktop start. Browser-only features can still work with the extension
  enabled. Sign out in the app to remove
  its saved SoundCloud login. Remove unwanted playlists in the app and manage
  saved files and diagnostics separately. Removing the extension does not
  erase desktop data, reverse website actions or revoke provider access.
  See [desktop retention and deletion](PROJECT_SPECIFICATION.md#12-privacy-lifecycle-and-retention)
  for details.

## Contact

Send privacy questions and data requests to [fbialogrecki@gmail.com](mailto:fbialogrecki@gmail.com).
