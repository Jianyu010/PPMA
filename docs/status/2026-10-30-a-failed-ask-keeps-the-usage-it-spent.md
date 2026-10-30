- 2026-10-30 — **A failed mission ask keeps the usage the engine reported (#2115)**: the mission
  harness built a failed `DispatchResult` with the port's empty `Usage()`, so tokens an engine
  really spent before failing — a retried sequence that burned several attempts inside its wall
  budget included — read as free to any per-dispatch accounting, while the money ledger, which
  settles at the engine edge, disagreed. The typed failure the ask raised now carries its reported
  usage onto the result, its figures win over a rejected answer's (the error covers the whole
  retried sequence, the answer only the one reply that arrived), and a failure names no engine
  identity because `InferenceError` has none — the roster stamps `engine`/`model` afterwards. An
  unknown stays unknown rather than a measured zero, and the log says which of the two the result
  is, so "nobody said" can never be read as "nothing was spent". The note follows `calls` and the
  port's meaning of `Usage()` (review F2): a refusal made before egress says nothing, because
  nothing was sent, and an error carrying the all-zero `Usage()` says the engine reported none —
  it never claims a measured zero.
