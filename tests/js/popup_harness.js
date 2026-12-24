// Runs the real popup.js against a stub DOM built from popup.html and a fake browser API (with the
// extension's own _locales as browser.i18n), and checks the panel: Open and the record, the link to the
// app, translations, the SoundCloud tab as a second source, which source Play acts on, Skip track and
// the running job's progress.
// Usage: node popup_harness.js <extension dir>; exits non-zero with the failed assertion.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const clock = require("./clock.js");

const dir = process.argv[2];
const html = fs.readFileSync(path.join(dir, "popup.html"), "utf8");
const source = fs.readFileSync(path.join(dir, "popup.js"), "utf8");
const manifest = JSON.parse(fs.readFileSync(path.join(dir, "manifest.json"), "utf8"));
const messages = (lang) => JSON.parse(fs.readFileSync(path.join(dir, "_locales", lang, "messages.json"), "utf8"));
const { Date, wait } = clock;
const tick = () => wait(10);
const fresh = (s) => s && { ...s, at: Date.now() / 1000 }; // a snapshot read just now
const PLAYER = { title: "", artist: "", playing: false, position: 0, duration: 0, at: 0, seed: 7, dark: true, needs: 0 };
const TRACK = { ...PLAYER, title: "Desk Track", artist: "Desk Artist", position: 30, duration: 300 };
const TOKEN = "a".repeat(32), TOKEN2 = "b".repeat(32), OP = "c".repeat(32), OP2 = "d".repeat(32);
const WEB = {
  source: "soundcloud", target: "t1", startedAt: 1, title: "Cloud Track", artist: "Cloud Artist", artwork: "",
  playing: true, duration: 200, position: 10, seekable: false, canToggle: true, canPrev: false, canNext: true,
};

function element(tag, attrs = "", doc = {}) {
  const classes = new Set(), listeners = {}, attributes = {}, dataset = {};
  for (const [, name, value] of attrs.matchAll(/\sdata-([\w-]+)="([^"]*)"/g)) dataset[name.replace(/-(\w)/g, (_, c) => c.toUpperCase())] = value;
  for (const [, name, value] of attrs.matchAll(/\s(aria-label|title|value)="([^"]*)"/g)) attributes[name] = value;
  return {
    tag, id: /\bid="([^"]+)"/.exec(attrs)?.[1], hidden: /\shidden(\s|$|=)/.test(attrs), disabled: /\sdisabled(\s|$|=)/.test(attrs),
    textContent: "", title: attributes.title ?? "", value: 0, clientWidth: 288, style: {}, attributes, dataset,
    classList: {
      remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
      toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
    },
    setAttribute(name, value) { attributes[name] = String(value); },
    getAttribute(name) { return attributes[name] ?? null; },
    removeAttribute(name) { delete attributes[name]; },
    contains: () => false, // no focus moves in this stub (document.activeElement is null)
    addEventListener(type, fn) { (listeners[type] ??= []).push(fn); },
    // event.detail: a pointer's click counts its clicks; a keyboard's or an assistive one has none
    click(event = {}) { if (!this.disabled) for (const fn of listeners.click ?? []) fn(event); },
    // the document's capture listeners first, as in a browser; the event says whether its default was prevented
    fire(type, event = {}) {
      const e = { target: this, preventDefault() { e.defaultPrevented = true; }, ...event };
      for (const fn of doc[type] ?? []) fn(e);
      for (const fn of listeners[type] ?? []) fn(e);
      return e;
    },
    getContext: () => new Proxy({}, { get: () => () => ({ addColorStop() {} }), set: () => true }),
  };
}

