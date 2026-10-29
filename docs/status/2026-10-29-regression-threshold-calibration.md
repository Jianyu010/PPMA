- 2026-10-29 — **A noisy latency bar and an uncalibrated resource counter now judge themselves
  from measured evidence (#1287)**: `scripts/ci_regression_metrics.py` compares a latency metric
  whose historical MAD exceeds 5% of its median against a threshold tuned from that variance
  (three MADs, never below 5%), reported as `threshold_percent`, and compares a resource counter
  against `median + 3 × MAD` from its five green runs, reported as `limit`. `NOISY` and
  `UNCALIBRATED` are no longer produced for a metric with a baseline; the scenario Markdown keeps
  `Not judged:` only for metrics without one. Everything stays advisory until #1283 decides
  policy. Tests: `tests/test_ci_regression_metrics.py` covers the tuned bar, the calibrated
  limit, a stable latency that keeps the 5% bar, and the Markdown no longer setting calibrated
  resources aside. Critical escalation is measured from the bar that raised the warning — 20% of
  a calibrated resource limit past it, or 20% past a tuned latency bar — because escalating on
  the raw delta made `WARN` unreachable for any bar above 20%; the default 5% bar keeps the
  historical 20-point rule (`_escalates`, PR #2004 F1).
