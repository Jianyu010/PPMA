- 2026-10-27 — **The base takes main's twenty-four commits (#773)**: while this round ran, `main`
  moved behind the base four separate times, and each move was fetched, merged and gated rather
  than assumed. Taken together: #1569's Commander mission controls, #1581's Feishu/Lark approved
  sends, #1591's fail-closed D9 invariants, #1593's `weekly-checkpoint.yml` writer, #1594's
  report-only release matrix (#1288), #1599's Windows scenario suite, #1602's D9 nightly-predicate
  retry (#1286) and #1609's "never show the old GUI after an update". The four merges were clean —
  no conflicts, 71 file-changes in total (5873 + 36 + 357 + 217 insertions) — and each one's gate
  passed on its own tree: `make check` **10065 passed** (355.43s), **10065** (353.58s), **10074**
  (353.44s) and **10083 passed, 26 skipped, 17 deselected** (361.79s) at the last, exit 0 every
  time, mypy clean over 1212 source files. The base moved on its own as well — #1604 ("route local
  ingestion and document the design") landed as `eb5fa6de` — so the sync was rebuilt on that tip
  instead of being pushed over it, and #1603's paused-download row is still in place: `local.js`'s
  `shownJob` keeps `installResumable`, and `tests/api/test_gui_preference.py` is 32 passed on the
  merged tree. The branch now contains every commit that was on `main` when the last merge was
  made: `git rev-list --left-right --count origin/main...HEAD` reads `0 228` on that merge commit
  (`0 229` with this entry's commit on top). This is a sync of the base, not a move of the base to
  `main`: integrating it into `main` remains the owner's own step.