// One popup opened with the background's stored `player` (null: the app is gone), the SoundCloud tab
// browser-playing answers with (`web`) and the browser's language. The panel opened before is gone.
let intervals = [];
async function open({ tab = "https://example.com/", kind = null, player, missing = false, status, replies = {}, approval = { on: false }, web = null, lang = "en", stored = {} }) {
  for (const id of intervals.splice(0)) clock.clearTimeout(id);
  const elements = {}, all = [], released = {};
  for (const [, tag, attrs] of html.matchAll(/<(\w+)((?:\s[^>]*)?)>/g)) {
    if (!/\b(id|data-i18n[\w-]*)="/.test(attrs)) continue;
    const el = element(tag, attrs, released);
    all.push(el);
    if (el.id) elements[el.id] = el;
  }
  const sent = [], pending = [], saved = [], created = [], said = [];
  let closed = false;
  const changed = [];
  const permissionChanged = [];
  const requested = [];
  const local = messages(lang), english = messages("en");
  const api = {
    // the optional SoundCloud approval: the person accepts what is requested
    permissions: {
      contains: async ({ origins }) => (assert.deepEqual(origins, manifest.optional_host_permissions), approval.on),
      request: async ({ origins }) => {
        requested.push(origins);
        approval.on = true;
        for (const f of permissionChanged) f({ origins });
        return true;
      },
      onAdded: { addListener: (f) => permissionChanged.push(f) }, onRemoved: { addListener() {} },
    },
    // chrome.i18n: the browser's language, English for a missing message, "" for an unknown one
    i18n: { getMessage: (key) => (local[key] ?? english[key])?.message ?? "" },
    runtime: {
      getManifest: () => manifest,
      sendMessage(m) {
        // a key set to undefined survives a structured clone, and the background reads its presence
        assert.ok(Object.values(m).every((v) => v !== undefined), `no key without a value: ${Object.keys(m)}`);
        sent.push(JSON.parse(JSON.stringify(m)));
        if (m.op === "page") return Promise.resolve({ kind });
        if (m.op === "browser-playing") return Promise.resolve(fresh(web));
        if (m.op === "browser-command") return Promise.resolve(replies[m.op]);
        if (m.op === "skip-track") return typeof replies[m.op] === "function" ? replies[m.op](m.token) : Promise.resolve(replies[m.op]);
        return new Promise((resolve) => pending.push(() => resolve(replies[m.op])));
      },
    },
    storage: { session: {
      get: async () => ({ djdPlayer: fresh(player), djdStatus: status ?? { missing }, ...stored }),
      set: async (v) => void saved.push(JSON.parse(JSON.stringify(v))),
      onChanged: { addListener: (f) => changed.push(f) },
    } },
    tabs: { query: async () => [{ url: tab }], create: ({ url }) => void created.push(url) },
  };
  const select = (selector) => {
    const name = /^\[data-([\w-]+)\]$/.exec(selector)[1].replace(/-(\w)/g, (_, c) => c.toUpperCase());
    return all.filter((el) => name in el.dataset);
  };
  const context = {
    chrome: api, console, Date, Blob, AbortController, URL, setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout,
    setInterval: (f, ms) => intervals.push(clock.setInterval(f, ms)),
    matchMedia: () => ({ matches: true }), devicePixelRatio: 1, addEventListener() {},
    document: { getElementById: (id) => elements[id], querySelectorAll: select, activeElement: null, documentElement: { dataset: {}, style: { setProperty() {} } },
      addEventListener: (type, fn) => (released[type] ??= []).push(fn) },
    window: { close: () => { closed = true; } },
  };
  context.globalThis = context;
  vm.runInNewContext(source, context);
  context.say = ((say) => (text) => (say(text), said.push(elements.notice.textContent)))(context.say); // every notice, in order
  await tick();
  return {
    $: (id) => elements[id], all, sent, saved, said, closed: () => closed, created: () => created, requested, lang: () => context.document.documentElement.lang,
    answer: async () => { pending.shift()(); await tick(); },
    connect: async (next) => { for (const f of changed) f({ djdPlayer: { newValue: fresh(next) } }); await tick(); },
    ops: (op) => sent.filter((m) => m.op === op),
    // a release reaches the document wherever it happens; the click, if any, comes right after it
    release: (type, event = {}) => { for (const fn of released[type] ?? []) fn(event); },
  };
}

const say = (key, lang = "en") => messages(lang)[key].message.replaceAll("dj-digger", "dj-\u2060digger"); // a word joiner keeps the name whole
const job = (jobs, more = {}) => open({ player: { ...PLAYER, jobs }, ...more });
const run = (id, more = {}) => ({ busy: true, state: "running", id, name: "Scanning", stage: "", label: "Scanning",
  done: 3, total: 9, unit: "files", cancelled: false, cancellable: true, ...more });
const shot = (jobs) => ({ ...PLAYER, jobs });
const playing = (skipToken, more = {}) => ({ ...TRACK, playing: true, skipToken, ...more });
// Presses as a browser reports them. Enter clicks on its keydown unless the keydown's default is prevented,
// Space on its keyup; `repeat` is missing from a held key's keydowns in Firefox on X11.
const keydown = (p, id, key, repeat) => {
  const e = p.$(id).fire("keydown", { key, repeat });
  if (key === "Enter" && !e.defaultPrevented) p.$(id).click();
  return e;
};
const keyup = (p, id, key) => { p.release("keyup", { key }); if (key === " ") p.$(id).click(); };
const pointer = (p, id, detail = 1) => { p.$(id).fire("pointerdown"); p.release("pointerup"); p.$(id).click({ detail }); };
// The app's state becomes `next` while the pointer, or `key`, is held on the control.
const pressAcross = async (p, id, next, key, repeat) => {
  if (key) keydown(p, id, key);
  else p.$(id).fire("pointerdown");
  p.release("keyup", { key: "Shift" }); // a release of something else ends no press
  await p.connect(next);
  for (let i = 0; key && i < 4; i++) keydown(p, id, key, repeat);
  if (key) keyup(p, id, key);
  else { p.release("pointerup"); p.$(id).click({ detail: 1 }); }
  await tick();
};

async function testRecordAndApp() {
  // The record is the way to the app: a native button, so Enter and Space click it too.
  const record = /<button id="record"[^>]*>/.exec(html)?.[0];
  assert.ok(record, "the record is a <button id=record>");
  assert.match(record, /type="button"/);
  assert.match(record, /aria-label="[^"]+"/);
  assert.doesNotMatch(record, /aria-hidden/);

  // App gone: Open is offered, the record opens it too and the popup closes once its window is in front.
  let p = await open({ player: null, replies: { launch: { ok: true, code: "opened" } } });
  assert.equal(p.$("launchButton").hidden, false);
  assert.equal(p.$("import").hidden, false);
  assert.equal(p.$("record").getAttribute("aria-label"), "Open dj-digger");
  assert.equal(p.$("record").title, "Open dj-digger");
  assert.equal(p.$("title").textContent, "Play in dj-digger or on SoundCloud to control it here");
  p.$("record").click();
  await tick();
  assert.deepEqual(p.sent.at(-1), { op: "launch" });
  assert.equal(p.$("importDone").textContent, "Opening dj-digger…");
  await p.answer();
  assert.equal(p.closed(), true);

  // App running: no Open button and no empty card, the record (full size) shows the app. The compositor may
  // keep focus elsewhere: the popup stays and says where the window is.
  for (const code of ["opened", "attention"]) {
    p = await open({ player: PLAYER, replies: { launch: { ok: true, code } } });
    assert.equal(p.$("launchButton").hidden, true);
    assert.equal(p.$("import").hidden, true, "no empty card");
    assert.equal(p.$("panel").dataset.size, "full", "the record keeps its full size");
    assert.equal(p.$("record").getAttribute("aria-label"), "Show dj-digger");
    assert.equal(p.$("title").textContent, "Nothing playing");
    assert.equal(p.$("source").hidden, true, "no source without a track");
    p.$("record").click();
    await tick();
    assert.deepEqual(p.sent.at(-1), { op: "launch" });
    assert.equal(p.$("import").hidden, true, "the record does not shrink under the pointer while it waits");
    assert.equal(p.$("record").disabled, true, "one show at a time");
    await p.answer();
    assert.equal(p.closed(), code === "opened");
  }
  assert.match(p.$("importDone").textContent, /taskbar/);
  assert.equal(p.$("importDone").hidden, false);

  // A profile import: a current app opened its panel and the person chooses there; an older one is already importing.
  for (const [reply, text] of [[{ panel: true }, "action_panel"], [{}, "action_accepted"]]) {
    p = await open({ player: PLAYER, tab: "https://soundcloud.com/some-dj", kind: "profile", replies: { import: { ok: true, code: "accepted", ...reply } } });
    assert.equal(p.$("importButton").textContent, say("import_profile"));
    p.$("importButton").click();
    await tick();
    assert.deepEqual(p.sent.at(-1), { op: "import", url: "https://soundcloud.com/some-dj" });
    await p.answer();
    assert.equal(p.$("importDone").textContent, messages("en")[text].message);
  }

  // The app quits or starts while the popup is open: Open comes and goes with it.
  p = await open({ player: PLAYER });
  await p.connect(null);
  assert.equal(p.$("launchButton").hidden, false);
  await p.connect(PLAYER);
  assert.equal(p.$("launchButton").hidden, true);

  // Gates waiting for a person: SoundCloud approval is offered with them while it is off, asked in the click.
  p = await open({ player: { ...PLAYER, needs: 2 } });
  assert.equal(p.$("gates").hidden, false);
  assert.equal(p.$("gatesText").textContent, "Gates waiting for you: 2");
  assert.equal(p.$("consentButton").hidden, false);
  p.$("consentButton").click();
  await tick();
  assert.deepEqual(p.requested, [["https://secure.soundcloud.com/*"]]);
  assert.equal(p.$("consentButton").hidden, true);
  p = await open({ player: { ...PLAYER, needs: 2 }, approval: { on: true } });
  assert.equal(p.$("consentButton").hidden, true);

  // No usable native host: the record does nothing, the download card is offered.
  p = await open({ player: null, missing: true });
  assert.equal(p.$("record").disabled, true);
  assert.equal(p.$("install").hidden, false);
  // Download opens the latest release in a tab, and the panel goes once the tab is there.
  p.$("download").click();
  await tick();
  assert.deepEqual(p.created(), ["https://djdigger.app/download/"]);
  assert.equal(p.closed(), true);

  // The link to the app, in words beside the dot: running, relay waiting, missing, failing.
  for (const [player, status, state, text] of [
    [PLAYER, { connected: true }, "ok", "Connected"],
    [null, { connected: true }, "wait", "App closed"],
    [null, { connected: false, missing: true }, "bad", "App not installed"],
    [null, { connected: false, error: "Native host has exited." }, "bad", "Not connected"],
  ]) {
    p = await open({ player, status });
    assert.equal(p.$("link").dataset.state, state, text);
    assert.equal(p.$("linkText").textContent, text);
  }
  assert.equal(p.$("link").title, "Native host has exited.", "the browser's reason on hover");
}

// Every visible word comes from _locales: Polish throughout, English for nothing, the page in Polish.
async function testLanguage() {
  const p = await open({ player: { ...TRACK, needs: 3, jobs: { busy: true, state: "running", label: "Importing playlists", name: "Importing playlists",
    stage: "", done: 1204, total: 3512, unit: "tracks", cancellable: true } }, lang: "pl" });
  assert.equal(p.lang(), "pl");
  assert.equal(p.$("gatesText").textContent, "Gate'y czekające na Ciebie: 3");
  assert.equal(p.$("record").getAttribute("aria-label"), "Pokaż dj-digger");
  assert.equal(p.$("prev").getAttribute("aria-label"), "Poprzedni utwór");
  assert.equal(p.$("toggle").getAttribute("aria-label"), "Odtwórz");
  assert.equal(p.$("jobLabel").textContent, "Importowanie playlist");
  assert.equal(p.$("jobCount").textContent, `Utwory: ${new Intl.NumberFormat("pl").format(1204)} / ${new Intl.NumberFormat("pl").format(3512)}`);
  for (const el of p.all) {
    const key = el.dataset.i18n;
    if (key) assert.equal(el.textContent, messages("pl")[key].message, key);
  }
}

async function testSources() {
  // A SoundCloud tab while the app is gone: its track, its source, its own transport by target.
  let p = await open({ player: null, web: WEB, replies: { "browser-command": false } });
  assert.equal(p.$("title").textContent, "Cloud Track");
  assert.equal(p.$("artist").textContent, "Cloud Artist");
  assert.equal(p.$("source").hidden, false);
  assert.equal(p.$("source").dataset.source, "soundcloud");
  assert.equal(p.$("sourceName").textContent, "SoundCloud");
  assert.equal(p.$("panel").classList.contains("playing"), true);
  assert.equal(p.$("toggle").getAttribute("aria-label"), "Pause");
  assert.equal(p.$("prev").disabled, true, "the page's own previous is unavailable");
  assert.equal(p.$("next").disabled, false);
  assert.equal(p.$("seek").disabled, true, "this page cannot seek");
  assert.equal(p.$("seek").title, "This SoundCloud page does not allow seeking");
  assert.match(p.$("seek").getAttribute("aria-valuetext"), /^0:1\d \/ 3:20$/);
  assert.equal(p.$("skipTrack").hidden, true, "Skip track is the app's only");
  assert.deepEqual(p.saved.at(-1), { djdPanelSource: "soundcloud" }, "seen playing: Play stays with it");
  const reads = p.ops("browser-playing").length;
  p.$("toggle").click();
  await tick();
  assert.deepEqual(p.ops("browser-command").at(-1), { op: "browser-command", action: "toggle", target: "t1" });
  assert.ok(p.ops("browser-playing").length > reads, "a command is followed by a fresh read");
  assert.equal(p.$("notice").textContent, "The SoundCloud tab changed. Try again.", "a refused command is said, never retried");
  assert.equal(p.ops("browser-command").length, 1);

  // Both at rest: Play stays where it last acted (stored), else with the app; playing always wins.
  const resting = { ...WEB, playing: false };
  p = await open({ player: TRACK, web: resting, stored: { djdPanelSource: "soundcloud" } });
  assert.equal(p.$("source").dataset.source, "soundcloud");
  p = await open({ player: TRACK, web: resting });
  assert.equal(p.$("source").dataset.source, "desktop");
  assert.equal(p.$("title").textContent, "Desk Track");
  p.$("toggle").click();
  await tick();
  assert.deepEqual(p.sent.at(-1), { op: "toggle" });
  assert.deepEqual(p.saved.at(-1), { djdPanelSource: "desktop" });
  p = await open({ player: TRACK, web: WEB });
  assert.equal(p.$("source").dataset.source, "soundcloud", "a playing tab beats a paused app");
  p = await open({ player: { ...TRACK, playing: true }, web: WEB, stored: { djdPanelSource: "soundcloud" } });
  assert.equal(p.$("source").dataset.source, "desktop", "the playing app beats everything");
  await wait(5000);
  assert.equal(p.ops("browser-playing").length, 0, "no tab is read while the app plays");
  assert.equal(p.$("elapsed").textContent, "0:35", "the clock moves between the app's reports");
  await p.connect(TRACK);
  await wait(5000);
  assert.equal(p.$("source").dataset.source, "soundcloud", "the app pauses: the playing tab is found");
  assert.ok(p.ops("browser-playing").length > 1, "and read again while it is shown");
}

const paused = { ...TRACK, seed: 11, position: 60 };
const move = (p, ...values) => { for (const value of values) { p.$("seek").value = value; p.$("seek").fire("input"); } };
const arrow = (p, key, times = 1) => { for (let i = 0; i < times; i++) assert.equal(p.$("seek").fire("keydown", { key }).defaultPrevented, true); };
const sentTo = (p) => p.ops("seek").map((m) => m.fraction * 300);

// Seeking from the keyboard: 5 s an arrow, each from where the last left the bar, the first sent at once and
// the latest within 250 ms, never past a second before the end and only for the track the keys were for.
async function testKeySeek() {
  let p = await open({ player: paused });
  arrow(p, "ArrowRight", 8);
  assert.equal(p.$("seek").value, Math.round((100 / 300) * 1000), "the bar shows where the keys went at once");
  assert.equal(p.$("elapsed").textContent, "1:40");
  await wait(300);
  assert.deepEqual(sentTo(p), [65, 100], "eight presses add up to 40 s, in two sends");
  await p.connect(paused); // a state from before the seek
  assert.equal(p.$("seek").value, Math.round((100 / 300) * 1000), "a late state never pulls the bar back");
  arrow(p, "ArrowLeft");
  await wait(300);
  assert.equal(sentTo(p).at(-1), 95, "the next key steps from the bar, not the late state");
  arrow(p, "End");
  arrow(p, "ArrowRight", 3);
  await wait(300);
  assert.equal(sentTo(p).at(-1), 299, "keys stop a second before the end");
  arrow(p, "Home");
  arrow(p, "PageUp");
  await wait(600);
  assert.equal(sentTo(p).at(-1), 30, "Home, then a tenth");
  // The track changes before the latest position is sent: it is dropped, never sent to the next track.
  const sends = p.ops("seek").length;
  arrow(p, "ArrowRight", 2);
  await p.connect({ ...paused, seed: 12, title: "Next Track", position: 0 });
  await wait(300);
  assert.deepEqual(sentTo(p).slice(sends), [35], "only the first, sent at once");
  // A drag in progress takes no keys, and the drag's release says where.
  p = await open({ player: paused });
  move(p, 200);
  arrow(p, "ArrowRight", 3);
  p.$("seek").fire("change");
  await wait(300);
  assert.deepEqual(sentTo(p), [60]);
  assert.equal(p.$("seek").value, 200, "the release holds the bar too");
  // Other keys and modified arrows are the browser's.
  assert.equal(p.$("seek").fire("keydown", { key: "Tab" }).defaultPrevented, undefined);
  assert.equal(p.$("seek").fire("keydown", { key: "ArrowRight", altKey: true }).defaultPrevented, undefined);
  // A seekable tab: the bar and the keys go to its target, and the app's own seek is not touched.
  p = await open({ player: null, web: { ...WEB, seekable: true, position: 60, playing: false }, replies: { "browser-command": true } });
  arrow(p, "ArrowRight", 2);
  await wait(300);
  move(p, 500);
  p.$("seek").fire("change");
  await tick();
  assert.deepEqual(p.ops("browser-command").map((m) => [m.action, m.target, Math.round(m.fraction * 200)]),
    [["seek", "t1", 65], ["seek", "t1", 70], ["seek", "t1", 100]]);
  assert.equal(p.ops("seek").length, 0);
}

// The app's playbackId is the occurrence a seek is for. The same recording played again (same seed, title,
// artist and length) is another occurrence, and a gesture begun on one never reaches the other.
const P1 = "1".repeat(32), P2 = "2".repeat(32);
const once = { ...paused, playbackId: P1, skipToken: TOKEN };
const again = { ...once, playbackId: P2, skipToken: TOKEN2, position: 0 };
const seeks = (p) => p.ops("seek").map((m) => ({ ...m, fraction: Math.round(m.fraction * 3000) / 10 }));

async function testKeysKeepTheirOccurrence() {
  // Two quick keys: the first goes at once with its playbackId, the second is due within 250 ms. The second
  // occurrence comes first, so the second key's position is dropped.
  let p = await open({ player: once });
  arrow(p, "ArrowRight", 2);
  await p.connect(again);
  await wait(300);
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 65, playbackId: P1 }], "the deferred key never reaches the next occurrence");
  // A key right after the change is a new gesture on the new occurrence, from its own position.
  p.release("keyup", { key: "ArrowRight" });
  arrow(p, "ArrowRight");
  assert.deepEqual(seeks(p).at(-1), { op: "seek", fraction: 5, playbackId: P2 });
  // A held arrow (repeats, no keyup) across the change stays with the occurrence it began on.
  p = await open({ player: once });
  arrow(p, "ArrowRight");
  await wait(300);
  await p.connect(again);
  for (const repeat of [true, true, false]) p.$("seek").fire("keydown", { key: "ArrowRight", repeat }); // Firefox may flag none
  await wait(300);
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 65, playbackId: P1 }], "one held key, one occurrence");
  p.release("keyup", { key: "ArrowRight" });
  arrow(p, "End");
  arrow(p, "Home");
  await wait(300);
  assert.deepEqual(seeks(p).slice(1), [{ op: "seek", fraction: 299, playbackId: P2 }, { op: "seek", fraction: 0, playbackId: P2 }],
    "fresh keys, End and Home among them, act on the new one");
  // A skipToken renewed in the same occurrence, a pause and a late reply change nothing: the keys add up.
  p = await open({ player: once });
  arrow(p, "ArrowRight", 2);
  await p.connect({ ...once, skipToken: TOKEN2 });
  await p.connect({ ...once, skipToken: TOKEN2, playing: false, position: 65 });
  await wait(300);
  arrow(p, "ArrowRight");
  await wait(300);
  assert.deepEqual(seeks(p), [65, 70, 75].map((fraction) => ({ op: "seek", fraction, playbackId: P1 })));
  // The app gone and back with the same occurrence, or a slider turned off (no length yet): nothing stays pending.
  for (const states of [[null, once], [{ ...once, duration: 0 }]]) {
    p = await open({ player: once });
    arrow(p, "ArrowRight", 2);
    for (const state of states) await p.connect(state);
    await wait(300);
    assert.deepEqual(seeks(p), [{ op: "seek", fraction: 65, playbackId: P1 }]);
  }
  // An older app sends no playbackId: the seek carries none.
  p = await open({ player: paused });
  arrow(p, "ArrowRight");
  move(p, 500);
  p.$("seek").fire("change");
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 65 }, { op: "seek", fraction: 150 }]);
}

