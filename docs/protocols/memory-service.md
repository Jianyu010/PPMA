# Memory service boundary

**Status: proposed architectural baseline, 2026-11-01; awaiting explicit lock-in.**
The submission subset is now owner-accepted under [ADR-0001](../adr/0001-memory-submission-v1.md)
and the [v1 design](../specs/memory/observation-submission.md). Broader architectural
rules remain proposed; acceptance does not imply implementation.

- Memory is independently usable by Linkie or DM. They share packages, not state;
  the initial instance owns one scope, with authenticated consumers/sources.
- Memory owns receipt processing, memory reconciliation, commit validation,
  retrieval and internal provenance. The host owns product admission/routing.
- Owner-agreed attachment direction (2026-11-02): callers send original file bytes
  with the event in one multipart submission; Memory owns asynchronous extraction.
  One durable receipt covers the event and all files. Hosts resolve source access;
  Memory does not depend on caller-local paths or app-specific resource fetching.
  JSON-only submission remains available. Initial PDF/JPEG formats and wire limits
  are defined in the accepted submission specification.
- Submitted events are evidence, not commands to change arbitrary memory records.
  Optional source change hints improve interpretation but cannot authorize mutation.
- Durable receipt transfers processing responsibility without implying completion
  or a surface change. Retrieval remains asynchronous and committed-state only.
- Source/event identity establishes retry deduplication. Source/item identity
  establishes object association. Neither event IDs nor reception time proves
  source order; optional producer versions and internal memory revisions differ.
- Deduplication uses the key alone, without payload comparison or conflict errors.
  The caller owns consistent identity reuse. Memory retains receipts indefinitely;
  an authorized repeat key returns its original receipt and creates no new work.
- Connector normalizes explicit source changes; it does not infer them from history.
  Backend persists event identity for retry-safe delivery. Upstream layers fill
  a complete observation_time/observation_party pair when no time attribution
  exists. Memory requires event_time or that complete pair, preserves both when
  supplied, and independently records event_receive_time. It never fabricates
  occurrence time or upstream observation attribution.
- Memory commit validation is the sole writer of authoritative memory. Reads do
  not mutate; skeleton data remains private. Public origin summaries are bounded
  projections, not an exposed graph.
- Missions receives Commander-controlled work and context, not a memory client.
  Proactivity/backend owns explaining actions; memory explains item origin only
  through the agreed public projection.
- Product self-evolution (filters, installed apps, policy changes) stays outside
  memory. Memory's own maintenance does not become an alternate product control path.
- A replacement implementation must preserve observable receipt, deduplication,
  authorization, revision and failure semantics and pass the eventual conformance kit.

Rationale and internal implications: [memory submission design](../architecture/memory-submission-design.md).
The [Memory–Commander interface draft](../specs/memory/commander-interface.md)
proposes menu/details, context revalidation, committed-change replay and explicit
action-status publication. It preserves this submission subset and does not make
Memory the operational owner of actions. Its new wire shapes remain proposals.
Submission wire defaults are accepted in ADR-0001. This does not accept unrelated
package matrices or the remaining architecture, or authorize migration/implementation.
