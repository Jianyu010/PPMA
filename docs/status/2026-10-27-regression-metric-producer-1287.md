- 2026-10-27 — **#1287 has a producer for the envelope its publisher accepts**: the scenario
  runner writes `scenario-execution.json` and the trusted vote layer renders one report per
  scenario, so nothing wrote the `run.json` that `scripts/ci_regression_publish.py` demands.
  `scripts/ci_regression_producer.py` now joins those per-scenario reports into that envelope,
  projecting only allowlisted fields and refusing a nightly cadence (one planned repeat), a stale
  or foreign SHA, a report from another Actions run, a non-green scenario or active case, a retry
  row counted as a fourth sample, a repeat set that is not exactly 1–3, a missing provider token
  count (never zeroed), a `cost_usd` without an identified cost model, an environment fingerprint
  with a stray key and a case pin that disagrees with its report. A validated probation,
  quarantined or retired case is omitted from the envelope rather than written with no attempts,
  and more than the publisher's 256 records is refused. It then runs the publisher's own
  `extract()` before writing, so a successful run is accepted by the publisher by construction.
  Twenty-five offline tests include one that feeds a real `render_scenario()` output through the
  producer and stages the record. Still no genuine runner, no live Nightly wiring, no authenticated
  artifact and no five-run baseline: metrics stay advisory.
