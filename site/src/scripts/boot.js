// Runs in the head, before first paint. Kept in its own file so astro.config.mjs can
// allow exactly this text in the content security policy.
const root = document.documentElement;
// The theme chosen with the header button; without one the site follows the system.
try {
  if (localStorage.djdTheme) root.dataset.theme = localStorage.djdTheme;
} catch {}

// Honor a saved language on the bare home URL. Direct links retain their page and language.
try {
  if (location.pathname === "/" && !location.search && !location.hash && localStorage.djdLang) {
    const alternate = [...document.querySelectorAll('link[rel="alternate"]')]
      .find(link => link.hreflang === localStorage.djdLang && link.hreflang !== "en");
    if (alternate) {
      root.dataset.redirecting = "true";
      location.replace(new URL(alternate.href).pathname);
    }
  }
  // Reserve the in-flow banner on a first visit before the consent module runs.
  if (!localStorage.getItem("djdAnalyticsConsent")) root.dataset.firstVisit = "";
} catch {}

// A page reached through the record-flip view transition skips the needle drop (global.css: .played).
addEventListener("pagereveal", (event) => {
  if (event.viewTransition) root.classList.add("played");
});
