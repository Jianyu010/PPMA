- 2026-10-27 — **The App SDK records a command an earlier app version handled (#1725, #630)**:
  `AppRuntime.record_handled(conn, outcome)` keeps that command terminal with its saved outcome,
  inside the caller's transaction, so a redelivery re-posts the outcome (same id) and runs
  nothing. eventkit's state.json migration (`Connector._handled`) uses it instead of writing
  rows into the SDK's `commands` table.
