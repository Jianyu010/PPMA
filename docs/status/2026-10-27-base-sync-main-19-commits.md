- 2026-10-27 — **The base takes main's nineteen commits (#773)**: `main` had moved sixteen commits
  past the base, across five merged PRs: #1569's Commander mission controls, #1581's Feishu/Lark
  approved sends, #1591's fail-closed D9 invariants in the scenario runner, #1593's
  `weekly-checkpoint.yml` writer, and #1594's report-only release matrix (#1288). Merging
  `ecca63ba` into `eb5fa6de` was clean — no conflicts, 54 files, 5873 insertions, 45 deletions —
  and the merge commit's own gate passed: `make check` **10065 passed, 26 skipped, 17 deselected**
  in 355.43s, exit 0, mypy clean over 1212 source files. Three more commits arrived on `main` while
  that gate ran (#1599's Windows scenario suite); merging `26f83a68` on top was clean as well — 6
  files, 36 insertions, 7 deletions — and its gate read the same totals in 353.58s, because those
  tests skip on this machine. The branch now contains every commit on `main`:
  `git rev-list --left-right --count origin/main...HEAD` reads `0 225` on that second merge commit
  (`0 226` with this entry's commit on top). The base moved on its own too — #1604 ("route local
  ingestion and document the design") landed as `eb5fa6de` — so the sync was rebuilt on that tip
  rather than pushed over it, and #1603's paused-download row is still in place (`local.js`'s
  `shownJob` keeps `installResumable`, and `tests/api/test_gui_preference.py` is 32 passed on the
  merged tree). This is a sync of the base, not a move of the base to `main`: integrating it into
  `main` remains the owner's own step.
