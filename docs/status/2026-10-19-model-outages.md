- 2026-10-19 — **Model outages keep observations pending (#679)**: a configured engine's
  connection, authentication or provider failure parks its trigger while ingress keeps recording.
  Reconnection resumes with a fresh Core view; a restart uses the existing ledger recovery.
  The home dot turns orange without ripples and says it is waiting for its model. A successful
  `/models` probe no longer clears a failed generation; System-1 outages fall back to main.