async function testDragsKeepTheirOccurrence() {
  // A drag held while the occurrence changes is cancelled: its release sends nothing, and the bar shows the new
  // one. A press on the thumb itself moves nothing, so no input comes until the pointer moves; the press already
  // belongs to the occurrence it began on.
  const drag = (p, ...values) => { p.$("seek").fire("pointerdown"); move(p, ...values); };
  let p;
  for (const values of [[200], []]) {
    p = await open({ player: once });
    drag(p, ...values);
    await p.connect(again);
    move(p, 400);
    p.release("pointerup");
    p.$("seek").fire("change");
    await wait(300);
    assert.deepEqual(seeks(p), [], "a drag across occurrences sends nothing");
    assert.equal(p.$("seek").value, 0, "the bar shows the new occurrence");
  }
  // The next drag is a gesture of its own, on the new occurrence.
  move(p, 100);
  p.$("seek").fire("change");
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 30, playbackId: P2 }]);
  // A drag held while the source changes (the app gone, the tab shown, and back) reaches neither source.
  const tab = { ...WEB, seekable: true, playing: false };
  for (const [from, to, source] of [[once, null, "soundcloud"], [null, { ...once, playing: true }, "desktop"]]) {
    p = await open({ player: from, web: tab, replies: { "browser-command": true } });
    drag(p, 200);
    await p.connect(to);
    assert.equal(p.$("source").dataset.source, source);
    p.$("seek").fire("change");
    await wait(300);
    assert.deepEqual([...p.ops("seek"), ...p.ops("browser-command")], [], "a drag across sources sends nothing");
  }
  // A drag across a renewed skipToken in the same occurrence lands as usual.
  p = await open({ player: once });
  move(p, 200);
  await p.connect({ ...once, skipToken: TOKEN2 });
  p.$("seek").fire("change");
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 60, playbackId: P1 }]);
  // A release where the drag began (or a cancelled pointer) brings no change, and the drag still ends with it.
  for (const end of ["pointerup", "pointercancel"]) {
    p = await open({ player: once });
    drag(p, 400, 200);
    p.release(end);
    await tick();
    arrow(p, "ArrowRight");
    assert.deepEqual(seeks(p), [{ op: "seek", fraction: 65, playbackId: P1 }], `keys work after a ${end} without a change`);
    p.release("keyup", { key: "ArrowRight" });
    await wait(1600); // past the 1.5 s the bar holds a key's position
    await p.connect({ ...once, playing: true, position: 100 });
    assert.equal(p.$("elapsed").textContent, "1:40", `the bar follows the app after a ${end}`);
  }
  // A drag cancelled by the next occurrence and ended without a change leaves the next drag its own.
  p = await open({ player: once });
  drag(p, 400);
  await p.connect(again);
  move(p, 0);
  p.release("pointercancel");
  await tick();
  drag(p, 100);
  p.release("pointerup");
  p.$("seek").fire("change");
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 30, playbackId: P2 }]);
}

