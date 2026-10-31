- 2026-10-31 — **Weekly refusal diagnostics prioritize counted failures (#1284)**: the
  authenticated Weekly proof lists failing active cases before probation cases in its bounded
  no-counted-pass reason, even when probation rows appear first. A zero-network regression
  fixture covers three failing probation cases preceding one failing active case. This changes
  diagnostic ordering only; BLOCKED verdicts and release authorization remain unchanged.
