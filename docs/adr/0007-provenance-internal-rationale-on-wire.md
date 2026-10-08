# ADR-0007: Provenance: always internal, rationale on the wire

- Status: Accepted
- Date: 2026-10-08

## Context
Full provenance in every API response is noise for apps. But the Epistemic Core *is* "what we
believe and why": corrections, forgetting, debugging and Route-B training data all need
decision→basis links.

## Decision
- Every belief, decision and command is recorded with its basis (events, statements, resources,
  model/adapter used) inside PPMA. Always.
- Wire: commands carry a one-line `rationale` and a `decision_id`. Full basis via
  `GET /decisions/{decision_id}/explain` on demand.

## Consequences
- "Why did it do that?" is answerable in any app UI (trust as a feature).
- User corrections can target the belief, not just the symptom.
