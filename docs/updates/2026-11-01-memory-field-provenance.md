- 2026-11-01 — Clarified [submission field ownership](specs/memory/observation-submission.md):
  backend-stable event identity, connector normalization of explicit change labels,
  required upstream event_time with first-missing-layer fallback and independent
  memory event_receive_time. Recorded [rationale](architecture/memory-submission-design.md)
  and updated the [memory boundary](protocols/memory-service.md). No connector-side
  semantic inference, timestamp repair by memory or implementation is introduced.
