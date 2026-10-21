- 2026-10-21 — **Incremental backups detect budget-only changes (#157 B4)**: the
  snapshot fingerprint now includes budget limits, reservations and terminal/unknown
  liabilities, so periodic copies cannot be skipped merely because no Core event or
  space version advanced. No production S2 hard-cost admission is claimed.
