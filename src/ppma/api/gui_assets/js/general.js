// Settings → General (#1314): what is set once and rarely changed (Timezone, Language, Privacy,
// Notifications) and About PPMA. Each row opens its own sheet, whose back button returns here.

import { h, icon } from "./dom.js";
import { language, t } from "./i18n.js";

const LANGUAGES_SUB = "English · 简体中文";

/** One settings row: icon tile, title, subtitle, chevron. The menu and General share its look. */
export function settingsItem(iconName, label, sub, onclick, role = null) {
  return h(
    "button",
    { class: "menu-item", type: "button", role, onclick },
    h("span", { class: "menu-icon" }, icon(iconName, 18)),
    h("span", {}, h("span", { class: "menu-label" }, label), h("span", { class: "menu-sub" }, sub)),
    icon("chevron", 16),
  );
}

/** `open(page)` opens a sheet; Notifications is listed only where the desktop shell can check it. */
export function renderGeneral(root, { open, notifications }) {
  root.append(
    h(
      "nav",
      { class: "slot settings-list", "aria-label": t("General") },
      settingsItem("clock", t("Timezone"), t("The time PPMA writes in"), () => open("timezone")),
      // Named in both languages, so whoever lands in the wrong one can still find the way back.
      settingsItem("globe", language() === "en" ? "Language · 语言" : `${t("Language")} · Language`, LANGUAGES_SUB, () => open("language")),
      settingsItem("shield", t("Privacy"), t("What apps and engines may see"), () => open("privacy")),
      settingsItem("spark", t("Performance profiling"), t("PPMA's own steps, off by default"), () => open("profiling")),
      notifications && settingsItem("bell", t("Notifications"), t("Check that PPMA can reach you"), () => open("notifications")),
      settingsItem("info", t("About PPMA"), t("Version, for bug reports"), () => open("about")),
    ),
  );
}
