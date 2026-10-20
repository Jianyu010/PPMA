- 2026-10-20 — **ADR-0041 accepted; Worker types and change-stating deltas (#911)**: the owner
  accepted ADR-0041 (mission Workers as transcript checkpoints, built under #910). New
  `core/workers/` holds the Worker record, partition, transcript messages and the `workers/live/`
  and `workers/track/` state keys; `core/surface/delta.py` renders a committed surface change as
  "field is now Y (was Z)", deterministic and blind to bookkeeping (confidence, counts, times).
  `PPMA_WORKERS` (default off) is read by nothing yet; no behaviour change.
