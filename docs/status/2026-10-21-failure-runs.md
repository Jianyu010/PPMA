- 2026-10-21 — **Repeated failures are one ledger run (#955)**: every failed or refused trigger
  still commits its own explainable decision, but identical failures (same space and reason, no
  30-minute gap) append `ppma.trigger_failed` only at the run's 1st, 10th, 100th, … failure, with
  `repeats` and `since` (shown on the tap's `failure`). A live install had 20,869 identical
  clearance refusals as separate events while a Gmail backlog drained.
