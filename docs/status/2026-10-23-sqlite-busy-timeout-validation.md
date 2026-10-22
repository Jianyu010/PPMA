- 2026-10-23 — **A SQLite store rejects a non-finite or negative busy_timeout before it opens
  a connection (#1245)**: `SqliteStoreBase.__init__` now raises `ValueError` naming the bad
  value up front. NaN used to raise `ValueError` and infinity `OverflowError` only at the
  millisecond conversion, past the `sqlite3.connect` call and outside the cleanup try, leaking
  the connection just opened; a negative timeout silently configured no wait at all.
