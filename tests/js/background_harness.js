// Runs the real background.js against a fake browser API: the work-window registry, navigation, offscreen frames,
// downloads, playlist writes, consent, hand-off, the panel's messages and imports; and soundcloud.js's tile buttons.
// Usage: node background_harness.js <extension dir>; exits non-zero with the failed assertion.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { Date, setTimeout, clearTimeout, wait, run } = require("./clock.js");

const dir = process.argv[2];
const read = (name) => fs.readFileSync(path.join(dir, name), "utf8");
const tick = () => wait(20);
const until = async (done) => { for (let i = 0; !done() && i < 100; i++) await tick(); assert.ok(done()); };

function event() {
  const fns = [];
  return { addListener: (f) => fns.push(f), removeListener() {}, fire: (...a) => fns.forEach((f) => f(...a)) };
}

// A runtime port as the background sees it: what it posted is kept, what the peer sends is fired.
function fakePort(name, sender) {
  const p = { name, sender, posted: [], disconnected: false, onMessage: event(), onDisconnect: event() };
  p.postMessage = (m) => p.posted.push(JSON.parse(JSON.stringify(m)));
  p.disconnect = () => (p.disconnected = true);
  return p;
}

function fakeBrowser({ offscreen = true, failOffscreen = false } = {}) {
  const session = {};
  const tabs = new Map();
  const wins = new Set();
  let nextTab = 1;
  let nextWin = 1;
  const calls = [];
  const sent = [];
  const e = {};
  for (const name of ["tabs.onCreated", "tabs.onUpdated", "tabs.onRemoved", "windows.onRemoved", "alarms.onAlarm",
    "webNavigation.onBeforeNavigate", "webNavigation.onCommitted", "webNavigation.onDOMContentLoaded",
    "webNavigation.onErrorOccurred", "webNavigation.onCreatedNavigationTarget", "webRequest.onResponseStarted", "webRequest.onBeforeRedirect",
    "webRequest.onCompleted", "downloads.onCreated", "downloads.onChanged", "runtime.onInstalled", "runtime.onConnect", "runtime.onMessage",
    "runtime.onStartup", "contextMenus.onClicked", "permissions.onAdded", "permissions.onRemoved"]) {
    e[name] = event();
  }
  const port = { onMessage: event(), onDisconnect: event(), postMessage: (m) => sent.push(JSON.parse(JSON.stringify(m))) };
  const newTab = (windowId, extra = {}) => {
    const tab = { id: nextTab++, windowId, url: "about:blank", ...extra };
    tabs.set(tab.id, tab);
    return tab;
  };
  const dropTab = (id, closing) => {
    const tab = tabs.get(id);
    tabs.delete(id);
    e["tabs.onRemoved"].fire(id, { windowId: tab.windowId, isWindowClosing: closing });
  };
  const off = { docs: 0, closed: 0, port: null, scripts: [], unregistered: 0 };
  const user = { window: null, created: [] }; // the person's last focused window; windows made
  const ui = { badge: "", badgeColor: null, menus: {}, sites: true, consent: false };
  const api = {
    scripting: {
      registerContentScripts: async (list) => {
        for (const sc of list) {
          if (off.scripts.some((x) => x.id === sc.id)) throw new Error("duplicate script id");
          off.scripts.push(JSON.parse(JSON.stringify(sc)));
        }
      },
      unregisterContentScripts: async ({ ids }) => {
        off.unregistered++;
        if (!off.scripts.some((x) => ids.includes(x.id))) throw new Error("nonexistent script");
        off.scripts = off.scripts.filter((x) => !ids.includes(x.id));
      },
    },
    ...(offscreen && {
      offscreen: {
        createDocument: async (opts) => {
          if (failOffscreen) throw new Error("no offscreen");
          if (off.docs > off.closed) throw new Error("Only a single offscreen document may be created.");
          off.docs++;
          off.opts = opts;
          setTimeout(() => {
            off.port = fakePort("offscreen", { url: "offscreen.html" }); // no tab, so Chrome sets no frameId
            e["runtime.onConnect"].fire(off.port);
          }, 5);
        },
        closeDocument: async () => {
          if (off.docs <= off.closed) throw new Error("no offscreen document");
          off.closed++;
        },
      },
    }),
    runtime: {
      onConnect: e["runtime.onConnect"],
      onMessage: e["runtime.onMessage"],
      id: "djd",
      getManifest: () => JSON.parse(read("manifest.json")),
      getURL: (n) => n,
      connectNative: () => port,
      onInstalled: e["runtime.onInstalled"],
      onStartup: e["runtime.onStartup"],
    },
    // the badge and the context menu as the browser keeps them
    action: {
      setBadgeText: async ({ text }) => void (ui.badge = text),
      setBadgeBackgroundColor: async ({ color }) => void (ui.badgeColor = color),
    },
    contextMenus: {
      create: (props, done) => {
        if (ui.menus[props.id]) api.runtime.lastError = { message: "duplicate id" };
        else ui.menus[props.id] = JSON.parse(JSON.stringify(props));
        done?.();
        delete api.runtime.lastError;
      },
      update: async (id, props) => {
        if (!ui.menus[id]) throw new Error("no such menu");
        Object.assign(ui.menus[id], props);
      },
      onClicked: e["contextMenus.onClicked"],
    },
    permissions: {
      // the required host permissions, or the optional secure.soundcloud.com one (SoundCloud approval)
      contains: async ({ origins }) => (origins.join() === "https://secure.soundcloud.com/*" ? ui.consent : ui.sites),
      onAdded: e["permissions.onAdded"], onRemoved: e["permissions.onRemoved"],
    },
    alarms: { create() {}, onAlarm: e["alarms.onAlarm"] },
    storage: {
      session: {
        get: async (k) => (k in session ? { [k]: JSON.parse(JSON.stringify(session[k])) } : {}),
        set: async (o) => Object.assign(session, JSON.parse(JSON.stringify(o))),
      },
    },
    windows: {
      create: async () => {
        const id = nextWin++;
        wins.add(id);
        user.created.push(id);
        return { id, tabs: [newTab(id)] };
      },
      getLastFocused: async () => (wins.has(user.window)
        ? { id: user.window, type: user.type ?? "normal", incognito: user.incognito ?? false }
        : Promise.reject(new Error("no window"))),
      update: async (id, props) => {
        calls.push(["windows.update", id, JSON.parse(JSON.stringify(props))]);
        return wins.has(id) ? { id } : Promise.reject(new Error("no window"));
      },
      remove: async (id) => {
        calls.push(["windows.remove", id]);
        if (!wins.has(id)) throw new Error("no window");
        for (const t of [...tabs.values()].filter((t) => t.windowId === id)) dropTab(t.id, true);
        wins.delete(id);
        e["windows.onRemoved"].fire(id);
      },
      onRemoved: e["windows.onRemoved"],
    },
    tabs: {
      get: async (id) => tabs.get(id) ?? Promise.reject(new Error("no tab")),
      query: async () => assert.fail("only the panel's tests look for tabs"),
      create: async ({ windowId, url, active }) => {
        windowId ??= user.window;
        if (!wins.has(windowId)) throw new Error("no window");
        return newTab(windowId, { url, active, status: "complete" });
      },
      update: async (id, { url, muted, active }) =>
        Object.assign(tabs.get(id), url ? { url } : {}, muted ? { muted } : {}, active ? { active } : {}),
      remove: async (id) => {
        calls.push(["tabs.remove", id]);
        if (!tabs.has(id)) throw new Error("no tab");
        dropTab(id, false);
        // a browser closes the window with its last tab
        const w = [...wins].filter((w) => ![...tabs.values()].some((t) => t.windowId === w));
        for (const id of w) {
          wins.delete(id);
          e["windows.onRemoved"].fire(id);
        }
      },
      onCreated: e["tabs.onCreated"], onUpdated: e["tabs.onUpdated"], onRemoved: e["tabs.onRemoved"],
    },
    webNavigation: Object.fromEntries(["onBeforeNavigate", "onCommitted", "onDOMContentLoaded", "onErrorOccurred", "onCreatedNavigationTarget"]
      .map((n) => [n, e["webNavigation." + n]])),
    webRequest: Object.fromEntries(["onResponseStarted", "onBeforeRedirect", "onCompleted"]
      .map((n) => [n, e["webRequest." + n]])),
    downloads: { onCreated: e["downloads.onCreated"], onChanged: e["downloads.onChanged"], search: async () => [] },
    cookies: {},
  };
  return { api, e, port, sent, calls, tabs, wins, newTab, session, off, user, ui };
}

