# Memory contract scenarios

[Documentation updates](../../UPDATES.md)

| Document | When to read | Status |
|---|---|---|
| [Design rationale](../../architecture/memory-submission-design.md) | Why the envelope changed; preprocessing, versions and explanation ownership | Discussion record |
| [Observation submission](observation-submission.md) | JSON/multipart events, extraction ownership, durable receipt, identity-only dedup, revisions and errors | Owner-accepted v1 design; not implemented |
| [ADR-0001](../../adr/0001-memory-submission-v1.md) | Acceptance, alternatives, retention and caller responsibility for consistent event identity | Accepted decision |

Following scenarios: menu/detail retrieval; correction/forgetting; committed-change
subscriptions and reconnect; reconciliation of related/conflicting observations.
Pending-observation visibility is deferred under [#2219](https://github.com/Jianyu010/PPMA/issues/2219).

Also deferred: [Proactivity–surface interaction](../../architecture/proactivity-surface-interaction.md),
including a dedicated retrievable action-status region. This is distinct from
source-event submission and from pending-observation search.
