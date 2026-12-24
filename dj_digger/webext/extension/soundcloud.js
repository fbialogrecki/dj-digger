// soundcloud.js - the manifest's one static content script, on https://soundcloud.com/* top frames only.
// Adds "Import to DJ Digger" to a playlist tile's More menu, a small logo button to a playlist and a profile, and
// "On disk" marks to tracks the app has a file for. Only a trusted click hands a link to the background for import.
// Also decorates the footer seek bar with the hero's waveform (djdWave); it reads the top document and the
// new layout's same-origin page iframe, and sends nothing anywhere. Quick add reuses SoundCloud's own panel.
"use strict";
// icons/icon-32.png (a test keeps them equal): with no web_accessible_resources the page cannot load the file
const DJD_ICON = "data:image/png;base64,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";
const DJD_PAGES = new Set(["discover", "feed", "stream", "you", "search", "upload", "charts", "settings", "messages",
  "notifications", "pages", "signin", "logout", "people", "tags", "terms-of-use", "pro", "mobile", "jobs", "imprint"]);
const DJD_SET = /^\/([A-Za-z0-9_-]+)\/sets\/([A-Za-z0-9_-]+)\/?$/;
const DJD_SYSTEM_SET = /^\/discover\/sets\/(new-for-you|weekly)(?::|%3[aA])(?::|%3[aA])([A-Za-z0-9_-]+)\/?$/;
const DJD_HEADER = ".listenEngagement__actions .sc-button-group";
const DJD_PROFILE_BAR = ".userInfoBar__buttons .sc-button-group";
const DJD_PROFILE = /^\/([A-Za-z0-9_-]+)(?:\/(?:sets|tracks|albums|popular-tracks|reposts))?\/?$/;
const DJD_TILE = ".playableTile";
const DJD_ROW = ".trackItem, .trackItem__actions, .sound__soundActions";

// `href` as a plain https://soundcloud.com URL without credentials, or null.
function djdUrl(href) {
  if (typeof href !== "string" || href.length > 512) return null;
  try {
    const u = new URL(href, "https://soundcloud.com/");
    return u.origin === "https://soundcloud.com" && !u.username && !u.password ? u : null;
  } catch {
    return null;
  }
}
// Canonical playlist link from a page header or a tile's own artwork anchor.
function djdTarget(href) {
  const u = djdUrl(href);
  if (!u) return null;
  const system = DJD_SYSTEM_SET.exec(u.pathname);
  if (system) return `https://soundcloud.com/discover/sets/${system[1]}::${system[2]}`;
  const set = DJD_SET.exec(u.pathname);
  return set && !DJD_PAGES.has(set[1].toLowerCase()) ? `https://soundcloud.com/${set[1]}/sets/${set[2]}` : null;
}

// The profile a page shows, on its own page or one of its tabs, else null.
function djdProfile(href) {
  const profile = DJD_PROFILE.exec(djdUrl(href)?.pathname ?? "");
  return profile && !DJD_PAGES.has(profile[1].toLowerCase()) ? `https://soundcloud.com/${profile[1]}` : null;
}

function djdTileAnchor(tile) {
  if (!tile.matches(DJD_TILE) || tile.closest(DJD_ROW) || tile.closest("a[href]") ||
      tile.parentElement?.closest(DJD_TILE)) return null;
  const links = [...tile.querySelectorAll("a.playableTile__artworkLink[href]")].filter(
    (link) => link.closest(DJD_TILE) === tile && !link.closest(DJD_ROW),
  );
  return links.length === 1 ? links[0] : null;
}

// Footer waveform: the hero's own, already drawn waveform behind the footer seek bar while the hero is scrolled
// away and both name the same sound. Every unverified shape keeps the plain native bar (2026-12-02 captures).
const djdFirstSeen = new WeakMap();
function djdPath(href) {
  try {
    const u = new URL(href);
    return u.origin === "https://soundcloud.com" ? u.pathname : null;
  } catch {
    return null;
  }
}
function djdOne(root, selector) {
  const all = root.querySelectorAll(selector);
  return all.length === 1 ? all[0] : null;
}
// The new layout's one visible page frame, or null. contentDocument is null, never an exception, for another origin.
function djdPageFrame() {
  const frames = [...document.querySelectorAll("iframe.webiIframe")].filter((f) => f.getClientRects().length);
  return frames.length === 1 ? frames[0] : null;
}
// An SPA change leaves the previous hero mounted for a while: a source first seen under another path never counts.
function djdFresh(element) {
  if (!djdFirstSeen.has(element)) djdFirstSeen.set(element, location.pathname);
  return djdFirstSeen.get(element) === location.pathname;
}
// The path of the sound a playlist's hero waveform shows, or null while that is not proven (live 2026-12-24). The
// playing row carries `active`, and SoundCloud changes that row and puts in a new waveform element in one go, so an
// element belongs to the row that was active when it was first seen. One seen before anything played shows the first
// track, so it counts only once it is marked as playing.
const djdListWaves = new WeakMap();
function djdListWave(wave) {
  const paths = new Set([...document.querySelectorAll(".trackItem.active a.trackItem__trackTitle[href]")].map((a) => djdPath(a.href)));
  const active = paths.size === 1 ? [...paths][0] : null;
  if (!djdListWaves.has(wave)) djdListWaves.set(wave, active);
  if (djdListWaves.get(wave) === null && wave.matches(".playing")) djdListWaves.set(wave, active);
  return active && djdListWaves.get(wave) === active ? active : null;
}
function djdWaveSource(watch) {
  const controls = djdOne(document, ".playControls");
  const bar = controls && djdOne(controls, ".playbackTimeline__progressWrapper[role=progressbar]");
  const sound = djdPath(controls && djdOne(controls, "a.playbackSoundBadge__titleLink")?.href);
  const hero = document.querySelector(".fullHero");
  if (hero) {
    const wave = djdOne(document, ".fullHero .fullHero__waveform .waveform");
    if (!wave || !djdFresh(wave) || !bar || !sound || djdOne(document, ".fullHero") !== hero) return null;
    const title = djdOne(hero, "a.fullHero__titleTextText");
    // Classic layout with the track's own link (stations): the hero keeps its seed after Next, so only its playing
    // waveform counts. A playlist's hero has no such link and follows the playing track.
    if (title ? djdPath(title.href) !== sound || !wave.matches(".loaded.playing") : djdListWave(wave) !== sound) return null;
    const r = wave.getBoundingClientRect();
    const top = document.querySelector("header.header")?.getBoundingClientRect().bottom ?? 0;
    const away = r.bottom <= top || r.top >= controls.getBoundingClientRect().top;
    if (!wave.matches(".loaded")) return { bar, away: false, sleeping: away ? wave : null };
    const canvas = wave.querySelector(":scope > .waveform__scene > canvas.sceneLayer:not(.waveformCommentsNode)");
    if (!canvas?.width || !canvas.height) return null;
    return { bar, away, draw: (g, w, h) => g.drawImage(canvas, 0, 0, w, h) };
  }
  // New track-page layout: the page itself is one visible same-origin iframe at /n/<user>/<track>.
  const frame = djdPageFrame(), doc = frame?.contentDocument;
  if (!doc) return null;
  watch(doc);
  // After an SPA change the previous page stays mounted under display: none, so only a rendered slider counts.
  const sliders = [...doc.querySelectorAll("[role=slider]")].filter((s) => s.getClientRects().length &&
    s.querySelector(':scope > svg > defs > clipPath[id^="waveform-progress-"]'));
  const slider = sliders.length === 1 ? sliders[0] : null;
  if (!slider || !djdFresh(slider) || !bar || location.pathname !== sound ||
      doc.location.pathname !== "/n" + location.pathname) return null;
  // The slider counts milliseconds, the footer whole seconds; a missing (Number(null) is 0) or bad one never matches.
  const ms = Number(slider.getAttribute("aria-valuemax")), seconds = Number(bar.getAttribute("aria-valuemax"));
  if (!(ms > 0 && seconds > 0 && Math.abs(ms / 1000 - seconds) <= 1)) return null;
  const svg = slider.querySelector(":scope > svg"), box = svg.viewBox.baseVal;
  const rects = [...(svg.querySelector("g > g > rect")?.parentElement.children ?? [])].filter((e) => e.localName === "rect");
  if (!box?.width || !box.height || rects.length < 2) return null;
  const r = slider.getBoundingClientRect();
  return { bar, away: r.bottom <= 0 || r.top >= frame.clientHeight, draw: (g, w, h) => {
    for (const rect of rects) {
      const v = (a) => rect[a].baseVal.value;
      g.fillRect(v("x") * w / box.width, v("y") * h / box.height, Math.max(1, v("width") * w / box.width), v("height") * h / box.height);
    }
  } };
}

