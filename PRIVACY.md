# Privacy policy for the DJ Digger desktop app and browser extension

Updated 2026-12-28. Includes extension 1.7.0 (unreleased).

DJ Digger keeps your music library on your computer. The optional extension
connects your browser to the desktop app on that computer. It can also control
SoundCloud playback without the desktop app.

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
  job progress and pending gate counts locally. A random ID in the player
  snapshot ties a seek from the toolbar to the current playback. Starting
  the same track again gives it a new ID. You can control playback,
  cancel a job or answer a gate prompt in the toolbar. Next advances playback.
  Skip track uses a one-time queue token to mark the current track skipped in
  the source playlist on this computer and advance. You can undo that mark in
  the app. A SoundCloud page cannot issue Skip or arbitrary desktop commands.
- **Import.** Opening the toolbar checks your active tab's URL for a supported
  playlist or profile. You can also import from a playlist or profile page and
  a playlist tile's menu, or use the SoundCloud page or link context menu, which
  also supports tracks. For a profile the app reads its playlists from SoundCloud
  and asks you which to import. Likes are read only if you tick them.
  Import sends the canonical SoundCloud URL without query or fragment to
  the app, with a local date and request ID for imports through the toolbar or page button. Open and Import can start the
  registered app. Collection and refresh send requests to SoundCloud.
- **"On disk" marks.** Off until you turn them on in Preferences → Accounts.
  While they are on and the app runs, the extension sends it the addresses of the tracks shown on your open
  SoundCloud pages, and the app answers which of them have a file on this
  computer. The app and the extension send this nowhere and do not store it.
  The marks are drawn on SoundCloud's page, though. We hide them from the page
  as far as browsers allow, but a page made for it can still read them in
  current Chrome, so SoundCloud could find out which tracks you have.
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

Undo reposts is a separate desktop command. The app checks the account and
complete repost list with SoundCloud, then removes only the selected tracks this
account has reposted. It rechecks the account before each removal and reads the
list again at the end. It stops at the first error and never automatically
repeats an uncertain removal. The lists stay in memory, and the titles and links
of the affected tracks appear in the app's Messages until it closes. Downloads
do not read your repost list.

## Downloads and store activity

The app can open temporary tabs or windows. Chromium can also run Hypeddit
steps in hidden frames. The Firefox package omits the offscreen permission.
The extension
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
  artist, title and version to Bandcamp and Beatport in your browser, also
  the artist its release names. When Bandcamp lists a shop on the label's
  own domain, the desktop asks that address where it forwards to, without
  cookies or account credentials. The desktop asks by default and lets you change that preference. Search reads
  product details and artwork links. When you review results, the desktop
  can request covers directly from f4.bcbits.com or geo-media.beatport.com.
  The image host receives your IP address and the requested image path.
  The desktop sends no cookies or account credentials and keeps the image
  bytes in memory only. Adding to a cart is a separate action.
- **Free Bandcamp files.** When a track's Bandcamp page offers it as a free
  download without an email, the desktop fetches that file from Bandcamp
  and bcbits.com, without your cookies, name or email.
- **Carts.** The extension handles product IDs, prices, currencies, cart
  contents and indicators such as Beatport's previous purchase warning.
  A requested addition sends the product and applicable price to the store
  using your browser session. The app checks the product, price and cart,
  and does not retry an uncertain addition automatically. Automation blocks
  known checkout and payment routes and does not enter payment details or
  place orders. Once a cart is handed over, you control it.

## Playlist files and YouTube links

**CSV files.** The desktop reads Spotify, TIDAL, YouTube and YouTube Music
playlist files locally without signing in to those providers. Imported rows
stay in your library. Store searches can use information from these files.
Neither CSV import nor a YouTube connection requires the extension.

