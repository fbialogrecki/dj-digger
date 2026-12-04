// welcome.js - status page. Reads state the background wrote to storage.session and can ask for
// the host permissions and the optional SoundCloud approval; it has no way to send a command.
"use strict";
const api = globalThis.browser ?? globalThis.chrome;
const origins = api.runtime.getManifest().host_permissions;
const consent = { origins: api.runtime.getManifest().optional_host_permissions };
const $ = (id) => document.getElementById(id);

async function render() {
  const { djdStatus: s } = await api.storage.session.get("djdStatus");
  $("link").textContent = !s
    ? "not started yet"
    : s.connected
      ? "connected, waiting for the app"
      : s.missing
        ? "dj-digger desktop app not installed (or out of date)"
        : `not connected${s.error ? ` (${s.error})` : ""}. Is dj-digger installed and has it been started once?`;
  $("linkRow").dataset.state = !s ? "wait" : s.connected ? "ok" : "bad";
  document.body.classList.toggle("linked", !!s?.connected); // the record plays while the app is linked
  $("install").hidden = !s?.missing;
  const granted = await api.permissions.contains({ origins });
  $("access").textContent = granted ? "granted" : "missing";
  $("accessRow").dataset.state = granted ? "ok" : "bad";
  $("grantBox").hidden = granted;
  const approving = await api.permissions.contains(consent);
  $("consent").textContent = approving ? "on: GateRush and Droploud only" : "off (optional)";
  $("consentRow").dataset.state = approving ? "ok" : "wait";
  $("consentBox").hidden = approving;
}

$("grant").addEventListener("click", async () => {
  await api.permissions.request({ origins });
  render();
});
// Asked in the click itself: the browser wants a user gesture.
$("consentGrant").addEventListener("click", () => api.permissions.request(consent).then(render, render));
api.storage.session.onChanged.addListener(render);
api.permissions.onAdded.addListener(render);
api.permissions.onRemoved.addListener(render);
render();
