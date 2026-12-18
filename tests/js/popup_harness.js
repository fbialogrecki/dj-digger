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

const dir = process.argv[2];
const html = fs.readFileSync(path.join(dir, "popup.html"), "utf8");
const source = fs.readFileSync(path.join(dir, "popup.js"), "utf8");
const manifest = JSON.parse(fs.readFileSync(path.join(dir, "manifest.json"), "utf8"));
const messages = (lang) => JSON.parse(fs.readFileSync(path.join(dir, "_locales", lang, "messages.json"), "utf8"));
const tick = () => new Promise((r) => setTimeout(r, 10));
const PLAYER = { title: "", artist: "", playing: false, position: 0, duration: 0, at: 0, seed: 7, dark: true, needs: 0 };
const TRACK = { ...PLAYER, title: "Desk Track", artist: "Desk Artist", position: 30, duration: 300, at: Date.now() / 1000 };
const TOKEN = "a".repeat(32), TOKEN2 = "b".repeat(32), OP = "c".repeat(32), OP2 = "d".repeat(32);
const WEB = {
  source: "soundcloud", target: "t1", startedAt: 1, title: "Cloud Track", artist: "Cloud Artist", artwork: "",
  playing: true, duration: 200, position: 10, at: Date.now() / 1000, seekable: false, canToggle: true, canPrev: false, canNext: true,
};

function element(tag, attrs = "", doc = {}) {
  const classes = new Set(), listeners = {}, attributes = {}, dataset = {};
  for (const [, name, value] of attrs.matchAll(/\sdata-([\w-]+)="([^"]*)"/g)) dataset[name.replace(/-(\w)/g, (_, c) => c.toUpperCase())] = value;
  for (const [, name, value] of attrs.matchAll(/\s(aria-label|title|value)="([^"]*)"/g)) attributes[name] = value;
  return {
    tag, id: /\bid="([^"]+)"/.exec(attrs)?.[1], hidden: /\shidden(\s|$|=)/.test(attrs), disabled: /\sdisabled(\s|$|=)/.test(attrs),
    textContent: "", title: attributes.title ?? "", value: 0, clientWidth: 288, style: {}, attributes, dataset,
    classList: {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
      toggle: (c, on) => (on ?? !classes.has(c)) ? classes.add(c) : classes.delete(c),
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
// browser-playing answers with (`web`, a value or a function of the call count) and the browser's language.
async function open({ player, missing = false, status, replies = {}, approval = { on: false }, web = null, lang = "en", stored = {} }) {
  const elements = {}, all = [], released = {};
  for (const [, tag, attrs] of html.matchAll(/<(\w+)((?:\s[^>]*)?)>/g)) {
    if (!/\b(id|data-i18n[\w-]*)="/.test(attrs)) continue;
    const el = element(tag, attrs, released);
    all.push(el);
    if (el.id) elements[el.id] = el;
  }
  const sent = [], pending = [], saved = [], created = [];
  let closed = false, reads = 0;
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
        if (m.op === "page") return Promise.resolve({ kind: null });
        if (m.op === "browser-playing") return Promise.resolve(typeof web === "function" ? web(++reads) : web);
        if (m.op === "browser-command" || m.op === "skip-track") return Promise.resolve(replies[m.op]);
        return new Promise((resolve) => pending.push(() => resolve(replies[m.op])));
      },
    },
    storage: { session: {
      get: async () => ({ djdPlayer: player, djdStatus: status ?? { missing }, ...stored }),
      set: async (v) => void saved.push(JSON.parse(JSON.stringify(v))),
      onChanged: { addListener: (f) => changed.push(f) },
    } },
    tabs: { query: async () => [{ url: "https://example.com/" }], create: ({ url }) => void created.push(url) },
  };
  const select = (selector) => {
    const name = /^\[data-([\w-]+)\]$/.exec(selector)[1].replace(/-(\w)/g, (_, c) => c.toUpperCase());
    return all.filter((el) => name in el.dataset);
  };
  const timers = [];
  const context = {
    chrome: api, console, Promise, Math, Date, String, Number, Blob, AbortController, Intl, URL,
    setTimeout: (f, ms) => (ms >= 700 ? timers.push(f) : setTimeout(f, ms)), clearTimeout() {},
    setInterval() {}, matchMedia: () => ({ matches: true }), devicePixelRatio: 1, addEventListener() {},
    document: { getElementById: (id) => elements[id], querySelectorAll: select, activeElement: null, documentElement: { dataset: {}, style: { setProperty() {} } },
      addEventListener: (type, fn) => (released[type] ??= []).push(fn) },
    window: { close: () => { closed = true; } },
  };
  context.globalThis = context;
  vm.runInNewContext(source, context);
  await tick();
  return {
    $: (id) => elements[id], all, sent, saved, closed: () => closed, created: () => created, requested, lang: () => context.document.documentElement.lang,
    answer: async () => { pending.shift()(); await tick(); },
    connect: async (next) => { for (const f of changed) f({ djdPlayer: { newValue: next } }); await tick(); },
    later: async () => { for (const f of timers.splice(0)) f(); await tick(); },
    ops: (op) => sent.filter((m) => m.op === op),
    // a release reaches the document wherever it happens; the click, if any, comes right after it
    release: (type, event = {}) => { for (const fn of released[type] ?? []) fn(event); },
  };
}

