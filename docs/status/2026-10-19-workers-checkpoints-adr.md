- 2026-10-19 — **ADR-0041 proposed: Workers are checkpoints, not live sessions (#786)**: one
  Worker per exact work ID keeps an append-only transcript (a base surface, then change-stating
  committed deltas, inputs, reports and the Core's verdicts), replayed in a fresh call so it gets
  a session's cache hits as data; compacted in batches, one mission at a time per Worker. Nothing
  is built yet.
