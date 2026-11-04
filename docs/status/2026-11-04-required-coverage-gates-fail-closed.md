# Required-coverage gates fail closed and receipts are lane-bound (#2039)

- 2026-11-04 — **Round-2 review fixes for the required-capability coverage mechanism (#2039)**:
  a scenario lane's receipt now evaluates only the capabilities whose declared
  platform/backend row that lane can prove, so a mixed live/fake manifest no longer
  reports BLOCKED on every lane; the weekly proof and the checkpoint writer require
  `required_coverage_verdict` to be exactly `PASS` on both the live and the fake lane
  receipts (a missing or null verdict is missing evidence, never a pass); the nightly
  tag job downloads the scenarios-live receipt and refuses a tag unless the receipt
  names the tagged SHA and reports PASS, with a malformed or unreadable receipt failing
  closed; `advance()` initializes `legacy_rollout_state` so a legitimate biweekly
  SKIPPED checkpoint survives the workflow fallback instead of being rewritten as
  BLOCKED; the evaluator prefers a reviewed active replacement when the inactive
  original also ran, honors a capability's declared `expected_outcome`, and
  `load_coverage` now rejects a hashless case binding, an unpinned replacement hash
  and an invalid populated performance-pack declaration.
