- 2026-10-20 — **The desktop app checks that its notifications reach you (#908)**: Settings ›
  Notifications sends a test notification and asks whether you saw it; on No it opens the
  system's notification settings. A home card and the tray offer the check until you say yes (the
  answer is kept in `~/.local/share/ppma-desktop/notify-check.json`). The OS can hide PPMA's
  notifications while Electron reports them shown (#891); detecting that without asking is still
  open on #908.
