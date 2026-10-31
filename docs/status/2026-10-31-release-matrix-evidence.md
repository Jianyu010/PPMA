- 2026-10-31 — **The Weekly lane publishes a report-only release-matrix verdict (#1288)**:
  `cadence-evidence.yml` gains a `release-matrix` job that needs `audit` and `candidate-inputs`,
  runs only on `main`, and is `continue-on-error` with no other job needing it, so the aggregate
  verdict is candidate evidence and never a gate. It fetches `scripts/ci_release_matrix.py` from
  the trusted main ref and `docs/specs/release-matrix-v1.json` at the candidate SHA, runs the
  reader with no receipts and no sign-offs, and uploads `release-matrix-<sha>/report.json` for a
  year. An embedded guard refuses any report that is not `report_only: true`,
  `release_allowed: false` and bound to the candidate SHA, and `CadenceLaneTests` runs that
  guard's exact text against a good report, a promoting one, an unbound one and a non-boolean
  `report_only`. With no receipt every required row is `NOT_RUN`, so the published verdict is
  `NOT_RUN` — absence of evidence, never a PASS. Feeding the verdict into the #527 release PR,
  the Tuesday–Thursday schedule and any release gate still need #1283, so #1288 stays open.