// Skip track: the app's playlist with a queue token, one send per token however often it is clicked.
async function testSkipTrack() {
  let p = await open({ player: playing(TOKEN), replies: { "skip-track": true } });
  assert.equal(p.$("skipTrack").hidden, false);
  pointer(p, "skipTrack");
  pointer(p, "skipTrack");
  await tick();
  assert.deepEqual(p.ops("skip-track"), [{ op: "skip-track", token: TOKEN }]);
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), "true", "it keeps focus but waits");
  // Sent is not skipped. After 2 s without the app's receipt it may yet land: neither called failed nor offered again.
  assert.deepEqual(p.said, []);
  await wait(2500);
  assert.deepEqual(p.said, [say("skip_unconfirmed")]);
  assert.equal(p.$("notice").textContent, say("skip_unconfirmed"));
  pointer(p, "skipTrack");
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), "true");
  assert.equal(p.ops("skip-track").length, 1, "a used token is never sent again");
  await p.connect(playing(TOKEN2, { title: "Next One" }));
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), null, "the next position can be skipped");
  await p.connect(playing(undefined));
  assert.equal(p.$("skipTrack").hidden, true, "no token, no Skip track (other playlists, the end of the queue)");

  // A refused skip says so and re-arms after the worker's double-click guard, for an explicit retry only.
  p = await open({ player: playing(TOKEN), replies: { "skip-track": false } });
  keydown(p, "skipTrack", "Enter");
  await tick();
  assert.deepEqual(p.said, [say("skip_failed")]);
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), "true");
  await wait(1000);
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), null);
  keydown(p, "skipTrack", "Enter", true);
  assert.equal(p.ops("skip-track").length, 1, "a held Enter is no retry");
  p.release("keyup", { key: "Enter" });
  pointer(p, "skipTrack");
  assert.deepEqual(p.ops("skip-track").map((m) => m.token), [TOKEN, TOKEN]);

  // A lost reply may have been sent: never offered again.
  p = await open({ player: playing(TOKEN), replies: { "skip-track": () => Promise.reject(new Error("lost")) } });
  pointer(p, "skipTrack");
  await wait(1000);
  pointer(p, "skipTrack");
  assert.equal(p.ops("skip-track").length, 1);
  assert.deepEqual(p.said, [say("skip_unconfirmed")]);
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), "true");
}

