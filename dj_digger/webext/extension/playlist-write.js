// Runs in the isolated world of a temporary SoundCloud track tab. Each call takes
// one step so that cancellation and a lost native connection can stop the next click.
function soundcloudPlaylistStep(request, phase) {
  const { track, account, destination, title, sharing } = request;
  if (location.origin + location.pathname !== track) return { error: "Track page changed" };
  const owner = document.querySelector("a.header__userNavUsernameButton");
  if (!owner) return phase === "open" ? null : { error: "SoundCloud account changed" };
  if (owner.href !== account) return { error: "The browser is signed in to a different SoundCloud account" };
  const visible = (e) => e && e.getClientRects().length && !e.disabled;
  const modal = document.querySelector(".addToPlaylistTabs");
  if (phase === "open") {
    let open = document.querySelector(".listenEngagement__actions button.sc-button-addtoset");
    if (!open) {
      // New track layout (seen 2026-12-02): the page is one visible same-origin iframe at /n + the track path, and
      // its "+" opens the same top-document modal. The observed Polish label first; in any other language, the one
      // visible labelled button drawn only as the observed plus icon. Zero or several candidates refuse.
      const frames = [...document.querySelectorAll("iframe.webiIframe")].filter((f) => f.getClientRects().length);
      let doc = null;
      try {
        doc = frames.length === 1 ? frames[0].contentDocument : null;
      } catch {
        doc = null;
      }
      const shown = (e) => e.getClientRects().length > 0;
      const icon = "M12 3.75V12M12 12V20.25M12 12H3.75M12 12H20.25";
      const labelled = doc?.location.pathname === "/n" + location.pathname ?
        [...doc.querySelectorAll('button[aria-label="Dodaj do playlisty"]')] : null;
      const plus = !labelled ? [] : labelled.length ? labelled.filter(shown) :
        [...doc.querySelectorAll('button[type="button"][aria-label]')].filter((b) => {
          const paths = b.querySelectorAll("svg path");
          return shown(b) && b.getAttribute("aria-label").trim() && paths.length === 1 && paths[0].getAttribute("d") === icon;
        });
      open = plus.length === 1 ? plus[0] : null;
    }
    if (!visible(open)) return null;
    open.click();
    return { next: destination ? "add" : "create-tab" };
  }
  if (!modal) return null;
  if (phase === "create-tab") {
    if (visible(modal.querySelector(".createPlaylist__title input"))) return { next: "form" };
    const tabs = modal.querySelectorAll(".tabs__tabs .tabs__tab");
    // SoundCloud's two-tab form declares add first and create second.
    if (tabs.length !== 2 || !visible(tabs[1])) return null;
    tabs[1].click();
    return { next: "form" };
  }
  if (phase === "form" || phase === "save") {
    const form = modal.querySelector(".createPlaylist");
    const name = form?.querySelector(".createPlaylist__title input");
    const choice = form?.querySelector('.createPlaylist__sharing input[type="radio"][value="' + sharing + '"]');
    if (!visible(name) || !choice || choice.disabled) return null;
    if (phase === "form") {
      name.value = title;
      name.dispatchEvent(new Event("input", { bubbles: true }));
      name.dispatchEvent(new Event("change", { bubbles: true }));
      if (!choice.checked) choice.click();
      return { next: "save" };
    }
    const save = form.querySelector("button.createPlaylist__saveButton");
    if (name.value !== title || !choice.checked || !visible(save)) return null;
    save.click();
    return { next: "created" };
  }
  if (phase === "created") {
    const link = modal.querySelector("a.createPlaylist__goToPlaylist");
    return visible(link) ? { destination: link.href } : null;
  }
  const rows = [...modal.querySelectorAll(".addToPlaylistItem")]
    .filter(row => row.querySelector("a.addToPlaylistItem__titleLink")?.href === destination);
  if (rows.length !== 1) return null;
  const button = rows[0].querySelector("button.addToPlaylistButton");
  if (!button) return null;
  // A selected button removes the track. Language-neutral state: the selected class, and an aria-pressed that
  // does not contradict it; anything else fails closed.
  const pressed = button.getAttribute("aria-pressed");
  if (button.classList.contains("sc-button-selected")) return pressed === null || pressed === "true" ? { destination } : null;
  if (phase !== "add" || !visible(button) || (pressed !== null && pressed !== "false")) return null;
  button.click();
  return { next: "added" };
}

