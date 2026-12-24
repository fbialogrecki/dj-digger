// popup.js - the toolbar panel: one player for two sources, the desktop app (djdPlayer in storage.session,
// null while the app is gone) or the SoundCloud tab the background picks (browser-playing), with previous,
// play/pause, next, a seek bar and, for the app's playlists, Skip track; the link to the app; the app's
// running job with its progress and Cancel; the gates waiting for a person; and the import of the
// SoundCloud set or profile this panel was opened over. It only asks the background, which alone talks to
// the app and to SoundCloud tabs and checks every ask again.
"use strict";
const api = globalThis.browser ?? globalThis.chrome;
const $ = (id) => document.getElementById(id);
// The browser's language from _locales (English where a message is missing); {name} is filled in here.
const t = (key, values = {}) => (api.i18n?.getMessage?.(key) || "").replace(/\{(\w+)\}/g, (_, k) => values[k] ?? "");
const LOCALE = t("locale") || "en";
document.documentElement.lang = LOCALE;
for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = t(el.dataset.i18n) || el.textContent;
for (const el of document.querySelectorAll("[data-i18n-title]")) el.title = t(el.dataset.i18nTitle) || el.title;
for (const el of document.querySelectorAll("[data-i18n-label]")) {
  const text = t(el.dataset.i18nLabel);
  if (text) el.setAttribute("aria-label", (el.title = text));
}
// Main.qml's default pair (magenta-blue) per theme: rest foot, rest top, neon foot, neon top.
const DEFAULT_PAIR = { dark: ["#b8286a", "#3a5fd6", "#ff2fa8", "#1e9bff"], light: ["#ff2187", "#4d77ff", "#ff0094", "#42b1ff"] };
const PLAY = "M7 4 L21 12 L7 20 Z";
const PAUSE = "M6 4 H10 V20 H6 Z M14 4 H18 V20 H14 Z";
const EMPTY_SEED = 7; // cover.hash of no track
const DOWNLOAD = "https://djdigger.app/download/";
const MAX_HEIGHT = 600; // the browser's popup limit; past it the panel would scroll
// The optional SoundCloud approval (tab.approveSoundCloud), offered with the gates that need a person.
const CONSENT = { origins: api.runtime.getManifest().optional_host_permissions };

