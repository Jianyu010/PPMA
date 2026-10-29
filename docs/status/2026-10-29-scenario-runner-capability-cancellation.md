- 2026-10-29 — **A scenario run now records the session it really has and stops cleanly when
  cancelled (#1286 §13)**: `tests/scenarios/runner.py` puts the `scripts/ci_capability_probe.py`
  record in the receipt as `capabilities` (platform, session, display proof, method, `probed_at`),
  and `--verify-runner` refuses a run pinned to `--platform` the probe cannot confirm before any
  child or model call (`runner_verified` is `true` only then). `SIGTERM`/`SIGINT` — installed by
  `tests/scenarios/__main__.py` — stop the run before the next attempt, keep the attempts already
  observed, record `cancelled` and the skipped slots, and always exit non-zero — including after a
  nightly first attempt asked for its retry. No lane passes the flag yet: a cadence job runs the
  *proven nightly* tarball with main's command line, so a flag added to the workflow would be
  rejected by any candidate older than it; the lane opts in once a nightly carrying the flag is
  the proven SHA. Tests: `tests/scenarios/test_runner.py` covers the recorded-but-not-enforced
  default, a mismatched and an unknown platform, a confirmed one, a probe that cannot run,
  cancellation before the first attempt, between attempts, after the last slot and before a
  nightly retry.
