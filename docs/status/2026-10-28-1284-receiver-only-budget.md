- 2026-10-28 — **`receiver-only` call-budget tuning hypothesis (#1284)**: two paid Weekly
  executions on `4910019c` (`40652595351/1`, `/2`) failed the declared hard invariant
  with `calls_used` 4 and 3 against a 4-call cap. The retained summary does **not** establish
  that the driver was clean or that `CallCap.refuse` caused the failure: step, settle and
  driver evidence was not published. Raising only this case's `budget.calls` from 4 to 8
  is a bounded experiment, **not a confirmed root-cause fix or Weekly PASS**. The next
  trusted physical run must report the redacted failure category, refusal count and
  actual case verdict before this hypothesis can be accepted. The case remains
  `probation` (`counts: false`); the reserved Weekly ceiling changes from 126 to 138
  of `WEEKLY_MAX_CALLS=1500`. This changes `case_hash`, invalidating prior comparisons.