**Optional YouTube connection.** DJ Digger uses YouTube API Services for
YouTube and YouTube Music playlist links. By using this feature you agree
to the [YouTube Terms of Service](https://www.youtube.com/t/terms).
The [Google Privacy Policy](https://policies.google.com/privacy) describes
how Google handles your data.

- **Connect.** If a desktop OAuth client is configured locally, you can
  choose **Connect YouTube** in the Library menu or when importing a link.
  If you continue, Google handles sign-in and consent in your browser.
  The desktop requests read-only YouTube account access (`youtube.readonly`).
  It receives an authorization code on this computer and exchanges it with
  Google for an access token.
- **Import and refresh.** When you request either action, the desktop sends
  the token, playlist ID and video IDs to the YouTube Data API. It checks
  visibility and availability and reads public or unlisted playlists to
  show the playlist title, video order, titles, channels, durations and links.
  YouTube mode checks video descriptions for shop links without visiting
  them. YouTube Music mode skips descriptions. The app does not search
  stores or export summaries for API tracks, stream or download YouTube
  media, or change your YouTube playlists. Opening a video takes you to
  YouTube or YouTube Music in your browser.
- **Disconnect.** The desktop keeps the token and retrieved playlist data
  in memory only, until you disconnect, quit or the token expires (at most one
  hour). It discards refresh tokens. **Disconnect YouTube** in the Library
  menu clears the session and requests revocation from Google once. If that
  request fails, the local session still ends. Quitting or letting the
  session expire does not revoke consent. You can revoke access directly
  in [Google security settings](https://security.google.com/settings/security/permissions).
- **Saved choices.** Disconnecting or revoking access leaves the normalized
  playlist link you supplied, import mode, timestamps, custom names, statuses,
  local additions and removals, and file assignments on this computer.
  DJ Digger uses SHA-256 hashes of video IDs to match your choices when you
  reconnect and refresh. Remove a saved playlist in the app to delete its
  library entry. Some choices can survive deletion as described below.

## Local file recognition

DJ Digger scans configured music folders in the background. It stores file metadata and
audio fingerprints locally in the library database. It never fingerprints SoundCloud streams.
Online identification is off by default. Setting `DJ_DIGGER_ACOUSTID_KEY` enables AcoustID
lookups for local files without ISRCs. This sends a fingerprint, duration and application key
to AcoustID. DJ Digger can then look up a recording ID on MusicBrainz. Audio files, paths
and playlist names stay local. The resulting recording details are cached with the file.
Unset the variable to stop future requests.

## Other connections

Native Messaging uses an installed local relay and an authenticated connection
to the app. The relay does not upload data. The desktop makes its own network
requests, including for SoundCloud media, linked sites and downloads.
When you play a track that SoundCloud protects with DRM, the Chromium extension opens
SoundCloud's own embeddable player for it in a hidden page. The player contacts
SoundCloud from your browser, as on any website that embeds it. The extension
receives only the playback state and position and passes them to the app.
Desktop update checks contact GitHub. They run daily by default and can be
disabled in Preferences. Installing an update can contact GitHub or PyPI.

**Find in stores** sends the selected artist and title to the search service you
choose, such as Spotify or Bandcamp, through your browser. A requested
Beatport playlist transfer saves a text file locally and sends the playlist
name and accepted track titles and artists to Soundiiz. On success, the app
tries to copy the track list to your clipboard and open the review page.

Links to [the project website](https://djdigger.app/) and its download page, the
GitHub repository, or Instagram open those sites when you choose them. The website
has its own privacy notice.

## Retention and deletion

- The extension keeps temporary player lookups in memory. Browser session
  storage holds work tab, window and download IDs, connection status, desktop
  player and job snapshots, the last controlled tab ID and the selected player
  source. This ends with the browser session. The extension does not sync these
  records. Browser history, cookies, site permissions and provider records are
  separate.
- The desktop retains its library, status decisions, search results, preferences,
  credentials and downloads locally across sessions without a general expiry.
  Logs and audio analysis reports can contain file names and paths.
  A negative store decision suppresses automatic search for 30 days and can
  remain stored afterward.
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
  The app has no single command to erase all local data or backups.
  See [desktop retention and deletion](PROJECT_SPECIFICATION.md#12-privacy-lifecycle-and-retention)
  for details.

## Contact

Send privacy questions and data requests to [fbialogrecki@gmail.com](mailto:fbialogrecki@gmail.com).
