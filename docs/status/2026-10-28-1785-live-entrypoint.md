- 2026-10-28 — **Six live-row scenario cases run through a generic live entrypoint (#1785)**:
  `tests/scenarios/live_entrypoint.py::run_case` plays a case's `request`, `event`, `import` and
  `wait: settled` steps on a fresh default-path build with the row's agent, capped at the case's
  `budget.calls` and bounded by `budget.minutes`, evaluates `ledger`/`feed` predicates and writes
  the spec §7.3 evidence; it shares the soak's stand-ins and `Night` settle barrier (now with
  `apps`/`user`/`manifests`, inbox modes `first_option|dismiss|silent` and stand-in outcomes
  `executed|rejected|failed`). `core-confidence/clear-command` and `ambiguous-request`,
  `backends-same-answer/url-key-request`, `apps-sender-receiver-roundtrip/receiver-only` and
  `sender-only`, and `history-import-then-operate/synthetic-note` are `automated` (still
  `probation`); their stand-in ids now meet the contract's app-id pattern. Not yet proven live.
