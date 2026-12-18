// welcome.js - status page. Reads state the background wrote to storage.session and can ask for
// the host permissions and the optional SoundCloud approval; it has no way to send a command.
"use strict";
const api = globalThis.browser ?? globalThis.chrome;
// The browser's language from _locales (English where a message is missing); {name} is filled in here.
const t = (key, values = {}) => (api.i18n?.getMessage?.(key) || "").replace(/\{(\w+)\}/g, (_, k) => values[k] ?? "");
document.documentElement.lang = t("locale") || "en";
for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = t(el.dataset.i18n) || el.textContent;
for (const el of document.querySelectorAll("[data-i18n-aria]")) el.setAttribute("aria-label", t(el.dataset.i18nAria) || el.getAttribute("aria-label"));
const origins = api.runtime.getManifest().host_permissions;
const consent = { origins: api.runtime.getManifest().optional_host_permissions };
const $ = (id) => document.getElementById(id);

async function render() {
  const { djdStatus: s, djdPlayer: app } = await api.storage.session.get(["djdStatus", "djdPlayer"]);
  // The app running, its relay waiting for it, no app, or no link (with the browser's reason).
  const [state, key] = app ? ["ok", "w_link_running"] : s?.missing ? ["bad", "w_link_missing"] :
    s?.connected ? ["wait", "w_link_closed"] : s ? ["bad", "w_link_offline"] : ["wait", "link_checking"];
  $("link").textContent = t(key) + (key === "w_link_offline" && s.error ? ` (${s.error})` : "");
  $("linkRow").dataset.state = state;
  document.body.classList.toggle("linked", !!s?.connected); // the record plays while the app is linked
  $("install").hidden = !s?.missing;
  const granted = await api.permissions.contains({ origins });
  $("access").textContent = t(granted ? "w_access_on" : "w_access_off");
  $("accessRow").dataset.state = granted ? "ok" : "bad";
  $("grantBox").hidden = granted;
  const approving = await api.permissions.contains(consent);
  $("consent").textContent = t(approving ? "w_consent_on" : "w_consent_off");
  $("consentRow").dataset.state = approving ? "ok" : "wait";
  $("consentBox").hidden = approving;
}

// One press of Enter is one click. Enter is held from its keydown until its keyup, whatever `repeat` says
// (Firefox on X11 flags none), so a held key opens no second tab and asks for no permission twice.
let enter = false;
document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  if (e.repeat || enter) e.preventDefault();
  enter = true;
}, true);
document.addEventListener("keyup", (e) => { if (e.key === "Enter") enter = false; }, true);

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
