- 2026-10-23 — **The nightly is started from hp-laptop, and a missing night opens an issue
  (#1304)**: `nightly.yml` lost its `schedule`; `tools/ci/nightly-start.timer` dispatches it at
  18:00 UTC with `night=true` (`nightly-watch.yml` is the fallback, and neither starts a second
  run). Every hour `scripts/ci_nightly_watchdog.py check` opens one `Nightly missing (date)` issue
  when no night completed on `main` in 26 hours and none is running, and closes it when one does.
  The owner installs the timers with `sh tools/ci/install-nightly-timers` (ADR-0021 Amendment 8).
