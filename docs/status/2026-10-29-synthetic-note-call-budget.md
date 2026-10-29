- 2026-10-29 — **`synthetic-note` gets the call budget its two-operation run needs (#1284)**: the
  manual Weekly lane on candidate `81023f79` (run 40800424663) was green in every job, yet the
  checkpoint observer refused it with "weekly: a hard invariant failed; no checkpoint". One of the
  three repeats of `synthetic-note` spent its whole `budget.calls: 10` and the engine refused the
  next call (`failure_code: model_call_refused`, `within_cap` false, attempt-0017); the other two
  passed, and a single hard failure vetoes the whole checkpoint. The case imports a note, asks for
  a summary and waits for the engine to settle, so 10 calls was the edge for a live model; the
  budget is now 14 (and its nightly share still fits `NIGHTLY_CALL_BUDGET`).
