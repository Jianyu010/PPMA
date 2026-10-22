- 2026-10-22 — **A SQLite open waits no longer than busy_timeout and rolls back a failed COMMIT
  (#1216)**: the WAL-switch retry sleeps in `_sqlite_common` now stop once their cumulative total
  would exceed the connection's configured `busy_timeout` (0 means no retry sleep; the default
  5s keeps the full ~1.6s schedule), and a schema COMMIT that fails is inside the rollback path,
  so the constructor raises with its transaction rolled back instead of leaving the connection
  mid-transaction. One deadline covers the whole open: the schema's `BEGIN IMMEDIATE` waits only
  what the retries left, so constructing a store blocks about `busy_timeout` in total.
