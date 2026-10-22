- 2026-10-22 — **The ask prefix share is measured offline (#783)**:
  `scripts/report_ask_prefix.py` plays the synthetic soak night in process on the fake agent (no
  model call) and reports, per task, the share of each repeated ask's wire text that repeats the
  start of an earlier ask of the same task — what a provider's byte-prefix cache can serve at its
  cached rate. It takes `--runs` nights and reports the median, because the night's concurrency
  changes how often a task is asked, and it compares two refs with `--before`. Run at the first
  parent of #804 and on `main`, three nights each: 11.3% before, 41.1% after (`ingest.gate`
  5.5% → 45.0%, `command.decide` 18.5% → 55.8%). It writes only lengths and ratios, never prompt
  text.
