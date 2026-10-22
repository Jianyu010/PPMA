- 2026-10-22 — **A feed notification clicked with no window does nothing (#1180)**: after a failed
  start or during the quit grace period, `openFeedItem` in `desktop/main.js` returns once
  `showWindow()` leaves no window, as `openNotifyCheck` does, instead of throwing a TypeError in
  the main process.
