- 2026-11-01 — **Physical metric reconciliation rejects hidden retry usage (#1287, #2054)**:
  the report-only consumer compares integer calls and tokens exactly, and USD totals with only
  an attempt-count-bounded (minimum 1e-12) absolute float64 roundoff allowance,
  using `math.fsum` over at most 200 paid attempts. Offline cases reject one-unit
  and micro-USD omissions while accepting legitimate 100-attempt float summation;
  malformed projected or declared counters report `invalid_measurement`. Independent provenance, real run.json cohorts and
  release activation remain unverified and BLOCKED.
