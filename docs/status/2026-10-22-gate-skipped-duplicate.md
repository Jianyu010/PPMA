- 2026-10-22 — **A skipped duplicate check run no longer hides a passing one in the gate (#1219)**:
  `latest_runs` in `scripts/ci_gate.py` never lets a completed skipped run supersede a non-skipped
  run of the same name, whatever their check-run ids, so two `pull_request` workflow runs fired a
  second apart (draft→ready) cannot revoke a gate the earlier run earned; among non-skipped runs the
  newest still wins, and a check that only ever skipped still reports skipped.
