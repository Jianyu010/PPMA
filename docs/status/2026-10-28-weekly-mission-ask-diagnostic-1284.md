- 2026-10-28 — **A failed Weekly mission ask now names the engine's own error (#1284)**: the
  cadence artifact's `pytest.log` used to report only counts when the real mission ask did not
  complete, so a refused gateway, an unset key or a spend cap read as `entrypoint_failed_or_skipped`
  with no cause. `tests/scenarios/missions_observation.py` gains
  `assert_one_completed_real_ask()`, which both Weekly mission cases now use: it states the
  attempt/answered/failed counts and the harness's own `outcome` and `log` (`InferenceError: …`,
  `BudgetExhaustedError: …`) in the assertion text; an ask that raises before producing a result
  records the exception instead, so a timeout still names its cause. Nothing about the verdict
  changes — a failed or refused ask is still a failing case, never a pass — and the helper is
  covered by eleven offline tests that need no model.
