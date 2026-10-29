- 2026-10-29 — **Weekly attempts expose bounded observed inference counters without claiming release proof (#1287)**:
  `tests/scenarios/runner.py` now records allowlisted `status.json.inference.live`
  model-call and token counts in `scenario-execution.json` when present. Cache counts
  stay unknown when provider reporting is incomplete; costs remain unknown when
  any active service class has no price. Offline tests reject missing, malformed
  and symlinked status evidence and prevent copying private fields. This is
  local observation only: the trusted vote join, real three-repeat `run.json`,
  cross-runner artifact publication, five comparable green runs and physical E2E
  are still missing; performance policy stays advisory.
