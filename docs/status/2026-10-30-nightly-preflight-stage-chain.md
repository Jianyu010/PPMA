- 2026-10-30 — **The nightly runs its model-free stages first and will not spend a live call after
  one of them fails (#2096)**: `check` and the fake-backend missions used to run beside `soak` and
  `live`, so a broken deterministic case was discovered only after the soak had spent up to 300
  model calls and the live tests more. A new `preflight` job needs both of them, records what they
  proved as one receipt — `stage`, `started_at`, `spent_calls` (always 0: no stage here calls a
  model), `skipped_reason` and an `artifact_digest` over the stage results — publishes it as the
  `preflight-<run>-<attempt>` artifact, and writes the stage chain into the run summary and the
  night's report. `soak` and `live` now require its success, and `report` and `tag` list it, so a
  skipped or failed preflight is a non-success stage the tag job already refuses to tag on. A stage
  that never ran reads `missing` and is `BLOCKED`, never green — distinct from a stage the owner
  turned off with `SOAK_NIGHTLY=false`, which still yields today's green `check`-only night. The
  standard's deterministic-job allowance now states the ordering and the receipt (§11.2).
