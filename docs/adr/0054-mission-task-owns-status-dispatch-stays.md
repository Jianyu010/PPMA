# ADR-0054: MissionTask owns mission status; DispatchStatus stays the dispatch's own

- Status: Proposed (owner decision requested by #1518; the issue is `agent/human-only`)
- Date: 2026-11-01
- Issues: #1518 (state ownership and recovery consistency checks), #1492 (Missions L/A3),
  #863 (Missions tracker), #1477 (architecture review)
- Related: ADR-0044 (Missions scoped routes, state ownership and confirmed lifecycle),
  ADR-0029 (Missions), ADR-0041 (Worker checkpoints), ARCHITECTURE.md "Managed-work authority"

## Context

The #1477 architecture review asked #1518 to settle one open question before any further protocol
expansion: should `MissionTask` subsume the dispatch status, so managed missions have one status
instead of a `DispatchStatus` beside a task lifecycle, an execution condition and an attempt
condition?

The records today each answer a different question:

- `DispatchStatus` (`queued`, `running`, `reviewing`, `completed`, `failed`, `cancelled`) answers
  how one dispatch's scheduling and the Core's staged review went. It is what `/dispatches` and the
  app-facing dispatch views read, and it exists for unmanaged dispatches too.
- `MissionTask.lifecycle` and `.execution` answer whether the continuing assignment may be started,
  resumed or ended, and what the last committed execution condition was.
- `MissionAttempt.condition` answers what one physical attempt reported, including `unknown`, which
  is deliberately not a pause and not a terminal state.
- `Worker.running` answers which dispatch a checkpoint's next review belongs to.

Collapsing them would require mapping four different state machines into one column, and the mapping
is lossy exactly where safety depends on the difference: a final dispatch does not prove a physical
stop, and an `unknown` attempt is not a failure. A migration would also have to rewrite every
committed task, attempt, dispatch and Worker record in live spaces, with no way to recover the
discarded distinctions.

Alternatives considered: make `MissionTask` the only status and derive the dispatch view from it
(rejected now: unmanaged dispatches have no task, and a derived view would hide a dispatch whose
task record is missing or unreadable); keep both but copy status from one into the other (rejected:
two writers for one fact, which is the disagreement class this ADR's companion check exists to
report); add a third "effective status" column (rejected: a third fact to keep in agreement).

## Decision

`MissionTask` is the authority for mission lifecycle, execution condition, owner epoch, revision,
scopes and the current binding. `DispatchStatus` remains the authority for dispatch scheduling, the
staged result and the Core's review outcome. Neither record copies the other's status, and no
record is migrated by this decision.

The link between them is one-way and explicit: a managed dispatch carries `mission_task_id`, and
the task's binding names that dispatch and the attempt it belongs to. The two may describe
different moments — a final dispatch beside a still possibly live attempt is a legal, observable
state — and that difference is reported, never resolved by preferring one record. Recovery
(`core.mission_control.consistency.diagnose`) enforces the linking invariants documented in
ARCHITECTURE.md, keeps locks and unknown execution on a disagreement, and never converts a final
dispatch into a stop.

Any future protocol expansion that needs a single mission status must first propose a superseding
ADR with an explicit mapping for every pair of values, a stated behavior for `unknown` and for the
unmanaged-dispatch case, and a versioned migration plan. A silent record migration is not
authorized.

## Consequences

Easier: the `/dispatches` contract and existing record schemas stay stable; unmanaged dispatches
keep working without a task record; recovery can tell a scheduling verdict from a stop; and a
disagreement is a report with an inspection action instead of a silent overwrite.

Harder: a mission's status cannot be read from `DispatchStatus` alone, so any new caller must name
which record it means. Every change to a lifecycle or execution value must update the binding in
the same commit (already enforced by `_lifecycle_record`), and the consistency check will report a
missed update instead of healing it. Consolidating the records later will be a larger migration,
not a smaller one.
