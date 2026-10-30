- 2026-10-30 — **Weekly memory-edge scenario content exists (#2047)**: a new
  `core-event-integrity` scenario (weekly, D7 fake row, zero calls) proves a reposted event id
  is recorded once with the first fact standing, out-of-order events keep their own
  `occurred_at`, and contradictory app facts both stay on the record; `history-import-then-operate`
  gains `duplicate-import-session-continues`. The `event` step of the reviewed entrypoints now
  accepts pinned `id`/`occurred_at` (a malformed pin blocks before any build). This is the first
  slice of #2047; corrections, filters and surface-growth cases remain.
