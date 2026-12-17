// soundcloud.js - the manifest's one static content script, on https://soundcloud.com/* top frames only.
// Add "Import to DJ digger" to playlist headers and tiles with their own playlist
// permalink. Only a trusted click hands a link to the background for import.
// Also decorates the footer seek bar with the hero's waveform (djdWave); it reads the top document and the
// new layout's same-origin page iframe, and sends nothing anywhere. Quick add reuses SoundCloud's own panel.
"use strict";
const DJD_LABEL = "Import to DJ digger";
// icons/icon-32.png (a test keeps them equal): with no web_accessible_resources the page cannot load the file
const DJD_ICON = "data:image/png;base64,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";
const DJD_PAGES = new Set(["discover", "feed", "stream", "you", "search", "upload", "charts", "settings", "messages",
  "notifications", "pages", "signin", "logout", "people", "tags", "terms-of-use", "pro", "mobile", "jobs", "imprint"]);
const DJD_SET = /^\/([A-Za-z0-9_-]+)\/sets\/([A-Za-z0-9_-]+)\/?$/;
const DJD_SYSTEM_SET = /^\/discover\/sets\/(new-for-you|weekly)(?::|%3[aA])(?::|%3[aA])([A-Za-z0-9_-]+)\/?$/;
const DJD_HEADER = ".listenEngagement__actions .sc-button-group";
const DJD_TILE = ".playableTile";
const DJD_ROW = ".trackItem, .trackItem__actions, .sound__soundActions";

