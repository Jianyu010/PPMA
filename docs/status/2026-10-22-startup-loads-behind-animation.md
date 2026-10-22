- 2026-10-22 — **The startup animation has no Skip; PPMA loads behind it (#1146)**: the desktop
  shell builds the home window hidden while the startup screen plays and shows it once the page
  reports its first paint settled (`ppmaShell.pageReady`, the feed and app list both answered), or
  8 s after it loaded; `startuppreload.js` and its skip IPC are gone.
