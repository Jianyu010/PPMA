- 2026-11-03 — **Regression producer refuses missing attempt evidence (#1287)**: A
  probation, quarantined or retired case without an explicit `attempts: []` can no longer
  disappear from the metric baseline as presumed zero physical spend. Three offline negative
  cases cover the missing field. This does not establish a trusted all-attempt ledger, a real
  `run.json` or cross-runner archival proof; performance remains advisory.
