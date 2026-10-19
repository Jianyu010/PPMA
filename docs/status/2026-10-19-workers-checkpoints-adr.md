- 2026-10-19 — **ADR-0041 proposed: Workers are checkpoints, not live sessions (#786)**: one
  Worker per exact work ID holds a handoff note, the Core's verdict and a watermark on a layered
  track of committed surface deltas; missions start fresh on that data, one at a time per Worker.
  Nothing is built yet; the cache TTL and layered-delta cost are still being measured on #786.
