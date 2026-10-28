# 2026-10-28 · Performance card: provider prompt-cache usage (#1828)

## Scope and evidence

- Owner: `lh913137941`; Issue: #1828. Follow-up on the merged #1738 performance view.
- The Nightly soak report now preserves the live inference tally's provider-reported
  prompt cache **read**, **write**, and unreported-ask counters. The dashboard's
  aggregate parser validates their consistency against input tokens and live asks;
  it recomputes cache miss and hit rate instead of trusting derived JSON fields.
- The existing token cost-proxy card shows per-completed-ask cache-hit input, cache-miss
  input and model output, a proportional bar when complete, the independent cache-write
  total and explicit coverage status. The historical table adds per-night cache-hit rate.
- Legacy/partial telemetry stays `未采集`/`部分上报` rather than making up misses.
  Cassette replay `hits` are not reinterpreted as prompt-cache hits.

## Policy and verification

- No model network calls or raw prompts, answers, personal data or logs are added.
- No watchdog thresholds, metrics, release gates or `soak-perf.json` policy change.
  The three advisory indicators remain P95, tokens/ask and failed-ask rate.
- Offline checks: `tests/soak/test_metrics.py` cache edge cases,
  `dashboard/tests/test_perf.py` sanitization and correct arithmetic, `node --check`
  for the static dashboard script. Remote `make check`, OpenCode review and
  `merge-gate` must complete before merge.
- Physical acceptance still needed: a real Nightly soak with an engine that reports
  cache usage, artifact inspection, and correct GUI display, including the case where
  the provider never reports cache fields. Keep #1828 open until evidence exists.
