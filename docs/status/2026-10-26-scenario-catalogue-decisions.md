- 2026-10-26 — **The owner decided the cadence policy, and a scenario catalogue says what to build
  (#1476, #1283)**: `docs/specs/regression-scenarios.md` §13 records D1–D11. The spec defaults
  are accepted. Fake-profile cases get their own nightly job and minute cap. The weekly runs 3
  repeats under a `WEEKLY_MAX_CALLS` cap. Twelve more default hard invariants are report-only for
  a week. Desktop and installer checks are manual on Windows first. The weekly runs Tuesday night;
  in a release week the biweekly on the candidate replaces it, with Friday releasing
  `X.(Y+1).0`. `docs/plans/2026-10-26-scenario-catalogue.md` proposes 39 scenarios and 172 cases
  with their tiers. None is built yet.
