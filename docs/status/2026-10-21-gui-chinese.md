- 2026-10-21 — **The GUI speaks Chinese (#946)**: Settings → Language picks English or 简体中文
  (first run follows the browser; the choice is kept in the page's local storage). Every string
  the GUI writes itself goes through `t()` in `gui_assets/js/i18n.js`, keyed by its English
  text, so an untranslated string shows in English; catalogs live in `js/i18n/<code>.js`, and
  `python -m scripts.i18n_report` lists what is untranslated. Dates and numbers follow the chosen
  language. What PPMA, its models and apps write stays in the language it was written in; the
  desktop shell's own words (tray, notifications, question windows) are still English.
