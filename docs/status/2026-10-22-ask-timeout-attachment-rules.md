- 2026-10-22 — **The ask timeout and attachment rules are written down (#601)**: one ask has one
  wall bound (`AskBudget.max_seconds`, 120 s by default, or its `deadline` when set), and every
  attempt gets what remains, so its retries, backoff and shape re-ask share the bound instead of
  multiplying it; a deadline may exceed 120 s and then `max_seconds` caps one attempt. A spent
  budget is permanent (`BudgetExhaustedError`), so the lane's two attempts are for an unavailable
  engine, never for a timeout. What adds up is the number of asks — a photo's gate, each extract pass (one or two if
  extract names additional categories), and jurisdiction have separate bounds — so the bound
  covers one ask, not the wait for one meal. §13.3 and
  the prompts doc now name which asks carry an event's bytes: gate, extract, `ingest.intake`,
  batch extract and the Commander, never jurisdiction, a burst or batch jurisdiction — an ask
  that shows the event without the bytes renders the resource `not attached`, and batch
  jurisdiction's chunk names no resources at all. Five tests lock the boundary. The 9-minute
  photo meal is not reproduced offline; a live run on a provisioned machine remains.
