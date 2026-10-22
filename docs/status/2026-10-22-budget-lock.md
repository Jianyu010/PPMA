- 2026-10-22 — **Concurrent budget processes wait instead of failing (#1078)**: opening the
  monetary budget ledger takes SQLite's write lock up front (`BEGIN IMMEDIATE`), so the busy timeout
  applies; a read-then-write upgrade failed at once with `database is locked`.
