- 2026-10-23 — **A SQLite store whose open fails cleans up after itself (#1232)**: the constructor
  now closes the connection it opened itself before re-raising a failed setup (pragmas, WAL
  switch, schema) — an injected connection is never closed — and the failure-path `ROLLBACK` in
  `_create_schema` runs under the configured `busy_timeout` restored first, so it is not starved
  by the deadline-shortened wait the open's budget left.
