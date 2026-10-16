# ADR-0019: Intake and action are separate

- Status: Superseded by ADR-0026 (2026-10-16); was Accepted (2026-10-11, #71)
- Date: 2026-10-11
- Refines: ADR-0017 §1 (pipeline), ADR-0018 §7 (decide)

## Context

ADR-0017 runs `decide` as the fourth stage of the same transaction that records memory and
surface changes. ADR-0018 §7 lets an event or timer act only when the surface changed.

The founder's model of PPMA has two halves. PPMA sees something, judges it relevant, processes
it and updates the surface; all of that is internal. A separate action component watches the
surface and decides whether to poke an app or launch a dispatch.

Review of ADR-0016–0018 also found that an explicit `user.request` can stall. If it spawns no hub
(the spawn policy may score it low), §7 allows only NOOP or UPDATE_STATE, so PPMA records the
request and never acts on it. Until PR #49 it also waited on the `background` lane behind app
facts.

Chat is out of scope here. How a user talks to an agent with PPMA's memory is ADR-0020.

## Decision

1. **Two phases, both in the Epistemic Core, both committing only through `epistemic.commit`.**
   - **Intake** is ADR-0017's interpret → decompose → maintain surface. It turns triggers into
     memory and surface operations and commits them. Its only output is state; it never issues
     a command or a dispatch. `UPDATE_STATE` describes what intake did.
   - **Action** is ADR-0017's decide stage, moved into its own transaction. It reads the
     committed surface and its diff since the version it last acted on, and returns `NOOP`,
     `ISSUE_COMMAND` or `DISPATCH`. It commits the decision, the command and dispatch records
     and their hub links (ADR-0017's finalization). The Runtime delivers only after that commit.
     Action never changes memory items. To learn something, it asks (a `ui.ask` whose answer is
     an event) or dispatches, and the result comes back through intake.
2. **One reasoning entry stays.** `Deliberation.run(trigger, profile)` remains the single entry
   (ADR-0009). A new trigger variant, `SurfaceChangedTrigger`, starts the action phase; every
   other trigger starts intake. This adds a trigger, not a reasoning path.
3. **Triggering and recovery.**
   - After an intake commit that changed the surface, the Runtime queues a
     `SurfaceChangedTrigger` for that space on the lane of the originating trigger. A user's
     event is therefore acted on in the `interactive` lane.
   - One action run may cover several surface versions (five events in a second become one
     decision). Action commits a cursor, the last surface version it acted on, with its
     decision. If the surface moved after it read it, the commit is refused and action reruns
     on the newer version.
   - After a restart, action runs once over any surface versions newer than its cursor. An
     intake commit can never be left without an action pass.
   - Timer routing from ADR-0017 §1 is unchanged: command expiry, memory lifecycle and
     attention timers enter intake. A hub may also hold a committed **action timer** (a one-shot
     or recurring duty of PPMA). It enters the action phase directly.
4. **A user request always surfaces, and nothing more is special.** A `user.request` opens or
   joins a hub without consulting the spawn policy, the same way an unverified contradiction
   always surfaces (ADR-0016 §3). That is the whole rule. There is no request role, no forced
   band, no deadline and no "may not NOOP". How much attention it gets is surface policy
   (ADR-0018 §9), which can rank user-originated items first. What follows (an answer, a
   command, the user acting on the result or going quiet) arrives as ordinary events and moves
   the surface like anything else. `user.correction` is a user assertion handled by intake
   (ADR-0016 §3) and surfaces only if it changes a hub.

## Consequences

- ADR-0017 §1: the intake transaction covers three stages. Decide, finalization and timer
  intents for actions move to the action commit. The staged-overlay and stale-version rules still
  apply inside each phase.
- ADR-0018 §7's rule (no surface change ⇒ no action) now holds for every trigger. Its converse
  exception is resolved by ADR-0020, not here.
- The health-demo trace (PR #47) asks where PPMA's own proposals and recurring duties live (F2,
  F3). This ADR answers both: proposals are action-phase command state, never memory items, and
  recurring duties are action timers held by a hub.
- Cost: an acting trigger takes two commits and one extra lane hop instead of one transaction.
- Implementation order: `user.*` on the `interactive` lane (PR #49, done). The phase split comes
  with the memory implementation of ADR-0016–0018.
