- 2026-10-24 — **One reply, one comparison and one download run at the same time (#773 §20 I05)**:
  the three streams of the optional local flow are now driven together in one loop instead of each
  on its own. While an install job is downloading and a shadow comparison is blocked inside the
  local engine, two owner questions are answered by the API — the first drawing the comparison, the
  second offered a pair and skipped as busy — and both replies come back with the download and the
  comparison still in flight, so neither is on the reply's path. The bounds are read from the
  records rather than from a clock: one physical local send, one `busy_skips`, one refused second
  install ("already running", not queued), and one download of the pinned model once the walk
  reaches `ready_unprofiled`.
