- 2026-11-04 — **The grounded-answer, imported-memory and correction nightly anchors exist as
  scenario content (#2041)**: `core-request-answered` and `core-corrections` join the reservoir
  (weekly floor: the nightly live minute reserve is 44 of its 45 minutes with retry included, so
  promotion to the nightly tiers awaits the M4 budget change, §13 D5), and
  `history-import-then-operate` gains `import-fact-required` while its `synthetic-note` anchor
  strengthens from "a decision happened" to "exactly one answer, decided, naming the imported
  facts the question never states". Each request anchor pins one substantive answer in the turn's
  own language — the English and Chinese rows require the seeded day, time and room verbatim —
  and each correction anchor requires the user's newer word in the next answer after a
  restatement and after the old record re-reports itself; the rule-18 user.correction flow is
  authored as documented content awaiting the correction-application step (#2040). The
  refusal side is proved offline: tests/scenarios/test_live_entrypoint.py evaluates the checked-in
  predicates against acknowledgement-only, wrong-fact, source-less, wrong-language and
  stale-correction answers and against a double or missing answer, each paired with the grounded
  control that must pass, and `request-answered-seam` runs the deterministic fake row where the
  "ok" acknowledgement is the deliberate counterexample substrate. All new cases stay probation
  pending their first trusted live receipts; no nightly budget, invariant or pytest-grid
  ownership changed.
