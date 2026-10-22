// The interface language (#946). Every string the page writes itself goes through `t`, keyed by
// its English text: a string with no translation shows in English, so a feature never waits for
// one. Text from PPMA, its models and apps is never translated here; it shows as it came.
//
// Keys are whole sentences with {placeholders}, never fragments glued together, so a language can
// put words in its own order. Catalogs live in i18n/<code>.js; scripts/i18n_report.py lists what
// is untranslated.

import zh from "./i18n/zh.js";

export const LANGUAGES = [
  { code: "en", name: "English" },
  { code: "zh", name: "简体中文" },
];

const CATALOGS = { zh };
const KEY = "ppma.language";

function stored() {
  try {
    return window.localStorage?.getItem(KEY) ?? null;
  } catch {
    return null; // private windows and test stubs may refuse storage
  }
}

/** The browser's own languages, most preferred first. */
function browserLanguages() {
  const nav = globalThis.navigator;
  return (nav?.languages?.length ? nav.languages : [nav?.language]).filter(Boolean);
}

/** The first browser language PPMA speaks; English otherwise. */
function fromBrowser() {
  for (const tag of browserLanguages()) {
    const code = String(tag).toLowerCase().split("-")[0];
    if (LANGUAGES.some((l) => l.code === code)) return code;
  }
  return "en";
}

const chosen = stored();
let current = LANGUAGES.some((l) => l.code === chosen) ? chosen : fromBrowser();

/** The interface language's code ("en" or "zh"). */
export function language() {
  return current;
}

/** Whether the owner picked the language, or it follows the browser. */
export function languagePinned() {
  return LANGUAGES.some((l) => l.code === stored());
}

/** Remember `code` (null: follow the browser again). The caller reloads the page. */
export function setLanguage(code) {
  try {
    if (code) window.localStorage?.setItem(KEY, code);
    else window.localStorage?.removeItem(KEY);
  } catch {
    // Unsaved, it still applies to this page.
  }
  current = code ?? fromBrowser();
}

/**
 * The BCP 47 tag for `Intl` and `lang=`: undefined keeps the browser's own locale, only when its
 * first language is the chosen one's (en-GB keeps its date order); "en" otherwise, since Intl
 * follows the first language, not any English further down the list.
 */
export function locale() {
  if (current === "zh") return "zh-CN";
  return /^en\b/i.test(browserLanguages()[0] ?? "") ? undefined : "en";
}

// Chinese sets a space between Han characters and Latin letters or digits ("连接 Gmail"). The
// catalogs already do; a filled-in value gets one where it meets the sentence around it.
const HAN = /[\u3400-\u9fff]/;
const LATIN = /[A-Za-z0-9]/;
function gap(left, right) {
  if (current !== "zh" || !left || !right) return "";
  const a = left.at(-1);
  const b = right[0];
  return (HAN.test(a) && LATIN.test(b)) || (LATIN.test(a) && HAN.test(b)) ? " " : "";
}

/** `text` in the interface language, with {name} placeholders filled from `vars`. */
export function t(text, vars) {
  const translated = CATALOGS[current]?.[text] ?? text;
  if (!vars) return translated;
  let out = "";
  for (const piece of translated.split(/(\{\w+\})/)) {
    const name = /^\{(\w+)\}$/.exec(piece)?.[1];
    const value = name && name in vars ? String(vars[name]) : piece;
    out += gap(out, value) + value;
  }
  return out;
}

/** `t` for a count: `one` when `n` is 1, else `other`; both are keys, and {n} is filled in. */
export function tn(n, one, other, vars = {}) {
  return t(n === 1 ? one : other, { n, ...vars });
}

/**
 * `t` for a sentence with elements inside it: returns the pieces to pass to `h`, with each
 * {name} replaced by `parts[name]` (a node or text), e.g.
 * `h("p", {}, ...tx("Open {link} to fix it.", { link: h("a", {}, t("Privacy")) }))`.
 */
export function tx(text, parts) {
  return t(text)
    .split(/(\{\w+\})/)
    .filter((piece) => piece !== "")
    .map((piece) => {
      const name = /^\{(\w+)\}$/.exec(piece)?.[1];
      return name && name in parts ? parts[name] : piece;
    });
}

/**
 * "Calendar, Diet and Mail" (`word` "and" or "or"); other languages join as their grammar does
 * ("日历、饮食和邮件").
 */
export function listOf(items, word = "and") {
  if (items.length <= 1) return items.join("");
  if (current !== "en") {
    try {
      const parts = new Intl.ListFormat(locale(), { type: word === "or" ? "disjunction" : "conjunction" }).formatToParts(items);
      return parts.reduce((out, part) => out + gap(out, part.value) + part.value, "");
    } catch {
      // An engine without ListFormat: the English shape below still reads.
    }
  }
  return `${items.slice(0, -1).join(", ")} ${word} ${items.at(-1)}`;
}