// Only the app's receipt of the very token pressed (skippedToken) says "Skipped", whatever comes first. Anything
// else leaves the skip unconfirmed, never failed, and no reply or timer of an older press overwrites a newer
// press's notice. Each step is a state of the app or [token, the worker's reply to it]; `said` is every notice.
async function testSkipReceipts() {
  const [A, B, C, X] = ["1", "2", "3", "f"].map((c) => c.repeat(32));
  const done = say("skipped"), unsure = say("skip_unconfirmed");
  const receipt = (skippedToken, skipToken = B) => playing(skipToken, { skippedToken });
  for (const [name, steps, said] of [
    ["reply, then the receipt", [[A, true], receipt(A)], [done]],
    ["receipt before the reply", [receipt(A), [A, true]], [done]],
    ["receipt before a refusal", [receipt(A), [A, false]], [done]],
    ["receipt before a lost reply", [receipt(A), [A, "lost"]], [done]],
    ["receipt after the queue moved", [[A, true], playing(B), 500, receipt(A, C)], [done]],
    ["receipt with the player unloaded", [[A, true], { ...PLAYER, skippedToken: A }], [done]],
    ["the queue moved without a receipt", [playing(B), [A, true]], [unsure]], // also a legacy desktop, which sends none
    ["the app gone", [null, [A, true]], [unsure]],
    ["another session with its own receipt", [receipt(X, C), [A, true]], [unsure]],
    ["lost reply, then the receipt", [[A, "lost"], receipt(A)], [unsure, done]],
    ["older reply true after the newer receipt", [playing(B), "press", receipt(B, C), [B, true], [A, true]], [done]],
    ["older reply false after the newer receipt", [playing(B), "press", receipt(B, C), [B, true], [A, false]], [done]],
    ["older reply lost after the newer receipt", [playing(B), "press", receipt(B, C), [B, true], [A, "lost"]], [done]],
    ["older timer during the newer press", [[A, true], playing(B), "press", 2300, receipt(B, C), [B, true]], [done]],
    ["older receipt while the newer waits", [[A, true], playing(B), "press", receipt(A, C), [B, true]], [unsure]],
  ]) {
    const replies = {};
    const p = await open({ player: playing(A), replies: { "skip-track": (token) => new Promise((resolve, reject) => { replies[token] = { resolve, reject }; }) } });
    pointer(p, "skipTrack");
    for (const step of steps) {
      if (step === "press") pointer(p, "skipTrack");
      else if (typeof step === "number") await wait(step);
      else if (!Array.isArray(step)) await p.connect(step);
      else if (step[1] === "lost") replies[step[0]].reject(new Error("lost"));
      else replies[step[0]].resolve(step[1]);
      await tick();
    }
    await wait(2400);
    assert.deepEqual(p.said, said, name);
    assert.equal(p.$("notice").textContent, said.at(-1), name);
    assert.equal(p.ops("skip-track").length, steps.includes("press") ? 2 : 1, "one message per press");
  }
}

