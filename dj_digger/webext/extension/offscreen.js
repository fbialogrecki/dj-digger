// offscreen.js - the offscreen document of the hidden gate pass (plan F4b): one iframe per virtual
// tab, named by a nonce that the frame's content script reports back. It has one channel, a port to
// background.js, which alone decides what is loaded (only allowlisted, navigable URLs). At other times
// it holds SoundCloud's own embeddable player for a track SoundCloud only streams with DRM.
"use strict";
const frames = new Map(); // nonce -> iframe
const port = chrome.runtime.connect({ name: "offscreen" });

// The player is steered with the messages of SoundCloud's Widget API; no script of theirs runs here.
const WIDGET = "https://w.soundcloud.com";
const STATES = { play: "playing", pause: "paused", playProgress: "progress", finish: "finished", error: "error" };
let player = null; // {id, frame, volume, told}
const tellWidget = (method, value) => player.frame.contentWindow?.postMessage(JSON.stringify({ method, value }), WIDGET);
function openPlayer({ id, trackId, volume }) {
  player?.frame.remove();
  const frame = document.createElement("iframe");
  frame.allow = "autoplay; encrypted-media";
  frame.referrerPolicy = "no-referrer";
  frame.src = `${WIDGET}/player/?${new URLSearchParams({
    url: `https://api.soundcloud.com/tracks/${trackId}`, auto_play: "true", show_related: "false" })}`;
  player = { id, frame, volume, told: 0 };
  document.body.append(frame);
}
addEventListener("message", ({ origin, source, data }) => {
  if (origin !== WIDGET || !player || source !== player.frame.contentWindow) return;
  let m;
  try {
    m = JSON.parse(data);
  } catch {
    return;
  }
  if (m?.method === "ready") {
    for (const name of Object.keys(STATES)) tellWidget("addEventListener", name);
    return tellWidget("setVolume", player.volume);
  }
  const state = Object.hasOwn(STATES, m?.method ?? "") ? STATES[m.method] : null;
  if (!state || (state === "progress" && Date.now() - player.told < 500)) return;
  player.told = Date.now();
  port.postMessage({ op: "audio", id: player.id, state, position: m.value?.currentPosition });
});

port.onMessage.addListener((m) => {
  if (m.op === "audio") {
    if (m.trackId) openPlayer(m);
    else if (player) tellWidget(m.method, m.value);
  } else if (m.op === "load") {
    let frame = frames.get(m.nonce);
    if (!frame) {
      frame = document.createElement("iframe");
      frame.name = m.nonce;
      // An offscreen document cannot be muted like a tab: no frame in it (nor the SoundCloud
      // player a gate embeds) may start playing by itself.
      frame.allow = "autoplay 'none'";
      // A gate opened from the address bar has no referrer either, and this extension's address is
      // nobody's business (a gate could send its sign-in back to it: redirectURL=document.referrer).
      frame.referrerPolicy = "no-referrer";
      document.body.append(frame);
      frames.set(m.nonce, frame);
    }
    if (m.url) frame.src = m.url;
  } else if (m.op === "remove") {
    frames.get(m.nonce)?.remove();
    frames.delete(m.nonce);
  }
});
port.onDisconnect.addListener(() => {
  for (const frame of frames.values()) frame.remove();
  frames.clear();
  player?.frame.remove(); // nobody could stop it any more
  player = null;
});
