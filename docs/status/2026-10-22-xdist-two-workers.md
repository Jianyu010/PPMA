- 2026-10-22 — **The suite runs on the two tested xdist workers (#814)**: `make test` passes
  `-n 2`, the count the self-hosted trial measured (wall 259.7 s → 153.2 s, CPU +3.3%, peak tree
  RSS 600.4 → 742.6 MB across six green runs with the same test-case fingerprint), and
  `pytest-xdist==3.8.0` is pinned in the dev group. `-n auto` stays out, and local `make check`
  and the required CI `check` run the same count (ADR-0010). The Linux runner still fails a hung
  test closed under xdist; on Windows the watchdog's `os._exit(124)` leaves the master waiting,
  recorded in `docs/plans/2026-10-22-xdist-ab-814.md`.
