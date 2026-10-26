- 2026-10-26 — **A distilled manual trace is executable the minute it is written (#1291)**:
  `python -m tests.scenarios distill` now emits a `status: probation` draft with
  `backends: [fake]`, `implementation: automated` and
  `tests/scenarios/fake_entrypoint.py::run_case`, which replays the recorded requests and app
  events against the in-process fake profile, evaluates the draft's ledger predicates after its
  own baseline and reports `calls_used: 0`. The runner therefore observes a fresh draft as
  `OBSERVED_PASS` (or `FAIL` on divergence) instead of refusing the whole suite for a
  documented-only case, and the rehearsal refuses any non-fake backend and fails closed on an
  attempted connection. A settle step is the soak's barrier and not just an `idle` read: the
  ledger head must also stand still for three polls, so a step's own entries are always visible
  before a predicate is evaluated. A draft still cannot become live evidence: `backends: [fake]`
  keeps it out of the live rows.
