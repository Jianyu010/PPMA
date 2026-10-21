- 2026-10-21 — **The gate no longer crashes on a queued check run (#1019)**: `ci_gate.py` orders
  the runs of one check by GitHub's check run `id` (`latest_runs`), so a queued re-run of a green
  check keeps tier 1 pending ("`check` is still queued") instead of raising `TypeError`, and a
  run that has not started is never read as having run before the PR's base changed (#1021).
