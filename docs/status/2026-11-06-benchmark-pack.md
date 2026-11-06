# Status 2026-11-06 — M6 benchmark workload pack (#2061)

- 2026-11-06 — **The M6 benchmark workload pack (#2061)**: the new
  `performance-task-pack` scenario holds the representative benchmark cases —
  the fixed short answer and its warm prompt-cache sibling (the nightly
  `short-task-performance-pack` cases, three repeats on the pinned main row),
  the confirmed-action, imported-history-answer and mission-review weekly
  cohorts (three repeats each), and the sustained-request-load row:
  a declared 48-request burst at concurrency 6 with 24 Linux `/proc` resource
  samples, recorded by the new `benchmark_entrypoint.py` into the attempt's
  `load-report.json` (nearest-rank P95, throughput, queue delay, signed RSS
  growth, idle-CPU fraction). Exact seeded facts gate every answer — a
  truncated or skipped answer fails its predicates and can never earn a
  cheaper best; cache/retry costs and pins ride #2052's measurement join
  unchanged, and the tail/resource metrics stay explicitly NO_BASELINE at the
  measurement-payload layer until the M4 vocabulary extends (#2054). The
  nightly live minute cap moves 45 -> 60 by owner decision 2026-11-06 (relayed by the
  M6 orchestrator, flagged prominently in the PR; the same pattern as the fake budget's
  45 -> 120 -> 140): at 45 minutes no arrangement holds the pack, the retained anchors and
  the impact selection's shadow pool — the pack is exactly reserved at 60. It is a one-time,
  recorded exception to §17.3's "never raise the cap", noted in the spec. The two pack
  cases are born `active` under a second PR-flagged exception (review F8): the pack
  validator requires active pack cases, while every other live row case still lands
  probation — relaxing the validator would reverse reviewed finding F15 (#2039), so the
  exception is recorded in the case files, the PR body and here. The trusted metric
  evidence feeds #2053
  from the Weekly lane's rerun (the join and the producer envelope accept the
  weekly-tier report); the nightly run holds the daily functional bar. `tests/ci/
  test_ci_benchmark_pack.py` proves a controlled slowdown (wall +50%) and
  token inflation (output +30%) through the #2052 join yield the expected
  FAIL/critical input for #2054's unchanged consumer, a >20% comparable token
  drop lands in completeness review, and a cohort with a skipped measurement
  can never seed a best.
