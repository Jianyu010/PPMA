- 2026-10-27 — **An update never shows the old GUI (#1079)**: `/app/` is served with
  `Cache-Control: no-cache` (revalidated, 304 when unchanged), and the desktop shell clears its HTTP
  and code caches before loading `/app/` when the installed build (`desktop.json`'s install record or
  the shell's version) differs from the one in userData's `gui-build.json` (`desktop/guicache.js`).
