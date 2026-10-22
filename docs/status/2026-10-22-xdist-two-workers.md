- 2026-10-22 — **The suite runs on the two tested xdist workers on Linux (#814)**: `make test`
  passes `-n 2` on the self-hosted Linux runner and only there — the count that trial measured
  (wall 259.7 s → 153.2 s, CPU +3.3%, peak tree RSS 600.4 → 742.6 MB across six green runs with
  the same test-case fingerprint) — and `pytest-xdist==3.8.0` is pinned in the dev group. `-n
  auto` stays out. Other platforms stay single-process: Windows because the hang watchdog's
  `os._exit(124)` leaves an xdist master waiting there, macOS and the rest because no trial
  measured them. The Linux runner still fails a hung test closed, and the decision and both
  limits are recorded in `docs/plans/2026-10-22-xdist-ab-814.md`.
