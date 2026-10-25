- 2026-10-25 — **An entry leaving the surface no longer rebuilds its cached base (#1387)**: the
  stable layout appends `{"id": …, "removed": true}` and keeps the old line until a flush (a
  quarter of the base, or rent or buy). Every stable-layout ask (full-surface intake and
  jurisdiction, unsliced trim, decide, whole exit check) counts the carried ids in its labels
  (ADR-0033). Measured cause: 23 of 33 rebases were departures (#1380). Part of #677.
