- 2026-10-21 — **The desktop app speaks the GUI's language (#1042)**: the tray, the notifications
  the shell composes, question windows, the startup screen and native dialogs follow Settings →
  Language. The page reports the pick over `ppmaShell.setLanguage`; the shell keeps it in
  `~/.local/share/ppma-desktop/language.json`, so the tray is right before a window opens, and
  follows the system when nothing was picked. Strings go through `desktop/i18n.js`'s `t()`,
  keyed by English as in the GUI; the Chinese is `desktop/i18n-zh.js`. PPMA's, models' and apps'
  words are shown as they came; English is unchanged.
