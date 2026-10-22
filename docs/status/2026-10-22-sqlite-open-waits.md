- 2026-10-22 — **A SQLite store opening while another process writes waits instead of failing
  (#1133)**: the open path installs its busy timeout at `connect`, applies the schema inside one
  `BEGIN IMMEDIATE` (the write lock is taken through the busy handler before any schema read, not
  upgraded per autocommit statement), and retries a BUSY `journal_mode = WAL` — the switch ignores
  `busy_timeout` — with a bounded backoff instead of dropping it, so a contended first open no
  longer stays in rollback mode, where concurrent opens starved the schema statements past the
  timeout and raised `database is locked`.
