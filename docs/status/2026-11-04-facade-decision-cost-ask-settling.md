- 2026-11-04 — **Facade decisions record their cost, and ask discipline reads settling (#2310)**:
  The D9 invariants' report-only week closed on 2026-11-03, making `provenance_complete` hard:
  the facade's decision factory (`core/facade/commits.py`) now appends the zero-cost basis ref
  when a decision records none, so owner pins (flow clearances, write scopes, interruptions,
  timezone, proactivity, take-open, filters), import session bookkeeping and every other
  engine-less decision carry the cost provenance AGENTS.md invariant 9 requires — fixing the
  red `test_the_runner_judges_the_entrypoint_receipt` on main and the same gap in the safety
  anchors' written evidence. `ask_discipline` now treats a `ui.ask` as repeated only when the
  earlier ask was settled (its result names one of the offered options, per
  `commander/asked._picked_option`): a free-text answer — the only answer a no-options
  question takes — never settles, so the product's bounded re-ask grid
  (`tests/api/test_system_asks.py`) is governed by the in-row chain cap, not flagged as a
  repeat. All 19 #2042 safety anchors' evidence is D9-clean.
