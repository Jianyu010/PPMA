- 2026-10-22 — **No home window appears while PPMA quits (#1174)**: `showWindow()` in
  `desktop/main.js` returns early while quitting, not only after a failed start, so a tray click,
  a second launch, a clicked notification or a Dock activation during the quit's grace period no
  longer shows or focuses the home window.
