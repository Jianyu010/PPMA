- 2026-10-23 — **The merge gate looks again before doubting a review (#1220)**:
  `scripts/ci_gate.py` looks up the review run up to twice more (1 s, then 2 s, never past the
  sweep's deadline) when GitHub lists none for a head with a clean review, and a read that times
  out or cannot connect is retried like a 5xx one (#1208). After that it fails closed as before:
  pending, never a false green.
