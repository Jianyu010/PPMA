- 2026-11-04 — **`ask_discipline` reads settling, and re-asks cap on any trigger (#2310)**: With
  the D9 report-only week closed and `provenance_complete` hard, the zero-cost provenance gap on
  owner-route and bookkeeping decisions is fixed by #2311's per-site `Cost().basis()` records;
  this entry records the remaining half. `ask_discipline` now treats a `ui.ask` as repeated only
  when the earlier ask was settled — its result names one of the offered options, per
  `commander/asked._picked_option` — so a free-text answer (the only answer a no-options
  question takes) leaves the question open and the product's bounded re-ask grid
  (`tests/api/test_system_asks.py`) is governed by the in-row chain cap, not flagged as a
  repeat. A same-question re-ask also extends that question's chain when its decision did not
  wake on the previous ask's outcome, so unsettled re-asks are capped on timer and event
  triggers too. All 19 #2042 safety anchors' written evidence is D9-clean.
