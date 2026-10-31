- 2026-10-31 — **The Weekly lane publishes a report-only release-matrix verdict (#1288)**:
  `cadence-evidence.yml` gains a `release-matrix` job that needs `audit` and `candidate-inputs`,
  runs only on `main`, and is `continue-on-error` with no other job needing it, so the aggregate
  verdict is candidate evidence and never a gate. It fetches `scripts/ci_release_matrix.py` from
  the trusted main ref and `docs/specs/release-matrix-v1.json` at the candidate SHA, runs the
  reader with no receipts and no sign-offs, and uploads `report.json` as
  `release-matrix-<sha>-<run id>-<attempt>` for a year. An embedded guard refuses any report that
  is not `report_only: true`, `release_allowed: false` and bound to the candidate SHA, and the
  upload is conditioned on that guard passing, so a refused report is never published;
  `CadenceLaneTests` runs the guard's exact text against the real v1 payload and against a
  promoting, an unbound and a non-boolean report. With no evidence the two Linux rows are
  `NOT_RUN` but the required Windows sign-off is `BLOCKED`, so the published aggregate verdict is
  `BLOCKED` — absence of evidence, never a PASS. Feeding the verdict into the #527 release PR,
  the Tuesday–Thursday schedule and any release gate still need #1283, so #1288 stays open.
