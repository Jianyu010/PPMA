# ADR-0029: Missions: scope, invariant 4 restated, and the Harness edge

- Status: Accepted (2026-10-16, owner, #334)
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
   scratch (#171). Each run has a run-attempt id in the record; once missions run outside PPMA's
   process (#164), a resume first tries to reattach to that attempt and starts a new one only
   when the old one is confirmed gone, so a restart never runs a mission twice.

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
   to and the harness reads. Delivery is at-least-once: each input carries the id of the ledger
   event it came from, the Core commits it as pending for the mission and marks it delivered on
   the harness's acknowledgement, and a resumed mission is re-sent its pending inputs, so a harness
   must ignore an id it has already seen. It is added with #170 under ADR-0028 decision 2; until
   then a mission has no inputs after it starts, and a new input means a new dispatch.

6. **The Harness edge.** A `Harness` implementation must:
   - write only inside the envelope's `workspace`;
   - stop when Missions cancels it (deadline, budget, kill) and return what it has;
   - report how it ended as one `DispatchOutcome` (`completed`, `failed`, `stopped`,
     `budget_exceeded`, `timed_out`), with usage and provenance;
   - classify its own failures as ADR-0028 says, and carry that class into the staged result: a
     `failed` ending says whether the cause was transient or permanent, so the Core can tell an
     outage from a mission that cannot succeed (a field added to `DispatchResult` with the next
     `Harness` port change).

   Budgets are enforced where the spend is visible. Missions enforces wall time and the deadline
   itself, by cancellation, so a harness that ignores them is still cut off. Token and cost
   limits are enforced per call: a harness spends only through `ask`, and HyperAgent's call policy
   (#157) refuses a call that would exceed the mission's remaining budget. A harness whose engine
   spends outside `ask` (a third-party agent with its own model access) needs live usage reports
   to be capped; until it has them it runs with a wall-time limit only, and that is said in its
   adapter. Every ending is a staged result, never an exception. On a cooperative stop the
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
- Status update (2026-10-17, #164): decision 8 is met for the one tool-using harness. With live
  Claude Code, `WorkspaceHarness` runs each mission in its own process with file tools, in an OS
  sandbox that hides PPMA's config and data dirs and allows writes only to the workspace and the
  engine's own state; the worker's deadline kills its whole process group. Containers remain
  future work.
- Status update (2026-10-28, part of #279): decision 5's mailbox now exists at the port —
  `LiveInput` with `deliver(dispatch_id, message)`, which a harness opts into by declaring
  `supports_live_input`; a plain `Harness` never gains it by having a `run`. The Host resolves a
  committed input's content and hands it to the running attempt, and the Core declares `inject`
  only when the wired harness declares the mailbox, so every other engine keeps the event pending
  for the next authorized turn (ADR-0044 §6.2). Engine adoption is slice by slice: the Claude Code
  adapter's streaming input is next.
- Status update (2026-10-28, part of #279): the Claude Code slice landed. A mission ask that
  carries a mailbox runs the CLI with `--input-format stream-json`, one user message per turn, and
  each later input is written into the same session, which keeps its input open until the `result`
  names the newest message written (measured on CLI 2.1.312: a message written one second into a
  running turn is queued behind it, and the two answers arrive in order, each naming its own
  `uuid`). `mission_harness` and both roster constructions declare the mailbox; the roster, which
  builds a harness per dispatch, forwards a delivery to the one that is running. A dispatch on
  codex or opencode declared nothing at that point and refused the input, so the Core kept it
  pending for the mission's next turn.
- Status update (2026-10-29, part of #279): the Codex slice landed, superseding the note above for
  codex. A codex mission ask that carries a mailbox runs the engine's app server instead of
  `codex exec`, and adds each later input as `turn/steer` on the running turn, which the server
  accepts only while `expectedTurnId` names the active turn and refuses once it has ended; the
  mailbox ends with `turn/completed`. opencode still declares nothing: its CLI is one-shot and its
  server's one injection point, `prompt_async`, returns before the running turn has seen anything
  and never says whether it did, so its dispatch refuses the input and the Core keeps it pending
  for the mission's next turn (ADR-0044 §6.2).
- The conformance kit (#161) gains `Harness` checks for decision 6 (workspace, cancellation,
  outcomes) when a second harness exists; `AskHarness` is the only one today.
