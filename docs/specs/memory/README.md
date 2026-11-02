# Memory contract scenarios

[Documentation updates](../../UPDATES.md)

| Document | When to read | Status |
|---|---|---|
| [Design rationale](../../architecture/memory-submission-design.md) | Why the envelope changed; preprocessing, versions and explanation ownership | Discussion record |
| [Observation submission](observation-submission.md) | JSON/multipart events, extraction ownership, durable receipt, identity-only dedup, revisions and errors | Owner-accepted v1 design; not implemented |
| [Scenario 2: memory retrieval and Commander interaction](commander-interface.md) | Operations, field ownership, request/response examples, errors, recovery and four diagrams; extends submission with MEM-02/04/05 and Host handoff | Interface proposal; only the stated action-consistency principle is accepted; not implemented or runtime-verified |
| [ADR-0001](../../adr/0001-memory-submission-v1.md) | Acceptance, alternatives, retention and caller responsibility for consistent event identity | Accepted decision |

Menu/detail retrieval, committed-change replay and action-status publication now have
concrete proposals in the interface draft above. Correction/forgetting and
reconciliation of related/conflicting observations remain later scenarios.
Pending-observation visibility is deferred under [#2219](https://github.com/Jianyu010/PPMA/issues/2219).

[Proactivity–surface interaction](../../architecture/proactivity-surface-interaction.md)
records the reason for a dedicated action-status region; its proposed contract is
in the interface draft, distinct from submission and pending-observation search.
