# Round-3 coverage-gate fixes: lane `any`-rows, tag ordering, fallback verdicts (#2039)

- 2026-11-04 — **Round-3 review fixes for the required-coverage promotion gates (#2039)**:
  lane matching now mirrors `backend_applies` (an `any`-backend row is live-only, so
  the Weekly fake lane is not permanently BLOCKED); the nightly tag job lists
  `scenarios-live` in its needs, resolves the scenario receipt across attempts and
  fails closed when the lane concluded without an artifact; a non-OBSERVED_PASS
  weekly proof names no counted-case verdict, so a coverage refusal keeps its reason
  and separated verdicts through the weekly-proof fallback; the checkpoint writer
  keeps `legacy_rollout_state` fallback-valid on early blocks; and the nightly
  predicate retry is one per case, matching the r+1 reservation and the selector's
  budget table.
