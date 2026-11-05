# Weekly memory-evolution, intake-filter and surface-growth scenarios (#2047)

- 2026-11-05 — **The weekly memory-edge scenario rows for #2047 are checked in (#2047)**:
  core-corrections gains `rejected-inference-not-relearned` (live: the app re-reports its
  rejected Tuesday record twice after the owner's Thursday restatement and the answer still
  carries the user's word); core-event-integrity gains `app-item-removed` (fake: an add and
  its removal both stay on the ledger with the same item id and their own provenance — the
  entry-retirement half awaits #1873 and the case says so); history-import-then-operate gains
  `overlap-import-adds-only-the-new` (live: a resumed export overlapping the first import
  closes both sessions and answers from both unique notes); the new core-intake-filters
  scenario holds `noise-held-requests-pass` and `lift-rereads-held-events` (fake through the
  reviewed `filter-hold`/`filter-hold-lift` scripts, plus live siblings — a user filter holds
  the app's pings model-free with a hold decision each, the user's question is still
  answered, and the lift reads the two held events again with an intake decision after the
  lift decision); the new core-surface-size scenario holds `oversize-trim-preserves-held-work`
  and `failed-trim-keeps-trigger` (fake through `trim-junk`/`fail-trim` — 24 bulk events cross
  the 64k-token trigger once, the pass retires the bulk while a held fix keeps withholding,
  and a pass whose ask fails for good is on record once, backs off and leaves the surface
  intact). All rows are weekly-tier probation; impact.yaml and coverage.yaml (six new
  capability bindings, #2041's two correction anchors registered) carry them; the offline
  counterexample oracles live in tests/scenarios/test_live_entrypoint.py. how: new case
  directories under tests/scenarios/, three new reviewed scripts in safety_scripts.py, no
  nightly budget spent.
