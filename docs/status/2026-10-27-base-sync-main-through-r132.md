- 2026-10-27 — **The base keeps up with main while it moves (#773)**: `main` advanced five times
  during this round, and each move that arrived was fetched, merged and gated rather than assumed.
  Taken together the sync took #1569's Commander mission controls, #1581's Feishu/Lark approved
  sends, #1591's fail-closed D9 invariants, #1593's `weekly-checkpoint.yml` writer, #1594's
  report-only release matrix (#1288), #1599's Windows scenario suite, #1602's D9 nightly-predicate
  retry (#1286), #1609's "never show the old GUI after an update" and #1576's candidate input
  snapshot (#1284). Every merge was clean — no conflicts — and each one's gate passed on its own
  tree: `make check` **10065 passed** (355.43s), **10065** (353.58s), **10074** (353.44s),
  **10083** (361.79s) and **10092 passed, 26 skipped, 17 deselected** (373.71s) at the last, exit 0
  every time, mypy clean over 1212 source files. The base moved on its own as well — #1604 ("route
  local ingestion and document the design") landed as `eb5fa6de` — so the sync was rebuilt on that
  tip instead of being pushed over it, and #1603's paused-download row is still in place:
  `local.js`'s `shownJob` keeps `installResumable`, and `tests/api/test_gui_preference.py` is 32
  passed on the
  merged tree. What the branch contains is `main` through `38b55bdc`; at the last fetch `main` read
  `91e9b9f7`, three commits further, so `git rev-list --left-right --count origin/main...HEAD` reads
  `3 230` on the final merge commit (`3 231` with this entry's commit on top) — main merged faster
  than a six-minute gate runs, so this entry records the readings it measured instead of claiming a
  steady "0 behind". This is a sync of the base, not a move of the base to `main`: integrating it
  into `main` remains the owner's own step.
