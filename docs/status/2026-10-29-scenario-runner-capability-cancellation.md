- 2026-10-29 — **A scenario run now records the session it really has and stops cleanly when
  cancelled (#1286 §13)**: `tests/scenarios/runner.py` puts the `scripts/ci_capability_probe.py`
  record in the receipt as `capabilities` (platform, session, display proof, method, `probed_at`),
  and `--verify-runner` refuses a run pinned to `--platform` the probe cannot confirm before any
  child or model call (`runner_verified` is `true` only then). `SIGTERM`/`SIGINT` — installed by
  `tests/scenarios/__main__.py` — stop the run before the next attempt, keep the attempts already
  observed, record `cancelled` and the skipped slots, and always exit non-zero. The weekly lane
  passes `--verify-runner` on both its live and fake executions. Tests:
  `tests/scenarios/test_runner.py` covers the recorded-but-not-enforced default, a mismatched and
  an unknown platform, a confirmed one, cancellation before the first attempt, between attempts
  and after the last slot.
