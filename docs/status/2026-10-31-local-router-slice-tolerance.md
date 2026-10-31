- 2026-10-31 — **The local router's slice test survives its own clock (#2124)**: the router stamps
  `budget.max_seconds` from a re-read clock (`local_deadline - now`), so the stamped slice is the
  window less the wall time since it was computed; the test's `pytest.approx` now allows 1 s of
  wall clock (the sibling re-stamp test's bound) instead of 25 µs, which is what had made
  `make check` red on `main`.
