// After a build: every page exists in every language with the same sections, pictures and
// code blocks as the English one, says its language, and links within that language.
import { existsSync, readFileSync } from "node:fs";
import { bases, codes as languages, languagesOf } from "../src/i18n/pages.mjs";
// Served once for every language: build output, the script and the preview card.
const shared = /^\/(_astro\/|install\.sh$|licenses\.txt$|og\.png$|sitemap\.xml$|robots\.txt$)/;
const problems = [];
const strings = Object.fromEntries(languages.map((code) => [code, JSON.parse(readFileSync(`src/i18n/${code}.json`, "utf8"))]));

const shape = (html) => ({
  sections: [...html.matchAll(/<section\b[^>]*?\sid="([^"]+)"/g)].map((m) => m[1]).join(" "),
  pictures: (html.match(/<picture/g) ?? []).length,
  code: [...html.matchAll(/data-copy="([^"]*)"/g)].map((m) => m[1]).join("\n"),
});

for (const base of bases) {
  const english = shape(readFileSync(`dist${base}index.html`, "utf8"));
  for (const lang of languages) {
    const path = lang === "en" ? base : `/${lang}${base}`;
    if (!languagesOf(base).includes(lang)) {
      if (existsSync(`dist${path}index.html`)) problems.push(`${path}: built, but not listed in src/i18n/pages.mjs`);
      continue;
    }
    let html;
    try {
      html = readFileSync(`dist${path}index.html`, "utf8");
    } catch {
      problems.push(`${path}: missing`);
      continue;
    }
    const page = shape(html);
    for (const key of Object.keys(page))
      if (page[key] !== english[key]) problems.push(`${path}: ${key} differ from English\n  ${page[key]}\n  ${english[key]}`);
    if (!html.includes(`<html lang="${lang}"`)) problems.push(`${path}: not marked lang="${lang}"`);
    const prefix = lang === "en" ? "" : "/" + lang;
    const { legal } = strings[lang];
    for (const policy of ["privacy", "terms"]) {
      if (!html.includes(`href="${prefix}/${policy}/"`) || !html.includes(legal[policy]))
        problems.push(`${path}: missing localized ${policy} link`);
    }
    if (process.env.GA4_MEASUREMENT_ID) {
      for (const key of ["bannerTitle", "accept", "reject", "settings"])
        if (!legal[key] || !html.includes(legal[key])) problems.push(`${path}: missing ${key}`);
    }
    for (const [anchor] of html.matchAll(/<a\b[^>]*>/g)) {
      const href = /href="([^"]*)"/.exec(anchor)?.[1] ?? "";
      if (!href.startsWith("/") || shared.test(href) || anchor.includes("hreflang=")) continue;
      const inLanguage = lang === "en" ? !languages.some((code) => href.startsWith(`/${code}/`)) : href.startsWith(`/${lang}/`);
      if (!inLanguage) problems.push(`${path}: links to ${href}`);
    }
  }
}

// Every language has the same text as English: the same keys, none left empty, and *stars* in pairs (Text.astro).
const flat = (value, key = "") =>
  typeof value === "object" ? Object.entries(value).flatMap(([name, inner]) => flat(inner, key ? `${key}.${name}` : name)) : [[key, value]];
// Empty on purpose: a link to a guide this language lacks, and the "(in English)" note on the English page.
const empty = (lang, key) =>
  (key === "pages.home.app.guide" && !languagesOf("/guides/soundcloud-to-rekordbox/").includes(lang)) || (key === "pages.faq.files.gates.guideNote" && lang === "en");
for (const lang of languages) {
  const own = new Map(flat(strings[lang]));
  const wanted = new Map(flat(strings.en).filter(([key]) => !key.startsWith("pages.faq.") || languagesOf("/faq/").includes(lang)));
  for (const key of wanted.keys()) if (!own.has(key)) problems.push(`src/i18n/${lang}.json: missing ${key}`);
  for (const [key, text] of own) {
    if (!wanted.has(key)) problems.push(`src/i18n/${lang}.json: extra ${key}`);
    if (!text !== empty(lang, key)) problems.push(`src/i18n/${lang}.json: ${text ? "expected empty" : "empty"} ${key}`);
    if (key.startsWith("pages.") && text.split("*").length % 2 === 0) problems.push(`src/i18n/${lang}.json: unpaired * in ${key}`);
  }
}

if (problems.length) {
  console.error(`Languages check failed:\n${problems.join("\n")}`);
  process.exit(1);
}
const built = bases.reduce((sum, base) => sum + languagesOf(base).length, 0);
console.log(`Languages check: ${bases.length} pages, ${built} in all, match their English versions.`);
