- 2026-11-01 — Replaced event_time_basis in the
  [submission contract](specs/memory/observation-submission.md) with optional
  event_time and the paired observation_time/observation_party fields. At least
  one complete branch is required; both may be supplied. Upstream fallback
  creates observation attribution, never guessed occurrence time. Updated the
  [boundary](protocols/memory-service.md) and [rationale](architecture/memory-submission-design.md).
  event_receive_time stays independently memory-assigned. Documentation only.
