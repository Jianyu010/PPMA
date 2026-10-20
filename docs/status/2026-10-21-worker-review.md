- 2026-10-21 — **A mission's review settles its Worker (#916)**: with `PPMA_WORKERS=on`, the
  Core reviews each mission on its Worker in its own commit: the input, the mission's report and
  a verdict (accepted, modified, rejected, and why) join the transcript, and only a mission it
  did not reject replaces the handoff note. Inputs that waited start one next mission, in ledger
  order. A transcript past 2× its base (`PPMA_WORKERS_COMPACT_AT`) is compacted onto a new base
  with the dated note; a clearance or partition change, or drift, resets it (model and trust resets wait for the roster's engine preference, ADR-0041 point 7).
  Anything that falls due while a mission runs is owed until its review, applied as retire >
  reset > compact > next mission, and counted in `workers/stats`. Keep the switch off until the
  lifecycle (#917) retires and archives Workers.