// root.seeded() in Main.qml (mulberry32): the same seed always draws the same record.
function seeded(state) {
  state |= 0;
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function canvas2d(el) {
  const size = el.clientWidth, ratio = devicePixelRatio || 1;
  el.width = el.height = Math.round(size * ratio);
  const ctx = el.getContext("2d");
  ctx.scale(ratio, ratio);
  return [ctx, size];
}
// ramp() in Main.qml: the way from one colour to the other in 65 [r, g, b] steps, blended in OKLCH through a
// middle hue (for nearly opposite colours the one closer to violet-blue), so nothing greys in between.
function ramp(first, second) {
  const ends = [first, second].map((hex) => {
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
      .map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
    const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
    const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
    const A = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s, B = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
    return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, Math.hypot(A, B), Math.atan2(B, A), 0.2126 * r + 0.7152 * g + 0.0722 * b];
  });
  const full = Math.PI * 2, wrap = (angle) => angle - full * Math.round(angle / full);
  let turn = wrap(ends[1][2] - ends[0][2]);
  if (Math.abs(turn) > (full * 140) / 360 && Math.abs(wrap(ends[0][2] + turn / 2 - full * 0.75)) > full / 4) turn -= full * Math.sign(turn);
  const dip = 0.5 * Math.min(1, Math.abs(turn) / Math.PI) ** 2;
  return Array.from({ length: 65 }, (_, i) => {
    const t = i / 64, [L, chroma, , Y] = ends[0].map((value, k) => value + (ends[1][k] - value) * t), hue = ends[0][2] + turn * t;
    const C = chroma * (1 - dip * 4 * t * (1 - t)), A = C * Math.cos(hue), B = C * Math.sin(hue);
    const l = (L + 0.3963377774 * A + 0.2158037573 * B) ** 3, m = (L - 0.1055613458 * A - 0.0638541728 * B) ** 3, s = (L - 0.0894841775 * A - 1.291485548 * B) ** 3;
    let rgb = [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
      -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s];
    // The luminance runs straight between the ends; outside sRGB, towards the grey of that luminance until it fits.
    const scale = Y / (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) || 0;
    rgb = rgb.map((c) => c * scale);
    const low = Math.min(...rgb), high = Math.max(...rgb);
    const fit = Math.min(1, low < 0 ? Y / (Y - low) : 1, high > 1 ? (1 - Y) / (high - Y) : 1);
    return rgb.map((c) => Math.max(0, Math.min(1, Y + (c - Y) * fit)))
      .map((c) => Math.round(255 * (c <= 0.0031308 ? c * 12.92 : 1.055 * c ** (1 / 2.4) - 0.055)));
  });
}
// The rings of the main buttons, in the same blend.
const ring = (first, second) => `linear-gradient(135deg, ${ramp(first, second).filter((_, i) => i % 8 === 0).map((c) => `rgb(${c})`)})`;
// Backdrop in Main.qml: the two colours blended along a seeded line, their middle tone pooled around a seeded spot.
function drawBackdrop(seed, first, second) {
  const [ctx, w] = canvas2d($("backdrop"));
  const random = seeded(seed), colors = ramp(first, second);
  const angle = random() * Math.PI * 2, dx = (Math.cos(angle) * w) / 2, dy = (Math.sin(angle) * w) / 2;
  const line = ctx.createLinearGradient(w / 2 - dx, w / 2 - dy, w / 2 + dx, w / 2 + dy);
  const from = random() * 0.35, to = 0.65 + random() * 0.35;
  for (let i = 0; i <= 64; i += 8) line.addColorStop(from + ((to - from) * i) / 64, `rgb(${colors[i]})`);
  ctx.fillStyle = line;
  ctx.fillRect(0, 0, w, w);
  const x = random() * w, y = random() * w;
  const spot = ctx.createRadialGradient(x, y, 0, x, y, w * (0.3 + random() * 0.4));
  spot.addColorStop(0, `rgb(${colors[32]})`);
  spot.addColorStop(1, `rgba(${colors[32]},0)`);
  ctx.fillStyle = spot;
  ctx.fillRect(0, 0, w, w);
}
// The trackCode canvas in Main.qml: radial strokes and dots from the label to the rim.
function drawCode(seed) {
  const [ctx, w] = canvas2d($("code"));
  const random = seeded(seed);
  const centre = w / 2, inner = w * (0.42 / 2 + 0.02), outer = w * 0.48;
  const patterns = [[[0, 1]], [[0, 0.5]], [[0.5, 1]], [[0.3, 0.7]], [[0, 1 / 3], [2 / 3, 1]], []];
  ctx.strokeStyle = ctx.fillStyle = "rgba(255, 255, 255, 0.6)";
  ctx.lineWidth = Math.max(1, w / 110);
  ctx.lineCap = "round";
  const count = 18 + Math.floor(random() * 10), turn = random() * Math.PI * 2;
  for (let i = 0; i < count; i++) {
    const angle = turn + ((i + 0.15 + random() * 0.7) / count) * Math.PI * 2, dx = Math.cos(angle), dy = Math.sin(angle);
    const pattern = patterns[Math.floor(random() * patterns.length)];
    for (const [a, b] of pattern) {
      const from = inner + a * (outer - inner), to = inner + b * (outer - inner);
      ctx.beginPath();
      ctx.moveTo(centre + dx * from, centre + dy * from);
      ctx.lineTo(centre + dx * to, centre + dy * to);
      ctx.stroke();
    }
    if (pattern.length === 0 || random() < 0.3) {
      for (let dots = 1 + Math.floor(random() * 3); dots > 0; dots--) {
        const r = inner + random() * (outer - inner);
        ctx.beginPath();
        ctx.arc(centre + dx * r, centre + dy * r, ctx.lineWidth * 1.2, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }
}
// Qt.darker(colour, 1.25): the HSV value over 1.25, i.e. every channel times 0.8.
const darker = (hex) =>
  "#" + [1, 3, 5].map((i) => Math.round(parseInt(hex.slice(i, i + 2), 16) * 0.8).toString(16).padStart(2, "0")).join("");

const clock = (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
// The track time now: the source's position runs on from when it was read while playing.
const elapsed = (s) => Math.min(s.duration, s.position + (s.playing && s.at ? Math.max(0, Date.now() / 1000 - s.at) : 0));
const number = new Intl.NumberFormat(LOCALE);
const percent = new Intl.NumberFormat(LOCALE, { style: "percent" });

let state = null; // djdPlayer
let status = null; // djdStatus: the native link
let webTrack = null; // the SoundCloud tab's player, as browser-playing last answered
let source = ""; // what Play last acted on or was last seen playing: "desktop" or "soundcloud" (djdPanelSource)
let shown = null, shownSource = ""; // the snapshot the transport acts on now
let coverRequest = null;
let coverSource = "";
let coverObject = "";
let dragging = false; // the seek bar is in the person's hand: the clock leaves it alone
let offer = null;
let pageUrl = "";
let waiting = ""; // the op of the click the background is still answering
let result = "";
let known = false; // storage is read: until then the app's state is unknown, so Open is not flashed
let commanding = false; // a SoundCloud command is on its way; its tab answers with a new target
let skipSent = ""; // the queue token Skip track used: one skip per position, never two on a double click
let skipWaiting = ""; // the newest skip sent, until the app's receipt of that very token (skippedToken)
// What Cancel or Skip track would act on when a press of it began, per kind of press: {id, target, key, used, up}.
const press = { pointer: null, key: null };
const down = {}; // Enter and Space: true from a key's keydown until its own keyup
let cancelSent = ""; // the operation already asked to cancel
let notice = "", noticeTimer = 0;
let room = MAX_HEIGHT; // the height the panel may take: lower once a short screen's toolbar container shows it
const ACTION_CODES = ["accepted", "panel", "sent", "busy", "update", "launch-failed", "timeout", "interrupted", "attention", "unavailable", "invalid"];
let missing = false; // the background found no usable native host (djdStatus.missing): offer the app's download
let approving = true; // the SoundCloud approval is on; until it is read no button shows

// Playing wins; with both at rest Play stays with the source it last acted on, so a poll never moves it.
function pick() {
  if (state?.playing) return "desktop";
  if (webTrack?.playing) return "soundcloud";
  if (source === "soundcloud" && webTrack) return "soundcloud";
  if (state?.title) return "desktop";
  return webTrack ? "soundcloud" : "";
}
function remember(which) {
  if (!which || which === source) return;
  source = which;
  Promise.resolve(api.storage.session.set?.({ djdPanelSource: which })).catch(() => {});
}
function say(text) {
  notice = text;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice = ""; render(state); }, 4000);
  render(state);
}
// aria-disabled, not disabled: a button that waits keeps the focus a keyboard gave it.
const block = (el, on) => (on ? el.setAttribute("aria-disabled", "true") : el.removeAttribute("aria-disabled"));
const blocked = (el) => el.getAttribute("aria-disabled") === "true";
// What Cancel would name: a running, cancellable job by its id; an older app's job (no state) by none; else nothing.
const cancelTarget = (j = state?.jobs) => !j?.busy ? null : !j.state ? {} :
  j.state === "running" && j.cancellable && j.id ? { operationId: j.id } : null;
// The app's job and stage names are English words or machine keys (unshare_read); the known ones are
// translated here, other words shown as sent, and an unknown key never: "" lets the job's name stand in.
const jobName = (label) => t("job_" + label.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "")) ||
  (/^[a-z0-9_]+$/.test(label) ? "" : label);
function bytes(n, scale) {
  const unit = scale >= 1e9 ? "gigabyte" : scale >= 1e6 ? "megabyte" : "kilobyte";
  const size = { gigabyte: 1e9, megabyte: 1e6, kilobyte: 1e3 }[unit];
  return new Intl.NumberFormat(LOCALE, { style: "unit", unit, maximumFractionDigits: 1 }).format(n / size);
}
function counts({ done, total, unit }) {
  if (!done && !total) return "";
  if (unit === "bytes") return total ? `${bytes(done, total)} / ${bytes(total, total)}` : bytes(done, done);
  const n = total ? `${number.format(done)} / ${number.format(total)}` : number.format(done);
  const name = unit ? t("unit_" + unit) : "";
  return name ? t("count", { unit: name, n }) : n;
}

const canSeek = () => !!shown && shown.duration > 0 && (shownSource === "desktop" || shown.seekable === true);
// What a seek gesture is for, "" while nothing can be sought. The app's occurrence is its playbackId, which a
// renewed skipToken, a pause or refined details keep and the same recording played again or a new session
// change. An older app sends none, so its cover seed, title and length stand in, and a tab has its target.
const trackKey = () => !canSeek() ? "" : shownSource === "desktop" && shown.playbackId ? "desktop|" + shown.playbackId :
  [shownSource, shownSource === "desktop" ? shown.seed : shown.target, shown.title, shown.duration].join("|");
// The position the person last asked for, on the bar until the source's state can have it (HOLD ms after the
// last key or drag), so a reply still on its way never pulls the bar back: {track, playbackId, fraction, at, sent}.
let hold = null;
const HOLD = 1500;
let sending = 0; // the keys' next send is due
let drag = null; // the drag in hand: {track, playbackId, cancelled}
let seekKey = null; // the arrow, Home or End held now and the target its press began on: {key, track}
const held = () => hold && shown?.duration > 0 && hold.track === trackKey() && Date.now() - hold.at < HOLD ?
  Math.min(shown.duration, hold.fraction * shown.duration + (shown.playing ? (Date.now() - hold.at) / 1000 : 0)) : null;
function tickSeek() {
  const on = canSeek();
  $("seek").disabled = !on;
  $("seek").title = shown && !on && shownSource === "soundcloud" ? t("seek_unavailable") : t("seek");
  if (dragging) return;
  const time = held() ?? (shown?.duration > 0 ? elapsed(shown) : 0);
  $("seek").value = shown?.duration > 0 ? Math.round((time / shown.duration) * 1000) : 0;
  $("elapsed").textContent = clock(time);
  $("total").textContent = clock(shown?.duration > 0 ? shown.duration : 0);
  $("seek").setAttribute("aria-valuetext", `${$("elapsed").textContent} / ${$("total").textContent}`);
}

// A notice (Skip track's outcome, a changed tab) shows below everything else, in room the size keeps for the
// language's longest one while one can come. So it changes no size and moves no control as it comes and goes.
const NOTICES = ["skipped", "skip_unconfirmed", "skip_failed", "tab_changed"];
const named = (text) => text.replaceAll("dj-digger", "dj-⁠digger"); // a word joiner keeps the name whole
// Each size is tried until the panel fits; a fake DOM without layout keeps the full one.
function fit() {
  const el = $("notice"), text = el.textContent, hidden = el.hidden;
  if (!hidden || !$("skipTrack").hidden || shownSource === "soundcloud") { // measured with the longest, shown or not
    el.textContent = named(NOTICES.map((key) => t(key)).reduce((a, b) => (b.length > a.length ? b : a)));
    el.hidden = false;
  }
  for (const size of ["full", "medium", "mini", "tight"]) {
    $("panel").dataset.size = size;
    if (!($("panel").offsetHeight > room)) break;
  }
  el.textContent = text;
  el.hidden = hidden;
}
// The container grows with the panel up to the browser's limit, which a short screen puts under 600 px. A height
// is that limit once it has held for SETTLE ms with the page still taller than its window. Firefox passes through
// lower ones for well under 100 ms as it opens or grows the panel (8 px, or the height before its content grew).
// A window taller than the limit learned shows it was none. Past the tightest size the page scrolls, never clips.
const SETTLE = 300;
let seen = 0, settling = 0;
addEventListener("resize", () => {
  if (innerHeight > room + 1) {
    room = MAX_HEIGHT;
    render(state);
  }
  if (innerHeight === seen) return; // Firefox repeats the event at an unchanged size
  seen = innerHeight;
  clearTimeout(settling);
  settling = setTimeout(() => {
    if (innerHeight === seen && innerHeight > 0 && innerHeight < room && $("panel").getBoundingClientRect().height > innerHeight + 1) {
      room = innerHeight;
      render(state);
    }
  }, SETTLE);
});
// A focused control this render hid or disabled (a finished job's Cancel, answered gates, Skip track at the
// queue's end, an import on its way) hands the keyboard to the seek bar, whose Enter and Space do nothing, so
// a key meant for the control that went changes nothing; with nothing to seek, to the record.
function keepFocus(was) {
  if (!$("panel").contains(was) || (!was.disabled && was.getClientRects().length)) return;
  ($("seek").disabled ? $("record") : $("seek")).focus();
}

let drawn = "";
function render(s) {
  const focused = document.activeElement; // before anything hides: the browser drops a hidden focus on layout
  state = s;
  if (s?.playing && webTrack) {
    webTrack = null;
    updateWebCover("");
  }
  shownSource = pick();
  if (s?.playing || webTrack?.playing) remember(shownSource);
  shown = shownSource === "desktop" ? s : shownSource === "soundcloud" ? webTrack : null;
  // A seek gesture ends with its target, so keys or a drag begun on one occurrence, source or link reach no other.
  if (hold && hold.track !== trackKey()) {
    hold = null;
    clearTimeout(sending);
    sending = 0;
  }
  if (drag && !drag.cancelled && drag.track !== trackKey()) {
    drag.cancelled = true;
    dragging = false;
  }
  const desk = shownSource === "desktop", web = shownSource === "soundcloud";

  // The link: the app running, its relay waiting for it, no app, or no link.
  const link = s ? ["ok", "link_running"] : missing ? ["bad", "link_missing"] : status?.connected ? ["wait", "link_closed"] :
    status ? ["bad", "link_offline"] : ["wait", "link_checking"];
  $("link").dataset.state = link[0];
  $("linkText").textContent = t(link[1]);
  $("link").title = !s && !missing && status && !status.connected && status.error ? status.error : "";

  // The cards: gates waiting for a person, the import this page offers, the running job.
  const needs = s?.needs ?? 0;
  $("gates").hidden = !needs;
  $("gatesText").textContent = t("gates_waiting", { n: number.format(needs) });
  $("consentButton").hidden = approving;
  $("install").hidden = !missing;
  const done = ["accepted", "panel", "sent"].includes(result);
  // Open only while the app is gone; once it runs, the record is the way to it.
  $("launchButton").hidden = !known || !!s;
  $("launchButton").disabled = !!waiting;
  const go = s ? t("show_app") : t("open_app");
  $("record").setAttribute("aria-label", go);
  $("record").title = go;
  $("record").disabled = !!waiting || missing;
  $("importButton").textContent = offer === "profile" ? t("import_profile") : t("import_playlist");
  $("importButton").hidden = !offer || done;
  $("importButton").disabled = !!waiting;
  // Showing a running app says nothing while it waits: a card would shrink the record under the pointer.
  const note = !waiting ? (ACTION_CODES.includes(result) ? t("action_" + result.replace("-", "_")) : "") :
    !s ? t("opening_app") : waiting === "import" ? t("sending_import") : "";
  $("importDone").textContent = note;
  $("importDone").hidden = !note;
  $("import").hidden = missing || ["launchButton", "importButton", "importDone"].every((id) => $(id).hidden);

  // The job: its name, how far (a bar without a made-up share while the total is unknown) and Cancel.
  const job = s?.jobs;
  $("job").hidden = !job?.busy;
  if (job?.busy) {
    const cancelling = job.state === "cancelling";
    const total = job.total || 0, part = total ? Math.min(job.done, total) : job.done || 0;
    $("jobLabel").textContent = $("jobLabel").title = cancelling ? t("job_cancelling") :
      jobName(job.label || "") || jobName(job.name || "") || t("job_working");
    if (total) $("jobBar").value = part / total;
    else $("jobBar").removeAttribute("value");
    $("jobCount").textContent = counts({ done: part, total, unit: job.unit });
    $("jobPercent").textContent = total ? percent.format(Math.floor((part / total) * 100) / 100) : "";
    $("jobCounts").hidden = !$("jobCount").textContent;
    // Cancel only what the app says can be: inert while cancelling or once asked; an older app's job always.
    const target = cancelTarget(job);
    $("cancel").hidden = !target && !cancelling;
    block($("cancel"), cancelling || (!!target?.operationId && target.operationId === cancelSent));
  }

  // Skip track: the app's playlist that can mark it Skipped, one queue position per click.
  const token = desk ? s.skipToken ?? "" : "";
  $("skipTrack").hidden = !token;
  block($("skipTrack"), !!token && token === skipSent);
  $("notice").textContent = named(notice);
  $("notice").hidden = !notice;

  const loaded = desk && !!s.title;
  $("panel").classList.toggle("idle", !loaded && !web);
  $("panel").classList.toggle("playing", !!shown?.playing);
  $("source").hidden = !shown;
  $("source").dataset.source = shownSource;
  $("sourceName").textContent = web ? "SoundCloud" : "dj-digger";
  $("title").textContent = shown ? shown.title : s ? t("nothing_playing") : t("nothing_open");
  $("title").title = shown?.title ?? "";
  $("artist").textContent = shown?.artist ?? "";
  const verb = shown?.playing ? t("pause") : t("play");
  $("toggleIcon").setAttribute("d", shown?.playing ? PAUSE : PLAY);
  $("toggle").setAttribute("aria-label", verb);
  $("toggle").title = verb;
  const can = { prev: web ? webTrack.canPrev : loaded, toggle: web ? webTrack.canToggle : loaded, next: web ? webTrack.canNext : loaded };
  for (const id of ["prev", "toggle", "next"]) {
    $(id).disabled = !can[id];
    block($(id), commanding);
  }
  fit(); // with every word in place, before the record is drawn at the size that fits
  keepFocus(focused);
  tickSeek();
  const dark = s ? s.dark : matchMedia("(prefers-color-scheme: dark)").matches;
  const pair = s?.colors ?? DEFAULT_PAIR[dark ? "dark" : "light"];
  const seed = loaded ? s.seed : EMPTY_SEED;
  const root = document.documentElement;
  root.dataset.theme = dark ? "dark" : "light";
  pair.forEach((c, i) => root.style.setProperty(`--c${i + 1}`, c));
  root.style.setProperty("--ring", ring(pair[0], pair[1]));
  root.style.setProperty("--ring-lit", ring(pair[2], pair[3]));
  root.style.setProperty("--label", darker((seed >> 5) % 2 ? pair[0] : pair[1]));
  const look = `${seed}|${pair}|${$("backdrop").clientWidth}`; // the record shrinks while cards show
  if (look !== drawn) {
    drawn = look;
    drawBackdrop(seed, pair[0], pair[1]);
    drawCode(seed);
  }
  const art = $("art");
  const picture = loaded ? s.artwork : web ? coverObject || s?.defaultArtwork || "" : "";
  if (art.getAttribute("src") !== picture) {
    art.classList.remove("ready");
    if (picture) art.src = picture;
    else art.removeAttribute("src");
  }
}

const ask = (m) => Promise.resolve(api.runtime.sendMessage(m)).catch(() => {});
// Only the canonical small SoundCloud thumbnail is fetched, without credentials or redirects.
async function updateWebCover(src) {
  if (src === coverSource) return;
  coverSource = src;
  coverRequest?.abort();
  if (coverObject) URL.revokeObjectURL(coverObject);
  coverObject = "";
  if (!src || !/^https:\/\/i1\.sndcdn\.com\/artworks-[a-zA-Z0-9_-]{1,200}-t200x200\.jpg$/.test(src)) return;
  const controller = new AbortController();
  coverRequest = controller;
  const timer = setTimeout(() => controller.abort(), 4000);
  try {
    const response = await fetch(src, { credentials: "omit", cache: "no-store", referrerPolicy: "no-referrer", redirect: "error", signal: controller.signal });
    if (!response.ok || response.headers.get("content-type")?.split(";")[0] !== "image/jpeg") return;
    const reader = response.body.getReader(), chunks = [];
    let size = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.length;
      if (size > 48 * 1024) { controller.abort(); return; }
      chunks.push(value);
    }
    if (controller.signal.aborted || state?.playing) return;
    coverObject = URL.createObjectURL(new Blob(chunks, { type: "image/jpeg" }));
    render(state);
  } catch { /* A blocked or missing cover leaves the vinyl label visible. */ }
  finally { clearTimeout(timer); }
}
// One read at a time; a read asked for meanwhile (after a command) runs once the current one ends, so
// the panel never keeps the snapshot from before the command.
let reading = null, readAgain = false;
function refreshTabs() {
  if (state?.playing) return Promise.resolve();
  if (reading) {
    readAgain = true;
    return reading;
  }
  reading = (async () => {
    try {
      do {
        readAgain = false;
        const track = await ask({ op: "browser-playing" });
        if (state?.playing) return;
        webTrack = track?.title && typeof track.target === "string" ? track : null;
      } while (readAgain);
      render(state);
      updateWebCover(shownSource === "soundcloud" ? webTrack.artwork || "" : ""); // no fetch for a tab not shown
    } finally { reading = null; }
  })();
  return reading;
}
// A SoundCloud command names the tab's current target; a changed tab refuses it and nothing is retried.
async function webCommand(action, fraction) {
  if (!webTrack || commanding) return;
  commanding = true;
  remember("soundcloud");
  render(state);
  const ok = await ask({ op: "browser-command", action, target: webTrack.target, ...(action === "seek" ? { fraction } : {}) });
  await refreshTabs();
  commanding = false;
  if (!ok) say(t("tab_changed"));
  else setTimeout(refreshTabs, 300); // SoundCloud can flip its button a moment after the click
  render(state);
}
async function act(request) {
  waiting = request.op;
  result = "";
  render(state);
  const answer = await ask(request);
  waiting = "";
  result = answer?.panel ? "panel" : answer?.code ?? "timeout";
  if (result === "opened") window.close(); // the app's window is in front; "attention" stays to say where it is
  render(state);
}
// The background turns "launch" into showing the running app (activate.request) or starting it first.
for (const id of ["launchButton", "record"]) $(id).addEventListener("click", () => act({ op: "launch" }));
$("importButton").addEventListener("click", () => act({ op: "import", url: pageUrl }));
$("art").addEventListener("load", () => $("art").classList.add("ready"));
$("art").addEventListener("error", () => {
  if (coverObject && $("art").getAttribute("src") === coverObject) {
    URL.revokeObjectURL(coverObject);
    coverObject = "";
    render(state);
  }
});
for (const op of ["prev", "toggle", "next"]) {
  $(op).addEventListener("click", () => {
    if (blocked($(op))) return;
    if (shownSource === "soundcloud") return void webCommand(op);
    remember("desktop");
    ask({ op });
  });
}
// The queue position Skip track would skip: the app's current token while the app's track is shown.
const skipTarget = () => (shownSource === "desktop" && state?.skipToken) || "";
// Cancel and Skip track name the job or queue position they were pressed on, taken when the press begins
// (pointer, Enter or Space) or, for an assistive click without a press, at the click. A job or track that
// changed meanwhile is never acted on in its place. A press acts once, so a held key's repeated clicks (also
// once a refusal re-armed the button) do nothing, nor do repeats of a key pressed elsewhere.
const bound = { cancel: cancelTarget, skipTrack: skipTarget };
for (const [id, now] of Object.entries(bound)) $(id).addEventListener("pointerdown", () => { press.pointer = { id, target: now() }; });
// One press of Enter or Space is one click on every control. A key is held from its keydown until its own
// keyup, whatever `repeat` says, since Firefox on X11 repeats a held key without it, and a held Enter clicks
// nothing more wherever the focus went. A keyup the panel never saw leaves the key held until its next press
// comes up, so that one press of Enter does nothing.
document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" && e.key !== " ") return;
  const id = e.target?.id;
  if (e.repeat || down[e.key]) {
    if (e.key === "Enter") e.preventDefault();
    if (bound[id] && press.key?.id !== id) press.key = { id, target: null, key: e.key };
    return;
  }
  down[e.key] = true;
  if (bound[id]) press.key = { id, target: bound[id](), key: e.key };
}, true);
// A press ends by its own release only (a pointer's by the pointer, a key's by that key), wherever it happens.
for (const type of ["pointerup", "pointercancel"]) document.addEventListener(type, () => { if (press.pointer) press.pointer.up = true; });
document.addEventListener("keyup", (e) => {
  down[e.key] = false;
  if (seekKey?.key === e.key) seekKey = null;
  if (press.key?.key === e.key) press.key.up = true;
}, true);
// A keyboard's click has no detail, a pointer's one. Enter clicks while held, Space and a pointer on release; a
// click once that press is over (released, and Enter's or a used one) is an assistive click without a press.
function pressed(id, now, e) {
  const p = e.detail ? press.pointer : press.key;
  if (!p || (p.up && (p.used || p.key === "Enter"))) return now();
  if (p.used) return null; // a held key's repeated click
  p.used = true;
  return p.id === id ? p.target : null;
}
$("cancel").addEventListener("click", (e) => {
  const target = pressed("cancel", cancelTarget, e), now = cancelTarget();
  if (blocked($("cancel")) || !target || !now || target.operationId !== now.operationId) return;
  // Sent once: the app answers by showing the job cancelling; it is never re-sent, least of all without the id.
  if (now.operationId) cancelSent = now.operationId;
  render(state);
  ask({ op: "cancel", ...now });
});
// The token binds the click to the track the press began on, which must still be playing: the app refuses it
// once the queue moved on. A double click's second click is no new press: one click skips one track.
$("skipTrack").addEventListener("click", async (e) => {
  const token = pressed("skipTrack", skipTarget, e);
  if (e.detail > 1 || !token || token !== skipTarget() || token === skipSent) return;
  skipSent = skipWaiting = token; // before the reply: the receipt may come first
  render(state);
  const answer = await ask({ op: "skip-track", token });
  if (skipWaiting !== token) return; // the receipt said it already, or a newer skip owns the notice
  if (answer === false) { // refused, so never sent: an explicit retry may follow, past the worker's 700 ms guard
    skipWaiting = "";
    say(t("skip_failed"));
    setTimeout(() => { if (skipSent === token) { skipSent = ""; render(state); } }, 800);
    return;
  }
  // Sent is not written: only the app's receipt says Skipped. A new token, no app or another session's state
  // may follow a write or none (expiry, a natural advance, the app refusing it, a desktop that sends no
  // receipt). A lost reply may have been sent too. The worker never sends a token twice, so a skip without
  // a receipt is neither called failed nor offered again; a receipt that comes later still says Skipped.
  if (answer !== true) return void say(t("skip_unconfirmed"));
  setTimeout(() => { if (skipWaiting === token) say(t("skip_unconfirmed")); }, 2000);
});
$("gatesOpen").addEventListener("click", () => ask({ op: "gates", choice: "open" }));
$("gatesSkip").addEventListener("click", () => ask({ op: "gates", choice: "skip" }));
const readApproval = () => api.permissions.contains(CONSENT).then((on) => { approving = on; render(state); }, () => {});
// Asked in the click itself (a user gesture); the browser may close the panel while it asks.
$("consentButton").addEventListener("click", () => api.permissions.request(CONSENT).then(readApproval, () => {}));
api.permissions.onAdded.addListener(readApproval);
api.permissions.onRemoved.addListener(readApproval);
readApproval();
$("seek").addEventListener("input", () => {
  if (drag?.cancelled) return void tickSeek(); // its target went: the bar shows the new one until the release
  drag ??= { track: trackKey(), playbackId: shown?.playbackId };
  dragging = true; // the drag takes over from the keys
  clearTimeout(sending);
  sending = 0;
  hold = null;
  $("elapsed").textContent = clock((shown?.duration ?? 0) * ($("seek").value / 1000));
  $("seek").setAttribute("aria-valuetext", `${$("elapsed").textContent} / ${$("total").textContent}`);
});
// The app's seek names the occurrence its gesture began on, when the app gave one (an older app gives none).
const seekTo = (fraction, playbackId) => shownSource === "soundcloud" ? webCommand("seek", fraction) :
  ask({ op: "seek", fraction, ...(playbackId ? { playbackId } : {}) });