// Quick add (t_f3728804). After the user adds a track in SoundCloud's own add-to-playlist panel, a later trusted
// click on another track's add-to-playlist button adds it to that same playlist and shows a notice with "Zmień".
// Row state is read language-neutrally; anything unclear leaves SoundCloud's normal panel open.
const DJD_OPENER = "button.sc-button-addtoset";
const DJD_PLUS = 'button[aria-label="Dodaj do playlisty"]';
const DJD_PLUS_ICON = "M12 3.75V12M12 12V20.25M12 12H3.75M12 12H20.25";
// The new layout's "+" in its page frame: the observed Polish label, else (any language) the one visible
// labelled button drawn only as the observed plus icon (2026-12-02). Zero or several → null.
function djdPlus(doc) {
  if (doc === document || doc.location.pathname !== "/n" + location.pathname) return null;
  const shown = (e) => e.getClientRects().length > 0;
  const labelled = [...doc.querySelectorAll(DJD_PLUS)];
  const plus = labelled.length ? labelled.filter(shown) :
    [...doc.querySelectorAll('button[type="button"][aria-label]')].filter((b) => {
      const paths = b.querySelectorAll("svg path");
      return shown(b) && b.getAttribute("aria-label").trim() && paths.length === 1 && paths[0].getAttribute("d") === DJD_PLUS_ICON;
    });
  return plus.length === 1 ? plus[0] : null;
}
function djdAccount() {
  return djdOne(document, "a.header__userNavUsernameButton")?.href ?? null;
}
// The one visible panel (only `within`, when given) and its one row for `destination`, or a reason to wait (null)
// or to give up (false). The panel never names its track, so its element is what binds a wait to one panel.
function djdPanelRow(destination, within) {
  const panel = djdOne(document, ".addToPlaylistTabs");
  if (within && panel !== within) return false;
  if (!panel?.getClientRects().length) return null;
  const links = [...panel.querySelectorAll("li.addToPlaylistList__item a.addToPlaylistItem__titleLink")]
    .filter((a) => a.href === destination);
  if (links.length > 1) return false;
  const buttons = links[0]?.closest("li.addToPlaylistList__item").querySelectorAll("button.addToPlaylistButton");
  return buttons?.length === 1 ? { panel, button: buttons[0] } : null;
}
// Language-neutral and two-valued: the selected class and an aria-pressed that does not contradict it.
function djdRowState(button) {
  const selected = button.classList.contains("sc-button-selected"), pressed = button.getAttribute("aria-pressed");
  if (button.disabled) return null;
  if (selected && (pressed === null || pressed === "true")) return "added";
  if (!selected && (pressed === null || pressed === "false")) return "free";
  return null;
}
// A playlist of the signed-in account, as the panel links it.
function djdOwnSet(href, account) {
  const set = djdTarget(href);
  return set && account && set.startsWith(account + "/sets/") && set === href ? set : null;
}
// The one dropdown that `more` alone owns, else null.
function djdDropdown(more) {
  const ids = more.getAttribute("aria-owns")?.match(/\S+/g);
  if (ids?.length !== 1 || document.querySelectorAll(`[aria-owns~="${CSS.escape(ids[0])}"]`).length !== 1) return null;
  return djdOne(document, `#${CSS.escape(ids[0])}`);
}
// In the stream the opener sits in a dropdown that closes with the click. The one More whose aria-owns names that
// dropdown (the surface playlist-write.js uses) stays and opens the panel again.
function djdMoreOf(opener) {
  if (!opener.matches(".moreActions button.moreActions__button")) return null;
  const owners = [...document.querySelectorAll("button.sc-button-more[aria-owns]")].filter((more) => djdDropdown(more)?.contains(opener));
  return owners.length === 1 ? owners[0] : null;
}
// The one "Dodaj do playlisty" in the open dropdown that `more` alone owns, else null.
function djdMenuItem(more) {
  const dropdown = djdDropdown(more);
  return dropdown && !dropdown.contains(more) ? djdOne(dropdown, ".moreActions button.sc-button-addtoset.moreActions__button") : null;
}
// Profile pages one segment below an account, as playlist-write.js's trackPath excludes them.
const DJD_PROFILE_PAGES = /^(sets|tracks|albums|popular-tracks|reposts|likes|followers|following|comments|spotlight)$/i;
// The canonical URL of the one SoundCloud track `href` links to, or null. Its query (a playlist's ?in=) is no part of it.
function djdTrack(href) {
  const u = djdUrl(href);
  if (!u) return null;
  const track = /^\/([A-Za-z0-9_-]+)\/([A-Za-z0-9_-]+)\/?$/.exec(u.pathname);
  return track && !DJD_PAGES.has(track[1].toLowerCase()) && !DJD_PROFILE_PAGES.test(track[2])
    ? `https://soundcloud.com/${track[1]}/${track[2]}` : null;
}
// Where a track's "On disk" mark goes: before the play count of a playlist row, or beside the title in a feed.
const DJD_TRACK_LINK = ".trackItem a.trackItem__trackTitle[href], .sound a.soundTitle__title[href]";
function djdMarkPlace(link) {
  const end = link.matches(".trackItem__trackTitle") ? link.closest(".trackItem").querySelector(".trackItem__additional") :
    link.closest(".soundTitle__titleContainer")?.querySelector(":scope > .soundTitle__additionalContainer");
  return end ? (end.matches(".trackItem__additional") ? [end, end.firstChild] : [end.parentElement, end]) : [];
}
function djdMarkLink(place) {
  const row = place?.closest(".trackItem, .soundTitle__titleContainer");
  return row && djdOne(row, "a.trackItem__trackTitle[href], a.soundTitle__title[href]");
}
// What binds a classic control to its track. On the track page's own toolbar it is the page, when that is a track.
// Elsewhere it is the control's row, the nearest list item or else the highest ancestor below the body in which it is
// the only control of its kind, when the row links exactly one track. Statystyki, the artist and links off the site
// prove no track, and a row SoundCloud reuses for another track keeps its element but links that track instead.
function djdRow(control) {
  if (control.closest(".listenEngagement__actions")) {
    const track = djdTrack(location.href);
    return track && { el: null, track };
  }
  const kind = control.matches("button.sc-button-more") ? "button.sc-button-more" : DJD_OPENER;
  let row = null;
  for (let el = control.parentElement; el && el !== control.ownerDocument.body && el.querySelectorAll(kind).length === 1;
    el = el.parentElement) {
    row = el;
    if (el.matches("li")) break; // the feed around a row is no part of it, even with no other control left in it
  }
  const tracks = new Set(row ? [...row.querySelectorAll("a[href]")].map((a) => djdTrack(a.href)) : []);
  tracks.delete(null);
  return tracks.size === 1 ? { el: row, track: [...tracks][0] } : null;
}

