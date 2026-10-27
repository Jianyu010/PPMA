- 2026-10-27 — **#1288 the button-by-button desktop checklist exists**: a second manual checklist,
  `core-confidence/desktop-install-and-controls`, now covers what the semester trace does not:
  installing from the candidate's own artifact on a machine with no PPMA, launching from the
  installed location, model Save/Test persistence, the essential controls, every documented hotkey,
  linking one app fixture and acting on its event, an answer that cites the fixture, upgrading over
  a previous build without forking the data directory, and uninstalling/restarting without a
  half-installed app or an unasked data wipe. It keeps the §6 shape (`Goal`/`Setup`/`Steps`/`Pass
  when`/`Fail when`) and its `case_hash` moves the row when the checklist changes. It is **not**
  bound to any v1 row: `release-matrix-v1.json` still names only `semester-long-trace` for the
  Windows/macOS manual rows, so giving the new checklist a required row is a manifest revision, not
  a tester's task — the support-claim inventory and the v1 section say so explicitly. `python -m
  tests.scenarios check` reports both checklists valid; no sign-off exists yet.
