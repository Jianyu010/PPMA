- 2026-11-01 — **Physical metric reconciliation rejects hidden retry usage (#1287, #2054)**:
  the report-only consumer compares integer calls and tokens exactly, and USD totals with only
  a fixed 1e-12 absolute roundoff allowance. Eight offline negative cases cover one-unit
  discrepancies at large volumes and micro-USD omissions; independent provenance, real
  run.json cohorts and release activation remain unverified and BLOCKED.
