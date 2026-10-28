- 2026-10-28 — **`receiver-only` gets the call budget its first paid runs measured (#1284)**: the
  case's `budget.calls` moves from 4 to 8. Both paid Weekly executions of the lane on `4910019c`
  (`40652595351/1`, `/2`) failed this case's declared hard invariant with `calls_used` 4 and 3
  while every step and the driver were clean, which only `CallCap.refuse` explains: the engine
  reserves a potential shape re-ask per admitted ask, so the 3–4 calls one request takes left the
  next attempt refused, and §7.2 makes an over-budget attempt a hard invariant failure rather than
  a retryable one. The case stays `probation` (`counts: false`); the Weekly lane's reserved ceiling
  moves from 126 to 138 of `WEEKLY_MAX_CALLS=1500`. Behaviour change: the edit changes the case's
  `case_hash`, so earlier runs of this case are stale for it.
