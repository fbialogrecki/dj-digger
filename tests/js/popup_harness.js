// Runs the real popup.js against a stub DOM built from popup.html's ids and a fake browser API, and checks
// the Open button and the record: Open only while the app is gone, the record asks the app to show itself.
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
const tick = () => new Promise((r) => setTimeout(r, 10));
const PLAYER = { title: "", artist: "", playing: false, position: 0, duration: 0, at: 0, seed: 7, dark: true, needs: 0 };

function element(tag, id, hidden) {
  const classes = new Set(), listeners = {}, attributes = {};
  return {
    tag, id, hidden, disabled: false, textContent: "", title: "", value: 0, clientWidth: 288, style: {}, attributes,
    classList: {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
      toggle: (c, on) => (on ?? !classes.has(c)) ? classes.add(c) : classes.delete(c),
    },
    setAttribute(name, value) { attributes[name] = String(value); },
    getAttribute(name) { return attributes[name] ?? null; },
    removeAttribute(name) { delete attributes[name]; },
    addEventListener(type, fn) { (listeners[type] ??= []).push(fn); },
    click() { if (!this.disabled) for (const fn of listeners.click ?? []) fn({}); },
    getContext: () => new Proxy({}, { get: () => () => ({ addColorStop() {} }), set: () => true }),
  };
}

// One popup opened over `tabUrl` with the background's stored `player` (null: the app is gone).
async function open({ player, missing = false, replies = {}, approval = { on: false } }) {
  const elements = {};
  for (const [, tag, attrs] of html.matchAll(/<(\w+)([^>]*\bid="[^"]+"[^>]*)>/g)) {
    const id = /\bid="([^"]+)"/.exec(attrs)[1];
    elements[id] = element(tag, id, /\shidden(\s|$|=)/.test(attrs));
  }
  const sent = [], pending = [];
  let closed = false;
  const changed = [];
  const permissionChanged = [];
  const requested = [];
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
    runtime: {
      getManifest: () => manifest,
      sendMessage(m) {
        sent.push(JSON.parse(JSON.stringify(m)));
        if (m.op === "page") return Promise.resolve({ kind: null });
        if (m.op === "browser-playing") return Promise.resolve(null);
        return new Promise((resolve) => pending.push(() => resolve(replies[m.op])));
      },
    },
    storage: { session: { get: async () => ({ djdPlayer: player, djdStatus: { missing } }), onChanged: { addListener: (f) => changed.push(f) } } },
    tabs: { query: async () => [{ url: "https://example.com/" }], create() {} },
  };
  const context = {
    chrome: api, console, Promise, Math, Date, String, Number, Blob, AbortController, setTimeout, clearTimeout,
    setInterval() {}, matchMedia: () => ({ matches: true }), devicePixelRatio: 1, URL,
    document: { getElementById: (id) => elements[id], documentElement: { dataset: {}, style: { setProperty() {} } } },
    window: { close: () => { closed = true; } },
  };
  context.globalThis = context;
  vm.runInNewContext(source, context);
  await tick();
  return {
    $: (id) => elements[id], sent, closed: () => closed, requested,
    answer: async () => { pending.shift()(); await tick(); },
    connect: async (next) => { for (const f of changed) f({ djdPlayer: { newValue: next } }); await tick(); },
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
  assert.equal(p.$("panel").classList.contains("extra"), false, "the record keeps its full size");
  assert.equal(p.$("record").getAttribute("aria-label"), "Show dj-digger");
  assert.equal(p.$("record").title, "Show dj-digger");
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
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
