# Proactivity and the memory surface

**Discussion record, updated 2026-11-02.** Owner-requested direction; the
[Memory–Commander interface draft](../specs/memory/commander-interface.md) now proposes
publication, retrieval and recovery with diagrams. No implementation or protocol freeze.

## Requirement and reason

The owner proposes a dedicated action-status region in Memory's retrievable
surface. Commander must be able to see that work is already triggered or underway
when it reads the surface again. Other authorized retrieval consumers need the
same visibility to avoid conflicting or duplicate action proposals.

Keeping all operational information exclusively in Proactivity's private state
does not meet that requirement. Memory may expose action status without taking
over the operational state machine. Proactivity continues to track its work;
execution and delivery retain their respective authoritative owners.

## Boundary carried into the interface draft

This belongs to a dedicated Proactivity–surface interaction contract, separate
from source-event submission and its durable received acknowledgement. Do not
assume action-status publication must wait for model-based event ingestion.
Do not give consumers direct access to Memory's private tables.

The proposed distinction is authoritative operational records versus a public,
scoped action-status projection maintained through an explicit interface. The
projection must preserve the reporting owner and distinguish a reported action
state from an inferred belief. Its physical storage and publication mechanism
are not decided by this note. Standalone Memory must not require a running Linkie
Proactivity instance or import its implementation.

## Questions addressed by the draft, not accepted promises

- Who can publish which action records; how identity and lifecycle updates work.
- How publication relates to accepting, dispatching and completing an action.
- Freshness, crash recovery and reconciliation of projected versus authoritative state.
- Which reads include action status, with what visibility and revision guarantees.
- Still deferred: how independent owners coordinate claims. Reading an action-status surface alone cannot
  guarantee duplicate prevention when two actors both read before either publishes.
- How action status affects Memory trimming versus Commander context assembly;
  distinguish memory reassessment/expiry, action reconsideration and execution deadlines.

The reviewer recommendation to move operational authority outside Memory must
not be read as excluding operational visibility from Memory retrieval.

See [data ownership](../protocols/data-ownership.md) and
[submission rationale](memory-submission-design.md).
