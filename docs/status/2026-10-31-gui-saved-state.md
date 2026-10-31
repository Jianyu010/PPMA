- 2026-10-31 — **The GUI settings walk proves what its clicks saved (#1293)**:
  `tests/scenarios/shapes.py` gains a `local` predicate kind — `route` must be a key of
  `LOCAL_ROUTES` (`timezone` → `/_local/timezone`, `proactivity` → `/_local/proactivity`) and
  `path` a dotted walk into that one document, so a case can read those two owner routes and
  nothing else. `gui_browser` evaluates it after the steps, polling to a deadline because a
  preset click's `PUT` is still in flight when the step returns, records the specs in
  `case_local`, and reports an unmet read as `{"kind": "local", "predicate": …, "found": …}`.
  The weekly `settings-controls` case now pins `Asia/Shanghai` on the timezone page and picks
  the `Eager` preset, then requires `source=pinned`, `zone=Asia/Shanghai` and `level=eager` —
  state the page's own banner cannot fake. `gui_entrypoint` treats `case_local` like
  `case_ledger`: a driver that ran the case but never read the routes back is a FAIL, and the
  broken-route negative still proves its ledger shortfall because ledger predicates are
  declared and checked first. Both cases' hashes change, so the next weekly run is the current
  receipt and the case stays `probation`; language, import category and the engine choice still
  have no readable saved state, so the issue stays open.
