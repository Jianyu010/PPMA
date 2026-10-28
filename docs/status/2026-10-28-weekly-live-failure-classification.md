- 2026-10-28 — **Weekly live failures carry an allowlisted diagnostic code (#1284)**: When a
  real scenario's declared hard assertion fails, the entrypoint now emits only a bounded category
  (step, settle, driver, model-cap refusal or exceeded cap). The runner validates this enum before
  placing it in the redacted Weekly receipt; raw app/model text and secrets remain private. This
  is diagnostic only: a failing case still blocks soak, live and the rollback checkpoint.