// Read-only preflight: never opens a menu or changes membership. With `pick` it returns
// the one verified control instead of true, for soundcloudPlaylistRemoveStep in the same call.
const classifySoundCloudPlaylistRemoval = function (request, surface = "row", pick = false) {
  const { track, account, destination } = request ?? {};
  if (window !== window.top || typeof track !== "string" || track.length > 512 || location.href !== track) return false;
  const trackPath = /^https:\/\/soundcloud\.com\/([\w-]+)\/([\w-]+)$/.exec(track);
  const reserved = /^(discover|feed|stream|you|search|upload|charts|settings|messages|notifications|pages|signin|logout|people|tags|terms-of-use|pro|mobile|jobs|imprint)$/i;
  if (!trackPath || reserved.test(trackPath[1]) ||
      /^(sets|tracks|albums|popular-tracks|reposts|likes|followers|following|comments|spotlight)$/.test(trackPath[2])) return false;

  const unique = (root, selector) => {
    const matches = root.querySelectorAll(selector);
    return matches.length === 1 ? matches[0] : null;
  };
  const visible = (el) => !!el && !el.closest('[hidden], [inert], [aria-hidden="true"]') &&
    !!el.checkVisibility?.({ checkOpacity: true, checkVisibilityCSS: true, contentVisibilityAuto: true }) &&
    [...el.getClientRects()].some(rect => rect.width > 0 && rect.height > 0);
  const enabled = (el) => visible(el) && !el.matches(":disabled") &&
    !el.closest('[aria-disabled="true"]') && getComputedStyle(el).pointerEvents !== "none";

  if (surface === "more-opener") {
    const more = unique(document, ".listenEngagement__actions button.sc-button-more");
    if (!enabled(more) || !more.matches('.sc-button-selected[aria-haspopup="true"]')) return false;
    const ids = more.getAttribute("aria-owns")?.match(/[^\t\n\f\r ]+/g);
    if (ids?.length !== 1) return false;
    const id = CSS.escape(ids[0]);
    // Even a hidden element outside the track toolbar can claim the same ID.
    if (unique(document, `[aria-owns~="${id}"]`) !== more) return false;
    const dropdown = unique(document, `#${id}`);
    if (!dropdown || dropdown.contains(more)) return false;
    const menu = unique(dropdown, ".moreActions");
    const opener = menu && unique(menu, "button.sc-button-addtoset.moreActions__button");
    return enabled(opener) && !opener.closest(".listenEngagement__actions") && (pick ? opener : true);
  }
  if (surface !== "row" || typeof account !== "string" || typeof destination !== "string" ||
      account.length > 512 || destination.length > 512) return false;
  const profile = /^https:\/\/soundcloud\.com\/([\w-]+)$/.exec(account);
  const set = /^https:\/\/soundcloud\.com\/([\w-]+)\/sets\/[\w-]+$/.exec(destination);
  if (!profile || reserved.test(profile[1]) || set?.[1] !== profile[1]) return false;
  const owner = unique(document, "a.header__userNavUsernameButton");
  const modal = unique(document, ".addToPlaylistTabs");
  if (!visible(owner) || owner.href !== account || !visible(modal)) return false;

  const titleSelector = "a.addToPlaylistItem__titleLink";
  const links = [...modal.querySelectorAll(titleSelector)].filter(link => link.href === destination);
  if (links.length !== 1 || !visible(links[0])) return false;
  const rowSelector = "li.addToPlaylistList__item";
  const row = links[0].closest(rowSelector);
  if (!row || !modal.contains(row) || row.parentElement.closest(rowSelector) || row.querySelector(rowSelector) ||
      unique(row, titleSelector) !== links[0]) return false;
  const actions = unique(row, ".addToPlaylistItem__actions");
  const button = unique(row, "button.addToPlaylistButton");
  if (!enabled(button) || !actions?.contains(button) || !button.matches('[type="submit"].sc-button-selected')) return false;
  const label = unique(button, ".sc-button-label");
  const pressed = button.getAttribute("aria-pressed");
  // Language-neutral: the selected class above plus an aria-pressed that does not contradict it; labels are not read.
  return visible(label) && label.innerText.trim() !== "" && (pressed === null || pressed === "true") && (pick ? button : true);
};

// playlist.removeTrack, one phase per call after playlist-write.js was injected into the tab's isolated
// world. Phases only move forward: more -> menu -> row (the one state-changing click) -> confirm (read-only);
// the new track layout opens the modal from "more" directly and skips menu.
function soundcloudPlaylistRemoveStep(request, phase) {
  const { track, account, destination } = request;
  if (location.href !== track) return { error: "Track page changed" };
  const owners = document.querySelectorAll("a.header__userNavUsernameButton");
  if (owners.length !== 1) return null;
  if (owners[0].href !== account) return { error: "The browser is signed in to a different SoundCloud account" };
  if (phase === "more") {
    const more = document.querySelectorAll(".listenEngagement__actions button.sc-button-more");
    if (!more.length) {
      // The new track layout has no More menu: its "+" opens the same modal, so the next phase is the row.
      const opened = soundcloudPlaylistStep(request, "open");
      return opened?.error ? opened : opened && { next: "row" };
    }
    if (more.length !== 1 || !more[0].getClientRects().length || more[0].disabled) return null;
    if (!more[0].classList.contains("sc-button-selected")) more[0].click();
    return { next: "menu" };
  }
  if (phase === "menu" || phase === "row") {
    const control = classifySoundCloudPlaylistRemoval(request, phase === "menu" ? "more-opener" : "row", true);
    if (!control) return null;
    control.click();
    return { next: phase === "menu" ? "row" : "confirm" };
  }
  if (phase !== "confirm") return null;
  // Removed only when the same unique row now shows the unselected Add state.
  const links = [...document.querySelectorAll(".addToPlaylistTabs a.addToPlaylistItem__titleLink")]
    .filter(link => link.href === destination);
  const buttons = links.length === 1 ? links[0].closest("li.addToPlaylistList__item")?.querySelectorAll("button.addToPlaylistButton") : null;
  const button = buttons?.length === 1 ? buttons[0] : null;
  const pressed = button?.getAttribute("aria-pressed");
  return button && !button.classList.contains("sc-button-selected") && (pressed === null || pressed === "false") ?
    { destination } : null;
}
