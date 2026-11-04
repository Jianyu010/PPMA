- 2026-11-04 — **connector fake rows settle deterministically (#2319)**: every `wait:
  settled` barrier in `connector_entrypoint.py` and `connector_smoke_entrypoint.py` now holds
  quiescence *on the same poll* that finds PPMA idle with a still ledger head: the
  connector's SDK outbox must hold nothing to flush, checked every poll, not once before
  the loop (a one-shot drain still let an enqueue-during-settle slip under the barrier —
  review F1 on #2320). A queued command outcome or reconcile echo can no longer let a
  barrier pass before its lagging flush wakes PPMA after the evidence snapshot — the
  `ends_idle False` flake that red-ed three unrelated runs (#2305, #2315, main @ e9417586).
  The probe reads a transient DB failure as not-quiescent (the settle deadline bounds the
  wait) instead of crashing the worker. Test-oracle fix only, no product behaviour.
