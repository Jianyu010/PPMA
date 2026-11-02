# Current status

Updated 2026-11-02. This page is mutable current guidance, not a history log.

- Linkie now has a documentation-and-structure-only Git branch, `codex/linkie-transition`.
  It contains no application code, PPMA Core logic, runtime tests, build/dependency files or
  executable CI. The existing PPMA implementation remains on other branches and in history.
  See the [roadmap](linkie-roadmap.md) for the source baseline and parallel work tracks.
- Branch workflow: refactor work integrates into `codex/linkie-transition`; normal development
  continues on `main`. After refactor completion, port continuing main developments, verify a
  final cutoff and promote the Linkie tree. See [the procedure](procedures/branching-and-cutover.md)
  and [convergence ledger](migration/main-convergence.md). No main replacement is happening now.
- Agreed direction: independently usable memory; three default persistent processes
  (product host, memory service, Bridge); HyperAgent as a library. These are design
  choices, not deployed capabilities or measured results.
- The maintainer has approved concise AGENTS guidance, README navigation,
  topic-based protocols/lessons and unified history with per-change entries.
- Submission v1 is owner-accepted under [ADR-0001](adr/0001-memory-submission-v1.md).
  The owner also selected committed-memory decisions with a pre-dispatch recheck,
  accepting changes after that check; see [the bounded principle](protocols/events-and-authority.md).
  The [Memory–Commander interface draft](specs/memory/commander-interface.md) supplies
  proposed operations, fields, diagrams and failure handling, not accepted wire defaults.
  Other contract definitions, dependency matrices, ownership transitions and
  migration mechanics remain proposals. No executable Linkie gates exist yet.
- The directory scaffold is provisional and partly speculative. It must be checked
  against existing responsibilities or agreed requirements before being populated.
- Current authorization is documentation/governance work. Do not infer permission
  to implement capabilities, migrate data, publish artifacts or change PPMA rules.

Accepted design: [scenario 1, memory event submission](specs/memory/observation-submission.md),
covering durable receipt, identity-only deduplication, revisions and errors. Subsequent
scenarios cover retrieval, correction/forgetting, change subscriptions and reconciliation.
PPMA's accepted architecture remains authoritative for its existing implementation on the
source branches. Linkie must explicitly reconcile those guarantees during extraction.

The submission design uses `/api/memory/v1/submit`, one scope per instance,
source/event identity and optional item/change hints. Event-plus-attachments in
one multipart request and Memory-owned extraction are owner-agreed; JSON-only
events remain supported. The optional source-issued monotonic item-version profile
and initial PDF/JPEG attachment formats are owner-agreed. The final acceptance
retains receipts indefinitely and delegates consistent payload identity to callers;
Memory does not compare duplicate payloads. Upload limits, sensitivity marks,
authentication/source binding and wire defaults are accepted, not implemented. See
[the memory baseline](protocols/memory-service.md) and
[decision rationale](architecture/memory-submission-design.md).

Review follow-up: distinguish reception semantics from internal processing and
deployment concerns; preserve the simple sensitivity-mark approach pending a
concrete need for more. The owner requests a dedicated action-status region in
Memory retrieval. The [Proactivity–surface rationale](architecture/proactivity-surface-interaction.md)
now links to a concrete interface proposal for publication, retrieval and recovery.
Those mechanisms remain proposals; no implementation or runtime validation has occurred.