// Skip track names the queue position its press began on, as Cancel names its job (below).
async function testSkipPresses() {
  const token = (n) => String(n).repeat(32);
  let p = await open({ player: playing(token(1)), replies: { "skip-track": true } });
  const tokens = () => p.ops("skip-track").map((m) => m.token[0]).join("");
  await pressAcross(p, "skipTrack", playing(token(2)));
  await pressAcross(p, "skipTrack", playing(token(3)), " ");
  await pressAcross(p, "skipTrack", playing(token(4)), " ", true);
  assert.equal(tokens(), "", "a pointer or Space held over a new position skips neither");
  await pressAcross(p, "skipTrack", playing(token(5)), "Enter");
  await pressAcross(p, "skipTrack", playing(token(6)), "Enter", true);
  assert.equal(tokens(), "45", "a held Enter skips once, what it began on");
  // Fresh presses right after one another, an assistive click among them, keep their own positions.
  pointer(p, "skipTrack");
  await p.connect(playing(token(7)));
  keydown(p, "skipTrack", "Enter");
  keyup(p, "skipTrack", "Enter");
  await p.connect(playing(token(8)));
  keydown(p, "skipTrack", " ");
  keyup(p, "skipTrack", " ");
  await p.connect(playing(token(9)));
  p.$("skipTrack").click();
  assert.equal(tokens(), "456789");
  // A double click's second click is no new press, even over the next position.
  await p.connect(playing(token(1)));
  pointer(p, "skipTrack");
  await p.connect(playing(token(2)));
  pointer(p, "skipTrack", 2);
  assert.equal(tokens(), "4567891");
  // Enter held across another session and a click elsewhere is still the same press.
  keydown(p, "skipTrack", "Enter");
  await p.connect(null);
  p.release("pointerup");
  await p.connect(playing(token(3), { title: "Another session" }));
  for (const repeat of [false, true]) assert.equal(keydown(p, "skipTrack", "Enter", repeat).defaultPrevented, true, "a held Enter clicks nothing more");
  p.release("keyup", { key: "Enter" });
  assert.equal(tokens(), "45678912");
  // A keyup the panel never saw leaves Enter held: the next press only ends that hold, then presses work again.
  keydown(p, "skipTrack", "Enter");
  await p.connect(playing(token(4)));
  assert.equal(keydown(p, "skipTrack", "Enter").defaultPrevented, true);
  p.release("keyup", { key: "Enter" });
  keydown(p, "skipTrack", "Enter");
  assert.equal(tokens(), "4567891234");
  // Enter held since before the panel opened is a repeat it never saw begin.
  p = await open({ player: playing(token(1)), replies: { "skip-track": true } });
  assert.equal(keydown(p, "skipTrack", "Enter", true).defaultPrevented, true);
  assert.equal(tokens(), "");
}