$("seek").addEventListener("change", () => {
  const fraction = $("seek").value / 1000, begun = drag ?? { track: trackKey(), playbackId: shown?.playbackId }; // or a set value
  drag = null;
  dragging = false;
  if (begun.cancelled || !begun.track || begun.track !== trackKey()) return void tickSeek();
  hold = { track: begun.track, playbackId: begun.playbackId, fraction, at: Date.now(), sent: fraction };
  seekTo(fraction, begun.playbackId);
});
// A press on the bar begins its drag, even on the thumb where nothing moves until the pointer does. A release
// that changed nothing (back where it began, or cancelled) ends it a moment later, after any change it brings.
$("seek").addEventListener("pointerdown", () => { drag = { track: trackKey(), playbackId: shown?.playbackId }; });
for (const type of ["pointerup", "pointercancel"]) document.addEventListener(type, () => {
  const ended = drag;
  if (ended) setTimeout(() => {
    if (drag !== ended) return;
    drag = null;
    dragging = false;
    tickSeek();
  });
});
// The keyboard moves STEP seconds an arrow, a tenth of the track a page and to its ends with Home and End, each
// key from where the last one left the bar, so quick presses add up whatever state arrives meanwhile. Keys stop
// a second before the end, so a held arrow never ends the track. The source hears the first key at once, then
// the latest position at most every 250 ms, and only for the occurrence and source the keys were for. A key held
// while its target changes does nothing more until it is released. A drag in progress takes no keys.
const STEP = 5;
function keySeek() {
  sending = 0;
  if (!hold || hold.track !== trackKey() || hold.fraction === hold.sent) return;
  if (shownSource === "soundcloud" && commanding) return void (sending = setTimeout(keySeek, 250)); // its tab answers first
  hold.sent = hold.fraction;
  seekTo(hold.sent, hold.playbackId);
  sending = setTimeout(keySeek, 250);
}
$("seek").addEventListener("keydown", (e) => {
  const length = shown?.duration;
  const steps = { ArrowRight: STEP, ArrowUp: STEP, ArrowLeft: -STEP, ArrowDown: -STEP, PageUp: length / 10, PageDown: -length / 10,
    Home: -Infinity, End: Infinity };
  if (!(e.key in steps) || e.altKey || e.ctrlKey || e.metaKey) return;
  e.preventDefault();
  if (dragging || !canSeek()) return;
  if (seekKey?.key !== e.key) seekKey = { key: e.key, track: trackKey() };
  else if (seekKey.track !== trackKey()) return; // held, or repeated without its keyup, across a change
  const from = held();
  if (from === null) hold = { track: trackKey(), playbackId: shown.playbackId, sent: null };
  const time = Math.min(Math.max(0, length - 1), Math.max(0, (from ?? elapsed(shown)) + steps[e.key]));
  hold.fraction = time / length;
  hold.at = Date.now();
  tickSeek();
  if (!sending) keySeek();
});
setInterval(tickSeek, 250);
setInterval(refreshTabs, 2000);
// The release page opens in a tab of its own, and the panel goes once it has (Firefox would leave it over the tab).
$("download").addEventListener("click", () => Promise.resolve(api.tabs.create({ url: DOWNLOAD })).then(() => window.close(), () => {}));
api.storage.session.onChanged.addListener((changes) => {
  if (changes.djdStatus) {
    status = changes.djdStatus.newValue ?? null;
    missing = !!status?.missing;
  }
  if (changes.djdPlayer && skipWaiting && changes.djdPlayer.newValue?.skippedToken === skipWaiting) {
    skipWaiting = "";
    say(t("skipped"));
  }
  if (changes.djdPlayer || changes.djdStatus) render(changes.djdPlayer ? changes.djdPlayer.newValue : state);
});
render(null);
api.storage.session.get(["djdPlayer", "djdStatus", "djdPanelSource"]).then(({ djdPlayer, djdStatus, djdPanelSource }) => {
  status = djdStatus ?? null;
  missing = !!djdStatus?.missing;
  source = djdPanelSource === "desktop" || djdPanelSource === "soundcloud" ? djdPanelSource : "";
  known = true;
  render(djdPlayer);
  refreshTabs();
});

// The page this panel was opened over: a SoundCloud playlist or profile can be imported. The URL is read only
// now (the activeTab grant of this click) and only the background decides what it is.
api.tabs.query({ active: true, currentWindow: true }).then(async ([tab]) => {
  pageUrl = tab?.url ?? "";
  offer = pageUrl ? (await ask({ op: "page", url: pageUrl }))?.kind ?? null : null;
  render(state);
}, () => {});
