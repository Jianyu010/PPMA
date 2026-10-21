// The desktop shell's language (#1042): the one the owner picked in the GUI (Settings → Language,
// #946), else this computer's. Every string the shell writes itself goes through `t`, keyed by its
// English text as in the GUI's js/i18n.js: whole sentences with {placeholders}, English when a
// key has no translation. Text from PPMA, its models and apps is never translated here.
//
// The page keeps its pick in localStorage, which the main process cannot read, so the page reports
// it over the preload bridge (`ppmaShell.setLanguage`) at boot. The shell keeps it in
// ~/.local/share/ppma-desktop/language.json (0600, folder 0700), so the tray speaks it before any
// window opens. No pick (null) follows the system, as the page does.
//
// Plain node: no Electron here, so it is tested by tests/api/test_desktop_i18n.py.

"use strict";

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const zh = require("./i18n-zh");

const LANGUAGES = ["en", "zh"];
const CATALOGS = { zh };
const DEFAULT_FILE = process.env.PPMA_LANGUAGE_PATH
  || path.join(os.homedir(), ".local", "share", "ppma-desktop", "language.json");

let current = "en";

/** The first of `tags` (BCP 47, most preferred first) the shell speaks; English otherwise. */
function fromSystem(tags) {
  for (const tag of tags ?? []) {
    const code = String(tag ?? "").toLowerCase().split(/[-_]/)[0];
    if (LANGUAGES.includes(code)) return code;
  }
  return "en";
}

/** The owner's pick ("en", "zh") kept in `file`, or null (follow the system). */
function readPick(file = DEFAULT_FILE) {
  try {
    const found = JSON.parse(fs.readFileSync(file, "utf8"));
    return found && LANGUAGES.includes(found.language) ? found.language : null;
  } catch {
    return null;
  }
}

/** Keep the pick (null: follow the system again). */
function writePick(pick, file = DEFAULT_FILE) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const temp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(temp, JSON.stringify({ language: LANGUAGES.includes(pick) ? pick : null }), { mode: 0o600 });
  fs.renameSync(temp, file);
}

/** Speak `code` from now on ("en" for anything the shell doesn't speak); returns it. */
function use(code) {
  current = LANGUAGES.includes(code) ? code : "en";
  return current;
}

/** The shell's language code ("en" or "zh"). */
function language() {
  return current;
}

// Chinese sets a space between Han characters and Latin letters or digits, as the GUI does: the
// catalog already has them; a filled-in value gets one where it meets the sentence around it.
const HAN = /[㐀-鿿]/;
const LATIN = /[A-Za-z0-9]/;
function gap(left, right) {
  if (current !== "zh" || !left || !right) return "";
  const a = left.at(-1);
  const b = right[0];
  return (HAN.test(a) && LATIN.test(b)) || (LATIN.test(a) && HAN.test(b)) ? " " : "";
}

/** `text` in the shell's language, with {name} placeholders filled from `vars`. */
function t(text, vars) {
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
function tn(n, one, other, vars = {}) {
  return t(n === 1 ? one : other, { n, ...vars });
}

/** The `lang` attribute for a page the shell writes. */
function htmlLang() {
  return current === "zh" ? "zh-CN" : "en";
}

module.exports = { DEFAULT_FILE, LANGUAGES, fromSystem, htmlLang, language, readPick, t, tn, use, writePick };
