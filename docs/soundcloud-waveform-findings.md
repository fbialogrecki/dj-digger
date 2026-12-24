# SoundCloud waveform and footer seek bar — findings (t_0bdab2f5)

Status 2026-12-02: **evidence collected in the user's signed-in Chrome** (Polish UI; no consent
dialog was shown and none was answered by the agent). The probes ran as page scripts in the
**main world** via Claude in Chrome, not in the extension's isolated world. Two public tracks and
one track station were played briefly and Next was pressed once, so the account's listening
history may show them. No playlist, like, follow or setting was touched. Only structure, counts,
ARIA values and same/different-element flags were recorded, with no names, cookies or full HTML.
The isolated-world reach into the same-origin iframe is verified offline
(`tests/test_webext_soundcloud_waveform.py`) and in the live acceptance run below.

## Two layouts at the same time

SoundCloud serves **two different DOMs** to the same signed-in account:

| Page | Layout | Where the hero lives |
| --- | --- | --- |
| Track page `/<user>/<track>` | New MUI layout ("webi", `v2_layout`) | A **same-origin** `iframe#__WEBI_IFRAME_PRELOADED__.webiIframe` (no `sandbox`) at `/n/<user>/<track>?…embedded…`, filling the viewport under the header. The top document has no `.fullHero`, no `.listenEngagement__actions`. |
| Station `/stations/track/<user>/<track>` → redirects to `/discover/sets/track-stations:<id>` | Classic layout | Top document: `.systemPlaylistHero.fullHero`. The webi iframe stays in the DOM but hidden. |

The footer `.playControls` is always the classic one in the **top document**, for both layouts.
The logged-out capture of 2026-11-30 saw the classic layout on a track page, so which layout a
track page gets is account/experiment dependent and must be detected, not assumed.

## Footer (both layouts)

`.playControls .playbackTimeline.is-scrubbable.has-sound` contains `__timePassed`,
`.playbackTimeline__progressWrapper[role=progressbar]` (`aria-valuenow`/`aria-valuemax` in
**whole seconds**, e.g. 3647 for a 3 648 000 ms track), `__progressBackground`, `__progressBar`,
`__progressHandle`, `__duration`. Geometry seen: 520×24 px. `.volume__sliderWrapper[role=slider]`
is volume. Identity of the playing sound: `a.playbackSoundBadge__titleLink` (`/<user>/<track>`).
`.playControl.playing` while playing. The footer keeps the **previously loaded** sound after page
navigation until Play is pressed on the new page (seen: footer 281 s / another track while the
page showed a 7070 s track).

## Track page, new layout (iframe)

- Waveform: `div[role=slider][tabindex=0]` with `aria-valuenow`/`aria-valuemax` in
  **milliseconds** and `aria-valuetext` (`0:04`), 784×130 px. Inside it an
  `svg[aria-hidden=true][viewBox="0 0 784 130"][preserveAspectRatio=none]`:
  `defs` with two `clipPath`s `#waveform-progress-<react-id>-played|-unplayed`, then
  `g` → three `g` layers of **261 `rect` bars each** (`width=2`, step 3, `x`, `y`, `height`
  attributes; heights 6.7–58.9) filled with `--mui-palette-contrast-light|contrastText|dark`,
  plus one `g` with a single rect (cursor/progress).
- **The shape is readable as plain attributes** (`rect` `height`) from the same-origin document;
  no pixels, canvas or new request needed.
- Hashed class names (`mui-xxxxxx`) carry no meaning; the stable hooks are `role=slider`,
  the `waveform-progress-…` clipPath ids, and the iframe id/class.
- Same moment, playing: slider `aria-valuenow` 4218 ms / max 7 070 041 ms; footer progressbar
  4 / 7070 s, `__timePassed` 0:04, `__duration` 1:57:50, `titleLink` path == page path.
  Identity check that held: iframe `location.pathname === "/n" + top location.pathname` and
  footer `titleLink` path === top path.
- Scrolling: the scroller is `#navigation-shell-right-side-container` **inside the iframe**
  (the top document does not scroll). The slider simply scrolls out (top −11 px at 150 px
  scrolled); there is no sticky copy.
- **SPA A→B** (clicking a track link inside the iframe): the top URL changes at once, the iframe
  element and its document stay the same, but for ~0.5–0.75 s the **old slider with A's values
  and bars is still in the DOM**; then it is replaced by a new element with B's values. The footer
  keeps playing A until Play is pressed on B, then switches immediately (identity first, then
  `aria-valuenow`).

## Station page, classic layout (top document)

