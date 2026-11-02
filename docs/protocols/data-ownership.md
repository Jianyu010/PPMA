# Authoritative data ownership

**Status: proposed architecture, not accepted or implemented.** No migration or implementation is authorized by this document.

| Owner | Authoritative state | Intended write boundary |
|---|---|---|
| Backend | Ingress journal, grants, routes, delivery records, calibrated emission policy | `ppma/backend/state/commit/` |
| Memory | Claims/hypotheses, evidence, memory provenance and revisions | `ppma/memory/backend/data/commit/` |
| Memory processing | Queue, ingestion checkpoints, recovery progress | Memory-data commit boundary, through typed processing operations |
| Proactivity | Acts, plans, decision provenance, completion criteria, command intents | `ppma/proactivity/backend/state/commit/` |
| Missions | Execution attempts, mailbox, checkpoints, execution evidence | `ppma/missions/backend/state/commit/` |
| Bridge | Links, connector operational records, receipts and credential references | `connector/backend/state/commit/`; secrets through vault interfaces |
| HyperAgent | Per-instance adapter sessions, usage, replay and process handles | Private adapter/session operations; no business-state authority |

Each unit owns its schema, migrations and repositories. No cross-owner SQL,
shared ORM objects, writable database files or generic storage-key APIs. Even
read-only access must use the owner's scoped API. Database files belong in runtime
data directories, not this source tree. UI preferences and dashboard caches are
local state, never authoritative substitutes for product records.

Private operational state can advance without a memory model call. Missions may
report execution completion but cannot declare an act fulfilled, create grants
or directly change memory. Proactivity validates completion evidence; memory
reconciles resulting knowledge. Source observations retain provenance and do not
become accepted beliefs merely by entering a journal.

Facts/acts surfaces and the skeleton are read projections over owned records,
with typed references and explicit revision/freshness information. A materialized
projection is rebuildable, not another writable source of truth. Coordinated
backup/restore and cross-owner consistency require designed protocols, not an
assumption that separate commits are one transaction.

Owner clarification, 2026-11-02: keeping operational authority in Proactivity and
execution owners does not exclude action status from Memory retrieval. A dedicated
surface region should expose work already triggered or underway to authorized
readers. Publication, freshness and recovery now have a
[concrete interface proposal](../specs/memory/commander-interface.md); cross-owner
claim coordination remains deferred. See the
[Proactivity–surface rationale](../architecture/proactivity-surface-interaction.md).