(async () => {
  // The record is the way to the app: a native button, so Enter and Space click it too.
  const record = /<button id="record"[^>]*>/.exec(html)?.[0];
  assert.ok(record, "the record is a <button id=record>");
  assert.match(record, /type="button"/);
  assert.match(record, /aria-label="[^"]+"/);
  assert.match(record, /title="[^"]+"/);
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

  // App running: no Open button and no empty card, the record (full size) shows the app.
  p = await open({ player: PLAYER, replies: { launch: { ok: true, code: "opened" } } });
  assert.equal(p.$("launchButton").hidden, true);
  assert.equal(p.$("import").hidden, true, "no empty card");
  assert.equal(p.$("panel").dataset.size, "full", "the record keeps its full size");
  assert.equal(p.$("record").getAttribute("aria-label"), "Show dj-digger");
  assert.equal(p.$("record").title, "Show dj-digger");
  assert.equal(p.$("title").textContent, "Nothing playing");
  assert.equal(p.$("source").hidden, true, "no source without a track");
  p.$("record").click();
  await tick();
  assert.deepEqual(p.sent.at(-1), { op: "launch" });
  assert.equal(p.$("import").hidden, true, "the record does not shrink under the pointer while it waits");
  assert.equal(p.$("record").disabled, true, "one show at a time");
  await p.answer();
  assert.equal(p.closed(), true);

  // The compositor kept focus elsewhere: the popup stays and says where the window is.
  p = await open({ player: PLAYER, replies: { launch: { ok: true, code: "attention" } } });
  p.$("record").click();
  await p.answer();
  assert.equal(p.closed(), false);
  assert.match(p.$("importDone").textContent, /taskbar/);
  assert.equal(p.$("importDone").hidden, false);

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
  assert.deepEqual(p.created(), ["https://github.com/fbialogrecki/dj-digger/releases/latest"]);
  assert.equal(p.closed(), true);

  // The link to the app, in words beside the dot: running, relay waiting, missing, failing, unknown.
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

  // Every visible word comes from _locales: Polish throughout, English for nothing, the page in Polish.
  p = await open({ player: { ...TRACK, needs: 3, jobs: { busy: true, state: "running", label: "Importing playlists", name: "Importing playlists",
    stage: "", done: 1204, total: 3512, unit: "tracks", cancellable: true } }, lang: "pl" });
  assert.equal(p.lang(), "pl");
  assert.equal(p.$("gatesOpen").textContent, "Otwórz je");
  assert.equal(p.$("gatesText").textContent, "Gate'y czekające na Ciebie: 3");
  assert.equal(p.$("record").getAttribute("aria-label"), "Pokaż dj-digger");
  assert.equal(p.$("prev").getAttribute("aria-label"), "Poprzedni utwór");
  assert.equal(p.$("toggle").getAttribute("aria-label"), "Odtwórz");
  assert.equal(p.$("jobLabel").textContent, "Importowanie playlist");
  assert.equal(p.$("jobCount").textContent, `Utwory: ${new Intl.NumberFormat("pl").format(1204)} / ${new Intl.NumberFormat("pl").format(3512)}`);
  assert.equal(p.$("cancel").textContent, "Anuluj");
  for (const el of p.all) {
    const key = el.dataset.i18n;
    if (key) assert.equal(el.textContent, messages("pl")[key].message, key);
  }

  // A SoundCloud tab while the app is gone: its track, its source, its own transport by target.
  p = await open({ player: null, web: WEB, replies: { "browser-command": false } });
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

  // A seekable tab: the seek bar sends the fraction with the target.
  p = await open({ player: null, web: { ...WEB, seekable: true }, replies: { "browser-command": true } });
  assert.equal(p.$("seek").disabled, false);
  p.$("seek").value = 500;
  p.$("seek").fire("change");
  await tick();
  assert.deepEqual(p.ops("browser-command").at(-1), { op: "browser-command", action: "seek", target: "t1", fraction: 0.5 });
  assert.equal(p.ops("seek").length, 0, "the app's seek is not touched");

  // Seeking from the keyboard: 5 s an arrow, each from where the last left the bar, the first sent at once and
  // the latest within 250 ms, never past a second before the end and only for the track the keys were for.
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const paused = { ...TRACK, seed: 11, position: 60, at: Date.now() / 1000 };
  const arrow = (p, key, times = 1) => { for (let i = 0; i < times; i++) assert.equal(p.$("seek").fire("keydown", { key }).defaultPrevented, true); };
  p = await open({ player: paused });
  arrow(p, "ArrowRight", 8);
  assert.equal(p.$("seek").value, Math.round((100 / 300) * 1000), "the bar shows where the keys went at once");
  assert.equal(p.$("elapsed").textContent, "1:40");
  await wait(300);
  assert.deepEqual(p.ops("seek").map((m) => m.fraction * 300), [65, 100], "eight presses add up to 40 s, in two sends");
  await p.connect({ ...paused, position: 60, at: Date.now() / 1000 }); // a state from before the seek
  assert.equal(p.$("seek").value, Math.round((100 / 300) * 1000), "a late state never pulls the bar back");
  arrow(p, "ArrowLeft");
  await wait(300);
  assert.deepEqual(p.ops("seek").at(-1).fraction * 300, 95, "the next key steps from the bar, not the late state");
  arrow(p, "End");
  arrow(p, "ArrowRight", 3);
  await wait(300);
  assert.equal(p.ops("seek").at(-1).fraction * 300, 299, "keys stop a second before the end");
  arrow(p, "Home");
  arrow(p, "PageUp");
  await wait(300);
  assert.equal(p.ops("seek").at(-1).fraction * 300, 30, "Home, then a tenth");
  // The track changes before the latest position is sent: it is dropped, never sent to the next track.
  await wait(300); // the last send's 250 ms are over
  const sends = p.ops("seek").length;
  arrow(p, "ArrowRight");
  arrow(p, "ArrowRight");
  await p.connect({ ...paused, seed: 12, title: "Next Track", position: 0, at: Date.now() / 1000 });
  await wait(300);
  assert.deepEqual(p.ops("seek").slice(sends).map((m) => m.fraction * 300), [35], "only the first, sent at once");
  // A drag in progress takes no keys, and the drag's release says where.
  p = await open({ player: paused });
  p.$("seek").value = 200;
  p.$("seek").fire("input");
  arrow(p, "ArrowRight", 3);
  p.$("seek").fire("change");
  await wait(300);
  assert.deepEqual(p.ops("seek").map((m) => m.fraction), [0.2]);
  assert.equal(p.$("seek").value, 200, "the release holds the bar too");
  // Other keys and modified arrows are the browser's.
  assert.equal(p.$("seek").fire("keydown", { key: "Tab" }).defaultPrevented, undefined);
  assert.equal(p.$("seek").fire("keydown", { key: "ArrowRight", altKey: true }).defaultPrevented, undefined);
  // A seekable tab: the keys go to its target, and a tab that changed meanwhile gets nothing.
  p = await open({ player: null, web: { ...WEB, seekable: true, position: 60, playing: false }, replies: { "browser-command": true } });
  arrow(p, "ArrowRight", 2);
  await wait(300);
  assert.deepEqual(p.ops("browser-command").filter((m) => m.action === "seek").map((m) => [m.target, Math.round(m.fraction * 200)]), [["t1", 65], ["t1", 70]]);

  // The app's playbackId is the occurrence a seek is for. The same recording played again (same seed, title,
  // artist and length) is another occurrence, and a gesture begun on one never reaches the other.
  const P1 = "1".repeat(32), P2 = "2".repeat(32);
  const once = { ...paused, playbackId: P1, skipToken: TOKEN };
  const again = { ...once, playbackId: P2, skipToken: TOKEN2, position: 0, at: Date.now() / 1000 };
  const seeks = (p) => p.ops("seek").map((m) => ({ ...m, fraction: Math.round(m.fraction * 3000) / 10 }));
  // Two quick keys: the first goes at once with its playbackId, the second is due within 250 ms. The second
  // occurrence comes first, so the second key's position is dropped.
  p = await open({ player: once });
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
  await p.connect({ ...once, skipToken: TOKEN2, at: Date.now() / 1000 });
  await p.connect({ ...once, skipToken: TOKEN2, playing: false, position: 65, at: Date.now() / 1000 });
  await wait(300);
  arrow(p, "ArrowRight");
  await wait(300);
  assert.deepEqual(seeks(p), [65, 70, 75].map((fraction) => ({ op: "seek", fraction, playbackId: P1 })));
  // The app gone and back with the same occurrence: the keys' interaction ended with the link.
  p = await open({ player: once });
  arrow(p, "ArrowRight", 2);
  await p.connect(null);
  await p.connect(once);
  await wait(300);
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 65, playbackId: P1 }], "nothing after a disconnection");
  // A slider turned off (no length yet) keeps nothing pending either.
  p = await open({ player: once });
  arrow(p, "ArrowRight", 2);
  await p.connect({ ...once, duration: 0 });
  await wait(300);
  assert.equal(p.ops("seek").length, 1, "nothing for a disabled slider");
  // A drag held while the occurrence changes is cancelled: its release sends nothing, and the bar shows the new one.
  p = await open({ player: once });
  p.$("seek").value = 200;
  p.$("seek").fire("input");
  await p.connect(again);
  p.$("seek").value = 400;
  p.$("seek").fire("input");
  p.$("seek").fire("change");
  await wait(300);
  assert.deepEqual(seeks(p), [], "a drag across occurrences sends nothing");
  assert.equal(p.$("seek").value, 0, "the bar shows the new occurrence");
  // The next drag is a gesture of its own, on the new occurrence.
  p.$("seek").value = 100;
  p.$("seek").fire("input");
  p.$("seek").fire("change");
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 30, playbackId: P2 }]);
  // A drag held while the source changes (the app gone, the tab shown, and back) reaches neither source.
  const tab = { ...WEB, seekable: true, playing: false };
  p = await open({ player: once, web: tab, replies: { "browser-command": true } });
  p.$("seek").value = 200;
  p.$("seek").fire("input");
  await p.connect(null);
  assert.equal(p.$("source").dataset.source, "soundcloud");
  p.$("seek").fire("change");
  p = await open({ player: null, web: tab, replies: { "browser-command": true } });
  assert.equal(p.$("source").dataset.source, "soundcloud");
  p.$("seek").value = 200;
  p.$("seek").fire("input");
  await p.connect({ ...once, playing: true });
  assert.equal(p.$("source").dataset.source, "desktop");
  p.$("seek").fire("change");
  await wait(300);
  assert.deepEqual([...p.ops("seek"), ...p.ops("browser-command")], [], "a drag across sources sends nothing");
  // A drag across a renewed skipToken in the same occurrence lands as usual.
  p = await open({ player: once });
  p.$("seek").value = 200;
  p.$("seek").fire("input");
  await p.connect({ ...once, skipToken: TOKEN2, at: Date.now() / 1000 });
  p.$("seek").fire("change");
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 60, playbackId: P1 }]);
  // An older app sends no playbackId: the seek carries none, and its track key (seed, title, length) still holds.
  p = await open({ player: paused });
  arrow(p, "ArrowRight");
  p.$("seek").value = 500;
  p.$("seek").fire("input");
  p.$("seek").fire("change");
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 65 }, { op: "seek", fraction: 150 }]);
  // A press on the thumb itself moves nothing, so no input comes until the pointer moves. The press already
  // belongs to the occurrence it began on, and its release on the next one sends nothing.
  const move = (p, ...values) => { for (const value of values) { p.$("seek").value = value; p.$("seek").fire("input"); } };
  const drag = (p, ...values) => { p.$("seek").fire("pointerdown"); move(p, ...values); };
  p = await open({ player: once });
  drag(p);
  await p.connect(again);
  move(p, 400);
  p.release("pointerup");
  p.$("seek").fire("change");
  await wait(300);
  assert.deepEqual(seeks(p), [], "a press on the thumb never reaches the next occurrence");
  // A release where the drag began (or a cancelled pointer) brings no change, and the drag still ends with it.
  for (const end of ["pointerup", "pointercancel"]) {
    p = await open({ player: once });
    drag(p, 400, 200);
    p.release(end);
    await wait(10);
    arrow(p, "ArrowRight");
    assert.deepEqual(seeks(p), [{ op: "seek", fraction: 65, playbackId: P1 }], `keys work after a ${end} without a change`);
    p.release("keyup", { key: "ArrowRight" });
    await wait(1600); // past the 1.5 s the bar holds a key's position
    await p.connect({ ...once, playing: true, position: 100, at: Date.now() / 1000 });
    assert.equal(p.$("elapsed").textContent, "1:40", `the bar follows the app after a ${end}`);
  }
  // A drag cancelled by the next occurrence and ended without a change leaves the next drag its own.
  p = await open({ player: once });
  drag(p, 400);
  await p.connect(again);
  move(p, 0);
  p.release("pointercancel");
  await wait(10);
  drag(p, 100);
  p.release("pointerup");
  p.$("seek").fire("change");
  assert.deepEqual(seeks(p), [{ op: "seek", fraction: 30, playbackId: P2 }]);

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
  assert.equal(p.ops("browser-playing").length, 0, "no tab is read while the app plays");

  // Skip track: the app's playlist with a queue token, one send per token however often it is clicked.
  p = await open({ player: { ...TRACK, playing: true, skipToken: TOKEN }, replies: { "skip-track": true } });
  assert.equal(p.$("skipTrack").hidden, false);
  p.$("skipTrack").click();
  p.$("skipTrack").click();
  await tick();
  assert.deepEqual(p.ops("skip-track"), [{ op: "skip-track", token: TOKEN }]);
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), "true", "it keeps focus but waits");
  assert.equal(p.$("notice").textContent, "", "sent is not skipped: the app may still refuse it");
  p.$("skipTrack").click();
  await tick();
  assert.equal(p.ops("skip-track").length, 1, "a used token is never sent again");
  await p.connect({ ...TRACK, playing: true, title: "Next One", skipToken: TOKEN2 });
  assert.equal(p.$("notice").textContent, "", "the queue moving on is no receipt");
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), null, "the next position can be skipped");
  await p.connect({ ...TRACK, playing: true, title: "Next One", skipToken: TOKEN2, skippedToken: TOKEN });
  assert.equal(p.$("notice").textContent, "Skipped. You can undo it in dj-\u2060digger.", "the app's receipt of that token (a word joiner keeps the name whole)");
  p.$("skipTrack").click();
  await tick();
  assert.deepEqual(p.ops("skip-track").at(-1), { op: "skip-track", token: TOKEN2 });
  await p.connect({ ...TRACK, playing: false, skipToken: undefined });
  assert.equal(p.$("skipTrack").hidden, true, "no token, no Skip track (other playlists, the end of the queue)");
  // Sent, but the app still shows the track after 2 s: it may yet land, so it is neither called failed nor
  // offered again (that token is never sent again); dj-digger is where to look.
  p = await open({ player: { ...TRACK, playing: true, skipToken: TOKEN }, replies: { "skip-track": true } });
  p.$("skipTrack").click();
  await tick();
  await p.later();
  assert.equal(p.$("notice").textContent, "The skip is not confirmed yet. Check dj-\u2060digger, where a skip can be undone.");
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), "true");
  assert.equal(p.ops("skip-track").length, 1);
  // A refused skip says so and re-arms after the worker's double-click guard.
  p = await open({ player: { ...TRACK, playing: true, skipToken: TOKEN }, replies: { "skip-track": false } });
  p.$("skipTrack").click();
  await tick();
  assert.equal(p.$("notice").textContent, "Could not skip this track.");
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), "true");
  await p.later();
  assert.equal(p.$("skipTrack").getAttribute("aria-disabled"), null);

  // The job: a known total gives a bar and a share, an unknown one a moving bar and no share.
  const job = (jobs) => open({ player: { ...PLAYER, jobs } });
  p = await job({ busy: true, state: "running", id: OP, name: "Scanning", stage: "", label: "Scanning", done: 1204, total: 3512, unit: "files", cancellable: true });
  assert.equal(p.$("job").hidden, false);
  assert.equal(p.$("jobLabel").textContent, "Scanning");
  assert.ok(Math.abs(p.$("jobBar").value - 1204 / 3512) < 1e-9);
  assert.equal(p.$("jobCount").textContent, "Files: 1,204 / 3,512");
  assert.equal(p.$("jobPercent").textContent, "34%");
  assert.equal(p.$("cancel").hidden, false);
  p.$("cancel").click();
  await tick();
  assert.deepEqual(p.sent.at(-1), { op: "cancel", operationId: OP });
  p = await job({ busy: true, state: "running", name: "Downloading", stage: "", label: "Downloading", done: 12, total: 0, unit: "tracks", cancellable: true });
  assert.equal(p.$("jobBar").getAttribute("value"), null, "indeterminate");
  assert.equal(p.$("jobCount").textContent, "Tracks: 12");
  assert.equal(p.$("jobPercent").textContent, "");
  p = await job({ busy: true, state: "running", name: "Downloading desktop update", stage: "", label: "Downloading desktop update",
    done: 2_500_000, total: 80_000_000, unit: "bytes", cancellable: true });
  assert.equal(p.$("jobCount").textContent, "2.5 MB / 80 MB");
  p = await job({ busy: true, state: "running", name: "Scanning", stage: "", label: "Scanning", done: 0, total: 0, unit: "", cancellable: false });
  assert.equal(p.$("jobCounts").hidden, true, "nothing counted yet: no empty line");
  assert.equal(p.$("cancel").hidden, true, "this job cannot be cancelled");
  p = await job({ busy: true, state: "cancelling", name: "Scanning", stage: "", label: "Scanning", done: 3, total: 9, unit: "files", cancelled: true, cancellable: false });
  assert.equal(p.$("jobLabel").textContent, "Cancelling…");
  assert.equal(p.$("cancel").hidden, false);
  assert.equal(p.$("cancel").getAttribute("aria-disabled"), "true");
  p.$("cancel").click();
  await tick();
  assert.equal(p.ops("cancel").length, 0, "cancelling once is enough");
  const max = Number.MAX_SAFE_INTEGER;
  p = await job({ busy: true, state: "running", name: "Collecting tracks", stage: "Fetching tracks", label: "Fetching tracks", done: max, total: max, unit: "tracks", cancellable: true });
  assert.equal(p.$("jobLabel").textContent, "Fetching tracks");
  assert.equal(p.$("jobCount").textContent, `Tracks: ${max.toLocaleString("en")} / ${max.toLocaleString("en")}`);
  assert.equal(p.$("jobPercent").textContent, "100%");
  // Machine keys are put into words, in every language; an unknown key never shows, the job's name stands in.
  const stage = (name, stage, more = {}) => ({ busy: true, state: "running", name, stage, label: stage || name, done: 2, total: 9,
    unit: "links", cancellable: true, ...more });
  p = await job(stage("unshare", "unshare_open"));
  assert.equal(p.$("jobLabel").textContent, "Opening reposts in the browser");
  assert.equal(p.$("jobCount").textContent, "Links: 2 / 9");
  p = await job(stage("unshare", ""));
  assert.equal(p.$("jobLabel").textContent, "Repost review");
  p = await job(stage("Exporting audio", "writing", { unit: "files" }));
  assert.equal(p.$("jobLabel").textContent, "Writing files");
  p = await job(stage("store_search", "store_search", { unit: "items" }));
  assert.equal(p.$("jobLabel").textContent, "Searching stores");
  p = await job(stage("unshare", "unshare_someday"));
  assert.equal(p.$("jobLabel").textContent, "Repost review", "an unknown stage key falls back to the name");
  p = await job(stage("future_job", "future_stage"));
  assert.equal(p.$("jobLabel").textContent, "Working…", "no machine key on screen");
  p = await open({ player: { ...PLAYER, jobs: stage("unshare", "unshare_read") }, lang: "ru" });
  assert.equal(p.$("jobLabel").textContent, "Проверка ваших репостов");
  p = await open({ player: { ...PLAYER, jobs: stage("Exporting audio", "checking", { unit: "files" }) }, lang: "de" });
  assert.equal(p.$("jobLabel").textContent, "Dateien werden geprüft");
  assert.equal(p.$("jobCount").textContent, "Dateien: 2 / 9");
  // An older app: four fields, its own label, always cancellable.
  p = await job({ busy: true, label: "Importing 2/5", done: 2, total: 5 });
  assert.equal(p.$("jobLabel").textContent, "Importing 2/5");
  assert.equal(p.$("jobCount").textContent, "2 / 5");
  assert.equal(p.$("cancel").hidden, false);
  p = await job({ busy: false, state: "finished", label: "Scanning", done: 5, total: 5 });
  assert.equal(p.$("job").hidden, true);

  // Cancel names the operation the press began on. Accepted: sent once with its id, inert until the app
  // shows it cancelling, gone once it ends; the next operation can be cancelled in its turn.
  const run = (id, more = {}) => ({ busy: true, state: "running", id, name: "Scanning", stage: "", label: "Scanning",
    done: 3, total: 9, unit: "files", cancelled: false, cancellable: true, ...more });
  const shot = (jobs) => ({ ...PLAYER, jobs });
  const pointer = (p) => { p.$("cancel").fire("pointerdown"); p.release("pointerup"); p.$("cancel").click({ detail: 1 }); };
  p = await job(run(OP));
  pointer(p);
  await tick();
  assert.deepEqual(p.ops("cancel"), [{ op: "cancel", operationId: OP }]);
  assert.equal(p.$("cancel").getAttribute("aria-disabled"), "true", "asked once: inert, focus kept");
  pointer(p);
  p.$("cancel").fire("keydown", { key: "Enter" });
  p.$("cancel").click();
  p.release("keyup", { key: "Enter" });
  await tick();
  assert.equal(p.ops("cancel").length, 1, "never sent twice");
  await p.connect(shot(run(OP, { state: "cancelling", cancelled: true })));
  assert.equal(p.$("jobLabel").textContent, "Cancelling…");
  assert.equal(p.$("cancel").getAttribute("aria-disabled"), "true");
  await p.connect(shot({ ...run(OP, { state: "finished", cancelled: true, cancellable: false }), busy: false }));
  assert.equal(p.$("job").hidden, true);
  await p.connect(shot(run(OP2)));
  assert.equal(p.$("cancel").getAttribute("aria-disabled"), null);
  pointer(p);
  await tick();
  assert.deepEqual(p.ops("cancel").at(-1), { op: "cancel", operationId: OP2 });
  // Stale: the job changes between press and release, by pointer or by Space (clicked on keyup): nothing is
  // sent, not the new job's id either, and no id-less retry; a fresh press then cancels the new job.
  p = await job(run(OP));
  p.$("cancel").fire("pointerdown");
  await p.connect(shot(run(OP2)));
  p.release("pointerup");
  p.$("cancel").click({ detail: 1 });
  await tick();
  assert.equal(p.ops("cancel").length, 0, "a pointer press on one job never cancels the next");
  p.$("cancel").fire("keydown", { key: " " });
  await p.connect(shot(run(OP)));
  p.$("cancel").fire("keydown", { key: " ", repeat: true });
  p.release("keyup", { key: " " });
  p.$("cancel").click();
  await tick();
  assert.equal(p.ops("cancel").length, 0, "Space held over a change never cancels the next");
  assert.equal(p.$("cancel").getAttribute("aria-disabled"), null);
  pointer(p);
  await tick();
  assert.deepEqual(p.ops("cancel"), [{ op: "cancel", operationId: OP }]);
  // A press that began with nothing to cancel (while cancelling) cancels nothing it released over.
  p = await job(run(OP, { state: "cancelling", cancelled: true }));
  p.$("cancel").fire("pointerdown");
  await p.connect(shot(run(OP2)));
  p.release("pointerup");
  p.$("cancel").click({ detail: 1 });
  await tick();
  assert.equal(p.ops("cancel").length, 0);
  // An assistive click has no press: it names the job shown at that moment.
  p.$("cancel").click();
  await tick();
  assert.deepEqual(p.ops("cancel"), [{ op: "cancel", operationId: OP2 }]);
  // The job ended under the press: nothing.
  p = await job(run(OP));
  p.$("cancel").fire("keydown", { key: "Enter" });
  await p.connect(shot({ ...run(OP, { state: "idle" }), busy: false }));
  p.$("cancel").click();
  p.release("keyup", { key: "Enter" });
  await tick();
  assert.equal(p.ops("cancel").length, 0);
  // Without an id, or not cancellable (the background playlist refresh), there is no Cancel to press.
  for (const jobs of [run(""), run(OP, { name: "Collecting tracks", label: "Collecting tracks", unit: "playlists", done: 3, total: 12, cancellable: false })]) {
    p = await job(jobs);
    assert.equal(p.$("cancel").hidden, true);
    p.$("cancel").click();
    await tick();
    assert.equal(p.ops("cancel").length, 0);
  }
  assert.equal(p.$("jobLabel").textContent, "Collecting tracks");
  assert.equal(p.$("jobCount").textContent, "Playlists: 3 / 12");
  assert.equal(p.$("jobPercent").textContent, "25%");
  // An older app (no state, no id): cancelled without one, as before, each click; a press on it never
  // cancels a newer app's job that replaced it.
  p = await job({ busy: true, label: "Importing 2/5", done: 2, total: 5 });
  p.$("cancel").click();
  pointer(p);
  await tick();
  assert.deepEqual(p.ops("cancel"), [{ op: "cancel" }, { op: "cancel" }]);
  assert.equal("operationId" in p.ops("cancel")[0], false);
  p.$("cancel").fire("pointerdown");
  await p.connect(shot(run(OP)));
  p.release("pointerup");
  p.$("cancel").click({ detail: 1 });
  await tick();
  assert.equal(p.ops("cancel").length, 2);

  // A held key is one press even when its keydowns carry no `repeat` (Firefox on X11): a held Enter clicks once and
  // a held Space binds what its press began on, for Skip track and Cancel, across a new position, session or job.
  // Enter clicks on its keydown unless the keydown's default is prevented.
  const enter = (p, id) => { const e = p.$(id).fire("keydown", { key: "Enter" }); if (!e.defaultPrevented) p.$(id).click(); return e; };
  const playing = (skipToken, more = {}) => ({ ...TRACK, playing: true, skipToken, ...more });
  p = await open({ player: playing(TOKEN), replies: { "skip-track": true } });
  enter(p, "skipTrack");
  await p.connect(playing(TOKEN2, { title: "Next One" }));
  assert.equal(enter(p, "skipTrack").defaultPrevented, true, "a held Enter clicks nothing more");
  await p.connect(null);
  await p.connect(playing(TOKEN, { title: "Another session" }));
  enter(p, "skipTrack");
  p.release("keyup", { key: "Enter" });
  await tick();
  assert.deepEqual(p.ops("skip-track"), [{ op: "skip-track", token: TOKEN }], "one hold, one skip");
  assert.equal(enter(p, "skipTrack").defaultPrevented, undefined, "released, Enter is a new press");
  p.release("keyup", { key: "Enter" });
  p = await open({ player: playing(TOKEN), replies: { "skip-track": true } });
  p.$("skipTrack").fire("keydown", { key: " " });
  await p.connect(playing(TOKEN2, { title: "Next One" }));
  p.$("skipTrack").fire("keydown", { key: " " });
  p.release("keyup", { key: " " });
  p.$("skipTrack").click();
  await tick();
  assert.deepEqual(p.ops("skip-track"), [], "Space held over a new position skips neither");
  p = await job(run(OP));
  enter(p, "cancel");
  await p.connect(shot(run(OP2)));
  enter(p, "cancel");
  p.$("cancel").fire("keydown", { key: " " });
  p.release("keyup", { key: " " });
  p.release("keyup", { key: "Enter" });
  await tick();
  assert.deepEqual(p.ops("cancel"), [{ op: "cancel", operationId: OP }], "one hold, one job");
  // Its control gone (the job ended, nothing to seek), focus is on the record: a held Enter opens nothing.
  p = await job(run(OP));
  enter(p, "cancel");
  await p.connect(shot({ ...run(OP, { state: "finished" }), busy: false }));
  assert.equal(p.$("job").hidden, true);
  assert.equal(enter(p, "record").defaultPrevented, true);
  p.release("keyup", { key: "Enter" });
  await tick();
  assert.equal(p.ops("launch").length, 0, "a held Enter never opens the app");
  enter(p, "record");
  await tick();
  assert.equal(p.ops("launch").length, 1, "a new press does");
  // A keyup the panel never saw leaves Enter held: the next press only ends that hold, then presses work again.
  p = await open({ player: playing(TOKEN), replies: { "skip-track": true } });
  enter(p, "skipTrack");
  await p.connect(playing(TOKEN2, { title: "Next One" }));
  assert.equal(enter(p, "skipTrack").defaultPrevented, true);
  p.release("keyup", { key: "Enter" });
  enter(p, "skipTrack");
  await tick();
  assert.deepEqual(p.ops("skip-track").map((m) => m.token), [TOKEN, TOKEN2]);

  // Both store carts: every phase has its own words, counted in items local to the phase; ready may stop
  // short of the total (finished is no promise of success) and an unknown total shows no share.
  const CART = { starting: "Preparing the carts", login: "Waiting for a store sign-in", preflight: "Checking the store pages",
    approval: "Waiting for your approval", adding: "Adding to carts", manual: "Finish in the browser", ready: "Cart results" };
  for (const [phase, words] of Object.entries(CART)) {
    p = await job(run(OP, { name: "Adding to store carts", stage: `cart_${phase}`, label: `cart_${phase}`, unit: "items", done: 3, total: 5 }));
    assert.equal(p.$("jobLabel").textContent, words, phase);
    assert.equal(p.$("jobCount").textContent, "Items: 3 / 5");
    assert.equal(p.$("jobPercent").textContent, "60%");
  }
  p = await job(run(OP, { name: "Downloading or adding to carts", stage: "cart_adding", label: "cart_adding", unit: "items", done: 4, total: 0 }));
  assert.equal(p.$("jobCount").textContent, "Items: 4");
  assert.equal(p.$("jobBar").getAttribute("value"), null);
  assert.equal(p.$("jobPercent").textContent, "");
  p = await job(run(OP, { name: "Adding to store carts", stage: "cart_", label: "cart_", unit: "items" }));
  assert.equal(p.$("jobLabel").textContent, "Adding to store carts", "the bare prefix is no stage");
  p = await open({ player: shot(run(OP, { name: "Adding to store carts", stage: "cart_manual", label: "cart_manual", unit: "items" })), lang: "pl" });
  assert.equal(p.$("jobLabel").textContent, "Dokończ w przeglądarce");
  assert.equal(p.$("jobCount").textContent, "Pozycje: 3 / 9");
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
