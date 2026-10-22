- 2026-10-22 — **The replay night's coalescing races hold still (#1083)**: the record/replay
  night compared every decision ID strictly, including the NOOPs that only record how a surface
  change joined a running wake (`SCHEDULING_NOOPS`); whether one is written at all, and which ID
  it takes, follows the lanes' interleaving, so under load the two takes recorded the same text at
  adjacent IDs and the night went red with no behaviour change. Those rows are now left out of the
  ledger bag, the `decisions/` state and the strict ID set. A scheduling NOOP's *slot* still moves
  every later ID, so the remaining decisions are paired by content (surface version aside, and
  including `decisions/` records the tap's snapshot missed) and renamed consistently rather than
  compared by ID; a burst is named by the events it took in for the same reason.
  The other race was the dispatch worker's report: it closes the dispatch's work record, which a
  running wake may have read as open, so the facade re-asked with the report folded in — but only
  when the report landed inside the wake's ask, which the record take's cassette writes and the
  replay's faster hits settled differently. The night now pins the answer to the time between
  wakes (its dispatch closed, no wake record due), folded under the command lock so no wake can
  start in between; a record a joined change left due is folded there instead of waiting for a
  surface change this night never makes. The facade, the scheduler and the cassette's strict
  matching are unchanged.
