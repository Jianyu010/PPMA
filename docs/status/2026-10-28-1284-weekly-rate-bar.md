- 2026-10-28 — **The Weekly lane decides a run by D4's rate, not by the first red case (#1284)**:
  `tests/scenarios/runner.py` now decides every planned (case, repeat) slot on the weekly and
  biweekly tiers instead of stopping the paid work at the first failure, so a run can report the
  bar §15 actually sets: each case is `PASS` at two of three repeats, and its report gains
  `case_verdicts`, `counted_cases`, `counted_passes`, `pass_rate` and `pass_rate_warning`. A row
  that failed a declared or D9 hard invariant carries `hard_invariant_failed` and is never
  included in `counted_passes`, whatever the rate says (§13). The stage exits 0 when every planned
  slot was decided and at least one counted case passed — or when the lane has no counted case at
  all, which runs but can never authorize a checkpoint; a lane with counted cases and none passing
  still exits 2 with `no counted case passed`. The nightly tier keeps its all-green bar and still
  stops at the first failure rather than buying more samples of a red tree. `scripts/ci_weekly_proof.py`
  still demands every row `OBSERVED_PASS`, so a checkpoint remains `NOT_AUTHORIZED` until the
  observer applies the same bar. Behaviour change: two paid Weekly executions on `4910019c`
  (`40652595351/1`, `/2`) both stopped at `apps-sender-receiver-roundtrip/receiver-only`, whose
  4-call budget the engine exhausted (`calls_used` 4 and 3 with a refused call), so the lane never
  reached a counted case.
