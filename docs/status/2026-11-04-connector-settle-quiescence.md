- 2026-11-04 — **connector-calendar fake rows settle deterministically (#2319)**: every
  `wait: settled` barrier in `connector_entrypoint.py` now drains the connector's SDK outbox
  before waiting for an idle, still-headed PPMA. A queued command outcome or reconcile echo
  can no longer slip under the barrier on a loaded runner and wake PPMA after the evidence
  snapshot — the `ends_idle False` flake that red-ed three unrelated runs (#2305, #2315,
  main @ e9417586). The quiescence ordering matches the connector-smoke entrypoint (#2045),
  which has not flaked; the change is test-oracle only, no product behaviour.