async function start(fake = fakeBrowser()) {
  const sandbox = {
    browser: fake.api, console, URL, Promise, Date, setTimeout, clearTimeout, AbortController, JSON,
    crypto: { randomUUID: ((n) => () => (n++ ? `nonce-${n}` : "instance"))(0) }, navigator: { userAgent: "Chrome/121.0" },
    fetch: async (url) => ({ json: async () => JSON.parse(read(url)) }),
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(read("dom.js"), sandbox);
  vm.runInContext(read("playlist-write.js"), sandbox);
  vm.runInContext(read("background.js"), sandbox);
  await tick();
  let id = 0;
  const call = async (cmd, args = {}, waitMs = 2000) => {
    const mine = ++id;
    fake.port.onMessage.fire({ id: mine, cmd, args });
    for (let i = 0; i < waitMs / 20; i++) {
      const reply = fake.sent.find((m) => m.id === mine);
      if (reply) return reply;
      await tick();
    }
    throw new Error(`no reply to ${cmd}`);
  };
  const events = (name) => fake.sent.filter((m) => m.event === name);
  return { ...fake, call, events };
}

async function testPlaylistWrite() {
  const x = await start();
  x.user.window = 80;
  x.wins.add(80);
  x.newTab(80); // Keep the user's window and original tab.
  const account = "https://soundcloud.com/owner";
  const track = "https://soundcloud.com/artist/track";
  const destination = account + "/sets/playlist";
  const request = { track, account, destination };
  const fresh = { ...request, destination: "", title: "Night set", sharing: "private" };
  const clicked = [];
  const phases = [];
  const calls = { selected: false, link: destination, page: track, owner: account, showForm: false };
  const element = (name, change, extra = {}) => ({
    getClientRects: () => [true], click: () => { clicked.push(name); change?.(); }, ...extra,
  });
  const title = element("title", null, { value: "", dispatchEvent: ({ type }) => clicked.push(type) });
  const privateRadio = element("private", () => { privateRadio.checked = true; publicRadio.checked = false; }, { checked: false });
  const publicRadio = element("public", () => { publicRadio.checked = true; privateRadio.checked = false; }, { checked: true });
  const save = element("save", () => { calls.saved = true; });
  const form = { querySelector: (s) => ({
    ".createPlaylist__title input": title,
    '.createPlaylist__sharing input[type="radio"][value="private"]': privateRadio,
    '.createPlaylist__sharing input[type="radio"][value="public"]': publicRadio,
    "button.createPlaylist__saveButton": save,
  })[s] };
  const add = element("add", () => { calls.selected = true; }, {
    classList: { contains: (c) => c === "sc-button-selected" && calls.selected },
    getAttribute: () => calls.pressed ?? null,
  });
  const row = { querySelector: (s) => ({
    "a.addToPlaylistItem__titleLink": { href: calls.link }, "button.addToPlaylistButton": add,
  })[s] };
  const modal = {
    querySelector: (s) => ({
      ".createPlaylist": calls.showForm ? form : null,
      ".createPlaylist__title input": calls.showForm ? title : null,
      "a.createPlaylist__goToPlaylist": calls.saved ? element("result", null, { href: calls.link }) : null,
    })[s],
    querySelectorAll: (s) => ({
      ".addToPlaylistItem": calls.duplicate ? [row, row] : [row],
      ".tabs__tabs .tabs__tab": [element("add-tab"), element("create-tab", () => { calls.showForm = true; })],
    })[s],
  };
  const document = { querySelector: (s) => ({
    "a.header__userNavUsernameButton": { href: calls.owner },
    ".listenEngagement__actions button.sc-button-addtoset": element("open"), ".addToPlaylistTabs": modal,
  })[s] };
  const step = (func, request, phase) => vm.runInNewContext(`(${func.toString()})(request, phase)`, {
    request, phase, document, location: new URL(calls.page),
    Event: class { constructor(type) { this.type = type; } },
  });
  const injected = async ({ target, func, args: [request, phase] }) => {
    assert.equal(x.tabs.get(target.tabId).active, false);
    assert.equal(x.tabs.get(target.tabId).muted, true);
    phases.push(phase);
    return [{ result: step(func, request, phase) }];
  };
  x.api.scripting.executeScript = injected;
  const write = (args) => x.call("playlist.writeTrack", args);

  calls.selected = true;
  assert.deepEqual((await write(request)).result, { destination });
  assert.deepEqual(clicked.splice(0), ["open"]); // selected is Remove, even for a retry
  calls.selected = false;
  assert.deepEqual((await write(request)).result, { destination });
  assert.deepEqual(clicked.splice(0), ["open", "add"]);

  calls.owner = "https://soundcloud.com/other";
  assert.equal((await write(request)).error.code, "refused");
  calls.owner = account;
  calls.page = "https://soundcloud.com/artist/other";
  assert.equal((await write(request)).error.code, "refused");
  calls.page = track;
  for (const args of [{ ...request, track: track + "/s-PRIVATE" },
    { ...request, track: track + "?in=owner/sets/playlist" }, { ...request, destination: destination + "/s-PRIVATE" },
    { ...request, destination: "https://soundcloud.com/other/sets/list" }, { ...fresh, destination: null }]) {
    const reply = await write(args);
    assert.equal(reply.error.code, "refused");
    assert.ok(!JSON.stringify(reply).includes("s-PRIVATE"));
  }
  assert.deepEqual(clicked.splice(0), []);

  const isolated = vm.createContext({});
  vm.runInContext(read("playlist-write.js"), isolated);
  calls.selected = false;
  calls.duplicate = true;
  assert.equal(step(isolated.soundcloudPlaylistStep, request, "add"), null);
  calls.duplicate = false;
  calls.link = account + "/sets/other";
  assert.equal(step(isolated.soundcloudPlaylistStep, request, "add"), null);
  calls.link = destination;
  calls.pressed = "true"; // unselected but pressed contradicts itself
  assert.equal(step(isolated.soundcloudPlaylistStep, request, "add"), null);
  calls.selected = true;
  calls.pressed = "false"; // selected but unpressed, too
  assert.equal(step(isolated.soundcloudPlaylistStep, request, "add"), null);
  calls.selected = false;
  calls.pressed = null;
  assert.deepEqual(clicked.splice(0), []);

  assert.deepEqual((await write(fresh)).result, { destination });
  assert.equal(title.value, fresh.title);
  assert.deepEqual(clicked.splice(0), ["open", "create-tab", "input", "change", "private", "save"]);
  title.value = "changed";
  assert.equal(step(isolated.soundcloudPlaylistStep, fresh, "save"), null);
  privateRadio.checked = false;
  title.value = fresh.title;
  assert.equal(step(isolated.soundcloudPlaylistStep, fresh, "save"), null);
  assert.deepEqual(clicked.splice(0), []);

  calls.showForm = calls.saved = publicRadio.checked = false;
  privateRadio.checked = true;
  assert.deepEqual((await write({ ...fresh, sharing: "public" })).result, { destination });
  assert.deepEqual(clicked.splice(0), ["open", "create-tab", "input", "change", "public", "save"]);

  x.api.scripting.executeScript = async () => [{ result: { destination: account + "/sets/wrong" } }];
  assert.equal((await write(request)).error.code, "unconfirmed");
  x.api.scripting.executeScript = async () => { throw new Error("Failed on " + destination + "/s-PRIVATE"); };
  const privateReply = await write(request);
  assert.equal(privateReply.error.code, "unconfirmed");
  assert.ok(!JSON.stringify(privateReply).includes("s-PRIVATE"));

  phases.length = 0;
  calls.selected = false;
  x.api.scripting.executeScript = async (call) => {
    const result = await injected(call);
    if (call.args[1] === "add") x.port.onMessage.fire({ event: "app-offline" });
    return result;
  };
  assert.equal((await write(request)).error.code, "unconfirmed");
  assert.deepEqual(phases.splice(0), ["open", "add"]);
  assert.deepEqual(clicked.splice(0), ["open", "add"]); // no retry after the click
  assert.equal(x.tabs.size, 1);

  const getTab = x.api.tabs.get;
  let releaseTab;
  x.api.tabs.get = async (id) => {
    await new Promise(resolve => { releaseTab = resolve; });
    return getTab(id);
  };
  x.port.onMessage.fire({ id: 200, cmd: "playlist.writeTrack", args: request });
  await until(() => releaseTab);
  const reconnected = fakePort("native");
  x.api.runtime.connectNative = () => reconnected;
  x.port.onDisconnect.fire();
  await until(() => reconnected.posted.some(message => message.event === "hello"));
  releaseTab();
  await until(() => x.tabs.size === 1);
  assert.deepEqual(phases, []); // native loss while awaiting tabs.get prevents injection
  assert.ok(!x.sent.some(reply => reply.id === 200));
  assert.ok(!reconnected.posted.some(reply => reply.id === 200));
}

// The production worker drives the removal phases; real DOM behaviour is in test_webext_soundcloud_chromium.py.
async function testPlaylistRemove() {
  const x = await start();
  x.user.window = 80;
  x.wins.add(80);
  x.newTab(80);
  assert.equal(x.events("hello")[0].playlistRemove, true);
  const account = "https://soundcloud.com/owner";
  const track = "https://soundcloud.com/artist/track";
  const destination = account + "/sets/playlist";
  const request = { track, account, destination };
  const log = [];
  let script = {};
  x.api.scripting.executeScript = async ({ target, func, files, args }) => {
    assert.equal(x.tabs.get(target.tabId).active, false);
    assert.equal(x.tabs.get(target.tabId).muted, true);
    if (files) {
      assert.equal(JSON.stringify(files), '["playlist-write.js"]');
      log.push("inject");
      return [{}];
    }
    const [r, phase] = args;
    assert.equal(JSON.stringify(r), JSON.stringify(request));
    log.push(phase);
    // The thunk must only call the injected step function.
    const answer = (script[phase] ?? []).shift() ?? null;
    return [{ result: vm.runInNewContext(`(${func.toString()})(r, p)`, {
      r, p: phase, soundcloudPlaylistRemoveStep: () => answer,
    }) }];
  };
  const remove = (args, waitMs) => x.call("playlist.removeTrack", args, waitMs);
  const reset = (s) => { log.length = 0; script = s; };

  reset({ more: [{ next: "menu" }], menu: [null, { next: "row" }], row: [{ next: "confirm" }],
    confirm: [null, { destination }] });
  assert.deepEqual((await remove(request)).result, { destination });
  assert.deepEqual(log, ["inject", "more", "menu", "menu", "row", "confirm", "confirm"]);
  assert.equal(x.tabs.size, 1);

  for (const args of [{ ...request, track: track + "?in=x" }, { ...request, destination: destination + "/s-PRIVATE" },
    { ...request, destination: "https://soundcloud.com/other/sets/list" }, { ...request, extra: 1 },
    { track, account }, null]) {
    reset({});
    const reply = await remove(args);
    assert.equal(reply.error.code, "refused");
    assert.ok(!JSON.stringify(reply).includes("s-PRIVATE"));
    assert.deepEqual(log, []);
  }

  // A refusal before the row click is a refusal; after it, nothing is clicked again and the answer is uncertain.
  reset({ more: [{ error: "The browser is signed in to a different SoundCloud account" }] });
  assert.equal((await remove(request)).error.code, "refused");
  assert.deepEqual(log, ["inject", "more"]);
  reset({ more: [{ next: "menu" }], menu: [{ next: "row" }], row: [{ next: "confirm" }],
    confirm: [{ error: "SoundCloud account changed" }] });
  assert.equal((await remove(request)).error.code, "unconfirmed");
  assert.deepEqual(log, ["inject", "more", "menu", "row", "confirm"]);

  // An unconfirmed toggle times out in the read-only phase; the row is never clicked twice.
  reset({ more: [{ next: "menu" }], menu: [{ next: "row" }], row: [{ next: "confirm" }] });
  assert.equal((await remove(request, 21000)).error.code, "unconfirmed");
  assert.equal(log.filter(phase => phase === "row").length, 1);
  assert.ok(log.slice(log.indexOf("row") + 1).every(phase => phase === "confirm"));
  assert.equal(x.tabs.size, 1);

  // Losing the app after the click is uncertain, not retried.
  reset({ more: [{ next: "menu" }], menu: [{ next: "row" }], row: [{ next: "confirm" }] });
  const run = x.api.scripting.executeScript;
  x.api.scripting.executeScript = async (call) => {
    const result = await run(call);
    if (call.args?.[1] === "row") x.port.onMessage.fire({ event: "app-offline" });
    return result;
  };
  assert.equal((await remove(request)).error.code, "unconfirmed");
  assert.deepEqual(log, ["inject", "more", "menu", "row"]);
  x.api.scripting.executeScript = run;

  // Shares the playlist-operation lock with writeTrack.
  let release;
  const getTab = x.api.tabs.get;
  x.api.tabs.get = async (id) => {
    await new Promise(resolve => { release = resolve; });
    return getTab(id);
  };
  reset({});
  x.port.onMessage.fire({ id: 900, cmd: "playlist.removeTrack", args: request });
  await until(() => release);
  assert.equal((await x.call("playlist.writeTrack", request)).error.code, "busy");
  assert.equal((await remove(request)).error.code, "busy");
  x.api.tabs.get = getTab;
  x.port.onMessage.fire({ event: "app-offline" });
  release();
  await until(() => x.tabs.size === 1);
}

async function testHandoff() {
  const x = await start();
  const { accepted, refused } = JSON.parse(fs.readFileSync(path.join(__dirname, "../fixtures/handoff_urls.json"), "utf8"));
  const first = accepted[0];
  const second = accepted[2];
  const third = accepted[4];
  const create = x.api.tabs.create;
  const creates = [];
  const groups = [];
  let failAt;
  x.api.tabs.create = async (args) => {
    creates.push(JSON.parse(JSON.stringify(args)));
    if (args.url === failAt) throw new Error("create failed");
    return create(args);
  };
  const handoff = (urls) => x.call("tabs.handoff", { urls });
  assert.equal((await handoff([first])).error.code, "no_window");
  const bg = (await x.call("window.open", { background: true })).result.windowId;
  x.user.window = x.user.created.at(-1);
  assert.equal((await handoff([first])).error.code, "no_window"); // session-owned temporary host
  const createWindow = x.api.windows.create;
  let finishOpen;
  x.api.windows.create = async (args) => {
    const window = await createWindow(args);
    x.user.window = window.id;
    await new Promise((resolve) => { finishOpen = resolve; });
    return window;
  };
  const opening = x.call("window.open", { visible: true });
  await tick();
  assert.equal((await handoff([first])).error.code, "no_window");
  finishOpen();
  const work = (await opening).result.windowId;
  assert.equal((await handoff([first])).error.code, "no_window");
  const removeTab = x.api.tabs.remove;
  let finishClose;
  x.api.tabs.remove = async (id) => {
    await new Promise((resolve) => { finishClose = resolve; });
    return removeTab(id);
  };
  const closing = x.call("window.close", { windowId: work });
  await tick();
  assert.equal((await handoff([first])).error.code, "no_window");
  finishClose();
  await closing;
  x.api.tabs.remove = removeTab;
  x.user.window = 80;
  x.wins.add(80);
  x.newTab(80);
  x.user.incognito = true;
  assert.equal((await handoff([first])).error.code, "no_window");
  x.user.incognito = false;
  x.user.type = "popup";
  assert.equal((await handoff([first])).error.code, "no_window");
  x.user.type = "normal";
  assert.deepEqual(creates, []);

  for (const url of [...refused, first + "x".repeat(512), 123]) {
    const reply = await handoff([first, url]);
    assert.equal(reply.error.code, "refused", JSON.stringify(url));
    assert.equal(reply.error.message, "invalid or duplicate public page");
  }
  for (const invalid of [[], first, [...accepted, "https://hypeddit.com/track/ninth"]]) {
    assert.equal((await handoff(invalid)).error.code, "bad_args");
  }
  for (const duplicate of [[first, accepted[1]], [second, second],
    [third, "https://www.beatport.com/en-us/track/other-slug/00012/"]]) {
    assert.equal((await handoff(duplicate)).error.code, "refused");
  }
  assert.deepEqual(creates, []);
  for (const url of accepted) assert.deepEqual((await handoff([url])).result, { opened: 1, grouped: false }, url);

  x.api.tabs.group = async (args) => groups.push(JSON.parse(JSON.stringify(args)));
  assert.deepEqual((await handoff([first])).result, { opened: 1, grouped: true });
  const singleton = [...x.tabs.values()].at(-1);
  assert.deepEqual(creates.at(-1), { windowId: 80, url: first, active: false });
  assert.deepEqual(groups.pop(), { tabIds: [singleton.id], createProperties: { windowId: 80 } });
  assert.deepEqual((await handoff([first, second])).result, { opened: 2, grouped: true });
  const lastTwo = [...x.tabs.values()].slice(-2).map((tab) => tab.id);
  assert.deepEqual(groups.pop(), { tabIds: lastTwo, createProperties: { windowId: 80 } });

  failAt = second;
  assert.deepEqual((await handoff([first, second, third])).result, { opened: 1, grouped: true });
  assert.deepEqual(creates.slice(-2).map((args) => args.url), [first, second]);
  assert.deepEqual((await handoff([second, third])).result, { opened: 0, grouped: false });
  failAt = undefined;
  x.api.tabs.group = async () => { throw new Error("grouping unavailable"); };
  assert.deepEqual((await handoff([first, second])).result, { opened: 2, grouped: false });
  const userTabs = [...x.tabs.values()].filter((tab) => tab.windowId === 80).map((tab) => tab.id);
  assert.equal((await x.call("tab.info", { tabId: singleton.id })).error.code, "not_owned");
  await x.call("window.close", { windowId: bg });
  x.port.onMessage.fire({ event: "app-offline" });
  await tick();
  assert.ok(userTabs.every((id) => x.tabs.has(id)));
}

// SoundCloud's consent page as dom.js's approveConsent sees it: `forms` forms.approve-authorize-form, each
// with its controls (id and type as the DOM reports them; a <button> without a type is "submit").
function consentPage({ forms = 1, controls = [["submit_approval", "submit"], ["", "button"]], ready = "complete" } = {}) {
  const clicked = [];
  const all = [];
  const form = () => {
    const elements = controls.map(([id, type, tag = "button"]) => {
      const el = { localName: tag, id, type, disabled: false, click: () => clicked.push(id || type) };
      all.push(el);
      return el;
    });
    return { elements, querySelectorAll: (s) => (s === "input" ? elements.filter((el) => el.localName === "input") : []) };
  };
  const list = Array.from({ length: forms }, form);
  const document = {
    readyState: ready,
    querySelectorAll: (s) => ({
      "form.approve-authorize-form": list,
      "#submit_approval": all.filter((el) => el.id === "submit_approval"),
    })[s] ?? [],
  };
  return { document, clicked };
}

async function testSoundCloudConsent() {
  const authorize = (client, callback, extra = "", path = "/authorize") =>
    `https://secure.soundcloud.com${path}?client_id=${client}&redirect_uri=${encodeURIComponent(callback)}` +
    `&response_type=code&code_challenge=CHALLENGE&code_challenge_method=S256&state=STATE${extra}`;
  const GR_CLIENT = "IWf1zoGb9JbTkq6lr7843fQzFFVgsQG8";
  const DL_CLIENT = "JDo1wTXw41y4VCQcDRpA1cffQv55K9ea";
  const GR = authorize(GR_CLIENT, "https://gaterush.me/callback/soundcloud");
  const DL = authorize(DL_CLIENT, "https://api.droploud.com/api/soundcloud/callback");
  const GR_START = "https://gaterush.me/auth/soundcloud?slug=9w9HQB";
  const DL_START = "https://api.droploud.com/api/soundcloud/connect?track_id=t&session_id=s";

  // the page function alone, as the browser runs it in the consent page (dom.js, isolated world)
  const isolated = vm.createContext({});
  vm.runInContext(read("dom.js"), isolated);
  const press = async (page, href = GR, at = GR, deadline = Date.now() + 150) => {
    const context = { document: page.document, location: { href: at }, Date, setTimeout, Promise, globalThis: {} };
    const reply = await vm.runInNewContext(`(${isolated.djDom.approveConsent.toString()})(href, deadline)`,
      { ...context, href, deadline });
    return JSON.parse(JSON.stringify(reply)); // out of the page's realm
  };
  let page = consentPage();
  assert.deepEqual(await press(page), { ok: true });
  assert.deepEqual(page.clicked, ["submit_approval"]);
  for (const [name, options] of [
    ["sign-in page (no consent form)", { forms: 0 }],
    ["two consent forms", { forms: 2 }],
    ["no submit button: Cancel only", { controls: [["", "button"]] }],
    ["Cancel made a submit too", { controls: [["submit_approval", "submit"], ["", "submit"]] }],
    ["the id on Cancel", { controls: [["", "submit"], ["submit_approval", "button"]] }],
    ["an image submit as well", { controls: [["submit_approval", "submit"], ["", "image", "input"]] }],
    ["an input#submit_approval", { controls: [["submit_approval", "submit", "input"]] }],
    ["still loading", { ready: "loading" }],
  ]) {
    page = consentPage(options);
    const reply = await press(page);
    assert.equal(reply.code, "refused", name);
    assert.deepEqual(page.clicked, [], name);
  }
  page = consentPage();
  assert.equal((await press(page, GR, GR + "&x=1")).code, "refused", "the document is not the checked URL");
  assert.deepEqual(page.clicked, []);
  // past its deadline (a late injection) it never presses
  page = consentPage();
  assert.equal((await press(page, GR, GR, Date.now() - 1)).code, "refused");
  assert.deepEqual(page.clicked, []);

  // the command: which tab, which page, which gate
  const x = await start();
  x.ui.consent = true;
  const injected = [];
  let dom = consentPage();
  x.api.scripting.executeScript = async ({ target, func, args, ...rest }) => {
    injected.push({ target, name: func.name, args, rest });
    if (dom.lost) throw new Error("Frame with ID 0 was removed."); // the press navigated before the reply
    const [href, deadline] = args;
    assert.ok(deadline > Date.now() && deadline <= Date.now() + 5000, "an absolute deadline, at most 5 s on");
    const context = { document: dom.document, location: { href }, Date, setTimeout, Promise, globalThis: {} };
    return [{ result: await vm.runInNewContext(`(${func.toString()})(href, deadline)`, { ...context, href, deadline }) }];
  };
  const w = (await x.call("window.open", {})).result.windowId;
  const navigate = (tabId, url) => x.e["webNavigation.onBeforeNavigate"].fire({ tabId, frameId: 0, url });
  const commit = (tabId, url) => {
    x.tabs.get(tabId).url = url;
    x.e["webNavigation.onCommitted"].fire({ tabId, frameId: 0, url });
  };
  const gateTab = async (url) => {
    const tabId = (await x.call("tab.new", { windowId: w })).result.tabId;
    navigate(tabId, url);
    commit(tabId, url);
    await tick();
    return tabId;
  };
  // a popup `source` opens with `start`, which the server redirects to `landing`; Firefox may first report
  // the new window's about:blank
  const popup = async (source, start, landing) => {
    const tab = x.newTab(w, { openerTabId: source, url: "" });
    x.e["tabs.onCreated"].fire(tab);
    x.e["webNavigation.onCreatedNavigationTarget"].fire({ sourceTabId: source, sourceFrameId: 0, tabId: tab.id, url: start });
    navigate(tab.id, "about:blank");
    navigate(tab.id, start);
    await tick(); // created at its start URL, as the browser reports it
    commit(tab.id, landing);
    await tick();
    return tab.id;
  };
  const approve = (tabId, gateHost = "gaterush.me") => x.call("tab.approveSoundCloud", { tabId, gateHost });
  const refused = async (what, tabId, gateHost, code = "refused", message) => {
    const before = injected.length;
    const reply = await approve(tabId, gateHost);
    assert.equal(reply.error?.code, code, what);
    if (message) assert.equal(reply.error.message, message, what);
    assert.equal(injected.length, before, `${what}: nothing was run in the page`);
    assert.ok(!/CHALLENGE|STATE|code_challenge/.test(JSON.stringify(reply)), `${what}: no secret in the reply`);
  };

  // GateRush: its popup through /auth/soundcloud to its own consent page is pressed, in frame 0, once
  const gr = await gateTab("https://gaterush.me/9w9HQB");
  const grPopup = await popup(gr, GR_START, GR);
  assert.equal((await approve(grPopup)).ok, true);
  assert.deepEqual(dom.clicked, ["submit_approval"]);
  assert.deepEqual(JSON.parse(JSON.stringify(injected.map((i) => [i.target, i.name, i.args[0], i.rest]))),
    [[{ tabId: grPopup }, "djApproveConsent", GR, {}]]); // the top frame only, the URL it checked
  await refused("a second approval in the same tab", grPopup);
  // Droploud with its popup blocked: the gate tab itself through api.droploud.com to its own consent page
  dom = consentPage();
  const dl = await gateTab("https://www.droploud.com/track/678f3aa8-8167-4b63-90a3-111f3a27fd8d");
  navigate(dl, DL_START);
  commit(dl, DL);
  await tick();
  assert.equal((await approve(dl, "droploud.com")).ok, true);
  assert.deepEqual(dom.clicked, ["submit_approval"]);
  // a page with no single Allow button is refused by the page function, nothing clicked
  dom = consentPage({ forms: 0 });
  const signIn = await popup(await gateTab("https://gaterush.me/9w9HQB"), GR_START, GR);
  const waited = Date.now();
  const noForm = await x.call("tab.approveSoundCloud", { tabId: signIn, gateHost: "gaterush.me" }, 7000);
  assert.equal(noForm.error.code, "refused");
  assert.ok(Date.now() - waited < 5500, "the page function gives up at its deadline");
  assert.deepEqual(dom.clicked, []);

  dom = consentPage();
  const fresh = async (landing, start = GR_START, from = "https://gaterush.me/9w9HQB") => popup(await gateTab(from), start, landing);
  await refused("another path", await fresh(authorize(GR_CLIENT, "https://gaterush.me/callback/soundcloud", "", "/signin")),
    "gaterush.me", "refused", "the tab is not on SoundCloud's consent page");
  await refused("a redirect_uri on gaterush.me.evil.com",
    await fresh(authorize(GR_CLIENT, "https://gaterush.me.evil.com/callback/soundcloud")));
  await refused("the other gate's client and callback", await fresh(DL), "gaterush.me", "refused",
    "the consent is not for this gate's app");
  await refused("Droploud's page for a GateRush gate", await fresh(GR, DL_START), "droploud.com");
  await refused("an unknown client_id", await fresh(authorize("x".repeat(32), "https://gaterush.me/callback/soundcloud")));
  await refused("a second client_id", await fresh(GR + `&client_id=${DL_CLIENT}`));
  await refused("a second redirect_uri", await fresh(GR + "&redirect_uri=https%3A%2F%2Fevil.example%2F"));
  await refused("no PKCE", await fresh(GR.replace("S256", "plain")));
  await refused("another host", await fresh(GR.replace("secure.soundcloud.com", "soundcloud.com")));
  await refused("credentials in the URL", await fresh(GR.replace("https://", "https://a:b@")));
  await refused("a start that is not the gate's OAuth start", await fresh(GR, "https://gaterush.me/other?slug=9w9HQB"),
    "gaterush.me", "refused", "the consent page was not reached through the gate's OAuth start");
  await refused("a popup of a tab that is not on the gate", await fresh(GR, GR_START, "https://hypeddit.com/track/x"),
    "gaterush.me", "refused", "the consent page was not reached from the gate's page");
  await refused("a gate that is not one of the two", await fresh(GR), "hypeddit.com", "bad_args");
  // the gate tab left the gate meanwhile
  const moved = await gateTab("https://gaterush.me/9w9HQB");
  const orphan = await popup(moved, GR_START, GR);
  navigate(moved, "https://hypeddit.com/track/x");
  commit(moved, "https://hypeddit.com/track/x");
  await tick();
  await refused("a popup whose gate tab left the gate", orphan, "gaterush.me", "refused", "the gate tab has left the gate");
  // a popup of a popup
  const outer = await fresh(GR);
  await refused("a popup of a popup", await popup(outer, GR_START, GR), "gaterush.me", "refused",
    "the consent page was not opened by an own gate tab");
  // an own tab whose navigation the background never saw (a restarted background keeps no trails)
  const unseen = await gateTab("https://gaterush.me/9w9HQB");
  await refused("no trail", await (async () => {
    const tab = x.newTab(w, { openerTabId: unseen, url: GR });
    x.e["tabs.onCreated"].fire(tab); // adopted, but no navigation was seen
    await tick();
    return tab.id;
  })(), "gaterush.me", "refused", "the way the tab came to the consent page is not known");
  // the popup went on to another page and back: its trail starts on SoundCloud now
  const wandered = await fresh(GR);
  navigate(wandered, GR);
  commit(wandered, GR);
  await tick();
  await refused("a consent page reached from SoundCloud itself", wandered, "gaterush.me", "refused",
    "the consent page was not opened by an own gate tab");
  // a popup of a tab that is not ours is not ours either
  const stranger = x.newTab(w, { url: GR });
  x.e["webNavigation.onCreatedNavigationTarget"].fire({ sourceTabId: 999, sourceFrameId: 0, tabId: stranger.id, url: GR_START });
  await tick();
  await refused("a popup of somebody else's tab", stranger.id, "gaterush.me", "not_owned");
  // the same tab, coming from anywhere but the gate
  const elsewhere = await gateTab("https://hypeddit.com/track/x");
  navigate(elsewhere, DL_START);
  commit(elsewhere, DL);
  await tick();
  await refused("a tab that did not come from the gate", elsewhere, "droploud.com");
  // a press whose reply is lost (the page navigated at once) is not a refusal: Allow may have been pressed
  dom = { ...consentPage(), lost: true };
  const lost = await fresh(GR);
  assert.equal((await approve(lost)).error.code, "unconfirmed");
  dom = consentPage();
  // SoundCloud approval turned off: refused before anything else
  x.ui.consent = false;
  await refused("approval off", await fresh(GR), "gaterush.me", "no_permission");
  assert.ok(!x.events("tab.created").concat(x.events("tab.updated")).some((m) => /CHALLENGE|STATE/.test(m.url)));
  // an allowlisted page (soundcloud.com) keeps its query in events, but never the PKCE challenge or the state
  x.e["tabs.onUpdated"].fire(grPopup, { url: GR.replace("secure.soundcloud.com", "soundcloud.com") });
  await tick();
  assert.match(x.events("tab.updated").at(-1).url, /^https:\/\/soundcloud\.com\/authorize\?client_id=/);
  assert.doesNotMatch(x.events("tab.updated").at(-1).url, /CHALLENGE|STATE/);
}

async function testBrowserSessions() {
  // two sessions, two windows; neither opening closes the other
  let x = await start();
  const a = (await x.call("window.open", { visible: false })).result.windowId;
  const b = (await x.call("window.open", { visible: true })).result.windowId;
  assert.notEqual(a, b);
  assert.deepEqual(x.calls, [["windows.update", a, { state: "minimized" }]]); // hidden one minimized again
  x.calls.length = 0;
  const ta = (await x.call("tab.new", { windowId: a })).result.tabId;
  const tb = (await x.call("tab.new", { windowId: b, url: "https://bandcamp.com/" })).result.tabId;
  const tb2 = (await x.call("tab.new", { windowId: b })).result.tabId;
  assert.equal(x.tabs.get(ta).windowId, a);
  assert.equal(x.tabs.get(tb2).windowId, b);
  assert.equal((await x.call("tab.new", { windowId: 999 })).error.code, "no_window");
  assert.equal((await x.call("tab.new", {})).error.code, "no_window");
  assert.equal((await x.call("window.show", { windowId: 999 })).error.code, "no_window");
  assert.equal((await x.call("window.hide", { windowId: a })).ok, true);

  // a popup of A's tab opened in a window of its own still belongs to A
  const stray = x.newTab(77, { openerTabId: ta, url: "https://accounts.spotify.com/x?code=1" });
  x.wins.add(77);
  x.e["tabs.onCreated"].fire(stray);
  await tick();
  assert.deepEqual(x.events("tab.created").map((m) => [m.tabId, m.openerTabId]), [[stray.id, ta]]);
  assert.equal((await x.call("tab.info", { tabId: stray.id })).ok, true);
  // own tabs are muted, and a hidden session's popup window is minimized
  assert.ok([ta, tb, tb2, stray.id].every((id) => x.tabs.get(id).muted));
  assert.deepEqual(x.calls.filter((c) => c[1] === 77), [["windows.update", 77, { state: "minimized" }]]);
  x.wins.add(78);
  const user = x.newTab(78); // the user's own window and tab: never ours
  assert.equal((await x.call("tab.close", { tabId: user.id })).error.code, "not_owned");

  // closing A closes A's tabs (popup included), reports them, and leaves B alone
  assert.equal((await x.call("window.close", { windowId: a })).ok, true);
  assert.deepEqual(x.events("tab.removed").map((m) => m.tabId).sort(), [ta, stray.id].sort());
  assert.deepEqual(x.events("window.removed"), [{ event: "window.removed", windowId: a }]);
  assert.ok(x.tabs.has(tb) && x.tabs.has(tb2) && x.tabs.has(user.id) && x.wins.has(b) && x.wins.has(78));
  assert.ok(!x.tabs.has(stray.id));
  assert.equal(x.calls.filter(([n, id]) => n === "windows.remove" && id === b).length, 0);
  assert.equal(x.events("tab.removed").length, 2); // the browser's own tabs.onRemoved did not double them
  assert.equal((await x.call("window.close", { windowId: a })).ok, true); // already gone: quiet
  assert.equal((await x.call("window.close", { windowId: 78 })).ok, true); // a window that is not ours
  assert.ok(x.wins.has(78) && x.tabs.has(user.id));
  assert.equal((await x.call("tab.new", { windowId: b })).ok, true); // B still works

  // B closed by hand: its tabs and the window are reported
  x.sent.length = 0;
  x.wins.delete(b);
  for (const t of [...x.tabs.values()].filter((t) => t.windowId === b)) {
    x.tabs.delete(t.id);
    x.e["tabs.onRemoved"].fire(t.id, { windowId: b, isWindowClosing: true });
  }
  x.e["windows.onRemoved"].fire(b);
  await tick();
  assert.equal(x.events("tab.removed").length, 3); // tb, tb2 and the tab made last
  assert.deepEqual(x.events("window.removed"), [{ event: "window.removed", windowId: b }]);
  assert.equal((await x.call("tab.new", { windowId: b })).error.code, "no_window");
  const registry = x.session.djdRegistry;
  assert.deepEqual([registry.windows, registry.owned], [[], []]);

  // app-offline ends every session: all work windows go, the user's windows stay
  x = await start();
  const c = (await x.call("window.open", {})).result.windowId;
  const d = (await x.call("window.open", {})).result.windowId;
  x.newTab(500);
  x.wins.add(500);
  x.port.onMessage.fire({ event: "app-offline" });
  await tick();
  assert.ok(!x.wins.has(c) && !x.wins.has(d) && x.wins.has(500));
  assert.equal(x.events("window.removed").length, 2);

  // leftovers of a previous background (a new instance ended their sessions) are closed on start
  const first = await start();
  const e1 = (await first.call("window.open", {})).result.windowId;
  const t1 = (await first.call("tab.new", { windowId: e1 })).result.tabId;
  const mine = first.newTab(first.wins.size + 100);
  first.wins.add(mine.windowId);
  assert.equal(first.session.djdRegistry.windows.length, 1);
  const second = await start(first); // same browser, background restarted
  assert.ok(!second.wins.has(e1) && !second.tabs.has(t1));
  assert.ok(second.wins.has(mine.windowId) && second.tabs.has(mine.id)); // the user's window stays
  assert.deepEqual([second.session.djdRegistry.windows, second.session.djdRegistry.owned], [[], []]);

  // site access taken back or granted in the browser's settings reaches the app at once, not only in hello
  x = await start();
  assert.equal(x.events("hello")[0].permissions, true);
  assert.equal(x.events("hello")[0].playlistWrite, true);
  x.ui.sites = false;
  x.e["permissions.onRemoved"].fire({ origins: ["https://hypeddit.com/*"] });
  await tick();
  x.ui.sites = true;
  x.e["permissions.onAdded"].fire({ origins: ["https://hypeddit.com/*"] });
  await tick();
  assert.deepEqual(x.events("permissions"), [
    { event: "permissions", granted: false, soundcloudConsent: false },
    { event: "permissions", granted: true, soundcloudConsent: false },
  ]);
  // so does the optional SoundCloud approval, which the hello also carries
  assert.equal(x.events("hello")[0].soundcloudConsent, false);
  x.ui.consent = true;
  x.e["permissions.onAdded"].fire({ origins: ["https://secure.soundcloud.com/*"] });
  await tick();
  assert.deepEqual(x.events("permissions").at(-1), { event: "permissions", granted: true, soundcloudConsent: true });
}

async function testNavigation() {
  // an aborted navigation superseded by the site's next one that loads is a success (Beatport)
  const x = await start();
  const nw = (await x.call("window.open", {})).result.windowId;
  const nt = (await x.call("tab.new", { windowId: nw })).result.tabId;
  const going = x.call("tab.goto", { tabId: nt, url: "https://www.beatport.com/track/a/1" });
  await tick();
  x.e["webNavigation.onErrorOccurred"].fire({ tabId: nt, frameId: 0, error: "net::ERR_ABORTED" });
  x.e["webNavigation.onCommitted"].fire({ tabId: nt, frameId: 0 });
  x.e["webNavigation.onDOMContentLoaded"].fire({ tabId: nt, frameId: 0 });
  assert.equal((await going).ok, true);
  // Firefox reports the same abort/redirect family as nsresult codes; the next load still wins (Hypeddit)
  const later = () => wait(150); // past a poll, inside the grace
  for (const error of ["net::ERR_ABORTED", "Error code 2152398850", "Error code 2152398859", "Error code 2147500036"]) {
    const loading = x.call("tab.goto", { tabId: nt, url: "https://hypeddit.com/1rjvpc" });
    await tick();
    x.e["webNavigation.onErrorOccurred"].fire({ tabId: nt, frameId: 0, error });
    await later();
    x.e["webNavigation.onCommitted"].fire({ tabId: nt, frameId: 0 });
    x.e["webNavigation.onDOMContentLoaded"].fire({ tabId: nt, frameId: 0 });
    assert.equal((await loading).ok, true, error);
  }
  // any other error (connection refused) fails at once
  const refused = x.call("tab.goto", { tabId: nt, url: "https://hypeddit.com/1rjvpc" });
  await tick();
  x.e["webNavigation.onErrorOccurred"].fire({ tabId: nt, frameId: 0, error: "Error code 2152398861" });
  assert.equal((await refused).error.code, "navigation_failed");
  // Firefox, first navigation of a new window: aborted with no further event while the page still loads;
  // once the grace is over the tab is asked, and the page that completes later is a success
  const HYP = "https://hypeddit.com/1rjvpc";
  const grace = () => wait(3300);
  const fw = (await x.call("window.open", {})).result.windowId;
  const ft = (await x.call("tab.new", { windowId: fw })).result.tabId;
  x.tabs.get(ft).status = "loading";
  const slow = x.call("tab.goto", { tabId: ft, url: HYP, timeoutMs: 15000 }, 10000);
  await tick();
  x.e["webNavigation.onErrorOccurred"].fire({ tabId: ft, frameId: 0, error: "Error code 2152398850" });
  await grace();
  x.tabs.get(ft).status = "complete"; // loaded, but no commit or DOMContentLoaded reached us
  assert.equal((await slow).ok, true);
  // a real abort: the tab stays a finished about:blank; the navigation is started once more, then it fails
  const blankTab = (await x.call("tab.new", { windowId: fw })).result.tabId;
  x.tabs.get(blankTab).status = "complete";
  const realUpdate = x.api.tabs.update;
  const starts = [];
  x.api.tabs.update = async (id, props) => (props.url && starts.push(id), x.tabs.get(id)); // the load never begins
  const stuck = x.call("tab.goto", { tabId: blankTab, url: HYP, timeoutMs: 15000 }, 10000);
  await tick();
  x.e["webNavigation.onErrorOccurred"].fire({ tabId: blankTab, frameId: 0, error: "Error code 2152398850" });
  assert.equal((await stuck).error.code, "navigation_failed");
  assert.deepEqual(starts, [blankTab, blankTab]);
  x.api.tabs.update = realUpdate;

  // Firefox: a window.open popup in a window of its own has no openerTabId; webNavigation names its
  // source, so it is the session's and closes with it. Chromium reports both: adopted once.
  const pw = (await x.call("window.open", {})).result.windowId;
  const pt = (await x.call("tab.new", { windowId: pw })).result.tabId;
  x.wins.add(90);
  const fx = x.newTab(90, { url: "about:blank" });
  x.e["tabs.onCreated"].fire(fx);
  x.e["webNavigation.onCreatedNavigationTarget"].fire({ sourceTabId: pt, sourceFrameId: 0, tabId: fx.id, url: "https://soundcloud.com/x" });
  x.wins.add(91);
  const cr = x.newTab(91, { openerTabId: pt, pendingUrl: "https://www.instagram.com/x" });
  x.e["tabs.onCreated"].fire(cr);
  x.e["webNavigation.onCreatedNavigationTarget"].fire({ sourceTabId: pt, sourceFrameId: 0, tabId: cr.id, url: "https://www.instagram.com/x" });
  x.wins.add(92);
  const other = x.newTab(92); // a popup of a tab that is not ours
  x.e["webNavigation.onCreatedNavigationTarget"].fire({ sourceTabId: 999, sourceFrameId: 0, tabId: other.id, url: "https://soundcloud.com/y" });
  await tick();
  assert.deepEqual(x.events("tab.created").map((m) => [m.tabId, m.openerTabId, m.url]),
    [[cr.id, pt, "https://www.instagram.com/"], [fx.id, pt, "https://soundcloud.com/x"]]);
  assert.ok(x.tabs.get(fx.id).muted);
  assert.deepEqual(x.calls.filter((c) => c[1] === 90 || c[1] === 91).map((c) => c[0]), ["windows.update", "windows.update"]);
  assert.equal((await x.call("window.close", { windowId: pw })).ok, true);
  assert.ok(!x.wins.has(90) && !x.wins.has(91) && !x.tabs.has(fx.id) && !x.tabs.has(cr.id));
  assert.ok(x.wins.has(92) && x.tabs.has(other.id));
  // only the allowlist's hosts, over plain https
  for (const url of ["https://example.com/", "http://bandcamp.com/", "https://a:b@bandcamp.com/", "https://bandcamp.com:8443/",
    "https://bandcamp.com.evil.net/", "https://evil-bandcamp.com/", "https://sub.hypeddit.com/", "https://www.www.hypeddit.com/",
    "https://secure.soundcloud.com/authorize", "https://soundcloud.com/artist"]) {
    assert.equal((await x.call("tab.goto", { tabId: nt, url })).error?.code, "refused", url);
  }
  // checkout stays closed under a locale prefix and at Bandcamp's real checkout entry
  for (const url of ["https://www.beatport.com/de/checkout/main/1", "https://www.beatport.com/en-us/checkout/a/1",
    "https://bandcamp.com/cart/checkout_start?x=1"]) {
    assert.equal((await x.call("tab.goto", { tabId: nt, url })).error.code, "forbidden", url);
  }
}

async function testDomDispatch() {
  const x = await start();
  const windowId = (await x.call("window.open", {})).result.windowId;
  const tabId = (await x.call("tab.new", { windowId })).result.tabId;
  x.tabs.get(tabId).url = "https://bandcamp.com/track/test";
  for (const op of ["click", "fill", "attr"]) {
    let calls = 0;
    x.api.scripting.executeScript = async () => {
      if (++calls === 1) {
        if (op === "fill") return [];
        throw new Error("frame removed");
      }
      return [{ result: { ok: true, result: "again" } }];
    };
    const reply = await x.call("dom." + op, { tabId, locator: [{ css: "input" }], timeoutMs: 1000 });
    if (op === "attr") assert.deepEqual([calls, reply.result], [2, "again"]);
    else assert.deepEqual([calls, reply.error?.code], [1, "unconfirmed"]);
  }
}

async function testDownloads() {
  // a download from a CDN webRequest never saw is the own tab's whose origin is its referrer
  let x = await start();
  const w = (await x.call("window.open", {})).result.windowId;
  const gate = (await x.call("tab.new", { windowId: w })).result.tabId;
  x.tabs.get(gate).url = "https://hypeddit.com/1rjvpc";
  x.e["downloads.onCreated"].fire({ id: 7, url: "https://cdn.example/f.mp3", referrer: "https://hypeddit.com/", danger: "safe" });
  await tick();
  assert.deepEqual(x.events("download.created").map((m) => [m.downloadId, m.tabId]), [[7, gate]]);
  // a referrer off the allowlist, or no own tab on its origin, is not attributed
  x.e["downloads.onCreated"].fire({ id: 8, url: "https://cdn.example/g.mp3", referrer: "https://cdn.example/", danger: "safe" });
  x.e["downloads.onCreated"].fire({ id: 9, url: "https://cdn.example/h.mp3", referrer: "https://bandcamp.com/", danger: "safe" });
  await tick();
  assert.equal(x.events("download.created").length, 1);
  // a file a frame of the own tab navigated to is that tab's, with no referrer and off host_permissions
  // (Droploud hands an R2 link to a hidden no-referrer iframe); the same URL navigated by a tab that is
  // not ours stays unattributed
  const R2 = "https://pub-0123.r2.dev/tracks/waterfall.wav?X-Amz-Signature=s";
  x.tabs.get(gate).url = "https://droploud.com/track/678f3aa8-8167-4b63-90a3-111f3a27fd8d";
  x.e["webNavigation.onBeforeNavigate"].fire({ tabId: 4242, frameId: 0, url: "https://pub-0123.r2.dev/other.wav" });
  x.e["webNavigation.onBeforeNavigate"].fire({ tabId: gate, frameId: 3, url: R2 });
  await tick();
  x.e["downloads.onCreated"].fire({ id: 10, url: R2, referrer: "", danger: "safe" });
  x.e["downloads.onCreated"].fire({ id: 11, url: "https://pub-0123.r2.dev/other.wav", referrer: "", danger: "safe" });
  await tick();
  assert.deepEqual(x.events("download.created").map((m) => [m.downloadId, m.tabId]), [[7, gate], [10, gate]]);
}

// ---- offscreen sessions (plan F4b): virtual window and tabs backed by frames of the offscreen document
const GATE = "https://hypeddit.com/1rjvpc";
const connectFrame = (x, tabId, url, extra = {}) => {
  const nonce = x.off.port.posted.find((m) => m.op === "load" && m.nonce === x.nonces[tabId]).nonce;
  const p = fakePort(nonce, { url, ...extra });
  x.e["runtime.onConnect"].fire(p);
  return p;
};
const opened = async (x, args = { visible: false, offscreen: true }) => (await x.call("window.open", args)).result;
const newVirtual = async (x, windowId, url) => {
  const tabId = (await x.call("tab.new", { windowId, url })).result.tabId;
  x.nonces ??= {};
  x.nonces[tabId] = x.off.port.posted.filter((m) => m.op === "load").at(-1).nonce;
  return tabId;
};
const answer = async (p, res, seen = p.posted.length) => {
  for (let i = 0; i < 20 && p.posted.length === seen; i++) await tick();
  const m = p.posted.at(-1);
  p.onMessage.fire({ id: m.id, res });
  return m;
};

async function testOffscreenFrameLost() {
  const x = await start();
  // An unanswered write must not run again in the replacement document.
  const mutationTab = await newVirtual(x, (await opened(x)).windowId, GATE);
  const old = connectFrame(x, mutationTab, GATE);
  await tick();
  const lost = x.call("dom.click", { tabId: mutationTab, locator: [{ css: "button" }], timeoutMs: 300 });
  await tick();
  assert.equal(old.posted.length, 1);
  old.onDisconnect.fire();
  await tick();
  const replacement = connectFrame(x, mutationTab, GATE);
  assert.equal((await lost).error.code, "unconfirmed");
  assert.equal(replacement.posted.length, 0);
  await x.call("tab.close", { tabId: mutationTab });
}

async function testOffscreenSession() {
  const x = await start();
  const ow = await opened(x);
  assert.equal(ow.offscreen, true);
  assert.ok(ow.windowId < -1);
  assert.equal(x.off.docs, 1);
  assert.equal(x.off.opts.reasons[0], "IFRAME_SCRIPTING");
  assert.equal(x.wins.size, 0); // no browser window at all
  const [script, main] = x.off.scripts;
  assert.deepEqual(script.matches, ["https://hypeddit.com/*", "https://www.hypeddit.com/*", "https://hypd.it/*", "https://www.hypd.it/*"]);
  // the "frames" groups: the gates
  assert.deepEqual([script.js, script.allFrames, script.persistAcrossSessions], [["dom.js", "frame.js"], true, false]);
  // the page-world part (no popups, no sound) runs before the gate's own scripts, on the same hosts
  assert.deepEqual([main.js, main.world, main.runAt, main.matches], [["frame-main.js"], "MAIN", "document_start", script.matches]);
  assert.equal((await opened(x)).offscreen, true); // a second session shares the document and the scripts
  assert.deepEqual([x.off.docs, x.off.scripts.length], [1, 2]);
  for (const cmd of ["window.show", "window.hide"]) assert.equal((await x.call(cmd, { windowId: ow.windowId })).error.code, "offscreen");

  assert.equal((await x.call("tab.new", { windowId: ow.windowId, url: "https://example.com/" })).error.code, "refused");
  const vt = await newVirtual(x, ow.windowId, GATE);
  assert.ok(vt < -1);
  assert.deepEqual(x.off.port.posted.at(-1), { op: "load", nonce: x.nonces[vt], url: GATE });
  assert.equal(x.off.port.posted.at(-1).nonce.startsWith("nonce-"), true);
  assert.equal((await x.call("tab.info", { tabId: vt })).result.url, "about:blank"); // nothing reported yet
  for (const cmd of ["tab.focus", "tab.capture", "dom.call"]) {
    assert.equal((await x.call(cmd, { tabId: vt, name: "bandcampTralbum" })).error.code, "offscreen", cmd);
  }
  assert.equal((await x.call("dom.count", { tabId: vt, locator: [{ css: "a" }] })).error.code, "refused"); // blank frame

  // tab.goto resolves when the new document's content script has connected
  const visiting = x.call("tab.goto", { tabId: vt, url: GATE, timeoutMs: 2000 });
  await tick();
  const fp = connectFrame(x, vt, GATE);
  assert.deepEqual((await visiting).result, { url: GATE, status: null });
  assert.equal(fp.disconnected, false);
  assert.deepEqual(x.events("tab.updated").map((m) => [m.tabId, m.url]), [[vt, GATE]]);
  assert.deepEqual(x.off.port.posted.at(-1), { op: "load", nonce: x.nonces[vt], url: GATE });
  assert.equal((await x.call("tab.goto", { tabId: vt, url: "https://example.com/" })).error.code, "refused");
  assert.equal((await x.call("tab.goto", { tabId: vt, url: "https://hypeddit.com/", timeoutMs: 100 })).error.code, "timeout");
  const info = (await x.call("tab.info", { tabId: vt })).result;
  assert.deepEqual([info.url, info.host, info.status, info.windowId], [GATE, "hypeddit.com", "complete", ow.windowId]);

  // dom.* and tab.html are forwarded to the frame's content script (the djDom engine), results untrusted
  let pending = x.call("dom.count", { tabId: vt, locator: [{ css: "a" }] });
  let sent = await answer(fp, { ok: true, result: 3 });
  assert.deepEqual([sent.op, sent.spec.op, sent.spec.locator, sent.spec.deny.pattern.includes("check")], ["run", "count", [{ css: "a" }], true]);
  assert.deepEqual((await pending).result, 3);
  pending = x.call("tab.html", { tabId: vt, maxBytes: 99 });
  assert.equal((await answer(fp, { html: "<p>", truncated: false })).maxBytes, 99);
  assert.deepEqual((await pending).result, { html: "<p>", truncated: false });
  pending = x.call("dom.text", { tabId: vt, locator: [{ css: "p" }] });
  await answer(fp, "not an object");
  assert.equal((await pending).error.code, "dom_error");

  // cancel: the running click is told in the frame, and its answer ends the command
  pending = x.call("dom.click", { tabId: vt, locator: [{ css: "a" }], timeoutMs: 5000 });
  await tick();
  const run = fp.posted.at(-1);
  x.port.onMessage.fire({ id: 9000, cmd: "cancel", args: { id: Number(run.spec.token) } });
  await tick();
  assert.deepEqual(fp.posted.at(-1), { op: "cancel", token: run.spec.token });
  fp.onMessage.fire({ id: run.id, res: { ok: false, code: "cancelled", message: "command cancelled" } });
  assert.equal((await pending).error.code, "cancelled");

  // A read can be sent again to the next document.
  pending = x.call("dom.count", { tabId: vt, locator: [{ css: "a" }] });
  await tick();
  fp.onDisconnect.fire(); // the frame navigates
  await tick();
  const fp2 = connectFrame(x, vt, "https://hypeddit.com/hot-or-not/x");
  await answer(fp2, { ok: true, result: 1 });
  assert.equal((await pending).result, 1);
  assert.equal(fp2.disconnected, false);
  assert.equal((await x.call("tab.info", { tabId: vt })).result.url, "https://hypeddit.com/hot-or-not/x");
  const reloading = x.call("tab.reload", { tabId: vt, timeoutMs: 2000 });
  await tick();
  assert.deepEqual(x.off.port.posted.at(-1), { op: "load", nonce: x.nonces[vt], url: "https://hypeddit.com/hot-or-not/x" });
  const fp3 = connectFrame(x, vt, "https://hypeddit.com/hot-or-not/x");
  assert.equal((await reloading).ok, true);
  assert.equal(fp2.disconnected, true); // replaced by the new document's port

  // window.close ends the session: frames, events, and - with the last offscreen window - script and document
  const ow2 = (await x.call("window.close", { windowId: ow.windowId })).result;
  assert.equal(ow2, null);
  assert.deepEqual(x.events("tab.removed").map((m) => m.tabId), [vt]);
  assert.deepEqual(x.events("window.removed").map((m) => m.windowId), [ow.windowId]);
  assert.equal(fp3.disconnected, true);
  assert.deepEqual([x.off.closed, x.off.scripts.length], [0, 2]); // the second session still needs them
  const ownId = x.session.djdRegistry.windows.map(([id]) => id);
  assert.equal(ownId.length, 1);
  assert.equal((await x.call("window.close", { windowId: ownId[0] })).ok, true);
  assert.deepEqual([x.off.closed, x.off.scripts.length], [1, 0]);
  assert.deepEqual([x.session.djdRegistry.windows, x.session.djdRegistry.owned], [[], []]);
  assert.equal((await x.call("tab.new", { windowId: ow.windowId })).error.code, "no_window");
}

async function testOffscreenPortsAndDownloads() {
  const x = await start();
  const ow = await opened(x);
  const vt = await newVirtual(x, ow.windowId, GATE);
  const fp3 = connectFrame(x, vt, GATE);
  await tick();
  // ports that are not a frame of a live virtual tab are cut at once
  const vt2 = await newVirtual(x, ow.windowId);
  assert.equal(x.off.port.posted.at(-1).url, null); // a blank frame
  const cut = (p) => {
    x.e["runtime.onConnect"].fire(p);
    return p;
  };
  const nonce2 = x.nonces[vt2];
  const url2 = "https://hypeddit.com/two";
  const bad = [
    fakePort("no-such-nonce", { url: url2 }),
    fakePort("", { url: url2 }),
    fakePort(nonce2, { frameId: 0, url: url2, tab: { id: 9 } }), // a tab of the user's own
    fakePort(nonce2, { url: "https://bandcamp.com/x" }), // allowlisted, but not a gate
    fakePort(nonce2, { url: "https://toneden.io.evil.example/" }),
    fakePort(nonce2, { url: "https://evil.example/" }),
    fakePort(nonce2, { url: "https://hypeddit.com.evil.example/" }),
    fakePort(nonce2, { url: "https://soundcloud.com/signin" }),
    fakePort(nonce2, { url: "welcome.html" }), // another page of the extension
    fakePort("offscreen", { url: "https://hypeddit.com/" }), // not the offscreen document
    fakePort("offscreen", { frameId: 0, url: "offscreen.html", tab: { id: 9 } }),
    fakePort("offscreen", { url: "welcome.html" }),
    fakePort(undefined, undefined),
  ].map(cut);
  await tick();
  assert.deepEqual(bad.map((p) => p.disconnected), bad.map(() => true));
  assert.equal(x.off.port.disconnected, false);
  assert.equal(fp3.disconnected, false);
  assert.equal(x.events("tab.updated").filter((m) => m.tabId === vt2).length, 0);
  const good = cut(fakePort(nonce2, { url: url2 }));
  await tick();
  assert.equal(good.disconnected, false);

  // a download from a CDN is the virtual tab's whose reported URL has the referrer's origin; two are ambiguous
  const dl = { id: 21, url: "https://cdn.example/f.mp3", referrer: "https://hypeddit.com/", danger: "safe" };
  x.e["downloads.onCreated"].fire(dl);
  await tick();
  assert.deepEqual(x.events("download.created"), []); // vt and vt2 are both on hypeddit.com
  // ... unless the app named the tab whose Download it is about to click
  assert.equal((await x.call("download.expect", { tabId: vt2 })).ok, true);
  x.e["downloads.onCreated"].fire({ ...dl, id: 20 });
  await tick();
  assert.deepEqual(x.events("download.created").map((m) => [m.downloadId, m.tabId]), [[20, vt2]]);
  x.e["downloads.onCreated"].fire({ ...dl, id: 19 }); // the expectation is used up
  await tick();
  assert.equal(x.events("download.created").length, 1);
  assert.equal((await x.call("download.expect", { tabId: 4242 })).error.code, "not_owned");
  x.sent.splice(0, x.sent.length, ...x.sent.filter((m) => m.event !== "download.created"));
  assert.equal((await x.call("tab.close", { tabId: vt2 })).ok, true);
  assert.deepEqual(x.off.port.posted.at(-1), { op: "remove", nonce: nonce2 });
  assert.equal(good.disconnected, true);
  assert.deepEqual(x.events("tab.removed"), [{ event: "tab.removed", tabId: vt2 }]);
  assert.equal((await x.call("tab.info", { tabId: vt2 })).error.code, "not_owned");
  x.e["downloads.onCreated"].fire(dl);
  await tick();
  assert.deepEqual(x.events("download.created").map((m) => [m.downloadId, m.tabId]), [[21, vt]]);
  x.e["downloads.onCreated"].fire({ ...dl, id: 22, referrer: "https://cdn.example/" });
  await tick();
  assert.equal(x.events("download.created").length, 1);
  // requests of the offscreen document itself are tab -1: never an own tab
  x.e["webRequest.onResponseStarted"].fire({ tabId: -1, url: "https://cdn.example/f.mp3" });
}

async function testOffscreenEndings() {
  // app-offline ends offscreen sessions like windows; a visible/real session next to it stays its own
  let x = await start();
  const oa = await opened(x);
  const real = (await x.call("window.open", { visible: true })).result;
  assert.deepEqual([real.offscreen, x.wins.has(real.windowId)], [false, true]);
  await newVirtual(x, oa.windowId, GATE);
  x.port.onMessage.fire({ event: "app-offline" });
  await tick();
  assert.deepEqual(x.events("window.removed").map((m) => m.windowId).sort(), [oa.windowId, real.windowId].sort());
  assert.equal(x.events("tab.removed").length, 2); // the virtual tab and the real window's spare
  assert.deepEqual([x.off.closed, x.off.scripts.length, x.wins.size], [1, 0, 0]);

  // the offscreen document going away ends its sessions
  x = await start();
  const od = await opened(x);
  await newVirtual(x, od.windowId, GATE);
  x.off.port.onDisconnect.fire();
  await tick();
  assert.deepEqual(x.events("window.removed").map((m) => m.windowId), [od.windowId]);

  // a restarted background closes the offscreen document and the frame script its predecessor left
  const before = await start();
  const o1 = await opened(before);
  await newVirtual(before, o1.windowId, GATE);
  assert.equal(before.session.djdRegistry.windows.length, 1);
  const after = await start(before);
  assert.deepEqual([before.off.closed, before.off.scripts.length], [1, 0]);
  assert.deepEqual([after.session.djdRegistry.windows, after.session.djdRegistry.owned], [[], []]);

  // Firefox has no chrome.offscreen: the reply says so and the window is a normal one, minimized
  x = await start(fakeBrowser({ offscreen: false }));
  const ff = await opened(x);
  assert.deepEqual([ff.offscreen, x.wins.has(ff.windowId)], [false, true]);
  assert.deepEqual(x.calls, [["windows.update", ff.windowId, { state: "minimized" }]]);
  assert.equal((await x.call("tab.new", { windowId: ff.windowId })).ok, true);
  // so does a browser whose offscreen document cannot be created, and nothing is left registered
  x = await start(fakeBrowser({ failOffscreen: true }));
  const fb = await opened(x);
  assert.deepEqual([fb.offscreen, x.wins.has(fb.windowId), x.off.scripts.length], [false, true, 0]);
  // a visible window is never offscreen
  x = await start();
  assert.deepEqual([(await opened(x, { visible: true, offscreen: true })).offscreen, x.off.docs], [false, 0]);
}

// ---- a protected SoundCloud track in SoundCloud's own player, framed by the offscreen document
const PLAYER = "a".repeat(32);
const audioLoad = async (x, args = {}) => {
  const seen = x.off.docs;
  const reply = x.call("audio.load", { player: PLAYER, trackId: 438233802, volume: 80, ...args });
  await until(() => x.off.docs > seen && x.off.port?.posted.some((m) => m.op === "audio"));
  return { reply, tell: (state, position, id = args.player ?? PLAYER) => x.off.port.onMessage.fire({ op: "audio", id, state, position }) };
};

async function testProtectedTrack() {
  let x = await start();
  let { reply, tell } = await audioLoad(x);
  assert.deepEqual(x.off.port.posted, [{ op: "audio", id: PLAYER, trackId: 438233802, volume: 80 }]);
  assert.equal(x.off.opts.reasons.join(), "AUDIO_PLAYBACK,IFRAME_SCRIPTING");
  // Pressing play proves nothing: the answer waits until the track's time moves.
  tell("playing", 0);
  tell("progress", 250.5);
  tell("progress", 900, "b".repeat(32)); // an earlier track's late word
  tell("anything", 900);
  assert.equal((await reply).ok, true);
  assert.deepEqual(x.events("audio").map((m) => [m.player, m.state, m.position]),
    [[PLAYER, "playing", 0], [PLAYER, "progress", 250.5]]);

  for (const [cmd, args] of [["pause", {}], ["seek", { position: 90000 }], ["volume", { volume: 400 }], ["play", {}]]) {
    assert.equal((await x.call(`audio.${cmd}`, { player: PLAYER, ...args })).ok, true, cmd);
  }
  assert.deepEqual(x.off.port.posted.slice(1).map((m) => [m.method, m.value]),
    [["pause", null], ["seekTo", 90000], ["setVolume", 100], ["play", null]]);
  assert.equal((await x.call("audio.seek", { player: PLAYER, position: "1" })).error.code, "refused");
  assert.equal((await x.call("audio.pause", { player: "b".repeat(32) })).error.code, "no_player");

  // A gate keeps a document of its own: meanwhile it gets the minimized window, and the track plays on.
  const gate = await opened(x);
  assert.deepEqual([gate.offscreen, x.off.docs, x.off.closed], [false, 1, 0]);
  assert.match(gate.offscreenError, /playing a SoundCloud track/);

  // The next track does not wait for the last document: the browser allows only one at a time.
  x.call("audio.close", { player: PLAYER });
  const next = await audioLoad(x, { player: "c".repeat(32), trackId: 7 });
  next.tell("progress", 200);
  assert.equal((await next.reply).ok, true);
  assert.deepEqual([x.off.docs, x.off.closed], [2, 1]);
  await x.call("audio.close", { player: PLAYER }); // a stale close leaves the new track alone
  assert.equal(x.off.closed, 1);

  // Without the app nothing plays on.
  x.port.onMessage.fire({ event: "app-offline" });
  await until(() => x.off.closed === 2);

  // A track its player cannot start, and a document that goes away.
  x = await start();
  ({ reply, tell } = await audioLoad(x));
  tell("error");
  assert.equal((await reply).error.code, "no_player");
  assert.equal(x.off.closed, 1);
  ({ reply, tell } = await audioLoad(x));
  tell("progress", 10);
  await reply;
  x.off.port.onDisconnect.fire();
  await tick();
  assert.equal(x.events("audio").at(-1).state, "error");

  // A gate has the document, the track number is not one, Firefox has no offscreen documents.
  x = await start();
  await opened(x);
  assert.equal((await x.call("audio.load", { player: PLAYER, trackId: 1, volume: 80 })).error.code, "busy");
  for (const args of [{ trackId: "1" }, { trackId: -1 }, { volume: 101 }, { player: "x" }]) {
    assert.equal((await x.call("audio.load", { player: PLAYER, trackId: 1, volume: 80, ...args })).error.code, "refused");
  }
  x = await start(fakeBrowser({ offscreen: false }));
  assert.equal((await x.call("audio.load", { player: PLAYER, trackId: 1, volume: 80 })).error.code, "offscreen");
}

// offscreen.js with a fake page: the one address it frames, and whose messages it believes.
async function testProtectedTrackFrame() {
  const port = fakePort("offscreen", {});
  const made = [];
  const heard = [];
  let onMessage;
  const context = {
    chrome: { runtime: { connect: () => port } }, URLSearchParams, JSON, Object, Map, Date,
    addEventListener: (_name, f) => (onMessage = f),
    document: {
      createElement: () => {
        const frame = { remove: () => (frame.removed = true), contentWindow: { postMessage: (m, to) => heard.push([JSON.parse(m), to]) } };
        made.push(frame);
        return frame;
      },
      body: { append() {} },
    },
  };
  vm.runInNewContext(read("offscreen.js"), context);
  port.onMessage.fire({ op: "audio", id: PLAYER, trackId: 438233802, volume: 40 });
  const [frame] = made;
  const src = new URL(frame.src);
  assert.deepEqual([src.origin, src.pathname, src.searchParams.get("url")],
    ["https://w.soundcloud.com", "/player/", "https://api.soundcloud.com/tracks/438233802"]);
  assert.deepEqual([frame.allow, frame.referrerPolicy], ["autoplay; encrypted-media", "no-referrer"]);
  const say = (m, from = {}) => onMessage({ origin: src.origin, source: frame.contentWindow, data: typeof m === "string" ? m : JSON.stringify(m), ...from });
  say({ method: "ready" });
  assert.deepEqual(heard.map(([m]) => m.method), [...Array(5).fill("addEventListener"), "setVolume"]);
  assert.ok(heard.every(([, to]) => to === "https://w.soundcloud.com"));
  say({ method: "play", value: { currentPosition: 12 } });
  say({ method: "playProgress", value: { currentPosition: 13 } }); // too soon after the last word
  say({ method: "finish" });
  say("not json");
  say("null");
  say({ method: "pause" }, { origin: "https://hypeddit.com" });
  say({ method: "pause" }, { source: {} });
  assert.deepEqual(port.posted, [{ op: "audio", id: PLAYER, state: "playing", position: 12 }, { op: "audio", id: PLAYER, state: "finished" }]);
  port.onMessage.fire({ op: "audio", id: PLAYER, trackId: 7, volume: 40 });
  assert.equal(frame.removed, true); // one player at a time
  port.onDisconnect.fire();
  assert.equal(made[1].removed, true); // nor one that nobody can stop
}

async function testFramedGateSignIn() {
  // a framed gate's Connect opens Spotify's sign-in as an inactive tab of the person's window, and
  // nothing else it asks to open (plan F10); the tab goes with the offscreen session
  const x = await start();
  const userWin = (await x.api.windows.create()).id;
  x.user.window = userWin;
  const sp = await opened(x);
  const spTab = await newVirtual(x, sp.windowId, GATE);
  await tick();
  const fport = connectFrame(x, spTab, GATE);
  await tick();
  const SPOTIFY = "https://accounts.spotify.com/authorize?client_id=x&redirect_uri=https%3A%2F%2Fhypeddit.com%2Fspotify_callback&state=s";
  const TD_AUTH = "https://www.toneden.io/auth/soundcloud?fanOptOut=true&redirectPostID=5834468&userType=fan&spotlightTrackID=5834468&clientAuth=true";
  for (const url of ["https://soundcloud.com/artist", "https://accounts.spotify.com/authorize?redirect_uri=https%3A%2F%2Fevil.example%2F",
    "javascript:alert(1)", TD_AUTH, SPOTIFY]) fport.onMessage.fire({ op: "open", url });
  await tick();
  const [signIn] = x.events("tab.created");
  assert.equal(x.events("tab.created").length, 1);
  assert.deepEqual([signIn.openerTabId, x.tabs.get(signIn.tabId).windowId, x.tabs.get(signIn.tabId).active, x.tabs.get(signIn.tabId).muted],
    [spTab, userWin, false, true]);
  assert.equal(signIn.url, "https://accounts.spotify.com/"); // the OAuth state never leaves in an event
  // back at the gate's site, the callback's credentials still never leave in an event
  x.e["tabs.onUpdated"].fire(signIn.tabId, { url: "https://hypeddit.com/spotify_callback?code=abc&state=s&jwt=t&x=1" });
  await tick();
  assert.equal(x.events("tab.updated").at(-1).url, "https://hypeddit.com/spotify_callback?x=1");
  // a download that reaches its file through a redirect is the tab's that made the request
  const FILE = "https://hypeddit.com/gate/file?jwt=secret";
  x.e["webRequest.onBeforeRedirect"].fire({ tabId: signIn.tabId, url: FILE, redirectUrl: "https://cdn.example/4me.mp3" });
  await tick();
  x.e["downloads.onCreated"].fire({ id: 31, url: FILE, finalUrl: "https://cdn.example/4me.mp3", referrer: "", danger: "safe" });
  await tick();
  assert.deepEqual(x.events("download.created").map((m) => [m.downloadId, m.tabId]), [[31, signIn.tabId]]);
  await x.call("window.close", { windowId: sp.windowId });
  assert.equal(x.tabs.has(signIn.tabId), false);
}

async function testBackgroundSession() {
  // a background session (carts) works in inactive tabs of the person's window and never makes one
  let x = await start();
  const mine2 = (await x.api.windows.create()).id;
  const theirs = x.newTab(mine2, { url: "https://example.com/", active: true });
  x.user.window = mine2;
  x.calls.length = 0;
  x.user.created.length = 0;
  const bg = (await x.call("window.open", { visible: false, background: true })).result;
  assert.ok(bg.background && bg.windowId < 0);
  const bt = (await x.call("tab.new", { windowId: bg.windowId, url: "https://bandcamp.com/" })).result.tabId;
  const bt2 = (await x.call("tab.new", { windowId: bg.windowId })).result.tabId;
  assert.deepEqual([x.tabs.get(bt).windowId, x.tabs.get(bt).active, x.tabs.get(bt2).windowId], [mine2, false, mine2]);
  assert.equal((await x.call("window.show", { windowId: bg.windowId })).ok, true);
  assert.equal((await x.call("tab.capture", { tabId: bt })).error.code, "background");
  x.e["tabs.onCreated"].fire(x.newTab(mine2, { openerTabId: bt, url: "https://bandcamp.com/x" })); // a popup tab
  await tick();
  assert.ok(!x.user.created.length && !x.calls.some(([name]) => name === "windows.update"), "nothing on screen moved");
  // the finished cart is handed over: no longer owned, so closing the session leaves it and the window
  assert.equal((await x.call("tab.release", { tabId: bt })).ok, true);
  assert.equal((await x.call("tab.goto", { tabId: bt, url: "https://bandcamp.com/cart" })).error.code, "not_owned");
  await x.call("window.close", { windowId: bg.windowId });
  assert.deepEqual([x.tabs.has(bt), x.tabs.has(bt2), x.tabs.has(theirs.id), x.wins.has(mine2)], [true, false, true, true]);

  // a browser with no window of its own gets one, and the session closes it again
  x = await start();
  const lone = (await x.call("window.open", { visible: false, background: true })).result.windowId;
  const [made] = x.user.created;
  await x.call("tab.new", { windowId: lone });
  await x.call("window.close", { windowId: lone });
  assert.equal(x.wins.has(made), false);
  // ... unless a cart was handed over in it: then that window holds the person's tab and stays
  x.user.created.length = 0;
  const lone2 = (await x.call("window.open", { visible: false, background: true })).result.windowId;
  const work = (await x.call("tab.new", { windowId: lone2, url: "https://bandcamp.com/" })).result.tabId;
  const cartTab = (await x.call("tab.new", { windowId: lone2, url: "https://bandcamp.com/cart" })).result.tabId;
  await x.call("tab.release", { tabId: cartTab });
  await x.call("window.close", { windowId: lone2 });
  assert.deepEqual([x.wins.has(x.user.created[0]), x.tabs.has(cartTab), x.tabs.has(work)], [true, true, false]);
}

// ---- the toolbar panel and soundcloud.js
const popup = { id: "djd", url: "popup.html" };
const SET = "https://soundcloud.com/some-dj/sets/deep_cuts-2";
const SYSTEM = "https://soundcloud.com/discover/sets/new-for-you::listener";
const ENCODED_SYSTEM = "https://soundcloud.com/discover/sets/new-for-you%3A%3alistener?si=drop";
const ready = { cmd: "player.state", args: {}, importInstance: "a".repeat(32) };
const asker = (x) => (m, sender = popup, ms = 100) => new Promise((resolve) => {
  x.e["runtime.onMessage"].fire(m, sender, (r) => resolve(JSON.parse(JSON.stringify(r))));
  setTimeout(() => resolve("unanswered"), ms);
});
// soundcloud.js asking from a page's top frame
const contentOf = (x) => (m, sender) => asker(x)(m, { id: "djd", tab: { id: 9 }, frameId: 0, url: SET, ...sender });
const operation = { id: "a".repeat(32), name: "Download", stage: "Copy", label: "Copy", state: "running",
  unit: "bytes", busy: true, cancelled: false, cancellable: true, done: 2 ** 36 + 1, total: Number.MAX_SAFE_INTEGER };
const progressOf = (x) => (jobs) => {
  x.port.onMessage.fire({cmd: "player.state", args: {jobs}});
  return x.session.djdPlayer.jobs;
};

async function testPlayerState() {
  // the toolbar panel: the app's player.state is kept checked, only popup.html may send prev/toggle/next
  const x = await start();
  const art = "data:image/jpeg;base64,/9j/4AAQ==";
  x.e["runtime.onInstalled"].fire({ reason: "update" });
  x.e["runtime.onStartup"].fire(); // again: the entries already there are kept, nothing throws
  await tick();
  assert.deepEqual(Object.keys(x.ui.menus), ["djd-dig-link", "djd-dig-page"]);
  const scPatterns = ["https://soundcloud.com/*", "https://www.soundcloud.com/*", "https://m.soundcloud.com/*"];
  assert.deepEqual(x.ui.menus["djd-dig-link"], { id: "djd-dig-link", title: "Dig in dj-digger", contexts: ["link"],
    targetUrlPatterns: scPatterns, visible: false }); // no app yet: hidden
  assert.deepEqual(x.ui.menus["djd-dig-page"].documentUrlPatterns, scPatterns);
  const pair = ["#b8286a", "#3a5fd6", "#ff2fa8", "#1e9bff"];
  x.port.onMessage.fire({ cmd: "player.state", args: {
    title: "T".repeat(500), artist: "A", playing: true, position: 61.5, duration: 200, at: 1700000000.25, seed: 123,
    artwork: art, colors: pair, dark: true, extra: "dropped",
    jobs: { busy: true, label: "L".repeat(200), done: 3, total: 10, more: 1 }, needs: 2 } });
  await tick();
  assert.deepEqual(x.session.djdPlayer, { title: "T".repeat(300), artist: "A", playing: true, position: 61.5, duration: 200,
    at: 1700000000.25, seed: 123, artwork: art, colors: pair, dark: true,
    jobs: { busy: true, label: "L".repeat(120), done: 3, total: 10 }, needs: 2 });
  assert.deepEqual([x.ui.badge, x.ui.badgeColor], ["2", "#ff2fa8"]); // the count in the pair's neon foot
  assert.equal(x.ui.menus["djd-dig-link"].visible && x.ui.menus["djd-dig-page"].visible, true);
  assert.equal(x.sent.filter((m) => "id" in m || m.ok !== undefined).length, 0); // no reply to it
  x.port.onMessage.fire({ cmd: "player.state", args: { title: 5, playing: "yes", seed: -1, dark: 1,
    artwork: "data:image/svg+xml;base64,PHN2Zz4=", colors: ["red", "#000000", "#000000", "#000000"],
    position: NaN, duration: -1, at: "now", jobs: { busy: 1, label: 7, done: -1, total: 1.5 }, needs: 1000 } });
  await tick();
  const empty = { busy: false, label: "", done: 0, total: 0 };
  assert.deepEqual(x.session.djdPlayer, { title: "", artist: "", playing: false, position: 0, duration: 0, at: 0, seed: 7,
    artwork: "", colors: null, dark: false, jobs: empty, needs: 0 });
  assert.equal(x.ui.badge, ""); // no gates waiting: cleared
  x.port.onMessage.fire({ cmd: "player.state", args: { artwork: "data:image/png;base64," + "A".repeat(48 * 1024), jobs: "busy", needs: 1 } });
  await tick();
  assert.deepEqual([x.session.djdPlayer.artwork, x.session.djdPlayer.jobs, x.ui.badge, x.ui.badgeColor], ["", empty, "1", "#ff0094"]);
  const progress = progressOf(x);
  assert.deepEqual(progress({...operation, extra: "discarded"}), operation);
  assert.deepEqual(progress({...operation, state: "cancelling", total: 0, stage: "", busy: false}),
    {...operation, state: "cancelling", total: 0, stage: "", label: "Download"});
  assert.deepEqual(progress({...operation, state: "finished", cancelled: true, cancellable: false}),
    {...operation, state: "finished", cancelled: true, cancellable: false, busy: false});
  assert.deepEqual(progress({state:"idle", unit:"other", id:42, name:["bad"], stage:false, cancelled:1,
    cancellable:"true", total:2 ** 53, done: -1}), {...empty, id:"", name:"", stage:"", unit:"",
    state:"idle", cancelled:false, cancellable:false});
  assert.deepEqual(progress({state: {}, name:"bad", total:NaN, done:1.5}), empty);
  x.port.onMessage.fire({ cmd: "player.state", args: { needs: 1 } });
  await tick();
  assert.equal(x.ui.badge, "1");
  x.port.onMessage.fire({ event: "app-offline" });
  await tick();
  assert.equal(x.session.djdPlayer, null);
  assert.equal(x.ui.badge, ""); // the app is gone: no count, no menu
  assert.equal(x.ui.menus["djd-dig-link"].visible || x.ui.menus["djd-dig-page"].visible, false);
}

async function testPanelCommands() {
  const x = await start(), progress = progressOf(x);
  x.port.onMessage.fire(ready);
  for (const [m, sender] of [[{ op: "next" }, popup], [{ op: "toggle" }, popup], [{ op: "prev" }, popup],
    [{ op: "cancel", operationId: 3 }, popup], [{ op: "seek", fraction: 0.25, extra: 1 }, popup], [{ op: "seek", fraction: 1 }, popup],
    [{ op: "gates", choice: "skip" }, popup],
    [{ op: "stop" }, popup], [{ op: "next" }, { id: "djd", url: "offscreen.html" }],
    [{ op: "seek", fraction: 1.5 }, popup], [{ op: "seek", fraction: NaN }, popup], [{ op: "seek", fraction: "0.5" }, popup],
    [{ op: "gates", choice: "all" }, popup], [{ op: "import", url: "https://evil.example/some-dj" }, popup],
    [{ op: "import", url: SET }, { id: "djd", url: "offscreen.html" }], [{ op: "page", url: SET }, { id: "djd", url: "welcome.html" }],
    [{ op: "gates", choice: "open" }, { id: "djd", url: "https://hypeddit.com/x", tab: { id: 3 } }],
    [{ op: "next" }, { id: "djd", url: "https://hypeddit.com/x", tab: { id: 3 } }],
    [{ op: "cancel" }, { id: "other", url: "popup.html" }], [null, popup], ["next", popup]]) {
    x.e["runtime.onMessage"].fire(m, sender, () => assert.fail("only the popup's page question is answered"));
  }
  assert.deepEqual(x.events("player.command"), [{ event: "player.command", op: "next" }, { event: "player.command", op: "toggle" },
    { event: "player.command", op: "prev" },
    { event: "player.command", op: "seek", fraction: 0.25 }, { event: "player.command", op: "seek", fraction: 1 },
    { event: "player.command", op: "gates", choice: "skip" }]);
  const cancel = (args) => x.e["runtime.onMessage"].fire({ op: "cancel", ...args }, popup, () => {});
  const beforeCancel = x.events("player.command").length;
  progress(operation);
  cancel({ operationId: operation.id });
  cancel({});
  cancel({ operationId: null });
  progress({ ...operation, id: "b".repeat(32) });
  cancel({ operationId: operation.id }); // stale click cannot move to the new job
  progress({ ...operation, cancellable: false });
  cancel({ operationId: operation.id });
  progress({ ...operation, state: "finished" });
  cancel({ operationId: operation.id });
  progress({ busy: true, label: "Legacy" });
  cancel({ operationId: operation.id });
  cancel({});
  assert.deepEqual(x.events("player.command").slice(beforeCancel), [
    { event: "player.command", op: "cancel", operationId: operation.id },
    { event: "player.command", op: "cancel" }]);
  // what the popup may offer for its page, and what an import may carry: nothing but these shapes
  const kind = (url) => {
    let answer;
    x.e["runtime.onMessage"].fire({ op: "page", url }, popup, (r) => (answer = r));
    return answer.kind;
  };
  for (const [url, expected] of [
    [SET, "set"], ["https://www.soundcloud.com/some-dj/sets/deep_cuts-2/", "set"], ["https://SoundCloud.com/some-dj", "profile"],
    [ENCODED_SYSTEM, "system-set"], ["https://soundcloud.com/discover/sets/weekly::listener", "system-set"],
    ["https://soundcloud.com/discover/sets/x", null], ["https://soundcloud.com/discover/sets/track-stations:123", null],
    ["https://soundcloud.com/discover/sets/weekly%253A%253Alistener", null],
    ["https://soundcloud.com/some-dj", "profile"], ["https://soundcloud.com/some-dj/sets", "profile"],
    ["https://soundcloud.com/some-dj/tracks?ref=x", "profile"], ["https://m.soundcloud.com/some-dj/popular-tracks", "profile"],
    ["https://soundcloud.com/some-dj/a-single-track", null], ["https://soundcloud.com/some-dj/sets/x/s-SECRET", null],
    ["https://soundcloud.com/discover", null], ["https://soundcloud.com/you/sets", null], ["https://soundcloud.com/", null],
    ["http://soundcloud.com/some-dj", null], ["https://evil.com/some-dj", null], ["https://soundcloud.com.evil.com/some-dj", null],
    ["https://api.soundcloud.com/some-dj", null], ["https://user:pw@soundcloud.com/some-dj", null],
    ["https://soundcloud.com:8443/some-dj", null], ["https://soundcloud.com/some%2Fdj", null],
    ["https://soundcloud.com/some-dj%2Fsets%2Fx", null], ["https://soundcloud.com/..%2F..%2Fsome-dj", null],
    ["https://soundcloud.com/some-dj/../evil", "profile"], // the URL parser resolves the dots: /evil
    ["javascript:alert(1)//soundcloud.com/x", null], ["data:text/html,https://soundcloud.com/x", null],
    ["https://soundcloud.com/" + "a".repeat(500), null], [42, null], [undefined, null]]) {
    assert.equal(kind(url), expected, String(url));
  }
  // the context menu: the link or the page clicked, the same check
  const sentBefore = x.events("player.command").length;
  for (const info of [{ menuItemId: "djd-dig-link", linkUrl: "https://soundcloud.com/some-dj/sets/x?si=1", pageUrl: "https://example.com/" },
    { menuItemId: "djd-dig-page", pageUrl: "https://www.soundcloud.com/other_dj/albums" },
    { menuItemId: "djd-dig-link", linkUrl: "https://soundcloud.com/some-dj/a-track" },
    { menuItemId: "djd-dig-page", linkUrl: SET, pageUrl: "https://soundcloud.com/some-dj/a-track" },
    { menuItemId: "someone-else", linkUrl: SET }]) {
    x.e["contextMenus.onClicked"].fire(info, { id: 5 });
  }
  assert.deepEqual(x.events("player.command").slice(sentBefore).map((m) => m.url), ["https://soundcloud.com/some-dj/sets/x",
    "https://soundcloud.com/other_dj", "https://soundcloud.com/some-dj/a-track", "https://soundcloud.com/some-dj/a-track"]);
}

async function testPageMessages() {
  const x = await start();
  const ask = asker(x), content = contentOf(x);
  x.port.onMessage.fire({ cmd: "player.state", args: {} });
  assert.equal((await ask({ op: "import", url: "https://m.soundcloud.com/some-dj/sets/deep_cuts-2?in=x#t=1" })).code, "sent");
  assert.equal(x.events("player.command").at(-1).url, SET); // an older app, which names no instance, still takes an ordinary set
  for (const [m, sender] of [[{ op: "import", url: SET }, { frameId: 3 }], [{ op: "import", url: SET }, { tab: undefined }],
    [{ op: "import", url: SET }, { url: "https://evil.example/" }], [{ op: "import", url: SET }, { url: "https://m.soundcloud.com/x" }],
    [{ op: "import", url: SET }, { url: "https://soundcloud.com/you/library" }],
    [{ op: "import", url: "https://soundcloud.com/some-dj/a-track" }, { url: "https://soundcloud.com/some-dj/a-track" }],
    [{ op: "import", url: SET }, { id: "other" }], [{ op: "import", url: "https://evil.example/a/b" }, {}],
    [{ op: "next" }, {}], [{ op: "launch" }, {}], [{ op: "page", url: SET }, {}], [{ op: "gates", choice: "open" }, {}]]) {
    assert.equal(await content(m, sender), "unanswered", JSON.stringify([m, sender]));
  }
  // A page's playlist hint: only a plain set, only from a SoundCloud top frame, only to a running app, no reply.
  const hints = () => x.events("playlist.changed");
  for (const [m, sender] of [[{ op: "playlist-changed", url: SET + "/s-SECRET" }, {}],
    [{ op: "playlist-changed", url: "https://soundcloud.com/some-dj" }, {}], [{ op: "playlist-changed", url: SET + "?x=1" }, {}],
    [{ op: "playlist-changed", url: SET }, { frameId: 2 }], [{ op: "playlist-changed", url: SET }, { url: "https://evil.example/" }]]) {
    await content(m, sender);
  }
  assert.equal(hints().length, 0);
  assert.equal(await content({ op: "playlist-changed", url: SET }, {}), "unanswered");
  assert.deepEqual(hints(), [{ event: "playlist.changed", url: SET }]);
  x.port.onMessage.fire({ event: "app-offline" });
  await tick();
  await content({ op: "playlist-changed", url: SET }, {});
  assert.equal(hints().length, 1); // no app: dropped, and nothing is launched for it
}

async function testLaunchAndImport() {
  let x = await start();
  let ask = asker(x);
  const content = contentOf(x);
  x.port.onMessage.fire({ event: "app-offline" });
  assert.equal((await ask({ op: "launch" })).code, "update"); // old relay can't start the GUI
  x.port.onMessage.fire({ event: "app-offline", canLaunch: true });
  assert.equal(x.events("desktop.launch").length, 0); // offline alone never opens anything
  const opening = ask({ op: "launch" });
  const openingAgain = ask({ op: "launch" });
  assert.deepEqual(x.events("desktop.launch"), [{ event: "desktop.launch" }]);
  x.port.onMessage.fire({ event: "desktop.launch-failed" });
  assert.equal((await opening).code, "launch-failed");
  assert.equal((await openingAgain).code, "launch-failed");
  const importing = content({ op: "import", url: SYSTEM }, { url: ENCODED_SYSTEM });
  const importingAgain = ask({ op: "import", url: ENCODED_SYSTEM });
  assert.equal((await ask({ op: "import", url: SET })).code, "busy");
  assert.equal(x.events("desktop.launch").length, 2);
  assert.equal(x.events("import.request").length, 0);
  x.port.onMessage.fire(ready);
  const [request] = x.events("import.request");
  assert.equal(request.url, SYSTEM);
  assert.match(request.date, /^\d{4}-\d{2}-\d{2}$/);
  x.port.onMessage.fire({ event: "app-offline", canLaunch: true });
  assert.equal(x.events("desktop.launch").length, 2);
  x.port.onMessage.fire(ready);
  assert.deepEqual(x.events("import.request"), [request, request]); // same operation key after reconnect
  x.port.onMessage.fire({ event: "import.result", request: "wrong", code: "invalid" });
  x.port.onMessage.fire({ event: "import.result", request: request.request, code: "accepted" });
  assert.deepEqual(await importing, { ok: true, code: "accepted" });
  assert.deepEqual(await importingAgain, { ok: true, code: "accepted" });
  const interrupted = ask({ op: "import", url: SET });
  const count = x.events("import.request").length;
  x.port.onMessage.fire({ event: "app-offline", canLaunch: true });
  x.port.onMessage.fire({ ...ready, importInstance: "b".repeat(32) });
  assert.equal((await interrupted).code, "interrupted");
  assert.equal(x.events("import.request").length, count);
  const launches = x.events("desktop.launch").length;
  const showing = ask({ op: "launch" });
  const [activation] = x.events("activate.request");
  x.port.onMessage.fire({ event: "activate.result", request: activation.request, code: "opened" });
  assert.deepEqual(await showing, { ok: true, code: "opened" });
  assert.equal(x.events("desktop.launch").length, launches);
  x.port.onMessage.fire({ event: "app-offline", canLaunch: true });
  const cold = ask({ op: "launch" });
  x.port.onMessage.fire(ready);
  const coldActivation = x.events("activate.request").at(-1);
  assert.notEqual(coldActivation.request, activation.request);
  x.port.onMessage.fire({ event: "activate.result", request: coldActivation.request, code: "attention" });
  assert.deepEqual(await cold, { ok: false, code: "attention" });
  const tileImport = content({ op: "import", url: SYSTEM, tilePage: "/discover" }, { url: "https://soundcloud.com/discover" });
  const tileRequest = x.events("import.request").at(-1);
  assert.equal(tileRequest.url, SYSTEM);
  x.port.onMessage.fire({ event: "import.result", request: tileRequest.request, code: "accepted" });
  assert.equal((await tileImport).code, "accepted");
  // a tile's import counts only from the page it says it is on, and only for a playlist
  const imports = x.events("import.request").length;
  await content({ op: "import", url: SYSTEM, tilePage: "/discover" }, { url: "https://soundcloud.com/you/sets" });
  await content({ op: "import", url: "https://soundcloud.com/artist/track", tilePage: "/discover" }, { url: "https://soundcloud.com/discover" });
  assert.equal(x.events("import.request").length, imports);

  x = await start(); // a CLI can hold the native socket without publishing desktop state
  ask = asker(x);
  assert.deepEqual(await ask({ op: "launch" }, popup, 21000), { ok: false, code: "timeout" });
  assert.equal(x.events("desktop.launch").length, 0);
  x.port.onMessage.fire(ready); // a GUI state could still be buffered when a CLI replaces it
  assert.deepEqual(await ask({ op: "launch" }, popup, 21000), { ok: false, code: "timeout" });
  assert.equal(x.events("activate.request").length, 1);
}

async function testPlayback() {
  const x = await start();
  const ask = asker(x), content = contentOf(x);
  x.port.onMessage.fire(ready);
  const gateWindow = (await x.call("window.open", {})).result.windowId;
  const gate = (await x.call("tab.new", { windowId: gateWindow })).result.tabId;
  const states = new Map([
    [801, {title: "Track 1", playing: true, startedAt: 11, target: "t1"}],
    [802, {title: "Track 2", playing: true, startedAt: 12, target: "t2"}],
  ]);
  x.api.tabs.query = async (q) => {
    assert.equal(q.url, "https://soundcloud.com/*");
    return [gate, 800, 801, 802].map(id => ({ id, active: id === 801, audible: true }));
  };
  const actions = [];
  x.api.scripting.executeScript = async ({target, func, args: [request]}) => {
    assert.notEqual(target.tabId, gate);
    assert.deepEqual(Array.from(target.frameIds), [0]);
    const state = states.get(target.tabId);
    if (!state) throw new Error("tab closed");
    const scope = { window: {}, location: {origin: "https://soundcloud.com"}, request,
      djdPlayback: (req) => {
        if (!req || req.action === "status") return { ...state };
        if (req.target !== state.target) return false;
        actions.push([target.tabId, req.action]);
        if (req.action === "pause") state.playing = false;
        return true;
      } };
    scope.window.top = scope.window;
    return [{result: vm.runInNewContext("(" + func.toString() + ")(request)", scope)}];
  };
  const browserCommand = {op: "browser-command", action: "seek", target: "t2", fraction: 0.4};
  assert.deepEqual(await ask({op: "browser-playing"}), states.get(802));
  assert.equal(await ask(browserCommand), true);
  assert.equal(await ask({...browserCommand, fraction: -1}), false);
  assert.equal(await ask({...browserCommand, action: "cancel"}), false);
  states.get(802).playing = false;
  assert.equal(await ask(browserCommand), false); // another tab is now playing
  states.get(801).playing = false;
  assert.equal((await ask({op: "browser-playing"})).target, "t2");
  const fresh = fakeBrowser();
  fresh.api.tabs.query = x.api.tabs.query;
  fresh.api.scripting.executeScript = x.api.scripting.executeScript;
  fresh.session.djdLastTab = x.session.djdLastTab;
  const restarted = await start(fresh);
  const afterRestart = await new Promise(resolve =>
    restarted.e["runtime.onMessage"].fire({op:"browser-playing"}, popup, resolve));
  assert.equal(afterRestart.target, "t2");
  assert.equal(await content({op: "browser-playing"}, {}), "unanswered");
  assert.equal(await content(browserCommand, {}), "unanswered");
  const frame = (args) => x.port.onMessage.fire({cmd: "player.state", args});
  const playbackId = "c".repeat(32);
  const seek = {op: "seek", fraction: 0.3, playbackId};
  const sendSeek = (m, sender = popup) => x.e["runtime.onMessage"].fire(m, sender, () => {});
  const beforeSeek = x.events("player.command").length;
  for (const invalid of [null, "A".repeat(32), [playbackId], playbackId + "0"]) {
    frame({playbackId: invalid});
    assert.equal("playbackId" in x.session.djdPlayer, false);
    sendSeek({...seek, playbackId: invalid});
    sendSeek(seek);
  }
  frame({playbackId});
  assert.equal(x.session.djdPlayer.playbackId, playbackId);
  await content(seek, {});
  sendSeek(seek, {...popup, frameId: 1});
  sendSeek({...seek, op: "next"});
  sendSeek({...seek, playbackId: "a".repeat(32)});
  sendSeek({...seek, fraction: -1});
  sendSeek(seek);
  frame({playbackId: "a".repeat(32)});
  sendSeek(seek);
  assert.deepEqual(x.events("player.command").slice(beforeSeek), [{event: "player.command", ...seek}]);
  const skipToken = "f".repeat(32);
  const skip = { op: "skip-track", token: skipToken };
  assert.equal(await ask(skip), false); // old app
  frame({skipToken});
  assert.equal(x.session.djdPlayer.skipToken, skipToken);
  assert.equal(await content(skip, {}), "unanswered");
  assert.equal(await ask(skip, {...popup, frameId: 1}), "unanswered");
  assert.equal(await ask({...skip, token: "e".repeat(32)}), false);
  assert.equal(await ask(skip), true);
  frame({skipToken});
  await wait(1000); // past the double-click guard
  assert.equal(await ask(skip), false);
  assert.deepEqual(x.events("player.command").at(-1), {event:"player.command", ...skip});
  for (const skippedToken of [undefined, "A".repeat(32), [skipToken], skipToken + "0"]) {
    frame({skippedToken});
    assert.equal("skippedToken" in x.session.djdPlayer, false);
  }
  frame({skippedToken: skipToken});
  assert.equal(x.session.djdPlayer.skippedToken, skipToken);
  assert.equal(x.session.djdPlayer.skipToken, undefined);
  assert.equal(await ask(skip), false);
  states.get(801).playing = states.get(802).playing = true;
  const prior = x.events("player.command").length;
  const playing = {playing: true, startedAt: 10, mutualPause: true};
  frame({...playing, mutualPause: false});
  await tick();
  assert.equal(await ask({op:"browser-playing"}), null);
  assert.equal(await ask(browserCommand), false);
  assert.equal(x.events("player.command").length, prior);
  frame(playing);
  await tick();
  frame(playing);
  const hint = {op: "playback-started", token: skipToken, title:"untrusted"};
  await content(hint, {tab:{id:802}});
  assert.deepEqual(x.events("player.command").slice(prior), [{event:"player.command", op:"pause", startedAt:10}]);
  frame({...playing, startedAt: 20});
  await tick();
  assert.deepEqual(actions, [[802,"seek"],[801,"pause"],[802,"pause"]]);
  Object.assign(states.get(801), {playing:true, startedAt:21});
  await content(hint, {tab:{id:gate}});
  await content(hint, {tab:{id:801}, frameId:1});
  assert.equal(x.events("player.command").length, prior + 1);
  await content(hint, {tab:{id:801}});
  assert.deepEqual(x.events("player.command").slice(prior + 1), [{event:"player.command",op:"pause",startedAt:20}]);
}

function testSoundCloudLinks() {
  // soundcloud.js's own link check, outside a page (no document: only its functions are defined)
  const sc = { URL, Set };
  vm.createContext(sc);
  vm.runInContext(read("soundcloud.js"), sc);
  for (const [href, expected] of [[SET, SET], ["https://soundcloud.com/some-dj/sets/deep_cuts-2/?in=x#t", SET],
    [ENCODED_SYSTEM, SYSTEM], ["/discover/sets/weekly::listener", "https://soundcloud.com/discover/sets/weekly::listener"],
    ["/discover/sets/weekly%3A%3Alistener%2Fbad", null], ["/discover/sets/track-stations:123", null],
    ["https://soundcloud.com/some-dj/a_track-2?in=some-dj/sets/x", null],
    ["https://soundcloud.com/some-dj", null], ["https://soundcloud.com/some-dj/sets", null], ["https://soundcloud.com/some-dj/likes", null],
    ["https://soundcloud.com/some-dj/popular-tracks", null], ["https://soundcloud.com/tags/house", null], ["https://soundcloud.com/discover/sets/x", null],
    ["https://soundcloud.com/some-dj/a-track/s-SECRET", null], ["https://soundcloud.com/some-dj/sets/x/s-SECRET", null],
    ["https://www.soundcloud.com/some-dj/a-track", null], ["http://soundcloud.com/some-dj/a-track", null],
    ["https://soundcloud.com.evil.com/some-dj/a-track", null], ["https://user@soundcloud.com/some-dj/a-track", null],
    ["https://soundcloud.com:8443/some-dj/a-track", null], ["https://soundcloud.com/some%2Fdj/a-track", null],
    ["javascript:alert(1)//soundcloud.com/a/b", null], ["/some-dj/a-track", null],
    ["//evil.example/some-dj/a-track", null], ["#", null], ["", null], [null, null], [undefined, null]]) {
    assert.equal(sc.djdTarget(href), expected, String(href));
  }
}

async function testAppAbilities() {
  const x = await start();
  const ask = asker(x), content = contentOf(x), told = [];
  const DJ = "https://soundcloud.com/some-dj", TRACK = DJ + "/a-track", onProfile = { url: DJ + "?ref=x" };
  x.api.tabs.query = async (q) => {
    assert.deepEqual({ ...q }, { url: "https://soundcloud.com/*" });
    return [{ id: 5 }, { id: 6 }];
  };
  x.api.tabs.sendMessage = async (id, m, options) => {
    told.push(JSON.parse(JSON.stringify([id, m, options])));
    if (id === 5) throw new Error("no receiver"); // a tab from before the extension was installed
  };
  const state = (abilities) => x.port.onMessage.fire({ ...ready, args: abilities === undefined ? {} : { abilities } });
  // An app of before this change names nothing: no profile import from a page (it would take everything at once) and
  // no question it does not know. Its other imports work, and a profile import from the panel is reported as before.
  state();
  await tick();
  assert.deepEqual(await content({ op: "abilities" }), []);
  assert.equal(await content({ op: "import", url: DJ }, onProfile), "unanswered");
  assert.equal(await content({ op: "on-disk", urls: [TRACK] }), null);
  assert.deepEqual([x.events("import.request").length, x.events("library.request").length], [0, 0]);
  const settle = (code = "accepted") => x.port.onMessage.fire({ event: "import.result", request: x.events("import.request").at(-1).request, code });
  let importing = ask({ op: "import", url: DJ });
  settle();
  assert.deepEqual(await importing, { ok: true, code: "accepted" });
  // What the pages hear: only known names, once per change, in top frames only.
  told.length = 0;
  state(["on-disk", "profile-panel", "newer", 7]);
  state(["profile-panel", "on-disk"]);
  await tick();
  const message = { op: "abilities", abilities: ["profile-panel", "on-disk"] };
  assert.deepEqual(told, [[5, message, { frameId: 0 }], [6, message, { frameId: 0 }]]);
  assert.deepEqual(await content({ op: "abilities" }), message.abilities);
  assert.equal(await content({ op: "abilities" }, { url: "https://evil.example/" }), "unanswered");
  assert.equal(await content({ op: "abilities" }, { frameId: 1 }), "unanswered");
  // The profile's own page may ask for its panel, another page may not; the answer says that a panel opened.
  assert.equal(await content({ op: "import", url: DJ }, { url: DJ + "-2" }), "unanswered");
  importing = content({ op: "import", url: DJ }, onProfile);
  assert.equal(x.events("import.request").at(-1).url, DJ);
  settle();
  assert.deepEqual(await importing, { ok: true, code: "accepted", panel: true });
  importing = content({ op: "import", url: SET });
  settle();
  assert.deepEqual(await importing, { ok: true, code: "accepted" });
  // Badges: at most 50 plain track links a question.
  const links = (n) => Array.from({ length: n }, (_, i) => `${DJ}/t${i}`);
  for (const urls of [undefined, [], links(51), [TRACK + "?in=x"], [SET], [DJ], ["https://evil.example/a/b"], [7], TRACK]) {
    assert.equal(await content({ op: "on-disk", urls }), null, JSON.stringify(urls));
  }
  assert.equal(await content({ op: "on-disk", urls: [TRACK] }, { url: "https://evil.example/" }), "unanswered");
  assert.equal(x.events("library.request").length, 0);
  // One question at a time, whichever tab asks; only the matching answer of the right shape counts.
  const questions = () => x.events("library.request");
  const answer = (onDisk, request = questions().at(-1).request) => x.port.onMessage.fire({ event: "library.result", request, onDisk });
  const first = content({ op: "on-disk", urls: links(50) }), second = content({ op: "on-disk", urls: [TRACK] }, { tab: { id: 10 } });
  await tick();
  assert.deepEqual(questions().map((m) => m.urls), [links(50)]);
  answer([true], "wrong");
  answer(links(50).map((_, i) => i === 3));
  assert.deepEqual(await first, links(50).map((_, i) => i === 3));
  await tick();
  assert.deepEqual(questions().at(-1).urls, [TRACK]);
  answer(["yes"]);
  assert.equal(await second, null);
  // The app goes away or never answers: the question ends and the next one can go out.
  const lost = content({ op: "on-disk", urls: [TRACK] });
  await tick();
  told.length = 0;
  x.port.onMessage.fire({ event: "app-offline", canLaunch: true });
  assert.equal(await lost, null);
  assert.deepEqual(told.map(([, m]) => m.abilities), [[], []]);
  state(["on-disk"]);
  assert.equal(await content({ op: "on-disk", urls: [TRACK] }, {}), "unanswered");
  await new Promise((resolve) => setTimeout(resolve, 5000));
  const after = content({ op: "on-disk", urls: [TRACK] });
  await tick();
  answer([true]);
  assert.deepEqual(await after, [true]);
}

async function testMissingHost() {
  // no usable native host (the app is not installed, or too old for this ID): the status says "missing" and
  // keeps saying it until a host answers; a host that is there but fails is not "missing". Last: each
  // disconnect leaves a 1 s reconnect behind.
  const x = await start();
  assert.equal(x.session.djdStatus.connected, true);
  const gone = async (message, viaPort) => {
    if (viaPort) x.port.error = { message }; // Firefox
    else x.api.runtime.lastError = { message }; // Chrome
    x.port.onDisconnect.fire();
    delete x.port.error;
    delete x.api.runtime.lastError;
    await tick();
    return x.session.djdStatus.missing;
  };
  assert.equal(await gone("Specified native messaging host not found."), true);
  assert.equal(x.session.djdStatus.connected, false);
  assert.equal(await gone("No such native application com.github.fbialogrecki.djdigger", true), true);
  assert.equal(await gone("Access to the specified native messaging host is forbidden."), true);
  x.port.onMessage.fire({ event: "app-offline" }); // installed meanwhile: the relay answers
  await tick();
  assert.deepEqual([x.session.djdStatus.connected, x.session.djdStatus.missing], [true, undefined]);
  assert.equal(await gone("Native host has exited."), false);
}

run(testProtectedTrack, testProtectedTrackFrame, testSoundCloudConsent, testPlaylistWrite, testPlaylistRemove, testHandoff, testBrowserSessions, testNavigation,
  testDomDispatch, testDownloads, testOffscreenFrameLost, testOffscreenSession, testOffscreenPortsAndDownloads,
  testOffscreenEndings, testFramedGateSignIn, testBackgroundSession, testPlayerState, testPanelCommands, testPageMessages,
  testLaunchAndImport, testPlayback, testSoundCloudLinks, testAppAbilities, testMissingHost);
