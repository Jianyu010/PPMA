- 2026-11-04 — **Safety anchors for asking, flow, holding and command/outcome boundaries (#2042)**:
  Four new weekly fake-row scenarios — `core-asking-discipline`, `core-flow-policy`,
  `core-holding` and `commands-and-outcomes` — anchor the command/confirmation boundary
  deterministically at zero calls (D7): answered, dismissed and silent questions are asked
  exactly once, an unsettling answer re-asks at most MAX_ASKS_IN_ROW times, denied/limited/full
  clearances are checked on the real command arguments (limited removes the value argument),
  content claiming a clearance grants nothing, user-held work receives no command while reads
  and notices still flow, send and publication proposals ask the owner concretely and a
  confirmed/dismissed/cancelled confirmation sends at most once, and executed/rejected/failed
  outcomes are claimed only for what actually happened with calibrated confidence and decision
  provenance on every command. The live entrypoint gained the owner `flow` step, pinned
  manifest declarations (event sensitivity, tool effect/requires_confirmation/carries) and
  `setup.script`, a reviewed library of scripted fake agents (`tests/scenarios/safety_scripts.py`)
  lifted from the pytest grids; scripts run on the fake row only. Rehearsal tests run every case
  offline. The capability-manifest registration (coverage.yaml, #2039) is a follow-up once that
  file exists on main; the wired delivery/promotion confirmation routes (#2211) stay with the
  pytest grid.