if (globalThis.document && window.top === window) {
  const api = globalThis.browser ?? globalThis.chrome;
  // The extension's catalogues, as popup.js reads them. One pass fills {title} and {source}, so a title's own braces,
  // dollar signs or markup stay text, and the result only ever reaches the page as textContent.
  const t = (key, values = {}) => (api.i18n?.getMessage?.(key) || "").replace(/\{(\w+)\}/g, (_, k) => values[k] ?? "");
  // A reload, update or removal of the extension leaves this script running in Chrome with no chrome.runtime and no
  // catalogue. From then on it clicks nothing, shows nothing and sends nothing. Every automated click checks this
  // first, and so does every runtime call, which could otherwise throw.
  const alive = () => {
    try {
      return !!api.runtime?.id;
    } catch {
      return false;
    }
  };
  const quietly = (send) => {
    try {
      if (alive()) send().catch(() => {});
    } catch { /* the extension went away meanwhile */ }
  };
  // Only the extension's isolated world can call this function. Keep the clock and
  // opaque document/track generation here so a suspended worker loses neither.
  let previous, startedAt = 0, target, pausing;
  function observePlayback() {
    const controls = djdOne(document, ".playControls");
    if (!controls) return null;
    const play = djdOne(controls, "button.playControl");
    const link = djdOne(controls, "a.playbackSoundBadge__titleLink");
    const path = djdPath(link?.href);
    if (!play || !path) return null;
    const playing = play.classList.contains("playing");
    if (previous?.path !== path || previous.playing !== playing) {
      previous = { path, playing };
      target = crypto.randomUUID();
      if (playing) {
        startedAt = Date.now();
        quietly(() => api.runtime.sendMessage({ op: "playback-started" }));
      }
    }
    return { controls, play, link, playing };
  }
  globalThis.djdPlayback = (request) => {
    const current = observePlayback();
    if (!current) return null;
    const { controls, play, link, playing } = current;
    if (request?.action === "status") return { target, playing, startedAt };
    const enabled = (el) => !!el && !el.disabled && !el.matches('.disabled, [aria-disabled="true"]');
    const prev = djdOne(controls, "button.skipControl__previous");
    const next = djdOne(controls, "button.skipControl__next");
    const bar = djdOne(controls, ".playbackTimeline__progressWrapper[role=progressbar]");
    const seconds = (name) => {
      const n = Number(bar?.getAttribute(name));
      return n > 0 && n <= 1e6 ? n : 0;
    };
    const duration = seconds("aria-valuemax");
    const rect = bar?.getBoundingClientRect();
    const seekable = duration > 0 && enabled(bar) && rect.width > 0 && rect.height > 0 &&
      !!bar.closest(".playbackTimeline.is-scrubbable");
    if (request) {
      if (request.target !== target) return false;
      if (request.action === "seek") {
        if (!seekable) return false;
        const point = { bubbles: true, cancelable: true, view: window,
          clientX: rect.left + rect.width * request.fraction, clientY: rect.top + rect.height / 2 };
        bar.dispatchEvent(new MouseEvent("mousedown", { ...point, buttons: 1 }));
        bar.dispatchEvent(new MouseEvent("mouseup", point));
        return true;
      }
      const button = request.action === "prev" ? prev : request.action === "next" ? next :
        request.action === "toggle" || (request.action === "pause" && playing) ? play : null;
      if (!enabled(button) || button.closest("a, form")) return false;
      if (request.action === "pause") {
        if (pausing === target) return false;
        pausing = target;
      }
      button.click();
      return true;
    }
    const meta = navigator.mediaSession?.metadata;
    const title = (link.title || link.textContent.trim() || meta?.title || "").slice(0, 200);
    const artist = (controls.querySelector(".playbackSoundBadge__lightLink")?.textContent.trim() || meta?.artist || "").slice(0, 200);
    const covers = controls.querySelectorAll(".playbackSoundBadge__avatar .sc-artwork");
    const sources = Array.from(covers).slice(0, 4).map(el =>
      getComputedStyle(el).backgroundImage.match(/^url\(["']?([^"')]+)["']?\)$/)?.[1]);
    let artwork = "";
    for (const src of [...sources, ...(meta?.artwork || []).slice(0, 6).map(a => a.src)]) {
      if (typeof src !== "string" || src.length > 256) continue;
      const match = /^https:\/\/i[1-4]\.sndcdn\.com\/(artworks-[a-zA-Z0-9_-]+)-[a-zA-Z0-9]+\.(?:jpg|png)$/.exec(src);
      if (match) {
        artwork = "https://i1.sndcdn.com/" + match[1] + "-t200x200.jpg";
        break;
      }
    }
    return { source: "soundcloud", target, startedAt, title, artist, artwork, playing, duration, seekable,
      position: Math.min(duration, seconds("aria-valuenow")), at: Date.now() / 1000,
      canToggle: enabled(play), canPrev: enabled(prev), canNext: enabled(next) };
  };
  // Import to DJ Digger: the last item of a tile's own More menu, and a small logo button on a playlist and a profile
  // that shows its words on hover and focus. Every click is the person's own, reads its link again and ends in a notice.
  const abilities = new Set(); // what the running app announced (background.js ABILITIES); none without it
  const STYLE = /^sc-button(-secondary|-tertiary|-small|-medium|-large|-icon|-responsive)?$/;
  const LOOK = Object.assign(document.createElement("style"), { textContent:
    // The slot keeps its 40 x 32 px. The words grow over the empty space beside it and move nothing on the page.
    ".djd-logo{position:relative;float:left;box-sizing:border-box;width:40px;height:32px;padding:0;border:0;background:none;cursor:pointer}" +
    ".djd-logo>span{position:absolute;top:0;left:0;z-index:1;display:grid;grid-template-columns:16px 0fr;align-items:center;" +
    "box-sizing:border-box;width:max-content;height:32px;padding:0 12px;border-radius:4px;white-space:nowrap;font-size:14px;font-weight:600;line-height:20px;" +
    "background:var(--highlight-color,#f3f3f3);color:var(--font-primary-color,#121212);transition:grid-template-columns .18s ease-out}" +
    ".djd-logo.djd-end>span{left:auto;right:0}" +
    ".djd-logo>span>span{min-width:0;overflow:hidden;text-indent:8px}" +
    ".djd-logo:is(:hover,:focus-visible)>span{grid-template-columns:16px 1fr}" +
    ".djd-logo:focus-visible{outline:none}.djd-logo:focus-visible>span{outline:2px solid currentColor;outline-offset:2px}" +
    ".djd-logo:disabled{cursor:default;opacity:.6}" +
    "@media (prefers-reduced-motion:reduce){.djd-logo>span{transition:none}}" });
  const logo = () => {
    const icon = Object.assign(document.createElement("img"), { src: DJD_ICON, alt: "" });
    icon.style.cssText = "display:block;width:16px;height:16px;border-radius:3px";
    return icon;
  };
  let importing = false;
  async function send(url, anchor, tilePage) {
    if (importing || !alive()) return;
    importing = true;
    notice(t("sending_import"), null, anchor);
    let answer = null;
    try {
      answer = await api.runtime.sendMessage({ op: "import", url, ...(tilePage === undefined ? {} : { tilePage }) });
    } catch {
      // the extension was reloaded or updated under this page
    }
    importing = false;
    const code = answer?.panel ? "panel" : String(answer?.code);
    notice(code === "missing" ? t("install_text") : t("action_" + code.replace("-", "_")) || t("action_unavailable"), null, anchor);
  }
  // Runs `act` on the person's own click only: the page must not start a desktop app by clicking our button.
  function onPress(b, act) {
    b.addEventListener("click", (e) => {
      if (!e.isTrusted) return;
      e.preventDefault();
      e.stopPropagation();
      act();
    });
  }
  const buttons = new Map(); // holder -> its button and whether that still stands
  function add(holder, b, place, matches, press) {
    const page = location.href;
    const valid = () => b.isConnected && b.parentElement === holder && location.href === page && matches();
    onPress(b, () => valid() && press());
    place(b);
    buttons.set(holder, { b, valid });
  }
  function logoButton(end) {
    if (!LOOK.isConnected) document.head.append(LOOK);
    const b = Object.assign(document.createElement("button"), { type: "button", className: end ? "djd-import djd-logo djd-end" : "djd-import djd-logo" });
    b.setAttribute("aria-label", t("page_import"));
    b.style.cssText = end ? "margin:0 16px 0 0" : "margin:0"; // SoundCloud gives every button but the last this gap
    const pill = document.createElement("span");
    pill.append(logo(), Object.assign(document.createElement("span"), { textContent: t("page_import") }));
    b.append(pill);
    return b;
  }
  // The tile's own More: the one button whose aria-owns names the menu it opens.
  const tileMore = (tile) => djdOne(tile, "button.sc-button-more[aria-owns]");
  let closed = false; // an opened tile menu took no item: SoundCloud changed it, so tiles get their own button instead
  function tileButton(tile, anchor, url) {
    const b = Object.assign(document.createElement("button"), { type: "button", title: t("page_import"),
      className: "djd-import sc-button sc-button-secondary sc-button-small" });
    const label = Object.assign(document.createElement("span"), { className: "sc-button-label", textContent: t("page_import") });
    label.style.marginLeft = "6px";
    b.append(logo(), label);
    add(tile, b, () => tile.append(b), () => (closed || !tileMore(tile)) && djdTileAnchor(tile) === anchor &&
      djdTarget(anchor.getAttribute("href")) === url, () => send(url, b, location.pathname));
  }
  // SoundCloud draws a tile's menu under <body> when it opens and removes it when it closes. The item copies the
  // look of the menu's last one and stays the last.
  function menuItem(tile) {
    const more = tileMore(tile), menu = more && djdDropdown(more), anchor = djdTileAnchor(tile);
    const url = djdTarget(anchor?.getAttribute("href"));
    if (!menu || !url || menu.contains(more)) return;
    const native = [...menu.querySelectorAll(".moreActions button.moreActions__button:not(.djd-item)")].at(-1);
    let item = menu.querySelector(".djd-item");
    if (!native) {
      if (!item) setTimeout(() => {
        if (closed || !menu.isConnected || menu.querySelector(".djd-item")) return;
        closed = true;
        schedule();
      }, 1000);
      return;
    }
    if (item) return void (native.nextElementSibling === item || native.after(item));
    item = Object.assign(document.createElement("button"), { type: "button", title: t("page_import"),
      className: ["djd-item", "moreActions__button", ...[...native.classList].filter((c) => STYLE.test(c))].join(" ") });
    const box = document.createElement("div");
    box.append(logo());
    item.append(box, Object.assign(document.createElement("span"),
      { textContent: t("page_import"), className: "sc-button-label" }));
    const page = location.href;
    onPress(item, () => {
      const same = more.isConnected && djdDropdown(more) === menu && location.href === page &&
        djdTileAnchor(tile) === anchor && djdTarget(anchor.getAttribute("href")) === url;
      if (alive() && more.matches(".sc-button-selected")) more.click(); // closes the menu, as a second click on More does
      more.focus({ preventScroll: true });
      if (same) send(url, more, location.pathname);
    });
    const before = menu.getBoundingClientRect();
    native.after(item);
    // SoundCloud placed the menu for its own items: one that opened upwards still ends at More, and none leaves the window.
    const after = menu.getBoundingClientRect();
    const up = menu.matches(".ui-flipped-top") ? after.height - before.height : Math.max(0, after.bottom - innerHeight + 8);
    if (up > 0) menu.style.top = `${parseFloat(menu.style.top) - up}px`;
  }
  function scan() {
    queued = false;
    for (const [holder, { b, valid }] of buttons) {
      if (!valid()) {
        b.remove();
        buttons.delete(holder);
      }
    }
    const target = djdTarget(location.href);
    for (const g of document.querySelectorAll(DJD_HEADER)) {
      const header = () => g.matches(DJD_HEADER) && !g.closest(`${DJD_TILE}, ${DJD_ROW}`);
      if (!target || !header() || buttons.has(g)) continue;
      const b = logoButton(false);
      add(g, b, () => g.append(b), header, () => send(target, b));
    }
    const profile = abilities.has("profile-panel") && djdProfile(location.href);
    const bar = profile && djdOne(document, DJD_PROFILE_BAR);
    if (bar && !buttons.has(bar)) {
      const b = logoButton(true);
      add(bar, b, () => bar.prepend(b), () => bar.matches(DJD_PROFILE_BAR) && abilities.has("profile-panel"), () => send(profile, b));
    }
    const open = !!document.querySelector(".dropdownMenu");
    for (const tile of document.querySelectorAll(DJD_TILE)) {
      if (open) menuItem(tile);
      if (buttons.has(tile) || (tileMore(tile) && !closed)) continue;
      const anchor = djdTileAnchor(tile);
      const url = djdTarget(anchor?.getAttribute("href"));
      if (url) tileButton(tile, anchor, url);
    }
    badges();
  }
  // "On disk": a mark beside every track whose file the app knows. The page should learn as little as possible, so every
  // track gets the same element before anything is asked and both answers draw the same shapes at the same size: an
  // answer changes only how solid their paint is, and the tooltip and label, inside a closed shadow root. The paint is
  // never fully clear, which a browser would skip, and changes a little with every answer, so that a "no" repaints like
  // a "yes". The page's own styles and edits cannot reach the host: these rules win over them.
  // One reading stays open, so the app's switch is off by default: a page may draw its own rows, marks included, on a
  // canvas and read the pixels (HTML in canvas, Chromium 157). A `drawable` attribute in here would keep the mark out of
  // the drawing, but Chromium then hands the page that element, label and all, in the canvas's paint event.
  const MARK = ":host{all:initial!important;display:block!important;flex:none!important;align-self:center!important;" +
    "width:16px!important;height:16px!important;margin:0 8px 0 0!important;contain:strict!important;" +
    // Selected text that is copied or dragged would carry the label to the page.
    "user-select:none!important}" +
    "div,svg{display:block;width:16px;height:16px}svg{pointer-events:none}" +
    "circle{fill:rgb(31 157 87/var(--ink))}path{fill:none;stroke:rgb(255 255 255/var(--ink));stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}";
  const marks = new Map(); // host -> { url, on(bool) }
  let onDisk = new Map(), asking = false; // track URL -> answer
  function mark(url) {
    const host = document.createElement("span"), root = host.attachShadow({ mode: "closed" });
    host.className = "djd-mark";
    const box = document.createElement("div");
    box.setAttribute("role", "img");
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    for (const [name, values] of [["circle", { cx: 8, cy: 8, r: 7 }], ["path", { d: "M4.8 8.2l2.2 2.2 4.2-4.6" }]]) {
      const shape = document.createElementNS("http://www.w3.org/2000/svg", name);
      for (const [key, value] of Object.entries(values)) shape.setAttribute(key, value);
      svg.append(shape);
    }
    box.append(svg);
    let turn = 0;
    const on = (yes) => {
      turn ^= 1;
      svg.style.setProperty("--ink", (yes ? 0.98 : 0.004) + turn * 0.004);
      box.title = yes ? t("page_on_disk") : "";
      box.ariaLabel = yes ? t("page_on_disk") : null;
      box.ariaHidden = yes ? null : "true";
    };
    on(false);
    root.append(Object.assign(document.createElement("style"), { textContent: MARK }), box);
    marks.set(host, { url, on });
    return host;
  }
  function badges() {
    const wanted = abilities.has("on-disk");
    for (const [host, { url }] of marks) {
      if (wanted && host.isConnected && djdTrack(djdMarkLink(host.parentElement)?.href) === url) continue;
      host.remove();
      marks.delete(host);
    }
    if (!wanted) return;
    for (const link of document.querySelectorAll(DJD_TRACK_LINK)) {
      const url = djdTrack(link.href), [place, before] = url ? djdMarkPlace(link) : [];
      if (!place || place.querySelector(":scope > .djd-mark")) continue;
      const host = mark(url);
      place.insertBefore(host, before);
      if (onDisk.has(url)) marks.get(host).on(onDisk.get(url));
    }
    askOnDisk();
  }
  // At most 50 links a question and one question at a time. An answer stays until the page or the window comes back.
  async function askOnDisk() {
    if (asking || !alive()) return;
    const urls = [...new Set([...marks.values()].map((m) => m.url))].filter((url) => !onDisk.has(url)).slice(0, 50);
    if (!urls.length) return;
    asking = true;
    const answers = onDisk;
    let answer = null;
    try {
      answer = await api.runtime.sendMessage({ op: "on-disk", urls });
    } catch { /* the extension went away meanwhile */ }
    asking = false;
    urls.forEach((url, i) => answers.set(url, answer?.[i] === true)); // no answer: not asked again until then either
    for (const { url, on } of marks.values()) if (onDisk.has(url)) on(onDisk.get(url));
    askOnDisk();
  }
  // The files may have changed: ask again, and keep what is drawn until the answer comes.
  function refreshOnDisk() {
    onDisk = new Map();
    askOnDisk();
  }
  function announced(names) {
    if (!Array.isArray(names) || names.join() === [...abilities].join()) return;
    abilities.clear();
    for (const name of names) abilities.add(name);
    onDisk = new Map();
    schedule();
  }
  // A confirmed membership change in the panel: the app, if it is already running, pulls that playlist again.
  function changed(destination) {
    quietly(() => api.runtime.sendMessage({ op: "playlist-changed", url: destination }));
  }
  // Quick add: `last` comes only from the user's own confirmed click in the panel and lives as long as this page.
  // `pick` is an armed Zmień and `pending` its requested panel (see change()). `clicks` counts trusted clicks.
  let last = null, auto = null, note = null, pick = null, pending = null, clicks = 0;
  // The panel stays out of sight while the script waits for its row, at most 4 s from the click. Only the 4 s
  // animation the style starts on the root moves it, and then never again, so a script the browser stopped with its
  // extension (Firefox) leaves no panel hidden. The panel's own opacity, visibility and clicks stay SoundCloud's.
  const hide = Object.assign(document.createElement("style"), {
    textContent: ":root{animation:djd-hide 4s}@keyframes djd-hide{from,to{--djd-hide:-200vw 0}}" +
      ".modal:has(.addToPlaylistTabs){translate:var(--djd-hide,none)}" });
  function reveal() {
    hide.remove();
    clearInterval(auto?.timer);
    auto = null;
  }
  function closePanel(panel) {
    panel.closest(".modal")?.querySelector("button.modal__closeButton")?.click();
  }
  // SoundCloud shows its own notices, an add's among them, in a gritter column at the top right. Its shipped CSS
  // of 2026-12-18 fixes that column 60 px from the top and 30 px from the right, 300 px wide with 10 px gaps. Ours
  // joins it below theirs and moves at once, in the same frame, as they come and go, so it never shows anywhere else
  // and never slides away from a pointer that aims at it. It stays on screen in a short or narrow window. While the
  // pointer is over it, a press is on it or the focus is in it, it stays where it is (inside the window) and its time
  // stands still. Escape closes it. Its 8 s run out in CSS, so a notice outlives no script that cannot remove it, and
  // the script counts the same 8 s, so page styles that stop animations cannot keep it either.
  const NOTE = Object.assign(document.createElement("style"), { textContent:
    ".djd-notice{animation:djd-notice 8s linear forwards}" +
    ".djd-notice:hover,.djd-notice:focus-within,.djd-notice:active{animation-play-state:paused}" +
    "@keyframes djd-notice{to{visibility:hidden}}" });
  function notice(text, change, anchor) {
    note?.();
    if (!text || !alive()) return;
    if (!NOTE.isConnected) document.head.append(NOTE);
    const owner = djdAccount(); // another account sees none of this one's playlist names
    const shown = document.createElement("div");
    shown.className = "djd-notice";
    shown.setAttribute("role", "status");
    shown.style.cssText = "position:fixed;top:60px;right:30px;z-index:2147483647;box-sizing:border-box;width:300px;" +
      "max-width:calc(100vw - 40px);display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:8px;" +
      "border-radius:4px;border:1px solid rgba(var(--primary-rgb,18,18,18),.15);background:var(--highlight-color,#f3f3f3);" +
      "color:var(--font-primary-color,#121212);box-shadow:0 2px 12px rgba(0,0,0,.2);font-size:14px;line-height:20px";
    const label = Object.assign(document.createElement("span"), { textContent: text });
    label.style.cssText = "flex:1 1 160px;overflow-wrap:anywhere";
    shown.append(label);
    let button = null;
    if (change) {
      button = Object.assign(document.createElement("button"), { type: "button", textContent: t("quick_change") });
      button.style.cssText = "flex:none;margin-left:auto;font:inherit;font-weight:600;color:inherit;background:none;cursor:pointer;" +
        "border:1px solid rgba(var(--primary-rgb,18,18,18),.3);border-radius:4px;padding:2px 10px";
      button.addEventListener("click", (e) => {
        if (!e.isTrusted) return;
        close();
        if (alive()) change();
      });
      shown.append(button);
    }
    shown.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      close();
      if (e.isTrusted && anchor?.isConnected) anchor.focus({ preventScroll: true }); // the focus goes back where it was
    });
    // The notice ends the page's Tab order, so the person's own Tab from the control that made the add comes to
    // Zmień, and Tab from Zmień goes on from that control in the page's order. Nothing moves the focus by itself.
    const docs = button && anchor ? [...new Set([document, anchor.ownerDocument])] : [];
    const tabbed = (e) => {
      if (!e.isTrusted || e.key !== "Tab" || e.altKey || e.ctrlKey || e.metaKey || !anchor.isConnected || !alive()) return;
      if (e.target === anchor && !e.shiftKey) {
        e.preventDefault();
        button.focus();
      } else if (e.target === button) {
        anchor.focus(); // Shift+Tab ends there, and Tab carries on to what follows it
        if (e.shiftKey) e.preventDefault();
      }
    };
    for (const doc of docs) doc.addEventListener("keydown", tabbed, true);
    shown.addEventListener("animationend", (e) => e.animationName === "djd-notice" && close());
    const held = () => shown.matches(":hover, :focus-within, :active");
    const place = () => {
      const native = document.getElementById("gritter-notice-wrapper")?.getBoundingClientRect();
      const top = held() ? parseFloat(shown.style.top) : Math.max(60, native?.height ? native.bottom : 0);
      shown.style.top = `${Math.min(top, innerHeight - shown.offsetHeight - 8)}px`;
    };
    // Mutation callbacks run before the next frame is drawn, so a native notice that comes, grows or goes moves ours
    // in the frame it shows in.
    let column = null;
    const restack = () => {
      const wrapper = document.getElementById("gritter-notice-wrapper");
      if (wrapper && wrapper !== column) watcher.observe(column = wrapper, { childList: true, subtree: true, attributes: true });
      place();
    };
    const watcher = new MutationObserver(restack);
    watcher.observe(document.body, { childList: true });
    let ticks = 0;
    const timer = setInterval(() => {
      if (!shown.isConnected || !alive() || djdAccount() !== owner || (!held() && ++ticks > 80)) return close();
      place();
    }, 100);
    function close() {
      clearInterval(timer);
      watcher.disconnect();
      for (const doc of docs) doc.removeEventListener("keydown", tabbed, true);
      shown.remove();
      if (note === close) note = null;
    }
    note = close;
    document.body.append(shown);
    restack();
  }
  // A move that will not happen. Its panel may by now be another track's, so the notice says only what the script
  // will not remove, by name on the add's page. Another account gets no notice, and neither does the user's own
  // toggle of the source row, which is their removal.
  function unmoved(from) {
    if (djdAccount() !== from.account) return;
    notice(location.href === from.page ? t("quick_no_move", { source: from.title }) : t("quick_no_move_plain"));
  }
  function drop(own) {
    const was = pick;
    pick = null;
    if (was && !own) unmoved(was);
  }
  // The control that opens the track's panel again, or null. It is checked again before every click, under the same
  // account and page URL as the add. In the new layout the page is that one track, so it is the current frame's one
  // "+". A reloaded frame leaves the old button connected to a dead document. Otherwise it is the More that owned the
  // add's dropdown or else the add's own opener, still in the page and bound to the same row and the same track.
  function reopener(from) {
    if (djdAccount() !== from.account || location.href !== from.page) return null;
    if (from.frame) {
      const doc = djdPageFrame()?.contentDocument;
      return doc ? djdPlus(doc) : null;
    }
    const control = from.more ?? from.opener, row = control.isConnected && from.row && djdRow(control);
    return row && row.el === from.row.el && row.track === from.row.track ? control : null;
  }
  // Zmień only opens the panel again and writes nothing. It acts once this click is over, because SoundCloud closes
  // an open modal on any click outside it, this one included. It also waits until no panel is left, because a closed
  // one fades for 500 ms. Any other trusted click stops it. If no control is provably the track's, or no panel shows
  // within 4 s, a notice says how to change it by hand. Once the reopening click went out its panel is `pending`
  // until it shows or 4 s pass, whatever the user does meanwhile, and no quick add starts. An add this page made
  // (`made`) is armed only if Zmień was the user's one click since its notice, since an earlier one may still be
  // opening another panel. The first panel that shows after the reopening click is then taken as this track's (seen
  // by a tick or, before one comes, by the user's click in it), and any other trusted click, another panel element,
  // account or route disarms it. Only the user's own confirmed add to another playlist in that panel then undoes `made`.
  function change(from, made) {
    const stamp = clicks, until = Date.now() + 4000, mine = {};
    pick = made && made.clicks === stamp - 1 && made.account === djdAccount() && made.page === location.href ?
      { ...made, panel: null } : null;
    const armed = pick;
    let step = "closed";
    const end = () => {
      clearInterval(timer);
      if (pending === mine) pending = null;
    };
    // The playlist is named only while account and page are those of the add this page confirmed.
    const lost = () => {
      end();
      if (pick === armed) pick = null;
      notice(djdAccount() === from.account && location.href === from.page ?
        t("quick_reopen_failed", { title: from.title }) : t("quick_reopen_failed_plain"));
    };
    const tick = () => {
      if (!alive()) {
        if (pick === armed) pick = null;
        return end();
      }
      if (step === "panel") {
        if (mine.bind()) return;
        if (Date.now() > until) return clicks === stamp ? lost() : end();
        return;
      }
      if (clicks !== stamp) return end();
      if (Date.now() > until) return lost();
      if (document.querySelector(".addToPlaylistTabs")) return;
      if (step === "closed") {
        const control = reopener(from);
        if (!control) return lost();
        if (control !== from.more) {
          control.click();
          return opened();
        }
        if (!control.matches(".sc-button-selected")) control.click();
        step = "menu";
      }
      const item = djdMenuItem(from.more);
      if (!item) return;
      if (reopener(from) !== from.more) return lost(); // the row may have changed while the dropdown loaded
      item.click();
      opened();
    };
    // While `pending`: the one visible panel is the one asked for (inside it, for the user's `target`). Only within
    // the 4 s: a tab the browser or the machine stopped may show it later, and then it proves nothing.
    mine.bind = (target) => {
      if (Date.now() > until) return false;
      const panel = djdOne(document, ".addToPlaylistTabs");
      if (!panel?.getClientRects().length || (target && !panel.contains(target))) return false;
      if (pick === armed && armed) armed.panel = panel;
      end();
      return true;
    };
    // Without an armed move the panel is only SoundCloud's, and the notice says nothing will be removed.
    const opened = () => {
      pending = mine;
      step = "panel";
      if (!armed) unmoved(from);
    };
    const timer = setInterval(tick, 100);
    setTimeout(tick);
  }
  // After the user's confirmed add to `title` in the armed panel one click undoes this page's add, never retried.
  // Only the account that made the move hears how it ended, so another one (or none) sees no playlist name.
  function moved(move, title) {
    if (pick !== move) return;
    pick = null;
    const same = () => djdAccount() === move.account;
    const partial = () => same() && notice(t("quick_partial", { title, source: move.title }));
    const row = djdPanelRow(move.destination, move.panel);
    if (!alive()) return;
    if (!row || !same() || location.href !== move.page || djdRowState(row.button) !== "added") return partial();
    row.button.click();
    follow(move.panel, move.destination, "free", () => {
      if (!same()) return;
      changed(move.destination);
      notice(t("quick_moved", { title }));
    }, partial);
  }
  // A panel already in the page, open or still fading, belongs to no click of this one. SoundCloud's own panel
  // then stays with the user. The first panel read is bound, and the page, account and that panel must hold.
  function quick(opener) {
    const account = djdAccount();
    if (!last || auto || account !== last.account || document.querySelector(".addToPlaylistTabs")) return false;
    const { destination, title } = last, page = location.href;
    const more = djdMoreOf(opener), frame = opener.ownerDocument !== document;
    const from = { opener, more, frame, page, account, title, row: frame ? null : djdRow(more ?? opener) };
    document.head.append(hide);
    auto = { clicked: false, until: Date.now() + 4000, panel: null };
    auto.timer = setInterval(() => {
      if (!alive()) return reveal();
      const row = djdPanelRow(destination, auto.panel);
      if (row === false || Date.now() > auto.until || djdAccount() !== account || location.href !== page) return reveal();
      if (!row) return;
      auto.panel = row.panel;
      const state = djdRowState(row.button);
      if (!auto.clicked && state === "free") {
        auto.clicked = true;
        row.button.click();
      } else if (state === "added") {
        const made = auto.clicked;
        closePanel(row.panel);
        reveal();
        if (made) changed(destination);
        const stamp = clicks;
        // Without a frame or a bound row nothing proves the track later, so the panel stays the user's to open.
        notice(made ? t("quick_added", { title }) : t("quick_already", { title }), (frame || from.row) &&
          (() => change(from, made && { account, page, destination, title, clicks: stamp })), more ?? opener);
      } else if (!auto.clicked) {
        reveal();
      }
    }, 100);
    return true;
  }
  // An opener click that starts no quick add still has a panel on its way, and the panel's DOM cannot tell it from a
  // later click's. So it is `pending` as well, until a panel that was not in the page yet shows or 4 s pass.
  function awaiting() {
    const mine = {}, before = [...document.querySelectorAll(".addToPlaylistTabs")], until = Date.now() + 4000;
    pending = mine;
    const timer = setInterval(() => {
      const panel = djdOne(document, ".addToPlaylistTabs");
      if (pending === mine && Date.now() <= until && !(panel?.getClientRects().length && !before.includes(panel))) return;
      clearInterval(timer);
      if (pending === mine) pending = null;
    }, 100);
  }
  // Wait up to 4 s for the row of `destination` (in `panel`, when given) to show `state`; SoundCloud may redraw
  // the row meanwhile.
  function follow(panel, destination, state, done, failed) {
    const until = Date.now() + 4000;
    const timer = setInterval(() => {
      if (!alive()) return void clearInterval(timer); // neither a later removal nor a notice
      const row = djdPanelRow(destination, panel);
      if (row === false || Date.now() > until) {
        clearInterval(timer);
        return failed?.();
      }
      if (!row || djdRowState(row.button) !== state) return;
      clearInterval(timer);
      done();
    }, 100);
  }
  // The user's own click on a row: an add becomes the next quick target; either change is a hint for the app.
  function remember(button) {
    const account = djdAccount(), link = button.closest("li.addToPlaylistList__item")?.querySelector("a.addToPlaylistItem__titleLink");
    const destination = djdOwnSet(link?.href, account), before = djdRowState(button);
    const panel = button.closest(".addToPlaylistTabs");
    // An armed Zmień counts only the user's first row click, an add to another playlist in the armed panel.
    const move = pick?.panel === panel && !pick.chosen && before === "free" && destination &&
      destination !== pick.destination ? pick : null;
    if (move) move.chosen = true;
    else drop(pick?.panel === panel && !!destination && destination === pick.destination);
    if (!destination || !before) return;
    const title = (link.title || link.textContent).trim().slice(0, 200);
    // Only the clicked row's own panel confirms it, so another track's panel showing the same playlist never does.
    follow(panel, destination, before === "free" ? "added" : "free", () => {
      if (djdAccount() !== account) return;
      if (before === "free") last = { account, destination, title };
      changed(destination);
      if (move) moved(move, title);
    }, move && (() => pick === move && drop())); // an unconfirmed choice in its panel means no removal follows
  }
  function clicked(e) {
    if (!e.isTrusted) return; // our own clicks, and the page's, never start or record anything
    if (!alive()) { // the page's own behaviour only, with any panel the script hid shown
      reveal();
      last = pick = null;
      return;
    }
    clicks++;
    pending?.bind?.(e.target); // a click in Zmień's panel before any tick saw it binds it, as that tick would
    // Any other trusted click while a quick add or an armed Zmień waits may open another track's panel, which
    // the panel's DOM cannot tell apart: leave SoundCloud's panel to the user and start nothing.
    const inPick = !!pick?.panel?.contains(e.target);
    const waiting = !!auto || !!pending || (!!pick && !inPick && pick.panel?.isConnected !== false);
    if (auto) reveal();
    if (!inPick) drop();
    const row = e.target.closest?.(".addToPlaylistTabs button.addToPlaylistButton");
    if (row) return void remember(row);
    const button = e.target.closest?.("button");
    const opener = button?.matches(DJD_OPENER) ? button : button && button === djdPlus(button.ownerDocument) ? button : null;
    if (opener && !opener.closest(".addToPlaylistTabs") && (waiting || !quick(opener))) awaiting();
  }
  document.addEventListener("click", clicked, true);
  let art = null, poll = 0;
  const watched = new WeakSet();
  function watch(doc) {
    if (watched.has(doc)) return;
    watched.add(doc);
    doc.addEventListener("scroll", schedule, { capture: true, passive: true });
    doc.addEventListener("click", clicked, true);
    new MutationObserver(schedule).observe(doc, { childList: true, subtree: true, attributeFilter: ["aria-valuemax"] });
  }
  // SoundCloud draws a hero waveform only once it is on screen, so after Next in a scrolled playlist there is none to
  // copy. Each such waveform is put behind the footer once, unseen, for at most 2 s, until SoundCloud has drawn it.
  const woken = new WeakSet();
  let waking = null;
  function wake(wave) {
    if (woken.has(wave)) return;
    woken.add(wave);
    const box = wave.closest(".fullHero__waveform"), style = box.getAttribute("style");
    const hero = box.parentElement, height = hero.style.height;
    hero.style.height = getComputedStyle(hero).height; // the page below keeps its place meanwhile
    box.style.cssText = `position:fixed;left:0;bottom:0;width:${box.clientWidth}px;opacity:0;pointer-events:none;z-index:-1`;
    const done = () => {
      clearTimeout(timer);
      waking = null;
      hero.style.height = height;
      if (!hero.getAttribute("style")) hero.removeAttribute("style");
      if (style === null) box.removeAttribute("style");
      else box.setAttribute("style", style);
      schedule();
    };
    const timer = setTimeout(done, 2000);
    waking = { wave, done };
  }
  function wave() {
    if (waking && (!waking.wave.isConnected || waking.wave.matches(".loaded"))) waking.done();
    const source = waking ? null : djdWaveSource(watch);
    if (source?.sleeping) wake(source.sleeping);
    if (!source || !source.away || getComputedStyle(source.bar).position === "static") {
      art?.remove();
      art = null;
      clearInterval(poll);
      return;
    }
    if (art?.parentElement !== source.bar) {
      art?.remove();
      clearInterval(poll);
      // pushState changes no DOM: recheck while the art is up, so a route change drops it within 100 ms. Only a
      // changed route also rescans the import buttons; otherwise the observer's mutations drive that scan.
      let route = location.href;
      poll = setInterval(() => {
        if (location.href === route) return wave();
        route = location.href;
        schedule();
      }, 100);
      art = document.createElement("canvas");
      art.className = "djd-wave";
      art.setAttribute("aria-hidden", "true");
      art.style.cssText = "position:absolute;inset:0;width:100%;height:100%;pointer-events:none;opacity:.4";
      source.bar.prepend(art);
    }
    const w = Math.round(source.bar.clientWidth * devicePixelRatio), h = Math.round(source.bar.clientHeight * devicePixelRatio);
    if (art.width !== w || art.height !== h) Object.assign(art, { width: w, height: h });
    const g = art.getContext("2d");
    g.clearRect(0, 0, w, h);
    g.fillStyle = getComputedStyle(source.bar).color;
    source.draw(g, w, h);
  }
  // SoundCloud is a single-page app: one observer, at most one scan a frame, each one idempotent.
  let queued = false;
  function schedule() {
    if (!queued) queued = !!requestAnimationFrame(() => {
      scan();
      wave();
    });
  }
  observePlayback();
  new MutationObserver(() => {
    observePlayback(); // background tabs can suspend animation frames
    schedule();
  }).observe(document.body, { childList: true, attributes: true, attributeFilter: ["class", "href", "aria-valuemax"], subtree: true });
  addEventListener("scroll", schedule, { capture: true, passive: true });
  addEventListener("focus", refreshOnDisk);
  api.runtime.onMessage.addListener((m, sender) => {
    if (sender.id === api.runtime.id && m?.op === "abilities") announced(m.abilities);
  });
  quietly(() => api.runtime.sendMessage({ op: "abilities" }).then(announced));
  scan();
  wave();
}
