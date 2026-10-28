- 2026-10-28 — **Shadow equivalence tests exclude only known scheduling NOOPs (#1882)**:
  the API take and soak compare business decisions without lane-coalescing bookkeeping, using
  the Core's existing `SCHEDULING_NOOPS` set. Semantic NOOPs and real commands remain compared;
  deterministic negatives retain target changes, missing commands and duplicate commands.
