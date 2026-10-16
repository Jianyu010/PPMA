# ADR-0029: Missions: scope, invariant 4 restated, and the Harness edge

- Status: Proposed
- Date: 2026-10-16
- Issues: #169 (this ADR), #172 (Missions tracker), #170 (long-lived missions), #171 (mission
  state across restarts), #164 (isolation outside PPMA's process)
- Related: ADR-0014 ("dispatch" is the wire term), ADR-0026 (missions run as one `mission.run`
  ask), ADR-0028 (HyperAgent)

## Context

`src/ppma/missions/` (renamed from `agents/`) runs bounded one-shot dispatches: `sandbox` (a
private directory per dispatch), `worker` (runs the `Harness` under wall-clock, deadline, cost
and token limits; a harness exception becomes a failed result), `staging` (drops artifacts
outside the workspace). The Runtime's `dispatches` module drives the lifecycle (running →
reviewing → result submitted to the `dispatches` lane), and the Core turns the result into a
`ppma.mission_reported` event and reviews it. `Harness.run` is served by `AskHarness`: one
`mission.run` ask of the configured agent.

Planned work outgrows a helper module: missions that live for days (a watch the Core extends or
ends on evidence, #170), state that survives a restart (#171), runs isolated outside PPMA's
process (#164). Before that work starts, the edges need to be written down: what Missions owns,
what it may never do, and what a harness must guarantee.

## Decision

1. **Missions owns running a mission:** spawning and ending the run, one sandbox per mission kept
   for its lifetime, supervision over that lifetime (budget, deadline, kill), delivery of routed
   inputs to a running mission, and staging of what it proposes. A one-shot dispatch is a short
   mission. **The Core owns the mission's record.** Its authoritative state (status, envelope,
   lifetime, what was delivered) is committed by the Core like any other state (invariant 3).
   After a restart, the Runtime reads the committed records and hands each live mission's
   snapshot to Missions to resume the run; Missions keeps only its sandbox and run-local
   scratch (#171).

2. **Missions does not own** the decision to start, extend or end a mission, or the review of its
   proposals (Epistemic Core); lanes and timers (Runtime); attention (surfaces, in the Core);
   talking to agents and models (HyperAgent, through the `Harness` port only).

3. **Invariant 4, restated: missions propose, never commit.** `ppma.missions` never imports
   `ppma.core` or `ppma.storage` (import-linter). A mission gets its context as data in the
   envelope and never reads memory. Its result reaches state only through the Core's review of
   the `ppma.mission_reported` event; nothing a mission produces is authoritative.

4. **Invariant 2 kept: no side door in.** An input reaches a running mission only after the
   doorbell has recorded it, by routing rules the Core keeps (#170). An app cannot address a
   mission directly.

5. **The envelope is the starting input, and the Core decides it.** Goal, completion criteria,
   context, tool scope, budget, deadline and stop conditions come from the Core's DISPATCH
   decision; the Runtime assembles them with the sandbox path. What context may go into an
   envelope, and to which engine, is the Core's gate (flow policy, #137, #159); Missions adds
   nothing to it.

   Inputs that arrive while a mission runs (decision 4) need a second channel: the `Harness` port
   gains a typed mailbox per running mission (`deliver(mission_id, input)`), which Missions writes
   to and the harness reads. It is added with #170 under ADR-0028 decision 2; until then a
   mission has no inputs after it starts, and a new input means a new dispatch.

6. **The Harness edge.** A `Harness` implementation must:
   - write only inside the envelope's `workspace`;
   - stop when Missions cancels it (deadline, budget, kill) and return what it has;
   - report how it ended as one `DispatchOutcome` (`completed`, `failed`, `stopped`,
     `budget_exceeded`, `timed_out`), with usage and provenance;
   - classify its own failures as ADR-0028 says, and carry that class into the staged result: a
     `failed` ending says whether the cause was transient or permanent, so the Core can tell an
     outage from a mission that cannot succeed (a field added to `DispatchResult` with the next
     `Harness` port change).

   Missions enforces the budget and deadline itself as well, so a harness that ignores them is
   still cut off. Every ending is a staged result, never an exception. On a cooperative stop the
   harness returns its report and artifacts so far, marked by its outcome. On a hard kill nothing
   comes back through `run`, so the staged result holds only what Missions itself can see: the
   outcome, the workspace's artifacts and the last checkpoint the harness wrote there. Long-lived
   missions (#170) write checkpoints to the workspace for exactly this reason. The Core reviews
   either kind like any other proposal. Missions does not retry a failed mission; trying again is the Core's decision (a new
   dispatch), so there is no hidden loop.

7. **"Dispatch" stays the wire term** (ADR-0014). Whether a long-lived mission needs its own
   contract view beyond `DispatchView` is decided with #170.

8. **Isolation.** Until #164 runs missions outside PPMA's process, invariant 4 holds by import
   rules only. A tool-using third-party agent with real tools is not run in-process for real
   data before #164.

## Consequences

- `ARCHITECTURE.md`'s Missions section points here.
- Mission records are Core state: #171 adds them through `core.commit`, never a Missions-side
  store, so there is no second commit authority.
- `DispatchResult` gains a failure class (transient or permanent) with the next `Harness` port
  change; until then a `failed` mission is treated as permanent.
- #170 and #171 build on decisions 1, 4 and 6; #164 on decision 8.
- The conformance kit (#161) gains `Harness` checks for decision 6 (workspace, cancellation,
  outcomes) when a second harness exists; `AskHarness` is the only one today.