// Cancel names the operation the press began on. Accepted: sent once with its id, inert until the app shows it
// cancelling, gone once it ends; the next operation can be cancelled in its turn.
async function testCancel() {
  const ids = (p) => p.ops("cancel").map((m) => m.operationId);
  let p = await job(run(OP));
  pointer(p, "cancel");
  await tick();
  assert.deepEqual(p.ops("cancel"), [{ op: "cancel", operationId: OP }]);
  assert.equal(p.$("cancel").getAttribute("aria-disabled"), "true", "asked once: inert, focus kept");
  pointer(p, "cancel");
  keydown(p, "cancel", "Enter");
  keyup(p, "cancel", "Enter");
  await p.connect(shot(run(OP, { state: "cancelling", cancelled: true })));
  assert.equal(p.$("jobLabel").textContent, "Cancelling…");
  assert.equal(p.$("cancel").getAttribute("aria-disabled"), "true");
  pointer(p, "cancel");
  assert.deepEqual(ids(p), [OP], "never sent twice");
  await p.connect(shot({ ...run(OP, { state: "finished", cancelled: true, cancellable: false }), busy: false }));
  assert.equal(p.$("job").hidden, true);
  await p.connect(shot(run(OP2)));
  assert.equal(p.$("cancel").getAttribute("aria-disabled"), null);
  pointer(p, "cancel");
  assert.deepEqual(ids(p), [OP, OP2]);

  // Stale: the job changes between press and release: nothing is sent, not the new job's id either, and no
  // id-less retry; a fresh press then cancels the new job.
  p = await job(run(OP));
  await pressAcross(p, "cancel", shot(run(OP2)));
  await pressAcross(p, "cancel", shot(run(OP)), " ");
  assert.deepEqual(ids(p), []);
  assert.equal(p.$("cancel").getAttribute("aria-disabled"), null);
  await pressAcross(p, "cancel", shot(run(OP2)), "Enter");
  assert.deepEqual(ids(p), [OP], "one hold, one job");
  // A press that began with nothing to cancel (while cancelling) cancels nothing it released over.
  p = await job(run(OP, { state: "cancelling", cancelled: true, cancellable: false }));
  assert.equal(p.$("cancel").hidden, false);
  await pressAcross(p, "cancel", shot(run(OP2)));
  assert.deepEqual(ids(p), []);
  // An assistive click has no press: it names the job shown at that moment.
  p.$("cancel").click();
  assert.deepEqual(ids(p), [OP2]);
  // The job ended under the press: nothing.
  p = await job(run(OP));
  await pressAcross(p, "cancel", shot({ ...run(OP, { state: "idle" }), busy: false }), " ");
  assert.deepEqual(ids(p), []);
  // Its control gone (the job ended, nothing to seek), focus is on the record: a held Enter opens nothing.
  p = await job(run(OP));
  keydown(p, "cancel", "Enter");
  await p.connect(shot({ ...run(OP, { state: "finished" }), busy: false }));
  assert.equal(keydown(p, "record", "Enter").defaultPrevented, true);
  p.release("keyup", { key: "Enter" });
  await tick();
  assert.equal(p.ops("launch").length, 0, "a held Enter never opens the app");
  keydown(p, "record", "Enter");
  await tick();
  assert.equal(p.ops("launch").length, 1, "a new press does");
  // Without an id, or not cancellable (the background playlist refresh), there is no Cancel to press.
  for (const jobs of [run(""), run(OP, { cancellable: false })]) {
    p = await job(jobs);
    assert.equal(p.$("cancel").hidden, true);
    p.$("cancel").click();
    assert.deepEqual(ids(p), []);
  }
  // An older app (no state, no id): cancelled without one, each click; a press on it never cancels a newer
  // app's job that replaced it.
  p = await job({ busy: true, label: "Importing 2/5", done: 2, total: 5 });
  assert.equal(p.$("jobLabel").textContent, "Importing 2/5");
  assert.equal(p.$("jobCount").textContent, "2 / 5");
  p.$("cancel").click();
  pointer(p, "cancel");
  assert.deepEqual(p.ops("cancel"), [{ op: "cancel" }, { op: "cancel" }]);
  await pressAcross(p, "cancel", shot(run(OP)));
  assert.equal(p.ops("cancel").length, 2);
}