- `.fullHero__waveform > .waveformWrapper > .waveformWrapper__waveform > .waveform.loaded`
  (`.playing` added while the hero's sound plays) > `.waveform__layer.waveform__scene` with three
  `canvas.g-box-full.sceneLayer` (784×100, CSS 784×100; the middle one is
  `.waveformCommentsNode`). Then comment placeholder/popover nodes.
- Canvas 1 (bars) is readable with `getImageData` (not tainted); the comments canvas throws
  `SecurityError` (cross-origin avatars). Copying canvas 1 with `drawImage` needs no request.
- Hero identity: `a.fullHero__titleTextText` (`/<user>/<track>`, the **station seed**) and
  `a.sc-button-play.playButton` (= page URL).
- After Play on the hero: same hero, waveform and canvas elements; `.waveform.loaded.playing`;
  hero title == footer `titleLink`.
- **After Next in the station**, the footer switches to track C at once, but the hero title stays
  the seed A, the `.waveform` element is **replaced** and loses `.playing`. The hero waveform is
  the seed's, not the current station track's. A footer decoration must therefore require
  `hero title path === footer titleLink path` **and** `.waveform.playing`.
- Scrolling: the top document scrolls; the hero is `position: relative`, header 46 px. The
  waveform leaves view between 200 and 400 px scrolled (top 66 → −134).

## Live check of the script's exact selectors (read-only, no Play)

On a signed-in new-layout track page, every selector `soundcloud.js` uses matched exactly once:
`.playControls`, the progressbar, `a.playbackSoundBadge__titleLink`, one visible
`iframe.webiIframe` at `/n` + the top path, and one `[role=slider]` whose svg has the
`waveform-progress-` clipPaths (viewBox 784×130, 261 rects in the first layer). The progress
wrapper is `position: relative`, 519×24 px, colour white. Its three children are
`position: absolute` with `z-index: auto`, so the inserted canvas (also absolute, first child)
paints under the native line and handle. The footer then held another track, so the script
would correctly not decorate.

## Live acceptance with the unpacked build (t_7596e866)

On 2026-12-02 the owner's signed-in Chromium had the extension (same ID, unpacked) pointed at this
work tree with the owner's consent; the content script then ran in its real isolated world. Checks
read the page from the main world and clicked like a user. Public tracks only; afterwards the
player was paused and the unpacked path was restored.

| Step | Result |
| --- | --- |
| New layout, track A playing, hero in view | no copy |
| Iframe scroller at 600 px (slider out of view) | copy drawn (521×24, `pointer-events: none`, `aria-hidden`, opacity 0.4); screenshot shows bars |
| Native click at 50 % of the bar | `aria-valuenow` 107 / 213 |
| Scroll back to 0 | copy removed |
| SPA click to track B, footer still A | no copy for 2 s |
| Play B, scroll out | **first run: no copy** (see below); after the fix: B's copy drawn |
| History back to A, footer plays B | no copy |
| Classic station, hero playing, in view / half under header / 400 px | none / none / copy |
| Next in the station (footer ≠ seed) | no copy for 2 s |

**Defect found live and fixed:** after an SPA change the new layout keeps the previous page mounted
under `display: none` (its slider still with A's 214 s), so there were two sliders and the
uniqueness check refused for every later track. Hidden sliders are now skipped
(`getClientRects().length`), and the offline fixture keeps the old page hidden the same way.

## Consequences

- t_a7712da9 is implemented on this evidence (`soundcloud.js`, spec §10.3): a decorator can take the bars from SVG `rect` heights (new layout)
  or a `drawImage` copy of the bars canvas (classic), show them only while hero identity ==
  footer identity and the hero is out of view, and drop them on any URL change before the new
  slider appears (the 0.5 s stale window above).
- **The new layout's add-to-playlist dialog is the classic modal.** Inspected live (read-only, no row clicked):
  the page iframe's `button[aria-label="Dodaj do playlisty"]` (MUI, no `aria-haspopup`; a script `.click()` also
  opens it) opens `.modal > .addToPlaylist .addToPlaylistTabs` in the **top document**, with
  `li.addToPlaylistList__item`, `a.addToPlaylistItem__titleLink`, `button.addToPlaylistButton` and
  `button.modal__closeButton`. Row states match the classic capture: unselected label `Dodaj do playlisty` with
  empty `title`/`aria-label`; a member row `sc-button-selected`, label `Dodano`, `title`/`aria-label` `Usuń`. The
  list loads `/users/<id>/playlists` in pages of 10 (30 rows seen, no more on scroll) and `Filtruj playlisty`
  filters only loaded rows. Before the fix `playlist.writeTrack` (Send to sync) and removal looked only for the
  classic opener, so both failed on this account; they now use the frame's opener (offline-verified only).
- **Language-neutral hooks (read-only, 2026-12-02 night).** The frame's "+" has no `data-testid` (none in the
  frame document); its svg has one path `M12 3.75V12M12 12V20.25M12 12H3.75M12 12H20.25`, and both elements with
  that path were add-to-playlist buttons (one visible). Panel rows had no `aria-pressed`. All 30 loaded rows,
  including 9 private playlists (`.addToPlaylistItem__private`), link a plain `/<user>/sets/<name>` without a
  share token. The panel was opened and closed; no row was clicked.

## Playlist pages (2026-12-24, signed out, throwaway profile, public pages)

- The classic playlist page has a `.fullHero` without `a.fullHero__titleTextText`; the playing row is `.trackItem.active`
  (gone on pause), and its link and the footer's both carry `?in=<user>/sets/<name>`.
- Play adds `.playing` to the first track's `.waveform.loaded`. Next and the natural end replace the element in the same
  tick as the active row and the footer; the new one becomes `.loaded` without `.playing`.
- An element scrolled away gets no canvas until it is on screen. One placed at a fixed position in the window is drawn in
  about 1.5 s. The real extension then showed the waveform after Play and after two Nexts with the hero out of view,
  and dropped it on pause.
- Signed-in playlist pages, and a new layout for them, were not looked at.
