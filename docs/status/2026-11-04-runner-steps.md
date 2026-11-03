- 2026-11-04 — **Runner steps close the declarative-to-executable gap (#2040)**: the scenario
  runner now executes the previously schema-only shapes. `answer: {match, option | dismiss}`
  closes one specific pending feed question through the real `POST /_local/feed/{id}/answer` or
  `/dismiss` route (polling bounded by the remaining budget), and `parallel: [<step>, …]`
  posts its `event`/`request`/`answer` sub-steps at once, both on the generic live entrypoint's
  live and fake rows; the live entrypoint also runs the bounded waits (`wait: {seconds: n}` and
  `wait: {until: <ledger|feed predicate>, seconds?: n}` against the ledger and feed routes) and
  evaluates `order` predicates over ledger cursor order. `shapes.py` closes the `answer` and
  `parallel` step shapes, so a case that no runner can execute fails `check` instead of passing
  schema validation alone; entrypoints that cannot execute an admitted shape (the runtime row's
  `answer`/`parallel`, a live-row `wait until` on `status`, an `order` side that is not a ledger
  predicate) still decline it BLOCKED with zero spend before any build. `missions_run.run`
  writes the entrypoint's `missions.json`, `junit.xml` and `pytest.log` into the runner-given
  attempt directory, so every attempt exports the evidence its assertions used; restart
  (term/kill), engine (set/dead_url/restore) and status predicates execute on the runtime row
  (#2048), `artifact`/`upstream` on the connector row (#2050), and `local` on the GUI row
  (#1293), each refusing everything else before spending.
