- 2026-10-19 — **Harness trust guard groundwork (#807)**: `ClearedHarness` now checks the
  dispatch and every context sensitivity label before invoking an external `Harness`, treating
  unstamped data as sensitive and refusing without egress. Offline regression tests cover the
  guard and worker staging. This guard is not yet wired to a JiuwenSwarm transport; the Draft
  #831 does not enable a new backend or authorize remote tools.
