- 2026-10-22 — **Missions reconciles the fenced epoch on revoke (#1152)**: Local task controls
  distinguish the old fenced epoch from the current committed snapshot epoch. Verified revoke
  intent references remain actionable after epoch/revision advances, stop only old-epoch attempts,
  and report their original epochs. Recovery preserves attempt ownership; missing targets remain
  unknown and block replacement. ADR-0044 and the protocol document the matching Core/Host
  commit/ACK obligations; their production wiring is still pending.
