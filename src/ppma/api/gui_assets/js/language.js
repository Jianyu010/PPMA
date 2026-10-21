// Settings → Language (#946): the language of PPMA's own words on this page. What PPMA, its models
// and apps write keeps the language it was written in.

import { fill, h } from "./dom.js";
import { LANGUAGES, language, languagePinned, setLanguage, t } from "./i18n.js";

export function renderLanguage(root) {
  const pick = (code) => {
    if (code === (languagePinned() ? language() : null)) return;
    setLanguage(code);
    // Tell the desktop shell before the reload, so its tray changes now (#1042); boot says it again.
    Promise.resolve(window.ppmaShell?.setLanguage?.(code)).catch(() => {}).finally(() => window.location.reload());
  };
  const option = (code, label, sub) =>
    h(
      "label",
      { class: "choice", "data-language": code ?? "auto" },
      h("input", {
        type: "radio",
        name: "language",
        value: code ?? "auto",
        checked: (languagePinned() ? language() : null) === code,
        onchange: () => pick(code),
      }),
      h("span", {}, h("span", { class: "choice-label" }, label), sub && h("span", { class: "hint" }, sub)),
    );
  fill(
    root,
    h("p", { class: "panel-intro" }, t("The language of PPMA's own words on this page. What PPMA, your apps and models write stays in the language it was written in.")),
    h(
      "section",
      { class: "slot", role: "radiogroup", "aria-label": t("Language") },
      option(null, t("Same as this computer"), t("Follows your browser's language.")),
      LANGUAGES.map((l) => option(l.code, l.name)),
    ),
  );
}