async function testJobProgress() {
  // A known total gives a bar and a share, an unknown one a moving bar and no share.
  const max = Number.MAX_SAFE_INTEGER;
  for (const [changes, count, share] of [
    [{ done: 1204, total: 3512 }, "Files: 1,204 / 3,512", "34%"],
    [{ done: max, total: max, unit: "tracks" }, `Tracks: ${max.toLocaleString("en")} / ${max.toLocaleString("en")}`, "100%"],
    [{ done: 2_500_000, total: 80_000_000, unit: "bytes" }, "2.5 MB / 80 MB", "3%"],
    [{ done: 12, total: 0, unit: "items" }, "Items: 12", ""],
    [{ done: 0, total: 0, unit: "" }, "", ""],
  ]) {
    const p = await job(run(OP, changes));
    assert.equal(p.$("jobCounts").hidden, !count, "nothing counted yet: no empty line");
    assert.equal(p.$("jobCount").textContent, count);
    assert.equal(p.$("jobPercent").textContent, share);
    if (share) assert.ok(Math.abs(p.$("jobBar").value - changes.done / changes.total) < 1e-9);
    else assert.equal(p.$("jobBar").getAttribute("value"), null, "indeterminate");
  }
  // Machine keys are put into words, in every language; an unknown key never shows, the job's name stands in.
  // The whole name is on hover too, for a label cut by a very wide font.
  for (const [name, stage, text, lang] of [
    ["Collecting tracks", "Fetching tracks", "Fetching tracks"],
    ["unshare", "unshare_open", "Opening reposts in the browser"],
    ["unshare", "", "Repost review"],
    ["unshare", "unshare_someday", "Repost review"],
    ["Exporting audio", "writing", "Writing files"],
    ["store_search", "store_search", "Searching stores"],
    ["future_job", "future_stage", "Working…"],
    ["unshare", "unshare_read", "Проверка ваших репостов", "ru"],
    ["Exporting audio", "checking", "Dateien werden geprüft", "de"],
    // Both store carts, phase by phase.
    ["Adding to store carts", "cart_starting", "Preparing the carts"],
    ["Adding to store carts", "cart_login", "Waiting for a store sign-in"],
    ["Adding to store carts", "cart_preflight", "Checking the store pages"],
    ["Adding to store carts", "cart_approval", "Waiting for your approval"],
    ["Adding to store carts", "cart_adding", "Adding to carts"],
    ["Adding to store carts", "cart_manual", "Finish in the browser"],
    ["Adding to store carts", "cart_ready", "Cart results"],
    ["Adding to store carts", "cart_", "Adding to store carts"], // the bare prefix is no stage
  ]) {
    const p = await job(run(OP, { name, stage, label: stage || name, unit: "links" }), { lang });
    assert.equal(p.$("jobLabel").textContent, text, stage);
    assert.equal(p.$("jobLabel").title, text, stage);
    if (lang === "de") assert.equal(p.$("jobCount").textContent, "Links: 3 / 9");
  }
}

clock.run(testRecordAndApp, testLanguage, testSources, testKeySeek, testKeysKeepTheirOccurrence, testDragsKeepTheirOccurrence,
  testSkipTrack, testSkipReceipts, testSkipPresses, testCancel, testJobProgress);
