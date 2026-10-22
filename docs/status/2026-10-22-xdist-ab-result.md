- 2026-10-22 — **The 1-vs-2-worker trial ran on the runner (#814)**: six green runs on
  `[self-hosted, ppma-ci]` (`main` @ `7fa0044a`) measured a median 259.7 s → 153.2 s wall
  (−41.0%) for 196.1 s → 202.6 s CPU (+3.3%) and 600.4 MB → 742.6 MB peak tree RSS (+23.7%),
  with the same test-case fingerprint in every run. The numbers are in
  `docs/plans/2026-10-22-xdist-ab-814.md` and on #814. No default worker count changed: the
  RSS condition and the adoption change stay separate decisions.
