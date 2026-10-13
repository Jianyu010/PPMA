# ci/

Inputs of the layered CI (ADR-0021), read by `.github/workflows/` and the Makefile.

- `suite.ref` — the `ppma-health-suite` commit whose scenarios and apps the scenario gate (tier 3)
  plays against this PPMA. Bump it deliberately, together with the golden.
- `golden/s1+s2.json` — the trace a full S1+S2 take must reproduce: commands, outcomes, dispatches,
  non-routine decisions, memory (see the suite's `scripts/scenario_trace.py`). An intended behaviour
  change re-records it in the same PR: `make scenarios-bless SUITE_DIR=<suite checkout at suite.ref>`
  (after `make install` there). Never bless a take that breaks an invariant.

The nightly also plays PPMA `main` against suite `main` with this golden, to show what bumping
`suite.ref` would change before anyone bumps it.
