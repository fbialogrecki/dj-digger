// background.js - Chrome service worker and Firefox event page (one file, MV3).
// Commands arrive only through the native messaging port (protocol: plan section 3); this file
// is the trust boundary of plan section 4: allowlisted hosts, own tabs only, no checkout.
"use strict";
// ponytail: Chrome loads dom.js with importScripts; Firefox lists it in manifest background.scripts
if (typeof importScripts === "function") importScripts("dom.js", "playlist-write.js");

const api = globalThis.browser ?? globalThis.chrome;
const HOST = "com.github.fbialogrecki.djdigger";
const PROTOCOL = 1;
const INSTANCE = crypto.randomUUID();
const manifest = api.runtime.getManifest();
const ACTION_TIMEOUT_MS = 15000;
const GOTO_TIMEOUT_MS = 30000;
// Window used for the hidden pass. Minimized throttles timers, but on Wayland an unfocused window still pops up (spike R2).
const HIDDEN = { state: "minimized" };

class Err extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------- allowlist (allowlist.json)

let allow;
let handoffRoutes;
const parse = (url) => {
  try {
    return new URL(url);
  } catch {
    return null;
  }
};
// The allowlist group a URL belongs to, or null: https only, default port, no credentials,
// exact host / "www." / subdomain boundaries exactly as links.py and store_urls.py.
function groupOf(url) {
  const u = typeof url === "string" ? parse(url) : url;
  if (!u || !allow.schemes.includes(u.protocol.slice(0, -1)) || u.username || u.password || u.port) {
    return null;
  }
  for (const g of Object.values(allow.groups)) {
    for (const h of g.hosts) {
      if (u.hostname === h || (g.www && u.hostname === "www." + h) || (g.subdomains && u.hostname.endsWith("." + h))) {
        return g;
      }
    }
  }
  return null;
}
function cleanPath(u) {
  let p = u.pathname;
  try {
    p = decodeURIComponent(p);
  } catch {
    // keep the raw path
  }
  p = p.toLowerCase().replace(/\/{2,}/g, "/");
  return p.length > 1 ? p.replace(/\/$/, "") : p;
}
// Beatport serves every route under a locale prefix too (/de/checkout/…), so the bare path counts.
const isForbidden = (g, p) => {
  const bare = p.replace(/^\/[a-z]{2}(?:-[a-z]{2})?(?=\/|$)/, "");
  return g.forbiddenPaths.some((f) => [p, bare].some((q) => q === f || q.startsWith(f + "/")));
};
// Non-allowlisted URLs (OAuth popups carry code= and state=) are reduced to their host; an allowlisted
// one loses the query parameters that carry a credential (an OAuth callback back at the gate's site, a
// jwt on a download link, a PKCE challenge).
const SECRET_PARAMS = ["code", "state", "jwt", "token", "access_token", "oauth_token", "code_challenge"];
function safeUrl(url) {
  const u = parse(url);
  if (!u) return "";
  if (url === "about:blank") return u.href;
  if (groupOf(u)) {
    if (SECRET_PARAMS.some((k) => u.searchParams.has(k))) for (const k of SECRET_PARAMS) u.searchParams.delete(k);
    return u.href;
  }
  return u.protocol.startsWith("http") ? `${u.protocol}//${u.hostname}/` : u.protocol;
}
const redactMessage = (m) => String(m ?? "").replace(/https?:\/\/[^\s"')]+/g, safeUrl);
// A URL the extension may navigate an own tab to.
function navigable(url) {
  const u = parse(url);
  const g = u && groupOf(u);
  if (!g) throw new Err("refused", `host is not allowlisted: ${safeUrl(url)}`);
  const p = cleanPath(u);
  if (g.allowedPaths && !g.allowedPaths.includes(p)) throw new Err("refused", `path is not allowed on ${u.hostname}`);
  if (isForbidden(g, p)) throw new Err("forbidden", `checkout and payment pages are never opened: ${safeUrl(url)}`);
  return u.href;
}

function handoffKey(url) {
  if (typeof url !== "string" || url.length > 512) return null;
  for (const [group, pattern] of handoffRoutes) {
    if (!pattern.test(url)) continue;
    const { hostname, pathname } = parse(url);
    const parts = pathname.replace(/\/$/, "").split("/");
    if (group === "beatport") {
      const [kind, , number] = parts.slice(-3);
      return `${hostname}/${kind}/${number.replace(/^0+/, "")}`;
    }
    return (group === "bandcamp" ? hostname : hostname.replace(/^www\./, "")) + parts.join("/");
  }
  return null;
}

// ---------------------------------------------------------------- registry of owned tabs

// One work window per session; several sessions (cart, gate batch, sign-in) run at once, each in its
// own window, and a command only ever touches the window and tabs of its own windowId.
const windows = new Map(); // windowId -> {visible, spare}; spare = blank tab reused by the first tab.new
let openingWorkWindows = 0;
const closingWorkWindows = new Set();
// Background sessions (carts, plan F10/Z1): a virtual window whose tabs are inactive tabs of the
// person's own last focused window ({background: true, host}); nothing new appears on screen, and
// closing the session closes only its tabs, never the person's window.
const owned = new Map(); // tabId -> {popup, windowId}; a popup belongs to its opener's window
const downloads = new Map(); // attributed downloadId -> tabId
// Offscreen sessions (Chromium, plan F4b): a virtual window has a negative id and no browser window, a
// virtual tab is an iframe of offscreen.html. -1 is the browser's "no tab" (webRequest reports the
// requests of the offscreen document as tab -1), so virtual ids start at -2.
const frames = new Map(); // virtual tabId -> {tabId, nonce, windowId, url, loads, port, pending, seq}
let nextVirtual = -2;
const isVirtual = (id) => id < 0;
const closing = new Set(); // tabs the checkout guard is already closing
const persist = () =>
  api.storage.session
    .set({ djdRegistry: { windows: [...windows], owned: [...owned], downloads: [...downloads] } })
    .catch(() => {});
const setStatus = (s) => api.storage.session.set({ djdStatus: { instance: INSTANCE, since: Date.now(), ...s } }).catch(() => {});

// A restarted background has a new INSTANCE, so the app has ended every session of the old one: the
// windows it left behind belong to nobody and are closed (a window of a live session is never here).
async function restore() {
  await closeOffscreen(); // a previous instance's offscreen document and frame script
  const { djdRegistry: r } = await api.storage.session.get("djdRegistry");
  if (!r) return;
  for (const [id] of r.owned ?? []) if (!isVirtual(id)) await api.tabs.remove(id).catch(() => {});
  for (const [id, w] of r.windows ?? []) {
    if (!isVirtual(id)) await api.windows.remove(id).catch(() => {});
    else if (w?.ownsHost) await api.windows.remove(w.host).catch(() => {}); // a window it had to make
  }
  for (const [id, tabId] of r.downloads ?? []) downloads.set(id, tabId);
  persist();
}
function workWindow(windowId) {
  const w = windows.get(windowId);
  if (!w) throw new Err("no_window", "no such work window, call window.open first");
  return w;
}
// Ends one work window: its tabs (popups elsewhere included) are closed and reported with tab.removed,
// then window.removed. Used for window.close, a window the user closed by hand and app-offline.
async function dropWindow(windowId) {
  const w = windows.get(windowId);
  if (!w) return; // not ours, or already dropped: never touch it
  const host = w.offscreen || (w.background && !w.ownsHost) ? null : (w.background ? w.host : windowId);
  if (host !== null) closingWorkWindows.add(host);
  windows.delete(windowId);
  const ids = [...owned].filter(([, v]) => v.windowId === windowId).map(([id]) => id);
  for (const id of ids) {
    owned.delete(id);
    closing.delete(id);
    killFrame(id);
    emit({ event: "tab.removed", tabId: id });
  }
  emit({ event: "window.removed", windowId });
  persist();
  if (w.offscreen) {
    // its frames go with the document; a provider tab a frame opened is a real tab
    await Promise.all(ids.filter((id) => !isVirtual(id)).map((id) => api.tabs.remove(id).catch(() => {})));
    if (![...windows.values()].some((x) => x.offscreen)) await closeOffscreen();
    return;
  }
  try {
    await Promise.all(ids.map((id) => api.tabs.remove(id).catch(() => {})));
    if (host !== null) await api.windows.remove(host).catch(() => {}); // already gone is fine
  } finally {
    closingWorkWindows.delete(host);
  }
}
function need(tabId) {
  if (!owned.has(tabId)) throw new Err("not_owned", "tab is not owned by dj-digger");
}
// A command that needs a real browser tab or window: a virtual one has none.
function offscreenRefused() {
  return new Err("offscreen", "not available in the offscreen window; it runs without a browser window");
}
function realTab(tabId) {
  need(tabId);
  if (isVirtual(tabId)) throw offscreenRefused();
}
const vtab = (id) => {
  const f = frames.get(id);
  if (!f) throw new Err("tab_closed", "tab no longer exists");
  return { id, windowId: f.windowId, url: f.url, status: f.port ? "complete" : "loading" };
};
async function getTab(tabId) {
  need(tabId);
  if (isVirtual(tabId)) return vtab(tabId);
  try {
    return await api.tabs.get(tabId);
  } catch {
    throw new Err("tab_closed", "tab no longer exists");
  }
}
const currentUrl = (tab) => tab.url || tab.pendingUrl || "";
const isBlank = (url) => url === "" || url === "about:blank";
// dom.*, tab.html and tab.capture need an allowlisted page that allows page access; navigation
// (goto, reload) also accepts a blank tab, which has nothing to read.
async function pageTab(tabId, { nav = false } = {}) {
  const tab = await getTab(tabId);
  const url = currentUrl(tab);
  const g = groupOf(url);
  if (g ? !nav && g.dom === false : !(nav && isBlank(url))) throw new Err("refused", `tab is on ${safeUrl(url)}`);
  return tab;
}

// ---------------------------------------------------------------- offscreen sessions (plan F4b)

// The hidden gate pass runs in iframes of offscreen.html (Chromium: no browser window at all), for the
// allowlist groups marked "frames" (Hypeddit).
// Two kinds of port reach the one onConnect listener below, and nothing else does:
//   "offscreen"  from offscreen.html itself: background -> it {op:"load"|"remove", nonce, url}
//   <nonce>      from frame.js, the content script of a gate framed by offscreen.html:
//                background -> frame {id, op:"run"|"html"|"cancel", ...}, frame -> background {id, res}
//                or {op:"open", url}: the page's window.open, honoured only for popupUrl()
// A frame's port is admitted only when it has no tab, comes from a frame below the top one, from an
// allowlisted URL of a "frames" group, under the nonce of a live virtual tab (admit()); everything it
// sends is untrusted page data.
const OFFSCREEN_PORT = "offscreen";
const FRAME_SCRIPTS = ["djd-frame", "djd-frame-main"];
const PORT_WAIT_MS = 5000;
let offscreenPort = null; // the offscreen document's port
let offscreenStart = null; // promise of the running or finished start
let offscreenHello = null;
let offscreenClosed = Promise.resolve(); // the last document's end: the browser allows one at a time

const tellOffscreen = (m) => {
  try {
    offscreenPort?.postMessage(m);
  } catch {
    // its disconnect handler ends the sessions
  }
};

async function startOffscreen() {
  const matches = Object.values(allow.groups).filter((g) => g.frames).flatMap((g) => g.hosts.flatMap((h) => [
    `https://${h}/*`, ...(g.www ? [`https://www.${h}/*`] : []), ...(g.subdomains ? [`https://*.${h}/*`] : []),
  ]));
  await offscreenClosed;
  const connected = new Promise((r) => (offscreenHello = r));
  await api.scripting.unregisterContentScripts({ ids: FRAME_SCRIPTS }).catch(() => {});
  await api.scripting.registerContentScripts([
    { id: FRAME_SCRIPTS[0], matches, js: ["dom.js", "frame.js"], allFrames: true, runAt: "document_idle", persistAcrossSessions: false },
    // page world, before the page's own scripts: no popups and no sound from a framed gate
    { id: FRAME_SCRIPTS[1], matches, js: ["frame-main.js"], allFrames: true, runAt: "document_start", world: "MAIN", persistAcrossSessions: false },
  ]);
  await api.offscreen.createDocument({
    url: "offscreen.html", reasons: audio ? ["AUDIO_PLAYBACK", "IFRAME_SCRIPTING"] : ["IFRAME_SCRIPTING"],
    justification: "Runs download gates (Hypeddit) in hidden frames, since a hidden browser window cannot be made on every desktop, and plays protected SoundCloud tracks in SoundCloud's own player for the DJ Digger app.",
  });
  await Promise.race([connected, sleep(PORT_WAIT_MS).then(() => Promise.reject(new Err("offscreen", "offscreen document did not start")))]);
}
// True when offscreen sessions work here (not in Firefox); a failed start is cleaned up and means false.
let offscreenWhyNot = ""; // why the last start was refused, told to the app with offscreen:false
async function openOffscreen() {
  if (!api.offscreen?.createDocument || !api.scripting?.registerContentScripts) {
    offscreenWhyNot = "this browser has no offscreen documents";
    return false;
  }
  try {
    await (offscreenStart ??= startOffscreen());
    return true;
  } catch (e) {
    offscreenWhyNot = redactMessage(e?.message ?? String(e));
    await closeOffscreen();
    return false;
  }
}
function closeOffscreen() {
  offscreenStart = null;
  offscreenPort = null;
  return (offscreenClosed = offscreenClosed.then(async () => {
    await api.scripting?.unregisterContentScripts?.({ ids: FRAME_SCRIPTS }).catch(() => {});
    await api.offscreen?.closeDocument().catch(() => {});
  }));
}

// A track SoundCloud only streams with DRM plays in its own embeddable player, framed by offscreen.html, where
// it may start without a click. The app sends a track number and steers; no audio and no address passes here.
// ponytail: the document serves the gates or the player, never both, so a gate keeps a document of its own.
// While a track is loaded the gates use the minimized window; a separate document needs browsers to allow two.
let audio = null; // {id, state}: the app's token of the loaded track; "playing" once its time moves, or "error"
function currentAudio(id) {
  if (!audio || audio.id !== id) throw new Err("no_player", "this track is no longer loaded");
}
async function stopAudio() {
  if (!audio) return;
  audio = null;
  await closeOffscreen();
}
function onAudio(m) {
  if (!audio || m.id !== audio.id || !["playing", "paused", "progress", "finished", "error"].includes(m.state)) return;
  if (m.state === "error" || m.position > 0) audio.state ??= m.state === "error" ? "error" : "playing";
  emit({ event: "audio", player: audio.id, state: m.state,
    position: Number.isFinite(m.position) && m.position >= 0 ? m.position : null });
}
const steer = (method, value = () => null) => async (args) => {
  currentAudio(args.player);
  const v = value(args);
  if (v !== null && !(Number.isFinite(v) && v >= 0)) throw new Err("refused", "not a number the player takes");
  tellOffscreen({ op: "audio", method, value: v });
};

function newFrame(windowId, url) {
  const tabId = nextVirtual--;
  const nonce = crypto.randomUUID();
  frames.set(tabId, { tabId, nonce, windowId, url: "about:blank", loads: 0, port: null, pending: new Map(), seq: 0 });
  owned.set(tabId, { popup: false, windowId });
  persist();
  tellOffscreen({ op: "load", nonce, url });
  return tabId;
}
// The frame is removed and anything waiting on it is released; the caller reports and unregisters it.
function killFrame(tabId) {
  const f = frames.get(tabId);
  if (!f) return;
  frames.delete(tabId);
  tellOffscreen({ op: "remove", nonce: f.nonce });
  f.port?.disconnect();
  f.port = null;
  for (const done of f.pending.values()) done(undefined);
}

// Decides who a new port is: "offscreen", a frame entry, or null (disconnected at once).
function admit(p) {
  const s = p.sender ?? {};
  const f = [...frames.values()].find((x) => x.nonce === p.name);
  // No tab here: the offscreen document and its frames are not in one. Chrome sets frameId only
  // together with tab, so a port is told by its URL and the frame's nonce, never by frameId.
  if (!s.tab) {
    if (p.name === OFFSCREEN_PORT && s.url === api.runtime.getURL("offscreen.html") && offscreenStart) {
      offscreenPort = p;
      offscreenHello?.();
      return OFFSCREEN_PORT;
    }
    if (f && groupOf(s.url)?.frames) {
      f.port?.disconnect(); // an older document of the same frame
      Object.assign(f, { port: p, url: s.url });
      f.loads++;
      emit({ event: "tab.updated", tabId: f.tabId, url: safeUrl(s.url) });
      return f;
    }
  }
  p.disconnect();
  return null;
}
// The popups a framed gate may open (plan F10), each as an inactive tab without an opener, by the group
// of the frame's own page: for Hypeddit, Spotify's sign-in for its Connect step; the callback tells the
// gate through Hypeddit's storage, so no opener is needed.
function popupUrl(g, url) {
  const u = parse(url);
  if (g !== allow.groups.hypeddit || u?.origin !== "https://accounts.spotify.com" || u.pathname !== "/authorize" ||
      u.username || u.password) return null;
  return groupOf(parse(u.searchParams.get("redirect_uri") ?? "")) === g ? u.href : null;
}
async function openFramePopup(f, url) {
  const href = popupUrl(groupOf(f.url), url);
  const opener = f.tabId;
  if (!href || !frames.has(opener)) return;
  const host = (await api.windows.getLastFocused({ windowTypes: ["normal"] }).catch(() => null))?.id;
  if (host == null) return; // no window to keep it out of the way in: the row is deferred as before
  const tab = await api.tabs.create({ windowId: host, url: href, active: false }).catch(() => null);
  if (!tab || !frames.has(opener)) return void (tab && api.tabs.remove(tab.id).catch(() => {}));
  owned.set(tab.id, { popup: true, windowId: f.windowId });
  persist();
  mute(tab.id);
  emit({ event: "tab.created", tabId: tab.id, openerTabId: opener, url: safeUrl(href) });
}
function onPortMessage(who, m) {
  if (!m || typeof m !== "object") return;
  if (who === OFFSCREEN_PORT) return void (m.op === "audio" && onAudio(m));
  if (m.op === "open") return void openFramePopup(who, m.url);
  const done = who.pending.get(m.id);
  who.pending.delete(m.id);
  done?.(m.res !== null && typeof m.res === "object" ? m.res : { ok: false, code: "dom_error", message: "bad reply from the frame" });
}
function onPortGone(who, p) {
  if (who === OFFSCREEN_PORT) {
    if (offscreenPort !== p) return; // closed on purpose
    offscreenPort = null; // the document is gone: so are its frames
    if (audio) onAudio({ id: audio.id, state: "error" });
    stopAudio();
    for (const [id, w] of windows) if (w.offscreen) dropWindow(id);
    return;
  }
  if (who.port !== p) return;
  who.port = null;
  for (const done of who.pending.values()) done(undefined);
  who.pending.clear();
}
// The only onConnect listener; the listeners on the port itself are added at once, the
// decision follows when the allowlist is loaded.
api.runtime.onConnect.addListener((p) => {
  const who = ready.then(() => admit(p));
  p.onMessage.addListener((m) => who.then((w) => w && onPortMessage(w, m)));
  p.onDisconnect.addListener(() => who.then((w) => w && onPortGone(w, p)));
});

// One request to a virtual tab's content script (djDom.html or djDom.run); undefined when its document went away first.
const askFrame = (f, func, arg) => new Promise((done) => {
  const id = ++f.seq;
  f.pending.set(id, done);
  try {
    f.port.postMessage(func === djDom.html ? { id, op: "html", maxBytes: arg } : { id, op: "run", spec: arg });
  } catch {
    f.pending.delete(id);
    done(undefined);
  }
});
// goto/reload of a virtual tab: ready when the new document's content script has connected.
async function navigateFrame(tabId, url, timeoutMs, ctx) {
  const f = frames.get(tabId);
  if (!f) throw new Err("tab_closed", "tab no longer exists");
  const seen = f.loads;
  tellOffscreen({ op: "load", nonce: f.nonce, url });
  await pollUntil(() => f.loads > seen || !frames.has(tabId), timeoutMs, ctx.signal, "page load");
  if (!frames.has(tabId)) throw new Err("tab_closed", "tab no longer exists");
  return { url: safeUrl(f.url), status: null }; // no webRequest status for a frame
}

// ---------------------------------------------------------------- native port and events

let port = null;
let failures = 0;
let missing = false; // the last disconnect said there is no usable host (NO_HOST)
const send = (m) => {
  if (!port) return false;
  try {
    port.postMessage(m);
    return true;
  } catch {
    // the disconnect handler reconnects
    return false;
  }
};
const emit = (e) => send(e);

async function browserInfo() {
  if (api.runtime.getBrowserInfo) {
    const i = await api.runtime.getBrowserInfo();
    return { name: i.name.toLowerCase(), version: i.version };
  }
  const ua = navigator.userAgent;
  const m = ua.match(/(Edg|OPR)\/([\d.]+)/) ?? ua.match(/(Chrome)\/([\d.]+)/);
  return { name: { Edg: "edge", OPR: "opera", Chrome: "chrome" }[m?.[1]] ?? "unknown", version: m?.[2] ?? "" };
}
const siteAccess = () => api.permissions.contains({ origins: manifest.host_permissions });
// The optional secure.soundcloud.com permission the person turns on in the panel or the welcome page: without
// it tab.approveSoundCloud refuses (and the browser would let no script into that page anyway).
const consentAccess = () => api.permissions.contains({ origins: manifest.optional_host_permissions });
async function hello() {
  const native = port;
  const info = await browserInfo();
  const permissions = await siteAccess();
  const soundcloudConsent = await consentAccess();
  if (port !== native) return;
  helloSent = send({
    event: "hello", browser: info.name, version: manifest.version, browserVersion: info.version,
    protocol: PROTOCOL, instance: INSTANCE, permissions, soundcloudConsent, playlistWrite: true, playlistRemove: true,
  });
  advanceDesktopAction();
}
// Site access or SoundCloud approval granted or taken back in the browser: the app learns it live.
const sitesChanged = () =>
  Promise.all([siteAccess(), consentAccess()])
    .then(([granted, soundcloudConsent]) => emit({ event: "permissions", granted, soundcloudConsent }), () => {});
api.permissions.onAdded.addListener(sitesChanged);
api.permissions.onRemoved.addListener(sitesChanged);
function connect() {
  if (port) return;
  let p;
  try {
    p = api.runtime.connectNative(HOST);
  } catch (e) {
    return retry(e);
  }
  port = p;
  p.onMessage.addListener((m) => {
    failures = 0;
    if (missing) {
      missing = false; // the host was installed meanwhile
      setStatus({ connected: true });
    }
    onMessage(m);
  });
  p.onDisconnect.addListener(() => {
    const e = api.runtime.lastError ?? p.error;
    port = null;
    for (const controller of running.values()) controller.abort();
    helloSent = false;
    stopAudio();
    desktopLost();
    setPlayer(null);
    retry(e);
  });
  // A missing host only ever disconnects: until a host answers, the status stays "missing" between retries
  // (the relay answers at once, app-offline without the app).
  if (!missing) setStatus({ connected: true });
  hello().catch(() => {});
}
// No usable host: never registered (the app is not installed or never started: Chrome "Specified native
// messaging host not found.", Firefox "No such native application ..."), or registered by an app too old
// to list this extension's ID ("... is forbidden.", Firefox "... does not have permission ..."). The
// welcome page and the panel then offer the download of the desktop app.
const NO_HOST = /not found|no such native application|forbidden|not have permission/i;
function retry(e) {
  const error = redactMessage(e?.message);
  missing = NO_HOST.test(error);
  setStatus({ connected: false, error, missing });
  if (missing) finishDesktopAction("missing");
  setTimeout(connect, Math.min(30000, 1000 * 2 ** failures++));
}

// ---------------------------------------------------------------- player panel (popup.html)

// The app sends {cmd: "player.state", args} (no id, no reply) when its player, its running job or the gates
// waiting for a person change, and on hello. It is kept, checked, in storage.session (djdPlayer; null while
// the app is gone), where the popup reads it, and never leaves the browser; `needs` is also the action's
// badge. The popup asks by runtime.sendMessage; only the popup page of this extension is heard (frames, the
// offscreen document and other content scripts are not; soundcloud.js only for an import), and a checked
// player command goes to the app as {event: "player.command", op, ...}. Playlist page
// imports can start the desktop and wait for admission.
const PLAYER_OPS = ["prev", "toggle", "next"];
const MAX_ARTWORK = 48 * 1024;
const ARTWORK = /^data:image\/(?:jpeg|png);base64,[A-Za-z0-9+/]+={0,2}$/;
const COLOR = /^#[0-9a-f]{6}$/i;
const isId = (v) => typeof v === "string" && /^[a-f0-9]{32}$/.test(v);
const cut = (v, n) => (typeof v === "string" ? v.slice(0, n) : "");
const count = (v, max) => (Number.isInteger(v) && v >= 0 && v <= max ? v : 0);
const seconds = (v, max) => (typeof v === "number" && v >= 0 && v <= max ? v : 0); // NaN fails both
function jobState(j) {
  const counts = { done: count(j?.done, Number.MAX_SAFE_INTEGER), total: count(j?.total, Number.MAX_SAFE_INTEGER) };
  if (!["running", "cancelling", "finished", "idle"].includes(j?.state)) {
    return { ...counts, busy: j?.busy === true, label: cut(j?.label, 120) }; // legacy snapshot
  }
  const name = cut(j.name, 120), stage = cut(j.stage, 120);
  return {
    ...counts, name, stage, label: stage || name, state: j.state,
    busy: j.state === "running" || j.state === "cancelling",
    id: isId(j.id) ? j.id : "",
    unit: ["tracks", "files", "bytes", "playlists", "items", "links", "gates"].includes(j.unit) ? j.unit : "",
    cancelled: j.cancelled === true, cancellable: j.cancellable === true,
  };
}
function playerState(a) {
  a = a && typeof a === "object" ? a : {};
  const colors = Array.isArray(a.colors) && a.colors.length === 4 && a.colors.every((c) => typeof c === "string" && COLOR.test(c)) ? a.colors : null;
  return {
    title: cut(a.title, 300), artist: cut(a.artist, 300), playing: a.playing === true,
    position: seconds(a.position, 1e6), duration: seconds(a.duration, 1e6), at: seconds(a.at, 1e11),
    seed: Number.isInteger(a.seed) && a.seed >= 0 && a.seed < 2 ** 32 ? a.seed : 7,
    artwork: typeof a.artwork === "string" && a.artwork.length <= MAX_ARTWORK && ARTWORK.test(a.artwork) ? a.artwork : "",
    ...(typeof a.defaultArtwork === "string" && a.defaultArtwork.length <= MAX_ARTWORK && ARTWORK.test(a.defaultArtwork) ? { defaultArtwork: a.defaultArtwork } : {}),
    colors, dark: a.dark === true,
    jobs: jobState(a.jobs),
    needs: count(a.needs, 999),
    ...Object.fromEntries(["playbackId", "skipToken", "skippedToken"].filter((k) => isId(a[k])).map((k) => [k, a[k]])),
  };
}
const quiet = (p) => Promise.resolve(p).catch(() => {}); // Chrome before 123 answers some of these with no promise
function setPlayer(s) {
  api.storage.session.set({ djdPlayer: s }).catch(() => {});
  const needs = s?.needs ?? 0;
  quiet(api.action.setBadgeText({ text: needs ? String(needs) : "" }));
  if (needs) quiet(api.action.setBadgeBackgroundColor({ color: s.colors?.[2] ?? "#ff0094" })); // the neon foot
  showMenus(!!s);
}
// the import entries only while an app is there to take them
const showMenus = (on) => MENUS.forEach((id) => quiet(api.contextMenus.update(id, { visible: on })));

// Validate the URL before offering an import. Track links are available from the
// context menu. Regular sets and system sets are also available on the playlist page.
const SC_HOSTS = ["soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"];
const SC_SET = /^\/([A-Za-z0-9_-]+)\/sets\/([A-Za-z0-9_-]+)\/?$/;
const SC_SYSTEM_SET = /^\/discover\/sets\/(new-for-you|weekly)(?::|%3[aA])(?::|%3[aA])([A-Za-z0-9_-]+)\/?$/;
const SC_PROFILE = /^\/([A-Za-z0-9_-]+)(?:\/(?:sets|tracks|albums|popular-tracks|reposts))?\/?$/;
const SC_TRACK = /^\/([A-Za-z0-9_-]+)\/([A-Za-z0-9_-]+)\/?$/; // after SC_PROFILE, so a profile tab is never one
const SC_NOT_TRACKS = new Set(["likes", "followers", "following", "comments", "spotlight"]);
// SoundCloud's own pages that look like a profile
const SC_PAGES = new Set(["discover", "feed", "stream", "you", "search", "upload", "charts", "settings", "messages",
  "notifications", "pages", "signin", "logout", "people", "tags", "terms-of-use", "pro", "mobile", "jobs", "imprint"]);
function importTarget(url) {
  const u = typeof url === "string" && url.length <= 512 ? parse(url) : null;
  if (!u || u.protocol !== "https:" || u.username || u.password || u.port || !SC_HOSTS.includes(u.hostname)) return null;
  const system = SC_SYSTEM_SET.exec(u.pathname);
  if (system) return { kind: "system-set", url: `https://soundcloud.com/discover/sets/${system[1]}::${system[2]}` };
  const set = SC_SET.exec(u.pathname);
  if (set) return SC_PAGES.has(set[1].toLowerCase()) ? null : { kind: "set", url: `https://soundcloud.com/${set[1]}/sets/${set[2]}` };
  const profile = SC_PROFILE.exec(u.pathname);
  const track = profile ? null : SC_TRACK.exec(u.pathname);
  const user = (profile ?? track)?.[1];
  if (!user || SC_PAGES.has(user.toLowerCase())) return null;
  if (profile) return { kind: "profile", url: `https://soundcloud.com/${user}` };
  return SC_NOT_TRACKS.has(track[2]) ? null : { kind: "track", url: `https://soundcloud.com/${user}/${track[2]}` };
}
// What the popup may ask of the player, checked; null for anything else.
function command(m) {
  if (PLAYER_OPS.includes(m.op)) return { op: m.op };
  if (m.op === "cancel") {
    const job = desktop?.jobs;
    if (!job?.busy) return null;
    // A legacy desktop has no operation ids. Never substitute the newest id for a stale click.
    if (!job.state && !("operationId" in m)) return { op: m.op };
    if (job.state === "running" && job.cancellable && job.id && m.operationId === job.id)
      return { op: m.op, operationId: m.operationId };
    return null;
  }
  if (m.op === "seek" && typeof m.fraction === "number" && m.fraction >= 0 && m.fraction <= 1) return { op: "seek", fraction: m.fraction };
  if (m.op === "gates" && (m.choice === "open" || m.choice === "skip")) return { op: "gates", choice: m.choice };
  return null;
}

// One click can wait for the desktop across reconnects. Only the same desktop
// instance may retry a delivery that may already have been accepted.
const DESKTOP_TIMEOUT_MS = 20000;
let helloSent = false;
let desktop = null;
let relayOffline = false;
let canLaunch = false;
let desktopAction = null;
function desktopLost() {
  desktop = null;
  library?.done(null);
  tellPages();
  relayOffline = false;
  canLaunch = false;
  if (desktopAction) desktopAction.sent = false;
}
function finishDesktopAction(code) {
  if (!desktopAction) return;
  const { replies, timer, target } = desktopAction;
  desktopAction = null;
  clearTimeout(timer);
  // An accepted profile opened the app's panel, where the person now chooses; an older app imports it all at once.
  const panel = code === "accepted" && target?.kind === "profile" && !!desktop?.abilities.includes("profile-panel");
  const result = { ok: ["accepted", "opened", "sent"].includes(code), code, ...(panel ? { panel } : {}) };
  for (const reply of replies) {
    try { reply(result); } catch { /* the tab or popup can close while the action waits */ }
  }
}
function advanceDesktopAction() {
  const action = desktopAction;
  if (!action || !helloSent) return;
  if (desktop) {
    if (action.instance && action.instance !== desktop.instance) return finishDesktopAction("interrupted");
    if (!desktop.instance) {
      if (!action.target || action.target.kind === "system-set") return finishDesktopAction("update");
      if (send({ event: "player.command", op: "import", url: action.target.url })) finishDesktopAction("sent");
      return;
    }
    const request = action.target ? { event: "import.request", request: action.request, url: action.target.url, date: action.date } :
      { event: "activate.request", request: action.request };
    if (!action.sent && send(request)) {
      action.instance = desktop.instance;
      action.sent = true;
    }
  } else if (relayOffline && !action.instance && !action.launched) {
    if (!canLaunch) return finishDesktopAction("update");
    action.launched = send({ event: "desktop.launch" });
  }
}
function beginDesktopAction(target, reply) {
  if (missing) return void reply({ ok: false, code: "missing" });
  if (desktopAction) {
    if (desktopAction.target?.url !== target?.url) return void reply({ ok: false, code: "busy" });
    desktopAction.replies.push(reply);
    return true;
  }
  const now = new Date();
  const date = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  const timer = setTimeout(() => finishDesktopAction("timeout"), DESKTOP_TIMEOUT_MS);
  desktopAction = { target, replies: [reply], date, timer, request: crypto.randomUUID() };
  connect();
  advanceDesktopAction();
  return true;
}

// What the running app can do beyond the first import buttons (player.state `abilities`; an older app names nothing).
// soundcloud.js asks when it starts and hears every change, so its profile button and badges come and go with the app.
const ABILITIES = ["profile-panel", "on-disk"];
let told = null;
function tellPages() {
  const abilities = desktop?.abilities ?? [];
  if (told === abilities.join()) return;
  told = abilities.join();
  quiet(api.tabs.query({ url: "https://soundcloud.com/*" }).then((tabs) => Promise.all(
    tabs.map((tab) => quiet(api.tabs.sendMessage(tab.id, { op: "abilities", abilities }, { frameId: 0 }))))));
}
// "Which of these tracks have a file on this computer?" for the badges: one question at a time, whatever the tabs ask.
const LIBRARY_URLS = 50, LIBRARY_WAIT_MS = 5000;
let library = null, libraryTail = Promise.resolve();
function askLibrary(urls) {
  return (libraryTail = libraryTail.then(() => new Promise((resolve) => {
    if (!desktop?.abilities.includes("on-disk")) return resolve(null);
    const request = crypto.randomUUID();
    const timer = setTimeout(() => library.done(null), LIBRARY_WAIT_MS);
    library = { request, count: urls.length, done(answer) {
      clearTimeout(timer);
      library = null;
      resolve(answer);
    } };
    if (!send({ event: "library.request", request, urls })) library.done(null);
  })));
}

// Fixed isolated-world entry point. Never send the page a native command,
// URL, token or selector, and never send the desktop anything read here.
function soundCloudPlayer(request) {
  if (window.top !== window || location.origin !== "https://soundcloud.com") return null;
  return globalThis.djdPlayback?.(request) ?? null;
}
async function inspectPlayer(tabId, request = null) {
  if (owned.has(tabId)) return null;
  try {
    const [frame] = await api.scripting.executeScript({
      target: { tabId, frameIds: [0] }, func: soundCloudPlayer, args: [request],
    });
    return owned.has(tabId) ? null : frame?.result;
  } catch { return null; } // closed, navigated, or site access withheld
}
async function players(statusOnly = false, senderId) {
  await ready;
  const tabs = await api.tabs.query({ url: "https://soundcloud.com/*" });
  const eligible = tabs.filter(t => !t.discarded && !t.frozen &&
    (senderId === undefined || (t.id === senderId && t.audible)));
  const results = await Promise.all(eligible.map(async (tab) =>
    ({ tab, state: await inspectPlayer(tab.id, statusOnly ? { action: "status" } : null) })));
  return results.filter(p => p.state);
}
async function browserPlaying(request) {
  // A popup message can wake the worker before the relay replays player.state.
  // An offline event or native disconnect clears this session snapshot.
  if (desktop?.playing ?? (await api.storage.session.get("djdPlayer")).djdPlayer?.playing) return null;
  const candidates = await players();
  const { djdLastTab } = await api.storage.session.get("djdLastTab");
  candidates.sort((a, b) => Number(b.state.playing) - Number(a.state.playing) ||
    b.state.startedAt - a.state.startedAt || Number(b.tab.id === djdLastTab) - Number(a.tab.id === djdLastTab) ||
    Number(b.tab.active) - Number(a.tab.active) || (b.tab.lastAccessed || 0) - (a.tab.lastAccessed || 0));
  if (desktop?.playing || !candidates.length) return null;
  const { tab, state } = candidates[0];
  if (!request) return state;
  if (state.target !== request.target || !await inspectPlayer(tab.id, request)) return false;
  await api.storage.session.set({ djdLastTab: tab.id });
  return true;
}

// The latest actual start wins. Snapshot replays, position ticks and metadata
// updates do not restart arbitration. Pause is bound to the losing generation.
async function reconcilePlayback(senderId) {
  const start = desktop?.startedAt;
  if (!start || !desktop.playing || !desktop.mutualPause || owned.has(senderId)) return;
  const playing = (await players(true, senderId)).filter(p => p.state.playing);
  if (!desktop?.playing || !desktop.mutualPause || desktop.startedAt !== start) return;
  if (playing.some(p => p.tab.audible && p.state.startedAt > start)) {
    if (!desktop.pausing) desktop.pausing = send({ event: "player.command", op: "pause", startedAt: start });
    return;
  }
  if (senderId !== undefined) return; // a page hint can only pause the desktop
  await Promise.all(playing.filter(p => p.state.startedAt <= start).map(p =>
    inspectPlayer(p.tab.id, { action: "pause", target: p.state.target })));
}
let consumedSkip, skipAfter = 0;

// The top-frame content script checks each tile's own artwork anchor on the click.
const fromSoundCloud = (sender) => !!sender.tab && sender.frameId === 0 && parse(sender.url)?.origin === "https://soundcloud.com";
const isPlaylist = (target) => target?.kind === "set" || target?.kind === "system-set";
api.runtime.onMessage.addListener((m, sender, reply) => {
  if (sender.id !== api.runtime.id || !m || typeof m !== "object") return;
  if (fromSoundCloud(sender)) {
    if (m.op === "playback-started") {
      quiet(reconcilePlayback(sender.tab.id));
      return;
    }
    if (m.op === "playlist-changed") {
      // A page-forgeable hint: only a running app hears it, and it only pulls that saved playlist.
      const set = importTarget(m.url);
      if (desktop && set?.kind === "set" && set.url === m.url) send({ event: "playlist.changed", url: set.url });
      return;
    }
    if (m.op === "abilities") return void reply(desktop?.abilities ?? []);
    if (m.op === "on-disk") {
      const known = (url) => typeof url === "string" && importTarget(url)?.kind === "track" && importTarget(url).url === url;
      if (!Array.isArray(m.urls) || !m.urls.length || m.urls.length > LIBRARY_URLS || !m.urls.every(known)) return void reply(null);
      askLibrary(m.urls).then(reply);
      return true;
    }
    const target = m.op === "import" ? importTarget(m.url) : null;
    const matchesPage = m.tilePage === undefined ? target?.url === importTarget(sender.url)?.url :
      typeof m.tilePage === "string" && m.tilePage.length <= 512 && m.tilePage === parse(sender.url).pathname;
    const panel = target?.kind === "profile" && desktop?.abilities.includes("profile-panel");
    if ((isPlaylist(target) || panel) && matchesPage) return beginDesktopAction(target, reply);
    return;
  }
  if (sender.url !== api.runtime.getURL("popup.html") || (sender.frameId !== undefined && sender.frameId !== 0)) return;
  if ("playbackId" in m && (m.op !== "seek" || !desktop?.playbackId || m.playbackId !== desktop.playbackId)) return;
  if (m.op === "page" || m.op === "import") {
    const target = importTarget(m.url);
    const kind = isPlaylist(target) || target?.kind === "profile" ? target.kind : null;
    if (m.op === "page") return void reply({ kind });
    if (kind) return beginDesktopAction(target, reply);
    return;
  }
  if (m.op === "skip-track") {
    const ok = !!desktop?.skipToken && m.token === desktop.skipToken && m.token !== consumedSkip &&
      Date.now() >= skipAfter && send({ event: "player.command", op: "skip-track", token: m.token });
    if (ok) {
      consumedSkip = m.token;
      skipAfter = Date.now() + 700;
    }
    reply(ok);
    return;
  }
  if (m.op === "browser-command") {
    const c = command({ op: m.action, fraction: m.fraction });
    if (!c || !["prev", "next", "toggle", "seek"].includes(c.op) || typeof m.target !== "string") return void reply(false);
    browserPlaying({ action: c.op, target: m.target, fraction: c.fraction ?? 0 }).then(ok => reply(!!ok), () => reply(false));
    return true;
  }
  if (m.op === "browser-playing") {
    browserPlaying().then(reply, () => reply(null));
    return true;
  }
  if (m.op === "launch") return beginDesktopAction(null, reply);
  const c = command(m);
  if (c && "playbackId" in m) c.playbackId = m.playbackId;
  if (c) send({ event: "player.command", ...c });
});
// Two entries: "page" is shown only where no link is under the pointer, so they never appear together.
const MENUS = ["djd-dig-link", "djd-dig-page"];
const SC_PATTERNS = SC_HOSTS.map((h) => `https://${h}/*`);
// Made on install, update and browser start; one that is already there (a duplicate id) is left as it is.
function createMenus() {
  const done = () => void api.runtime.lastError;
  api.contextMenus.create({ id: MENUS[0], title: "Dig in dj-digger", contexts: ["link"], targetUrlPatterns: SC_PATTERNS, visible: false }, done);
  api.contextMenus.create({ id: MENUS[1], title: "Dig in dj-digger", contexts: ["page"], documentUrlPatterns: SC_PATTERNS, visible: false }, done);
  api.storage.session.get("djdPlayer").then(({ djdPlayer }) => showMenus(!!djdPlayer), () => {});
}
api.contextMenus.onClicked.addListener((info) => {
  if (!desktop || !MENUS.includes(info.menuItemId)) return;
  const target = importTarget(info.menuItemId === MENUS[0] ? info.linkUrl : info.pageUrl);
  if (target?.kind === "system-set") beginDesktopAction(target, () => {});
  else if (target) send({ event: "player.command", op: "import", url: target.url });
});
api.runtime.onStartup.addListener(createMenus);

// ---------------------------------------------------------------- SoundCloud consent (tab.approveSoundCloud)

// The two gates whose SoundCloud app dj-digger may approve, from their real consent URLs (owner, 2026-12-03):
// the gate's own OAuth start (origin and path), its client_id and its redirect_uri.
const CONSENT_ORIGIN = "https://secure.soundcloud.com";
const CONSENT_GATES = {
  "gaterush.me": {
    start: "https://gaterush.me/auth/soundcloud",
    client: "IWf1zoGb9JbTkq6lr7843fQzFFVgsQG8", callback: "https://gaterush.me/callback/soundcloud",
  },
  "droploud.com": {
    start: "https://api.droploud.com/api/soundcloud/connect",
    client: "JDo1wTXw41y4VCQcDRpA1cffQv55K9ea", callback: "https://api.droploud.com/api/soundcloud/callback",
  },
};
const CONSENT_WAIT_MS = 5000; // the app sees the host at commit; the form may come a moment later
// How each own tab came to its current page, in memory only (a restarted background closes its tabs, and a
// tab without a trail is refused). A top-frame navigation's trail is the tab whose gate page it left
// (source), that page's host (from) and its first URL (start); a popup's first load keeps the trail its
// opener gave it. Server redirects are not seen, so the start is where the gate sent the tab.
const pages = new Map(); // tabId -> host of the top frame's last committed document
const trails = new Map(); // tabId -> {source, from, start}
const consented = new Set(); // tabs whose consent was approved: once each
const onGate = (host, gateHost) => host === gateHost || host === "www." + gateHost;
// Why the tab is not on `gateHost`'s own consent page, or "" when it is: exactly this origin and path, the
// gate's client_id and redirect_uri once each, reached from that gate's page through its OAuth start, either
// as a popup of an own gate tab still on the gate or as that gate tab itself (Droploud takes its own tab there
// when the popup is blocked). Nothing on the page itself is trusted for this. Each reason is a fixed text
// (no URL, no parameter), so a refusal seen live says which check failed.
function consentRefusal(tabId, gateHost, url) {
  const gate = CONSENT_GATES[gateHost];
  const u = parse(url);
  if (!u || u.origin !== CONSENT_ORIGIN || u.pathname !== "/authorize" || u.username || u.password) {
    return "the tab is not on SoundCloud's consent page";
  }
  const one = (k) => (u.searchParams.getAll(k).length === 1 ? u.searchParams.get(k) : null);
  if (one("client_id") !== gate.client || one("redirect_uri") !== gate.callback) return "the consent is not for this gate's app";
  if (one("response_type") !== "code" || one("code_challenge_method") !== "S256") return "the consent is not a PKCE code request";
  const trail = trails.get(tabId);
  if (!trail) return "the way the tab came to the consent page is not known";
  const source = owned.get(trail.source);
  if (!source || source.popup) return "the consent page was not opened by an own gate tab";
  if (!onGate(trail.from, gateHost)) return "the consent page was not reached from the gate's page";
  if (!sameDoc(trail.start, gate.start)) return "the consent page was not reached through the gate's OAuth start";
  if (trail.source === tabId) return ""; // the own gate tab itself
  if (!owned.get(tabId).popup) return "the consent page was not opened by an own gate tab";
  return onGate(pages.get(trail.source), gateHost) ? "" : "the gate tab has left the gate";
}

// ---------------------------------------------------------------- commands

const running = new Map(); // command id -> AbortController
const queues = new Map(); // tabId -> tail of that tab's serial queue
const UNQUEUED = new Set(["tab.close", "tab.info", "tab.focus"]); // never stuck behind a wait

function enqueue(tabId, job) {
  const tail = (queues.get(tabId) ?? Promise.resolve()).then(job);
  queues.set(tabId, tail);
  tail.then(() => queues.get(tabId) === tail && queues.delete(tabId));
}

function onMessage(m) {
  if (!m || typeof m !== "object") return;
  if (m.event === "app-offline") {
    for (const controller of running.values()) controller.abort();
    // the relay lost the app: its sessions are over, leave no work window behind
    for (const id of [...windows.keys()]) dropWindow(id);
    stopAudio();
    desktopLost();
    relayOffline = true;
    canLaunch = m.canLaunch === true;
    setPlayer(null);
    advanceDesktopAction();
    return;
  }
  if (m.event === "desktop.launch-failed") return finishDesktopAction("launch-failed");
  if (m.event === "import.result" || m.event === "activate.result") {
    const event = desktopAction?.target ? "import.result" : "activate.result";
    const codes = event === "import.result" ? ["accepted", "busy", "invalid", "unavailable"] : ["opened", "attention", "unavailable"];
    if (desktopAction?.request === m.request && m.event === event && codes.includes(m.code)) finishDesktopAction(m.code);
    return;
  }
  if (m.event === "library.result") {
    const fits = Array.isArray(m.onDisk) && m.onDisk.length === library?.count && m.onDisk.every((v) => typeof v === "boolean");
    if (library?.request === m.request) library.done(fits ? m.onDisk : null);
    return;
  }
  if (m.cmd === "player.state") {
    const instance = isId(m.importInstance) ? m.importInstance : null;
    const state = playerState(m.args);
    const startedAt = Number.isSafeInteger(m.args?.startedAt) && m.args.startedAt > 0 ? m.args.startedAt : 0;
    const mutualPause = m.args?.mutualPause === true;
    const sameStart = desktop?.playing && desktop.startedAt === startedAt && desktop.mutualPause === mutualPause;
    desktop = { instance, jobs: state.jobs, playing: state.playing, playbackId: state.playbackId,
      skipToken: state.skipToken, startedAt, mutualPause,
      abilities: ABILITIES.filter((name) => Array.isArray(m.args?.abilities) && m.args.abilities.includes(name)),
      pausing: sameStart && desktop.pausing };
    tellPages();
    setPlayer(state);
    if (!sameStart && state.playing) quiet(reconcilePlayback());
    advanceDesktopAction();
    return;
  }
  if (m.cmd === "cancel") {
    running.get(m.args?.id)?.abort();
    return send({ id: m.id, ok: true, result: null });
  }
  const args = m.args && typeof m.args === "object" ? m.args : {};
  const native = port;
  const ac = new AbortController();
  running.set(m.id, ac);
  const job = async () => {
    const opensWindow = m.cmd === "window.open";
    if (opensWindow) openingWorkWindows++;
    try {
      await ready;
      if (ac.signal.aborted || native !== port) throw new Err("cancelled", "command cancelled");
      if (!Object.hasOwn(commands, m.cmd)) throw new Err("unknown_cmd", `unknown command ${m.cmd}`);
      const result = await commands[m.cmd](args, { id: m.id, signal: ac.signal });
      if (native === port) send({ id: m.id, ok: true, result: result ?? null });
    } catch (e) {
      if (native === port) send({ id: m.id, ok: false, error: { code: e.code ?? "internal", message: redactMessage(e.message) } });
    } finally {
      if (opensWindow) openingWorkWindows--;
      if (running.get(m.id) === ac) running.delete(m.id);
    }
  };
  if (typeof args.tabId === "number" && !UNQUEUED.has(m.cmd)) enqueue(args.tabId, job);
  else job();
}

// Waits for check() while honouring cancel and a deadline.
async function pollUntil(check, timeoutMs, signal, what) {
  const end = Date.now() + timeoutMs;
  for (;;) {
    if (signal.aborted) throw new Err("cancelled", "command cancelled");
    if (check()) return;
    if (Date.now() >= end) throw new Err("timeout", `timeout waiting for ${what}`);
    await sleep(50);
  }
}

// Only reads can be repeated after navigation. A lost reply can follow an actual click or fill.
const TRANSIENT = /frame.*(removed|not found)|no frame|invalidated|destroyed|receiving end|navigat/i;
async function inject(tabId, func, makeArgs, { budgetMs, world, signal, once }) {
  const end = Date.now() + budgetMs;
  for (;;) {
    if (signal.aborted) throw new Err("cancelled", "command cancelled");
    const f = isVirtual(tabId) ? frames.get(tabId) : null;
    if (f === undefined) throw new Err("tab_closed", "tab no longer exists");
    if (!f || f.port) { // a frame between two documents is not asked: wait for the next one
      const args = makeArgs(Math.max(0, end - Date.now()));
      let result;
      if (f) result = await askFrame(f, func, args[0]);
      else try {
        const [r] = await api.scripting.executeScript({ target: { tabId }, func, args, ...(world && { world }) });
        result = r?.result;
      } catch (e) {
        if (/cannot access|permission/i.test(e.message)) throw new Err("no_permission", redactMessage(e.message));
        if (!once && !TRANSIENT.test(e.message)) throw e;
      }
      if (result !== undefined) return result;
      if (once) throw new Err("unconfirmed", `${f ? "frame" : "page"} did not confirm the action`);
    }
    if (Date.now() >= end) throw new Err("timeout", "page did not answer");
    await sleep(100);
  }
}

const WAITING = new Set(["attr", "text", "value", "click", "fill", "waitVisible"]);
async function runDom(op, a, ctx) {
  await pageTab(a.tabId);
  if (!Array.isArray(a.locator)) throw new Err("bad_args", "locator must be a list of steps");
  const waits = WAITING.has(op);
  const token = String(ctx.id);
  const cancelInPage = () =>
    isVirtual(a.tabId)
      ? frames.get(a.tabId)?.port?.postMessage({ op: "cancel", token })
      : api.scripting
          .executeScript({ target: { tabId: a.tabId }, func: (t) => (globalThis.__djdCancel ||= new Set()).add(t), args: [token] })
          .catch(() => {});
  ctx.signal.addEventListener("abort", cancelInPage, { once: true });
  try {
    const res = await inject(
      a.tabId,
      djDom.run,
      (remaining) => [{
        op, locator: a.locator, name: a.name, value: a.value, attrs: a.attrs, text: a.text, limit: a.limit,
        timeoutMs: waits ? remaining : 0, deny: allow.clickDenylist, token,
      }],
      { budgetMs: waits ? (a.timeoutMs ?? ACTION_TIMEOUT_MS) : 1500, signal: ctx.signal, once: op === "click" || op === "fill" }
    );
    if (!res.ok) throw new Err(res.code, res.message);
    return res.result;
  } finally {
    ctx.signal.removeEventListener("abort", cancelInPage);
  }
}

// Navigation: listeners go in before the navigation starts. Ready = DOMContentLoaded of the
// top frame after its commit; status = last main_frame onCompleted; errors from webNavigation.
const ABORT_GRACE_MS = 3000;
// A navigation superseded by another (a redirect, the site's own next one): Chromium says net::ERR_ABORTED,
// Firefox "Error code <nsresult>" for NS_BINDING_ABORTED, NS_BINDING_REDIRECTED and NS_ERROR_ABORT.
const isAbort = (error) =>
  /^net::ERR_ABORTED$|NS_BINDING_(ABORTED|REDIRECTED)|NS_ERROR_ABORT|^Error code (2152398850|2152398859|2147500036)$/
    .test(error ?? "");
// Same document: origin and path (a redirect elsewhere is not the target).
const sameDoc = (a, b) => {
  const x = parse(a);
  const y = parse(b);
  return !!x && !!y && x.origin === y.origin && x.pathname === y.pathname;
};
async function navigate(tabId, start, target, timeoutMs, ctx) {
  const st = { committed: false, dcl: false, status: null, error: null };
  const top = (d) => d.tabId === tabId && d.frameId === 0;
  const onCommitted = (d) => top(d) && (st.committed = true);
  const onDcl = (d) => top(d) && st.committed && (st.dcl = true);
  const onError = (d) => top(d) && Object.assign(st, { error: d.error, errorAt: Date.now() });
  const onCompleted = (d) => (st.status = d.statusCode);
  const filter = { urls: manifest.host_permissions, tabId, types: ["main_frame"] };
  api.webNavigation.onCommitted.addListener(onCommitted);
  api.webNavigation.onDOMContentLoaded.addListener(onDcl);
  api.webNavigation.onErrorOccurred.addListener(onError);
  api.webRequest.onCompleted.addListener(onCompleted, filter);
  try {
    await start();
    // An aborted navigation is often just superseded by the site's own next one (Beatport track to
    // track): wait a little for that one to load before reporting the abort.
    const settled = () =>
      st.dcl || (st.error && (!isAbort(st.error) || Date.now() - st.errorAt > ABORT_GRACE_MS));
    const end = Date.now() + timeoutMs;
    let retried = false;
    for (;;) {
      await pollUntil(settled, end - Date.now(), ctx.signal, "page load");
      if (st.dcl) break;
      if (!isAbort(st.error)) throw new Err("navigation_failed", st.error);
      // The grace is over with no further event: ask the tab. Firefox aborts the first navigation of a
      // new window (its initial about:blank) and may then load the page, or nothing, without telling us.
      const tab = await getTab(tabId);
      const url = currentUrl(tab);
      if (tab.status === "complete" && sameDoc(url, target)) break; // it loaded, the events went missing
      if (tab.status === "complete" && isBlank(url) && !retried) {
        retried = true; // the navigation never started: once more
        await start();
      } else if (tab.status !== "loading") {
        throw new Err("navigation_failed", st.error);
      }
      st.errorAt = Date.now(); // still loading (or retried): another grace, within the timeout
    }
    if (st.status === null) await sleep(300); // onCompleted can trail DOMContentLoaded
    return { url: safeUrl(currentUrl(await getTab(tabId))), status: st.status };
  } finally {
    api.webNavigation.onCommitted.removeListener(onCommitted);
    api.webNavigation.onDOMContentLoaded.removeListener(onDcl);
    api.webNavigation.onErrorOccurred.removeListener(onError);
    api.webRequest.onCompleted.removeListener(onCompleted);
  }
}

const gone = () => {
  throw new Err("no_window", "work window is gone, call window.open again");
};
const setVisible = (visible, props) => async ({ windowId }) => {
  const w = workWindow(windowId);
  if (w.offscreen) throw offscreenRefused();
  if (w.background) return; // its tabs are already in the person's window: tab.focus shows one
  await api.windows.update(windowId, props).catch(gone);
  w.visible = visible;
  persist();
};
// Own tabs never make a sound: SoundCloud popups autoplay (spike R1).
const mute = (tabId) => api.tabs.update(tabId, { muted: true }).catch(() => {});
const isCanonical = (url, kind) => {
  const target = importTarget(url);
  return target?.kind === kind && target.url === url;
};
const isOwnSet = (url, account) => isCanonical(url, "set") && url.startsWith(account + "/sets/");
// A playlist command owns its tab on the track's page. Generic DOM commands retain the /signin-only rule.
// `step` runs one phase in the page; an answer with a destination ends the command when `confirmed` accepts it.
let playlistWriteActive = false;
async function onTrackTab(track, signal, phase, { unconfirmed, refused, step, confirmed }) {
  if (playlistWriteActive) throw new Err("busy", "SoundCloud playlist operation in progress");
  playlistWriteActive = true;
  let tab;
  const native = port;
  const deadline = Date.now() + 20000;
  const current = () => !signal.aborted && native && native === port && Date.now() < deadline;
  try {
    if (!current()) throw unconfirmed();
    tab = await api.tabs.create({ url: track, active: false });
    if (!current()) throw unconfirmed();
    await mute(tab.id);
    while (current()) {
      const page = await api.tabs.get(tab.id);
      if (!current()) break;
      if (page.status === "complete" && page.url === track) {
        const state = await step({ tabId: tab.id }, phase, current);
        if (!current()) break;
        if (state?.error) throw refused(state.error);
        if (state?.destination && confirmed(state.destination, phase)) return { destination: state.destination };
        if (state?.next) phase = state.next;
      } else if (page.url && page.url !== "about:blank" && page.url !== track) {
        throw refused("SoundCloud track navigation changed");
      }
      await sleep(150);
    }
    throw unconfirmed();
  } catch (error) {
    // Browser API errors can contain the source or destination URL.
    throw error instanceof Err ? error : unconfirmed();
  } finally {
    if (tab) await api.tabs.remove(tab.id).catch(() => {});
    playlistWriteActive = false;
  }
}
async function writePlaylistTrack(a, { signal }) {
  const newSet = a.destination === "" && typeof a.title === "string" && a.title.trim() &&
    a.title.length <= 200 && ["private", "public"].includes(a.sharing);
  if (!isCanonical(a.account, "profile") || !isCanonical(a.track, "track") || (!newSet && !isOwnSet(a.destination, a.account)))
    throw new Err("refused", "Invalid SoundCloud playlist request");
  const unconfirmed = () => new Err("unconfirmed", "Could not confirm the SoundCloud form. Check the playlist on SoundCloud.");
  return onTrackTab(a.track, signal, "open", {
    unconfirmed,
    refused: (message) => new Err("refused", message),
    step: async (target, phase) =>
      (await api.scripting.executeScript({ target, func: soundcloudPlaylistStep, args: [a, phase] }))[0]?.result,
    confirmed(url) {
      if (!isOwnSet(url, a.account) || (!newSet && url !== a.destination)) throw unconfirmed();
      return true;
    },
  });
}

// One click on the exact selected row of an owned playlist, then a read-only check of the same row.
// The desktop verifies membership with the API afterwards; nothing here repeats a click.
async function removePlaylistTrack(a, { signal }) {
  if (!isCanonical(a?.account, "profile") || !isCanonical(a.track, "track") || !isOwnSet(a.destination, a.account) ||
      Object.keys(a).length !== 3)
    throw new Err("refused", "Invalid SoundCloud playlist request");
  let injected = false;
  let clicked = false;
  const unconfirmed = () => new Err("unconfirmed", "Could not confirm the removal. Check the playlist on SoundCloud.");
  return onTrackTab(a.track, signal, "more", {
    unconfirmed,
    refused: (message) => (clicked ? unconfirmed() : new Err("refused", message)),
    async step(target, phase, current) {
      if (!injected) {
        await api.scripting.executeScript({ target, files: ["playlist-write.js"] });
        injected = true;
        if (!current()) return null;
      }
      const [frame] = await api.scripting.executeScript({
        target, func: (r, p) => soundcloudPlaylistRemoveStep(r, p), args: [a, phase],
      });
      if (phase === "row" && frame?.result?.next === "confirm") clicked = true;
      return frame?.result;
    },
    confirmed: (url, phase) => phase === "confirm" && url === a.destination,
  });
}

const commands = {
  async "tabs.handoff"({ urls }, { signal }) {
    if (!Array.isArray(urls) || !urls.length || urls.length > 8) {
      throw new Err("bad_args", "expected one to eight public pages");
    }
    const keys = urls.map(handoffKey);
    if (keys.includes(null) || new Set(keys).size !== urls.length) {
      throw new Err("refused", "invalid or duplicate public page");
    }
    const targets = urls.map(navigable);
    const win = await api.windows.getLastFocused({ windowTypes: ["normal"] }).catch(() => null);
    if (!win || !Number.isInteger(win.id) || win.type !== "normal" || win.incognito !== false ||
        openingWorkWindows || closingWorkWindows.has(win.id) || windows.has(win.id) ||
        [...windows.values()].some((w) => w.ownsHost && w.host === win.id)) {
      throw new Err("no_window", "no normal user window is available");
    }
    const tabIds = [];
    for (const url of targets) {
      if (signal.aborted) break;
      let tab;
      try {
        tab = await api.tabs.create({ windowId: win.id, url, active: false });
      } catch {
        break;
      }
      if (!Number.isInteger(tab?.id) || tab.id < 0) throw new Err("unconfirmed", "tab creation was not confirmed");
      tabIds.push(tab.id);
    }
    let grouped = false;
    if (tabIds.length && !signal.aborted && typeof api.tabs.group === "function") {
      try {
        await api.tabs.group({ tabIds, createProperties: { windowId: win.id } });
        grouped = true;
      } catch {
        // The tabs already belong to the user and stay open.
      }
    }
    return { opened: tabIds.length, grouped };
  },
  "playlist.writeTrack": writePlaylistTrack,
  "playlist.removeTrack": removePlaylistTrack,
  "playlist.review": async () => {
    await api.tabs.create({ url: "https://soundcloud.com/you/sets", active: true });
    return true;
  },
  async "window.open"({ visible, offscreen, background }) {
    if (background && !visible) {
      // the person's own window; a browser without one gets a new window (nothing else to use)
      let host = (await api.windows.getLastFocused({ windowTypes: ["normal"] }).catch(() => null))?.id;
      const ownsHost = host == null;
      if (ownsHost) host = (await api.windows.create({ url: "about:blank", focused: false })).id;
      const windowId = nextVirtual--;
      windows.set(windowId, { visible: false, spare: null, background: true, host, ownsHost });
      persist();
      return { windowId, offscreen: false, background: true };
    }
    // offscreen (hidden pass, Chromium): a virtual window without any browser window; elsewhere the
    // reply says offscreen:false and the session gets the minimized window as before
    if (audio) offscreenWhyNot = "the hidden page is playing a SoundCloud track";
    if (offscreen && !visible && !audio && (await openOffscreen())) {
      const windowId = nextVirtual--;
      windows.set(windowId, { visible: false, spare: null, offscreen: true });
      persist();
      return { windowId, offscreen: true };
    }
    // always a NEW window: the windows of other sessions are none of its business
    const w = await api.windows.create({ url: "about:blank", ...(visible ? { focused: true } : HIDDEN) });
    // Wayland ignores focused:false and may map a window before minimizing it (spike R2)
    if (!visible) await api.windows.update(w.id, HIDDEN).catch(() => {});
    const spare = (w.tabs ?? (await api.tabs.query({ windowId: w.id })))[0].id;
    mute(spare);
    windows.set(w.id, { visible: !!visible, spare });
    owned.set(spare, { popup: false, windowId: w.id });
    persist();
    return { windowId: w.id, offscreen: false, ...(offscreen && !visible ? { offscreenError: offscreenWhyNot } : {}) };
  },
  async "audio.load"({ player, trackId, volume }, { signal }) {
    if (!isId(player) || !Number.isSafeInteger(trackId) || trackId <= 0 || !(volume >= 0 && volume <= 100)) {
      throw new Err("refused", "not a SoundCloud track");
    }
    if (!audio && offscreenStart) throw new Err("busy", "a download gate is using the hidden page");
    const mine = (audio = { id: player, state: null });
    try {
      if (!(await openOffscreen())) throw new Err("offscreen", offscreenWhyNot);
      if (audio === mine) tellOffscreen({ op: "audio", id: player, trackId, volume });
      await pollUntil(() => mine.state || audio !== mine, 20000, signal, "SoundCloud's player");
      if (mine.state !== "playing") throw new Err("no_player", "SoundCloud's player did not start this track");
    } catch (e) {
      if (audio === mine) await stopAudio();
      throw e;
    }
  },
  "audio.play": steer("play"),
  "audio.pause": steer("pause"),
  "audio.seek": steer("seekTo", (a) => a.position),
  "audio.volume": steer("setVolume", (a) => Math.min(a.volume, 100)),
  async "audio.close"({ player }) {
    if (audio?.id === player) await stopAudio();
  },
  "window.show": setVisible(true, { state: "normal", focused: true }),
  "window.hide": setVisible(false, HIDDEN),
  async "window.close"({ windowId }) {
    await dropWindow(windowId); // not in plan section 3: ends a session; unknown or closed already is fine
  },
  async "tab.new"({ windowId, url }) {
    const target = url ? navigable(url) : "about:blank";
    const w = workWindow(windowId);
    if (w.offscreen) return { tabId: newFrame(windowId, url ? target : null) };
    let tab;
    try {
      if (w.spare !== null) {
        const id = w.spare;
        w.spare = null;
        tab = target === "about:blank" ? await api.tabs.get(id) : await api.tabs.update(id, { url: target });
      } else {
        tab = await api.tabs.create({ windowId: w.background ? w.host : windowId, url: target, active: false });
      }
    } catch {
      throw new Err("no_window", "work window is gone, call window.open again");
    }
    owned.set(tab.id, { popup: false, windowId });
    persist();
    mute(tab.id);
    return { tabId: tab.id };
  },
  async "tab.goto"({ tabId, url, timeoutMs }, ctx) {
    const target = navigable(url);
    await pageTab(tabId, { nav: true });
    if (isVirtual(tabId)) return navigateFrame(tabId, target, timeoutMs ?? GOTO_TIMEOUT_MS, ctx);
    return navigate(tabId, () => api.tabs.update(tabId, { url: target }), target, timeoutMs ?? GOTO_TIMEOUT_MS, ctx);
  },
  async "tab.reload"({ tabId, timeoutMs }, ctx) {
    const tab = await pageTab(tabId, { nav: true });
    if (isVirtual(tabId)) return navigateFrame(tabId, navigable(frames.get(tabId).url), timeoutMs ?? GOTO_TIMEOUT_MS, ctx);
    return navigate(tabId, () => api.tabs.reload(tabId), currentUrl(tab), timeoutMs ?? GOTO_TIMEOUT_MS, ctx);
  },
  async "tab.close"({ tabId }) {
    need(tabId);
    if (isVirtual(tabId)) {
      killFrame(tabId);
      owned.delete(tabId);
      persist();
      emit({ event: "tab.removed", tabId });
      return;
    }
    await api.tabs.remove(tabId).catch(() => {}); // already gone is fine; onRemoved cleans up
  },
  async "tab.info"({ tabId }) {
    const tab = await getTab(tabId);
    const url = currentUrl(tab);
    return {
      tabId, url: safeUrl(url), host: parse(url)?.hostname ?? "", status: tab.status ?? null,
      windowId: tab.windowId, openerTabId: tab.openerTabId ?? null,
    };
  },
  // Hands a tab over to the person (the finished cart): no longer owned, so nothing here closes,
  // drives or guards it any more - checkout from it is theirs.
  async "tab.release"({ tabId }) {
    realTab(tabId);
    // a window made for a browser that had none now holds the person's tab: it is theirs, never closed here
    const w = windows.get(owned.get(tabId).windowId);
    if (w?.background) w.ownsHost = false;
    owned.delete(tabId);
    persist();
    emit({ event: "tab.removed", tabId });
  },
  async "tab.focus"({ tabId }) {
    realTab(tabId);
    const tab = await getTab(tabId);
    await api.tabs.update(tabId, { active: true });
    await api.windows.update(tab.windowId, { focused: true });
  },
  async "tab.html"({ tabId, maxBytes }, ctx) {
    await pageTab(tabId);
    const limit = Number.isInteger(maxBytes) && maxBytes > 0 ? maxBytes : 2_000_000;
    return inject(tabId, djDom.html, () => [limit], { budgetMs: 3000, signal: ctx.signal });
  },
  async "tab.capture"({ tabId }) {
    // Best effort, diagnostics only: needs the tab active in a visible window.
    realTab(tabId);
    if (windows.get(owned.get(tabId).windowId)?.background) {
      throw new Err("background", "a background tab is not brought forward for a screenshot");
    }
    const tab = await pageTab(tabId);
    await api.tabs.update(tabId, { active: true });
    const png = await api.tabs.captureVisibleTab(tab.windowId, { format: "png" });
    return { png: png.replace(/^data:image\/png;base64,/, "") };
  },
  // Presses Allow on SoundCloud's consent page of a GateRush or Droploud gate (consentRefusal), once per tab, with
  // the optional permission only. The page's own text is never read: any interface language.
  async "tab.approveSoundCloud"({ tabId, gateHost }, ctx) {
    realTab(tabId);
    if (!Object.hasOwn(CONSENT_GATES, gateHost)) throw new Err("bad_args", "not a gate whose SoundCloud app dj-digger approves");
    if (!(await consentAccess())) throw new Err("no_permission", "SoundCloud approval is not turned on in the extension");
    const url = (await getTab(tabId)).url ?? ""; // the committed document, never a pending one
    const refusal = consentRefusal(tabId, gateHost, url);
    if (refusal) throw new Err("refused", refusal);
    if (consented.has(tabId)) throw new Err("refused", "SoundCloud consent was already approved in this tab");
    // Run once, never retried like inject(): a reply lost after the press must not press again. The page
    // function gives up at an absolute deadline, so it cannot press after the app stopped waiting.
    let res;
    try {
      [{ result: res } = {}] = await api.scripting.executeScript({
        target: { tabId }, func: djDom.approveConsent, args: [url, Date.now() + CONSENT_WAIT_MS],
      });
    } catch (e) {
      if (/cannot access|permission/i.test(e.message)) throw new Err("no_permission", redactMessage(e.message));
      throw new Err("unconfirmed", "the consent page did not answer; Allow may have been pressed");
    }
    if (!res?.ok) throw new Err(res?.code ?? "unconfirmed", res?.message ?? "the consent page did not answer");
    consented.add(tabId);
  },
  ...Object.fromEntries(["count", "visible", "attr", "text", "value", "all", "click", "fill", "waitVisible"]
    .map((op) => [`dom.${op}`, (a, ctx) => runDom(op, a, ctx)])),
  async "dom.call"({ tabId, name }, ctx) {
    if (typeof name !== "string" || !Object.hasOwn(djDom.main, name)) throw new Err("bad_args", "unknown function");
    realTab(tabId); // MAIN-world functions cannot run in an offscreen frame
    await pageTab(tabId);
    const result = await inject(tabId, djDom.main[name], () => [], { budgetMs: 3000, world: "MAIN", signal: ctx.signal });
    if (JSON.stringify(result ?? null).length > 100_000) throw new Err("too_large", "page returned too much data");
    return result; // untrusted: the page can replace the globals the function reads
  },
  async "cookie.soundcloudToken"() {
    const c = await api.cookies.get({ url: "https://soundcloud.com/", name: "oauth_token" });
    return c ? c.value : null;
  },
  async "cookie.clearGateDownload"() {
    const g = allow.groups.hypeddit;
    let removed = 0;
    for (const h of g.hosts.flatMap((x) => [x, "www." + x])) {
      if (await api.cookies.remove({ url: `https://${h}/`, name: "filedownloading" })) removed++;
    }
    return { removed };
  },
  // Development: re-read the extension's files from disk (an unpacked install) without a trip to
  // chrome://extensions. The reply goes out first; the work windows close as on any restart.
  async "extension.reload"() {
    setTimeout(() => api.runtime.reload(), 200);
  },
  // The app downloads one gate file at a time; it names the tab right before that click, so a
  // CDN download with only an origin for a referrer is that tab's even when others share the origin.
  async "download.expect"({ tabId }) {
    need(tabId);
    expected = { tabId, t: Date.now() };
  },
  async "download.discard"({ downloadId }) {
    if (!downloads.has(downloadId)) throw new Err("not_owned", "download was not attributed to an own tab");
    await api.downloads.removeFile(downloadId).catch(() => {}); // already moved or deleted
    await api.downloads.erase({ id: downloadId });
    downloads.delete(downloadId);
    persist();
  },
};

// ---------------------------------------------------------------- browser events

// Registered synchronously (a service worker must), but handled once the allowlist and the
// registry are loaded.
const on = (event, fn, ...extra) => event.addListener((...a) => ready.then(() => fn(...a)), ...extra);

// A popup of an own tab is the opener's session's: muted, and closed with its window.
function adopt(tab, opener, url) {
  if (opener == null || !owned.has(opener) || owned.has(tab.id)) return;
  const windowId = owned.get(opener).windowId;
  owned.set(tab.id, { popup: true, windowId });
  persist();
  mute(tab.id);
  // a popup window of a hidden session is hidden too (never the person's window a background session uses)
  const w = windows.get(windowId);
  if (tab.windowId !== windowId && w?.visible === false && !w.background) {
    api.windows.update(tab.windowId, HIDDEN).catch(() => {});
  }
  emit({ event: "tab.created", tabId: tab.id, openerTabId: opener, url: safeUrl(url) });
}
on(api.tabs.onCreated, (tab) => adopt(tab, tab.openerTabId, tab.pendingUrl || tab.url || ""));
// Firefox gives a window.open popup in a window of its own no openerTabId; webNavigation names its
// source tab in both browsers (Chromium: whichever comes first adopts it).
on(api.webNavigation.onCreatedNavigationTarget, (d) => {
  if (!owned.has(d.sourceTabId)) return;
  // the popup's trail, kept here and now: adopt() waits for tabs.get
  if (!owned.get(d.sourceTabId).popup) trails.set(d.tabId, { source: d.sourceTabId, from: pages.get(d.sourceTabId), start: d.url });
  api.tabs.get(d.tabId).then((tab) => adopt(tab, d.sourceTabId, d.url), () => {});
});
// The trails of tab.approveSoundCloud (see `trails`).
on(api.webNavigation.onBeforeNavigate, (d) => {
  // a new window's initial about:blank is no page of its own (Firefox reports it)
  if (d.frameId !== 0 || isBlank(d.url) || !(owned.has(d.tabId) || trails.has(d.tabId))) return;
  const trail = trails.get(d.tabId);
  if (trail && trail.source !== d.tabId && !pages.has(d.tabId) && trail.start === d.url) return; // a popup's first load
  trails.set(d.tabId, { source: d.tabId, from: pages.get(d.tabId), start: d.url });
});
on(api.webNavigation.onCommitted, (d) => {
  if (d.frameId === 0 && !isBlank(d.url) && (owned.has(d.tabId) || trails.has(d.tabId))) pages.set(d.tabId, parse(d.url)?.hostname);
});
on(api.tabs.onUpdated, (tabId, change, tab) => {
  if (change.audible && parse(tab?.url)?.origin === "https://soundcloud.com") quiet(reconcilePlayback(tabId));
  if (owned.has(tabId) && change.url !== undefined) emit({ event: "tab.updated", tabId, url: safeUrl(change.url) });
});
on(api.tabs.onRemoved, (tabId) => {
  pages.delete(tabId);
  trails.delete(tabId);
  consented.delete(tabId);
  if (!owned.delete(tabId)) return;
  for (const w of windows.values()) if (w.spare === tabId) w.spare = null;
  closing.delete(tabId);
  persist();
  emit({ event: "tab.removed", tabId });
});
on(api.windows.onRemoved, (windowId) => {
  dropWindow(windowId); // closed by hand: same events as window.close
  for (const [id, w] of windows) if (w.background && w.host === windowId) dropWindow(id);
});

// Checkout guard: an own tab heading to a forbidden path is closed and reported.
function guard(d) {
  if (!owned.has(d.tabId) || closing.has(d.tabId)) return;
  const u = parse(d.url);
  const g = u && groupOf(u);
  if (!g || !isForbidden(g, cleanPath(u))) return;
  closing.add(d.tabId);
  api.tabs.remove(d.tabId).catch(() => {});
  emit({ event: "tab.error", tabId: d.tabId, code: "forbidden_path", url: safeUrl(d.url) });
}
on(api.webNavigation.onBeforeNavigate, guard);
on(api.webNavigation.onCommitted, guard); // also catches a redirect into a forbidden path

// Download attribution (plan D5): a response seen in an own tab with the download's URL.
const recent = []; // {url, tabId, t}
const note = (d, url) => {
  if (!owned.has(d.tabId)) return;
  recent.push({ url, tabId: d.tabId, t: Date.now() });
  if (recent.length > 200) recent.shift();
};
const responses = { urls: manifest.host_permissions };
on(api.webRequest.onResponseStarted, (d) => note(d, d.url), responses);
// A file a frame of an own tab navigates to, on any host: Droploud hands its file (R2, outside
// host_permissions) to a hidden iframe with no referrer, which neither webRequest nor the referrer sees.
on(api.webNavigation.onBeforeNavigate, (d) => note(d, d.url));
on(api.webRequest.onBeforeRedirect, (d) => {
  note(d, d.url);
  note(d, d.redirectUrl);
}, responses);

let expected = null; // {tabId, t} named by download.expect
const blocked = new Set();
function block(downloadId, tabId, reason) {
  if (blocked.has(downloadId)) return;
  blocked.add(downloadId);
  emit({ event: "download.blocked", downloadId, tabId, reason });
}
on(api.downloads.onCreated, async (item) => {
  let tabs = new Set(
    recent.filter((r) => Date.now() - r.t < 60000 && (r.url === item.url || r.url === item.finalUrl)).map((r) => r.tabId)
  );
  // Spike R5: a gate's file comes from a CDN outside host_permissions, so webRequest never
  // sees it. Fall back to the page that started it: the one own (non-popup) tab on the
  // referrer's allowlisted origin. The referrer is often cut to the origin, so match that.
  const from = parse(item.referrer || "");
  if (!tabs.size && from && groupOf(from)) {
    const own = [...owned]
      .filter(([, o]) => !o.popup)
      .map(([id]) => (isVirtual(id) ? Promise.resolve(frames.has(id) ? vtab(id) : null) : api.tabs.get(id).catch(() => null)));
    tabs = new Set((await Promise.all(own)).filter((t) => t && parse(t.url)?.origin === from.origin).map((t) => t.id));
    if (tabs.size > 1 && expected && tabs.has(expected.tabId) && Date.now() - expected.t < 60000) {
      tabs = new Set([expected.tabId]);
    }
  }
  if (tabs.size !== 1) return; // not attributable: ignored, never reported as a row's file
  if (expected && tabs.has(expected.tabId)) expected = null;
  const [tabId] = tabs;
  downloads.set(item.id, tabId);
  persist();
  emit({ event: "download.created", downloadId: item.id, tabId, danger: item.danger });
  if (item.danger !== "safe") return block(item.id, tabId, `danger: ${item.danger}`);
  // ponytail: a "where to save" prompt is recognised by a filename still missing after 5 s (spike R5)
  setTimeout(async () => {
    const [now] = await api.downloads.search({ id: item.id }).catch(() => []);
    if (now?.state === "in_progress" && !now.filename && !now.paused) block(item.id, tabId, "save_as_dialog");
  }, 5000);
});
on(api.downloads.onChanged, async (delta) => {
  const tabId = downloads.get(delta.id);
  if (tabId === undefined) return;
  if (delta.danger && delta.danger.current !== "safe") return block(delta.id, tabId, `danger: ${delta.danger.current}`);
  const state = delta.state?.current;
  if (state === "interrupted") {
    emit({ event: "download.failed", downloadId: delta.id, error: delta.error?.current ?? "interrupted" });
  } else if (state === "complete") {
    const [item] = await api.downloads.search({ id: delta.id });
    if (item.danger !== "safe") return block(delta.id, tabId, `danger: ${item.danger}`);
    emit({
      event: "download.done", downloadId: delta.id, path: item.filename, filename: item.filename,
      bytes: item.fileSize >= 0 ? item.fileSize : item.totalBytes, mime: item.mime,
    });
  }
});

// ---------------------------------------------------------------- start

const ready = (async () => {
  allow = await (await fetch(api.runtime.getURL("allowlist.json"))).json();
  const routes = await (await fetch(api.runtime.getURL("handoff-routes.json"))).json();
  handoffRoutes = Object.entries(routes).map(([group, pattern]) => [group, new RegExp(`^(?:${pattern})(?![\\s\\S])`)]);
  await restore();
  api.alarms.create("djd-reconnect", { periodInMinutes: 0.5 });
  connect();
})();
api.alarms.onAlarm.addListener(() => ready.then(connect));
api.runtime.onInstalled.addListener((d) => {
  createMenus();
  if (d.reason === "install") api.tabs.create({ url: api.runtime.getURL("welcome.html") });
});
