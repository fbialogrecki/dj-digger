# dj-digger website

The project site: static [Astro](https://astro.build) pages, plain CSS, no UI framework
and no runtime dependencies. One idea carries it: the site is a record. The vinyl from
the app icon, seen from straight above, turns as the page scrolls, and can be grabbed
and turned to scroll it.

```bash
cd site
npm install
npm run dev       # http://localhost:4321/
npm run build     # static files in site/dist/
npm run preview   # serve the build
```

Node 22.23.4 or newer (Astro's minimum).

## Pages

| Path | File | Role |
| --- | --- | --- |
| `/` | `src/pages/[...lang]/index.astro` | What it is, the player, the pinned three-step scene (Collect, Decide, Buy or download), the app and the extension, trust, download |
| `/app/` | `src/pages/[...lang]/app.astro` | The desktop app, section by section, each with a crop of the real window |
| `/extension/` | `src/pages/[...lang]/extension.astro` | The browser extension (Chrome, Edge and Brave), permissions, privacy |
| `/download/` | `src/pages/[...lang]/download.astro` | One box with a tab per system (the visitor's first), checksums, then the extension |
| `/about/` | `src/pages/[...lang]/about.astro` | How it is built, and the credits (`#credits`). `/liner-notes/` redirects here (301, `firebase.json`) |
| `/privacy/`, `/terms/` | `src/pages/[...policy].astro` | Website privacy, consent choices, terms of use and third-party licences in all seven languages |
| `/faq/` | `src/pages/[...lang]/faq.astro` | Questions and answers (English, German, Polish) |
| `/guides/…/` | `src/pages/guides/*.astro` | SoundCloud to rekordbox and where to buy a SoundCloud track (English, German, Polish); Hypeddit gates, organizing downloads and FLAC vs WAV for DJs (English) |
| `/llms.txt` | `src/pages/llms.txt.js` | A plain-text map of the site for language models |
| 404 | `src/pages/404.astro` | One sentence and the way home |

Every page but the 404, the questions and the guides exists in all the app's languages, under the
language's code: `src/pages/[...lang]/app.astro` is `/app/`, `/de/app/`, and so on for `es`, `fr`, `it`,
`pl`, `ru`. A guide is an article of its own per language (`src/pages/de/guides/…`).
`src/i18n/pages.mjs` lists every page and the languages it exists in; the hreflang links, the
language switcher, the footer, the sitemap and `scripts/check-languages.mjs` all read it, so a new
page or translation is added there. Pages carry schema.org JSON-LD from `Base.astro`; a guide passes
`article={{ published }}` to be described as an article.

`blueprint/blueprint.md` is the agreed structure: pages, sections, their order and
purpose. Only describe features that ship; `PROJECT_SPECIFICATION.md`, `README.md` and
`CHANGELOG.md` at the released commit are the source of truth.

## How it is put together

- **`site.config.mjs`** holds the public address (`SITE_URL`), the repository links,
  and the public release version supplied by CI (local preview defaults to `pyproject.toml`). Download links are composed from that
  version (`asset("windows-x64-test.exe")`), never typed by hand.
- **`src/layouts/Base.astro`** is every page's shell: head and SEO, the one-line
  header (App, Extension, About, Download, GitHub, language, theme; a Menu disclosure
  on narrow screens), the deck (the record) beside the text, the full-width
  footer under both (three labelled columns of plain links), and the one lightbox `<dialog>`
  every `<Shot>` opens in; on phones the lightbox shows the picture at the size it was taken and
  pans. The analytics consent box sits under the header, above the page, centred. A page
  passes `title`, `description` and `label` (which colours its record label takes:
  `home`, `app`, `extension`, `download`, `about`).
- **Sections.** A page is a list of sections, each a `<Track id title heading>`, with
  no numbers and no overline labels. The first is its hero: `<Track hero …>` renders
  an `h1`, and `<Track hero sub …>` is the quieter opening of every page but the
  landing page. Sections are parted by space, not rules. The `h1` alone is set in condensed
  capitals; `h2` is sentence case. The deck is sticky inside the page grid, so the record stops
  where the text ends and the footer runs under it. On wide screens the record is large and a
  little under half of it is tucked past the window's right edge (`--disc`, `--hidden`).
- **`src/components/Record.astro`** draws the record as inline SVG. Its radial code comes from the same
  seeded generator as `scripts/app_icon.py`.
- **`src/scripts/deck.js`** lets the record be grabbed and turned (the page scrolls by
  the same share of its length, all the way to the footer), runs the Copy buttons and
  the theme button, and is the fallback where CSS scroll-driven animations are missing.
  `lightbox.js` opens shots larger, `player.js` runs the player, `seeded.js` is the
  records' seeded generator (build time), and `src/scripts/boot.js` runs in the head.
- **Content security policy.** Every page carries one (`security.csp` in
  `astro.config.mjs`): bundled scripts and styles are allowed by hash; a measurement-enabled build also permits the Google tag script and analytics endpoints, and `firebase.json` adds the header-only directives. So no `style="…"`
  attributes and no `is:inline` scripts in pages; the one script that must run before
  first paint is `src/scripts/boot.js`, allowed by its own hash.
- **Motion** is CSS first: `animation-timeline: scroll()` turns the disc; the spin-up on each load is keyframes. Going
  to another page turns the record over with a cross-document view transition: the disc
  flips over its spindle. Everything is off under
  `prefers-reduced-motion`, and the page is complete without JavaScript.

## Languages

The site speaks the app's seven languages, English at the root. `src/i18n/index.mjs`
lists them and maps paths between them; `src/i18n/<code>.json` holds the layout's and
components' strings (header, footer, Copy, the extension's data-flow diagram) and, under
`pages`, the text of every page in `src/pages/[...lang]/`, named by section. The page itself is written
once: `pageIn` in `src/i18n/page.mjs` gives it `t` (its text), `to("/app/")` (a link in its language)
and `shot("crops/cart")` (its language's screenshot from `src/assets/screenshots/<code>/`; the extension
panel and the player are shared, as the extension's shots are English only). In a sentence shown with
`<Text>`, `*stars*` mark the words set in bold, or in the element named by `as`; a language that puts
them in quotation marks instead has no stars. Text is escaped, so it carries no HTML. Name the app's buttons and dialogs as the app's
catalog does (`dj_digger/gui/translations/<code>.ts`).

`npm run build` runs `scripts/check-languages.mjs`: every translation listed in the route registry must have
the English page's section ids (in order), pictures and commands, the right `lang` and links that stay in
its language, and every language's JSON the same keys as English, none empty but the two it names, with stars in pairs. So new
text on a shared page goes into all seven files (three for the questions). After building,
run `python3 scripts/check-seo.py` from this directory to verify canonical URLs, the sitemap,
language clusters, metadata, structured data and internal links. The Hosting workflow runs this check before deployment.

The header's language switcher works without a script. Each page names its other
languages in `hreflang` links, and the sitemap lists them too. Direct links retain their language. Only the bare homepage honors a previously
selected language (`localStorage.djdLang`). A first visit always keeps the requested URL.

## Page kit

Shared pieces live in `src/styles/global.css` and `src/components/`. Use them before
writing page-specific CSS; put what is truly page-specific in the page's own `<style>`.

| Piece | Use |
| --- | --- |
| `<Track id title heading? hero? sub?>` | A section with its heading; no numbers, no overline |
| `<Shot src alt full? eager? wide?>` | A real screenshot or crop, always whole at its own shape. `wide` (one main window shot per page) shows the window's top-left corner, larger, on phones. A click opens it larger in the lightbox: `full` (the whole-window shot it was cut from) or the same image. Without a script it is a link to that image (WebP, up to 2560 px) |
| `<Code code label?>` | A command with a Copy key |
| `<Loop>` | The player, recreated in HTML: cover with the track's artwork, title, waveform and transport; no audio (one per page) |
| `<Icon name weight?>` | A [Phosphor](https://phosphoricons.com) icon inlined at build time, `aria-hidden`, 1.15em; `weight` is `regular` (default), `thin`, `light`, `bold`, `fill` or `duotone` |
| `.lede`, `.copy` | Opening paragraph, body paragraph |
| `.stack` | Vertical rhythm between children |
| `.movement` | A sub-point inside a track: `h3`, text, usually a shot |
| `.ticks` | A short list of facts |
| `.cta`, `.button`, `.button.primary`, `.button.compact`, `.button.icon-only` | Actions, drawn as the player's keys: mono uppercase label after an icon (`<a class="button primary"><Icon name="download-simple" />Download</a>`). One magenta primary per screen; the rest are dark keys whose blue edge lights on hover and focus. `compact` is the small key (Copy, header, player); `icon-only` needs an `aria-label`. No text-link style: a link is a button, or plain in running text |
| `.with-shot` | Text with a small upright shot beside it |
| `.cards`, `.card` | A few parallel items |
| `.spec` | Label and value pairs (`dl`) |
| `.table` | A scrollable wrapper around a `table` |
| `.facts` | A row of short facts with a dot each |
| `kbd`, `.sr` | A key; text for screen readers only |

Colours are the app's dark and light themes and its magenta-blue waveform pair. The
site follows the system's theme; the header button switches it and remembers the
choice (`localStorage`, restored by `boot.js` before first paint). Switching back to the
system's own theme forgets the choice, so the site follows the system again. Every colour token
is one `light-dark()` value in `global.css`, so a new colour needs both sides there.
Text uses `--fg`, `--muted` and `--accent` only, which keep WCAG AA contrast on `--bg`
and `--panel` in both themes; `--neon-foot` and `--neon-top` are never text, but keep 3:1 as
strokes in the diagrams in both themes. A control's edge is `--control` (3:1 on `--bg`).

Sizes come from scales in `global.css`, not from hand-picked values: type `--fs-xs` to `--fs-xl`
(12, 14, 16, 20, 25 px on a 16 px root; the `h1` and `h2` clamps above them), spacing `--s-1` to
`--s-9` (4 to 96 px on a 4 px grid), radii `--r-key` (4, the player's keys), `--r-card` (12:
cards, shots, code) and `--r-menu` (16: menus and the lightbox), `--target` (44 px, the smallest
thing to tap) and one overlay shadow, `--overlay`. A page's own `<style>` uses the same tokens.

## Images, the player and its music

The screenshots come from one script, run on the release the site describes, so the site
never shows an interface that has not shipped. In an extracted `git archive` of the release
tag (with this branch's `scripts/site_screenshots.py` copied in, if the tag predates it), from
its root:

```bash
uv run --extra gui --extra analyze python scripts/site_screenshots.py --track PATH [lang]
```

`PATH` (or `DJD_SITE_TRACK`) is the MP3 of "Drift Away" by JMHBM, the demo track that plays in
the screenshots. The script never downloads it. It runs the real app against an isolated demo
profile in a new private folder, which it makes in the system's temporary directory for each run
and removes at the end. The folder's random name shows in the paths of the Connect browser
dialog. The run stops with a message naming the cause when the window or the panel no longer
matches the script, such as a renamed QML item, a script error in the panel or an empty label,
and `tests/test_site_screenshots.py` checks the same names offline. It writes, under
`site/src/assets/` of that tree (copy them back here):

- `screenshots/*.png`: eight whole windows at 2x and the extension panel (playing, and
  during a cart job); `screenshots/crops/*.png`: tight crops of those windows.

With a language code (`de`, `es`, `fr`, `it`, `pl`, `ru`) the app runs in that language and
only its window shots and crops are written, to `screenshots/<code>/`. The extension is
translated as well, and every page of the site shows the same English panel, so only an English
run shoots the panels.
Nothing there is drawn by hand. "Drift Away" is by JMHBM (Johnathon M. Horner, Beat Mekanik),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), via
[Free Music Archive](https://freemusicarchive.org/music/beat-mekanik/single/drift-away/); the
About page credits it.

The player (`<Loop>`) is not a recording: it recreates the app's player in HTML and SVG,
showing "Mathilde Fernandez - Temple Sourire (Strenx & Lezguy Edit)" by Strenx & Lezguy, used
with the artists' permission, as the app shows a SoundCloud track: its artwork on the record's
label and the title as SoundCloud writes it (no artist line under it). `src/assets/player/temple-sourire.json`
(title, duration, the permalink and SoundCloud's waveform samples scaled to 0-1) and
`temple-sourire.jpg` (the `t500x500` artwork) were taken once from the public track page
(`artwork_url`, `waveform_url`); the site serves both itself and requests nothing from SoundCloud.
There is no audio: the playhead only runs over the track's duration. SoundCloud gives no BPM or
key for the track, so there are no chips and no kick light. The About page credits it.

`uv run --extra gui --with fonttools --with brotli python scripts/site_og.py` redraws
`public/og.png`, the preview card, from the app icon's own drawing routine.

Fonts are Archivo and JetBrains Mono, with Cyrillic from Roboto Flex (Archivo has none; it has the
same width and weight axes), all SIL Open Font License (texts beside them in `src/assets/fonts/`).
They are subset to Latin, Latin Extended-A and Cyrillic, split by `unicode-range` so a page
downloads only the files its letters need, and served from this site. Icons are
[Phosphor Icons](https://github.com/phosphor-icons/core) (`@phosphor-icons/core` 2.1.1,
MIT License, © 2023 Phosphor Icons), inlined into the pages at build time.

## Deploy

Firebase Hosting serves `site/dist` (`firebase.json` in the repository root).
`.github/workflows/site.yml` builds and deploys when a release is published or by
manual dispatch; setup and manual deployment are in
[docs/site-deployment.md](../docs/site-deployment.md). The site also serves
`public/install.sh`, the Linux install script.
