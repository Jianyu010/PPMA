- 2026-10-27 — **Busy scoped buttons say they are busy (#1507)**: Save, Test connection and Read
  again buttons with a scoped `aria-label` now switch it to the busy name ("Saving the main
  agent…", "Reading again: <file>…", in en and zh) and set `aria-busy` while they run, through
  `busyName` in `gui_assets/js/pending.js`.