// Canonical playlist link from a page header or a tile's own artwork anchor.
function djdTarget(href) {
  if (typeof href !== "string" || href.length > 512) return null;
  let u;
  try {
    u = new URL(href, "https://soundcloud.com/");
  } catch {
    return null;
  }
  if (u.protocol !== "https:" || u.hostname !== "soundcloud.com" || u.port || u.username || u.password) return null;
  const system = DJD_SYSTEM_SET.exec(u.pathname);
  if (system) return `https://soundcloud.com/discover/sets/${system[1]}::${system[2]}`;
  const set = DJD_SET.exec(u.pathname);
  return set && !DJD_PAGES.has(set[1].toLowerCase()) ? `https://soundcloud.com/${set[1]}/sets/${set[2]}` : null;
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
// An SPA change leaves the previous hero mounted for a while: a source first seen under another path never counts.
function djdFresh(element) {
  if (!djdFirstSeen.has(element)) djdFirstSeen.set(element, location.pathname);
  return djdFirstSeen.get(element) === location.pathname;
}
function djdWaveSource(watch) {
  const controls = djdOne(document, ".playControls");
  const bar = controls && djdOne(controls, ".playbackTimeline__progressWrapper[role=progressbar]");
  const sound = djdPath(controls && djdOne(controls, "a.playbackSoundBadge__titleLink")?.href);
  const hero = document.querySelector(".fullHero");
  if (hero) {
    // Classic layout (stations): the hero keeps its seed after Next, so only its playing waveform counts.
    const wave = djdOne(document, ".fullHero .fullHero__waveform .waveform");
    if (!wave || !djdFresh(wave) || !bar || !sound || djdOne(document, ".fullHero") !== hero ||
        djdPath(djdOne(hero, "a.fullHero__titleTextText")?.href) !== sound || !wave.matches(".loaded.playing")) return null;
    const canvas = wave.querySelector(":scope > .waveform__scene > canvas.sceneLayer:not(.waveformCommentsNode)");
    if (!canvas?.width || !canvas.height) return null;
    const r = wave.getBoundingClientRect();
    const top = document.querySelector("header.header")?.getBoundingClientRect().bottom ?? 0;
    return { bar, away: r.bottom <= top || r.top >= controls.getBoundingClientRect().top,
      draw: (g, w, h) => g.drawImage(canvas, 0, 0, w, h) };
  }
  // New track-page layout: the page itself is one visible same-origin iframe at /n/<user>/<track>.
  const frames = [...document.querySelectorAll("iframe.webiIframe")].filter((f) => f.getClientRects().length);
  let doc = null;
  try {
    doc = frames.length === 1 ? frames[0].contentDocument : null;
  } catch {
    return null;
  }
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
  return { bar, away: r.bottom <= 0 || r.top >= frames[0].clientHeight, draw: (g, w, h) => {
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

if (globalThis.document && window.top === window) {
  const api = globalThis.browser ?? globalThis.chrome;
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
        if (api.runtime.id) api.runtime.sendMessage({ op: "playback-started" }).catch(() => {});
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
  const buttons = new Map();
  const STYLE = /^sc-button(-secondary|-tertiary|-small|-medium|-large|-icon|-responsive)?$/;
  const show = (b, label, text) => {
    label.textContent = b.title = text;
    b.setAttribute("aria-label", text);
  };
  async function send(b, label, url, tilePage) {
    b.disabled = true;
    show(b, label, "Opening or sending to dj-digger…");
    let answer = null;
    try {
      answer = await api.runtime.sendMessage({ op: "import", url, ...(tilePage === undefined ? {} : { tilePage }) });
    } catch {
      // the extension was reloaded or updated under this page
    }
    const messages = {
      accepted: "Importing in dj-digger…", sent: "Sent to dj-digger", busy: "dj-digger is busy. Try again.",
      missing: "Install dj-digger and start it once.", update: "Update dj-digger to use this import.",
      "launch-failed": "Could not start dj-digger.", timeout: "dj-digger did not respond. Try again.",
    };
    show(b, label, messages[answer?.code] ?? "Could not send to dj-digger. Try again.");
    setTimeout(() => {
      show(b, label, DJD_LABEL);
      b.disabled = false;
    }, 3000);
  }
  function add(holder, ref, place, url, matches, tilePage) {
    if (!url || buttons.has(holder)) return;
    const page = location.href;
    const b = document.createElement("button");
    b.type = "button";
    const classes = ref ? [...ref.classList].filter((c) => STYLE.test(c)) : ["sc-button", "sc-button-secondary", "sc-button-small"];
    b.className = ["djd-import", ...classes].join(" ");
    b.title = DJD_LABEL;
    b.setAttribute("aria-label", DJD_LABEL);
    const icon = Object.assign(document.createElement("img"), { src: DJD_ICON, alt: "" });
    icon.style.cssText = "width:16px;height:16px;vertical-align:middle;border-radius:3px";
    const box = document.createElement("div");
    box.append(icon);
    const label = Object.assign(document.createElement("span"), { textContent: DJD_LABEL });
    label.className = ref?.querySelector(".sc-button-label")?.className || "sc-button-label";
    b.append(box, label);
    const valid = () => b.isConnected && b.parentElement === holder && location.href === page && matches();
    b.addEventListener("click", (e) => {
      if (!e.isTrusted) return; // the page must not start a desktop app by clicking our button
      e.preventDefault();
      e.stopPropagation();
      if (!b.disabled && valid()) send(b, label, url, tilePage);
    });
    place(b);
    buttons.set(holder, { b, valid });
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
      const after = g.querySelector(":scope > .sc-button-addtoset");
      const more = g.querySelector(":scope > .sc-button-more");
      add(g, after ?? more ?? g.querySelector(":scope > button"),
        (b) => (after ? after.after(b) : g.insertBefore(b, more)), target, header);
    }
    for (const tile of document.querySelectorAll(DJD_TILE)) {
      if (buttons.has(tile)) continue;
      const anchor = djdTileAnchor(tile);
      const url = djdTarget(anchor?.getAttribute("href"));
      add(tile, null, (b) => tile.append(b), url,
        () => djdTileAnchor(tile) === anchor && djdTarget(anchor.getAttribute("href")) === url, location.pathname);
    }
  }
  // A confirmed membership change in the panel: the app, if it is already running, pulls that playlist again.
  function changed(destination) {
    api.runtime.sendMessage({ op: "playlist-changed", url: destination }).catch(() => {});
  }
  // Quick add: `last` comes only from the user's own confirmed click in the panel and lives as long as this page.
  // `pick` is an armed Zmień (see change()); `clicks` counts the user's trusted clicks.
  let last = null, auto = null, note = null, pick = null, clicks = 0;
  const hide = Object.assign(document.createElement("style"), {
    textContent: ".modal:has(.addToPlaylistTabs){opacity:0!important;pointer-events:none!important}" });
  function reveal() {
    hide.remove();
    clearInterval(auto?.timer);
    auto = null;
  }
  function closePanel() {
    djdOne(document, ".addToPlaylistTabs")?.closest(".modal")?.querySelector("button.modal__closeButton")?.click();
  }
  function notice(text, change) {
    note?.remove();
    note = document.createElement("div");
    note.className = "djd-notice";
    note.setAttribute("role", "status");
    note.style.cssText = "position:fixed;left:50%;bottom:64px;transform:translateX(-50%);z-index:2147483647;" +
      "display:flex;gap:12px;align-items:center;padding:8px 12px;border-radius:4px;background:#333;color:#fff;" +
      "font:14px/1.4 sans-serif;box-shadow:0 2px 8px rgba(0,0,0,.4)";
    note.append(Object.assign(document.createElement("span"), { textContent: text }));
    if (change) {
      const button = Object.assign(document.createElement("button"), { type: "button", textContent: "Zmień" });
      button.style.cssText = "font:inherit;color:inherit;background:none;border:1px solid currentColor;border-radius:3px;padding:2px 8px;cursor:pointer";
      button.addEventListener("click", (e) => {
        if (!e.isTrusted) return;
        note.remove();
        change();
      });
      note.append(button);
    }
    document.body.append(note);
    const shown = note;
    setTimeout(() => shown.remove(), 8000);
  }
  // Zmień only opens the panel again and writes nothing. An add this page made (`made`) is armed only if Zmień was
  // the user's one click since its notice (an earlier one may still be opening another panel): the first panel
  // that shows within 4 s is taken as this track's, and any other trusted click, another panel element, account
  // or route disarms it. Only the user's own confirmed add to another playlist in that panel then undoes `made`.
  function change(opener, made) {
    if (!opener.isConnected) return;
    pick = made && made.clicks === clicks - 1 && made.account === djdAccount() && made.page === location.href &&
      !djdOne(document, ".addToPlaylistTabs") ? { ...made, panel: null } : null;
    const armed = pick, until = Date.now() + 4000;
    const timer = armed && setInterval(() => {
      if (pick !== armed || armed.panel) return clearInterval(timer);
      if (Date.now() > until) return void (pick = null, clearInterval(timer));
      const panel = djdOne(document, ".addToPlaylistTabs");
      if (panel?.getClientRects().length) armed.panel = panel;
    }, 100);
    opener.click();
  }
  // After the user's confirmed add to `title` in the armed panel: one click undoes this page's add, never retried.
  function moved(move, title) {
    if (pick !== move) return;
    pick = null;
    const partial = () => notice(`Dodano do „${title}”; nie potwierdzono usunięcia z „${move.title}”`);
    const row = djdPanelRow(move.destination, move.panel);
    if (!row || djdAccount() !== move.account || location.href !== move.page || djdRowState(row.button) !== "added") {
      return partial();
    }
    row.button.click();
    follow(move.panel, move.destination, "free", () => {
      changed(move.destination);
      notice(`Przeniesiono do „${title}”`);
    }, partial);
  }
  function quick(opener) {
    const account = djdAccount();
    if (!last || auto || account !== last.account) return;
    const { destination, title } = last, page = location.href;
    document.head.append(hide);
    auto = { clicked: false, until: Date.now() + 4000 };
    auto.timer = setInterval(() => {
      const row = djdPanelRow(destination);
      if (row === false || Date.now() > auto.until || djdAccount() !== account) return reveal();
      if (!row) return;
      const state = djdRowState(row.button);
      if (!auto.clicked && state === "free") {
        auto.clicked = true;
        row.button.click();
      } else if (state === "added") {
        const made = auto.clicked;
        closePanel();
        reveal();
        if (made) changed(destination);
        const stamp = clicks;
        notice(made ? `Dodano do „${title}”` : `Już jest w „${title}”`,
          () => change(opener, made && { account, page, destination, title, clicks: stamp }));
      } else if (!auto.clicked) {
        reveal();
      }
    }, 100);
  }
  // Wait up to 4 s for the row of `destination` (in `panel`, when given) to show `state`; SoundCloud may redraw
  // the row meanwhile.
  function follow(panel, destination, state, done, failed) {
    const until = Date.now() + 4000;
    const timer = setInterval(() => {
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
    else pick = null;
    if (!destination || !before) return;
    const title = (link.title || link.textContent).trim().slice(0, 200);
    follow(move?.panel, destination, before === "free" ? "added" : "free", () => {
      if (djdAccount() !== account) return;
      if (before === "free") last = { account, destination, title };
      changed(destination);
      if (move) moved(move, title);
    });
  }
  function clicked(e) {
    if (!e.isTrusted) return; // our own clicks, and the page's, never start or record anything
    clicks++;
    // Any other trusted click while a quick add or an armed Zmień waits may open another track's panel, which
    // the panel's DOM cannot tell apart: leave SoundCloud's panel to the user and start nothing.
    const inPick = !!pick?.panel?.contains(e.target);
    const waiting = !!auto || (!!pick && !inPick && pick.panel?.isConnected !== false);
    if (auto) reveal();
    if (!inPick) pick = null;
    const row = e.target.closest?.(".addToPlaylistTabs button.addToPlaylistButton");
    if (row) return void remember(row);
    const button = e.target.closest?.("button");
    const opener = button?.matches(DJD_OPENER) ? button : button && button === djdPlus(button.ownerDocument) ? button : null;
    if (opener && !waiting && !opener.closest(".addToPlaylistTabs")) quick(opener);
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
  function wave() {
    const source = djdWaveSource(watch);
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
  scan();
  wave();
}
