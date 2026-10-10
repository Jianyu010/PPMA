# ADR-0019: Intake and action are separate; user requests always surface; one entrance

- Status: Proposed
- Date: 2026-10-11
- Refines: ADR-0017 §1 (pipeline), ADR-0018 §7 (decide)
- On acceptance, supersedes: ADR-0009's "two entrances" bullet (only that bullet)

## Context

ADR-0017 runs `decide` as the fourth stage of the same transaction that records memory and
surface changes. ADR-0018 §7 lets an event or timer act only when the surface changed, and
exempts chat (`/converse`), which always gets an answer.

Review of ADR-0016–0018 found that an explicit user request can stall. `user.request` arrives as
an event on `/messages`. If it spawns no hub (the spawn policy scores links to pinned goals), §7
allows only NOOP or UPDATE_STATE, so PPMA records the request and never acts on it. Any dispatch
it did start would have no originating hub, which ADR-0018 §2 assumes. Until PR #49 it also
waited on the `background` lane behind app facts.

The founder's model of PPMA has two halves. PPMA sees something, judges it relevant, processes
it and updates the surface; all of that is internal. A separate action component watches the
surface and decides whether to poke an app or launch a dispatch. User requests outrank work PPMA
starts on its own.

ADR-0009 kept two entrances because delivery differs: `/converse` streams a reply to a waiting
caller, while `/messages` ingests facts. That makes chat the one exception to invariant 2 ("all
app→PPMA traffic is events on `/messages`"). The contract already has `user.request`, an
explicit user ask that "PPMA decides what it becomes (answer, command, dispatch)". That is
what a chat turn is.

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
     request is therefore acted on in the `interactive` lane.
   - One action run may cover several surface versions (five events in a second become one
     decision). Action commits a cursor, the last surface version it acted on, with its
     decision. If the surface moved after it read it, the commit is refused and action reruns
     on the newer version.
   - After a restart, action runs once over any surface versions newer than its cursor. An
     intake commit can never be left without an action pass.
   - Timer routing from ADR-0017 §1 is unchanged: command expiry, memory lifecycle and
     attention timers enter intake. A hub may also hold a committed **action timer** (a one-shot
     or recurring duty of PPMA). It enters the action phase directly.
4. **User requests always surface.**
   - Every `user.request` opens or joins a hub with the role `request`, owed to the user. Intake
     never triages it away, and the hub-spawn policy is not consulted.
   - While the request is open, its hub stays in the top band (no decay). When several hubs
     changed, action handles request hubs first. Work PPMA starts on its own always waits behind
     the user's requests.
   - Action may not return `NOOP` for an open request. It answers, issues a command, dispatches,
     or asks a clarifying `ui.ask`. A dispatch it launches links to the request hub.
   - The hub resolves when the request is answered or its dispatch result is delivered.
   - `user.correction` is not a request. It is a user assertion handled by intake (ADR-0016 §3)
     and surfaces only if it changes a hub.

   With this, every trigger follows ADR-0018 §7's rule (no surface change ⇒ no action), and the
   converse exception is removed.
5. **One entrance.** Chat folds into `/messages`:
   - A chat turn is a `user.request` event with a `correlation_id`.
   - The reply is a `ppma.reply` event targeted at the requesting app on `/stream`, recorded in
     the ledger and carrying `decision_id`. Optional `ppma.reply_delta` frames stream the text
     first; they are not recorded and not resumable. Commands issued for the request travel on
     `/stream` as today.
   - Invariant 2 then holds with no exception.

   Exact type names and payloads are set by the contract PR. The change is additive first: add
   `ppma.reply` and mark `/converse` deprecated. Removing `/converse` and the `converse.*` frames
   later is a breaking change: a MINOR bump in 0.x with a CHANGELOG entry (AGENTS.md §6). This
   is built after the Route A demo (2026-10-16); the demo uses no chat.

## Consequences

- ADR-0017 §1: the intake transaction covers three stages. Decide, finalization and timer
  intents for actions move to the action commit. The staged-overlay and stale-version rules still
  apply inside each phase.
- ADR-0018 §7: the converse exception goes. Request hubs give user-originated dispatches the
  originating hub ADR-0018 §2 assumes, so `explain` always has a hub to cite.
- The health-demo trace (PR #47) asks where PPMA's own proposals and recurring duties live (F2,
  F3). This ADR gives a direct reading for maintainers to confirm: proposals are action-phase
  command state, never memory items, and recurring duties are action timers held by a hub.
- Cost: an acting trigger takes two commits and one extra lane hop instead of one transaction.
- Converse callers move from a dedicated stream to `/stream` correlation. The suite's apps need a
  client change when `/converse` is removed.
- Implementation order: `user.*` on the `interactive` lane (PR #49, done). The phase split and
  request hubs come with the memory implementation of ADR-0016–0018. The entrance merge comes
  after the demo, with a contract release.
