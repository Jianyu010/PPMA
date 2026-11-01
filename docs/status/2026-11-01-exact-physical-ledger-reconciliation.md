- 2026-11-01 — **Physical metric reconciliation rejects hidden retry usage (#1287, #2054)**:
  the report-only consumer compares integer calls and tokens exactly, and USD totals with only
  a bounded four-ULP (minimum 1e-12) absolute float64 roundoff allowance. The original
  eight negative cases reject one-unit and micro-USD omissions; follow-up regression
  cases cover legitimate large-total rounding and malformed projected counters, which
  now report `invalid_measurement`. Independent provenance, real run.json cohorts and
  release activation remain unverified and BLOCKED.
