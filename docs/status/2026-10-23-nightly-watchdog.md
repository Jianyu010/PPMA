- 2026-10-23 — **The nightly starts from hp-laptop, and a missing night opens an issue (#1304)**:
  `tools/ci/nightly-start.timer` dispatches `nightly.yml` at 18:00 UTC with `night=true`; the
  workflow's own `schedule` stays as the fallback, and its new `night` job cancels a scheduled run
  when tonight's night already exists, so a night runs once. Every hour
  `scripts/ci_nightly_watchdog.py check` opens one `Nightly missing (date)` issue when no night ran
  to the end on `main` in 26 hours and none started in the last 12 is running, and closes it only
  when one completes. The owner installs the timers with `sh tools/ci/install-nightly-timers`
  (ADR-0021 Amendment 8).
