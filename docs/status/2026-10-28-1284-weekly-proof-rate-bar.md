- 2026-10-28 — **the Weekly proof reads D4's rate bar from the rows (#1284)**: `scripts/ci_weekly_proof.py`
  no longer requires every attempt row to be `OBSERVED_PASS`. It groups the lane's rows by
  `scenario_id`/`case_id`, refuses a case with a missing or duplicated `repeat` (or a row whose
  `counts` flag disagrees with its own case), and decides each case at two of three decided repeats,
  as §15 D4 sets it. The checkpoint bar is at least one counted (active, non-probation) case that
  really passed: a counted case carrying `hard_invariant_failed` on any repeat is not a counted pass
  (§13), and a probation-only lane still runs but never authorizes a rollback point. The proof
  publishes `pass_rate` (counted passes / counted cases) and `pass_rate_warning` (below 2/3) beside
  `weekly_verdict`, and refuses a receipt whose own `counted_cases`/`counted_passes`/`pass_rate`
  summary disagrees with the rows it was derived from. The zero-call fake lane keeps the all-green
  rule, since a deterministic lane has no sampling to forgive. `weekly-proof.yml`'s fail-closed
  validator accepts the two new fields and requires a rate on `OBSERVED_PASS`. `weekly_verdict`,
  `weekly_checkpoint` and every release field are unchanged: the observer still authorizes nothing.
