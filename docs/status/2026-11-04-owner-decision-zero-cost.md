- 2026-11-04 — **Owner-route and bookkeeping decisions record a zero cost (#2309)**: the D9
  report-only window closed on 2026-11-03, making `provenance_complete` hard and main red
  (`make check` failed
  `tests/scenarios/test_live_entrypoint.py::test_the_runner_judges_the_entrypoint_receipt`).
  Flow clearances, the proactivity/zone/interruption pins, filter lifts, write-scope grants
  and import bookkeeping decisions now carry `Cost().basis()` (`calls=0 in=0 out=0`) next to
  their owner/import basis, so every moved decision names what it spent — nothing, when no
  model ran.
