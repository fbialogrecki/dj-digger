// What a translated page needs: its routes, its text, and links and screenshots in its language.
import { langOf, pathIn, ui } from "./index.mjs";
import { languagesOf } from "./pages.mjs";

const shots = import.meta.glob("../assets/screenshots/**/*.png", { eager: true, import: "default" });

// English lives at the root, so its [...lang] parameter is undefined.
export const paths = (base) => () => languagesOf(base).map((code) => ({ params: { lang: code === "en" ? undefined : code } }));

export const pageIn = (path, page) => {
  const lang = langOf(path);
  return {
    lang,
    t: ui(path).pages[page],
    to: (base) => pathIn(lang, base),
    foreign: lang === "en" ? undefined : "en", // the language of a link to a page only English has
    shot: (name) => {
      const image = shots[`../assets/screenshots/${lang === "en" ? "" : `${lang}/`}${name}.png`];
      if (!image) throw new Error(`No ${lang} screenshot ${name}`);
      return image;
    },
  };
};
