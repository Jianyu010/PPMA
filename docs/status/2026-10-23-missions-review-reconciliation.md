- 2026-10-23 — **Missions reconciles terminal and retryable execution outcomes (#1152)**: Completed
  attempts no longer block later dispatches; revoke retries reuse confirmed stops and reconsider
  unknown results after snapshots advance. Snapshot updates during revocation are reconciled before
  reporting, input remains responsive during stop confirmation, and finished executor handles are
  released with bounded state and pending-result retention; overflow is surfaced explicitly.
