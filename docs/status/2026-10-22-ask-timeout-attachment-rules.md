- 2026-10-22 — **The ask timeout and attachment rules are written down (#601)**: one ask has one
  wall budget (`AskBudget.max_seconds`, 120 s unless the request sets one), which its retries,
  backoff and shape re-ask share; a spent budget is permanent (`BudgetExhaustedError`), so the
  lane's two attempts cover only a transient failure and no ask exceeds its own budget. What adds
  up is the number of asks — a photo's gate, extract and jurisdiction each get one — so the
  budget bounds one ask, not the wait for one meal. §13.3 and the prompts doc now name which asks
  carry an event's bytes: gate, extract, `ingest.intake` and batch extract, never jurisdiction or
  a burst. Two tests lock that boundary. The 9-minute photo meal is not reproduced offline; a live
  run on a provisioned machine remains.
