# ADR-0011: PPMA only outputs decisions; silence is the outcome of a decision at its deadline

- Status: Accepted
- Date: 2026-10-09
- Refines: ADR-0004 (events in, commands out), ADR-0006 (app-side execution policy)

## Context
"General silence handling" was an open question. A proactive agent produces three kinds of
"asks" toward a person: **notifications** (look at this), **permission requests** (may I?) and
**decisions** (choose / do this). If PPMA produced all three, each would need its own lifecycle
and its own idea of what "no answer" means.

## Decision
1. **PPMA's only actionable output is a decision.** Toward apps (north) a decision is delivered
   as one or more `command`s; toward agents (south) as a `JobEnvelope`. "Notify the user that X,
   confidence 0.7" is a decision (`ui.notify` command); whether a notification is actually shown,
   auto-executed or offered as a suggestion is decided by the app's execution policy (ADR-0006).
   PPMA never prompts anyone directly.
   PPMA also emits facts about its own state (`ppma.memory_updated`, `ppma.job_updated`); these
   are cache-invalidation events, never asks.
2. **Permissions are granted once, per app, not asked at runtime.** Registering an app manifest
   (`PUT /v0/apps/{app}/manifest`) grants PPMA: receipt of the app's events, read access to its
   declared resources
   (`resources.read`, effect `none`, never asked), and the right to *propose* its declared tools.
   PPMA's own derived structures (memory, topology, jobs) need no grant. Executing an effectful
   tool stays guarded by the app's policy — that is the app protecting its user, not PPMA asking.
   In v0 the grant is global per app (one space per user, no accounts); scoping grants per
   space or per user belongs to the open auth question and will need a contract change.
3. **Every command has a deadline and owes exactly one outcome.** PPMA always sets `expires_at`
   (default per tool, e.g. `ui.notify` 1 h). Silence is then read from the outcome:
   - **ignored** — `command.outcome{status: expired, path: asked}`: shown, deadline passed;
   - **dismissed** — `command.outcome{status: dismissed, path: asked}`: the user closed the ask
     without accepting or rejecting it (new status; `rejected` stays an explicit "no");
   - **app silence** — no outcome at all by `expires_at` + grace. PPMA's own timer fires and
     records `no_outcome`. This is a delivery/app problem, not a user signal.
   Jobs follow the same rule south-side: budget/deadline → `timed_out`.
4. Silence outcomes are calibration labels and Deliberation inputs like any other outcome; they
   are never treated as acceptance.
5. The wire keeps the word `command`: one decision (which may also be NOOP or a pure state
   update, and is the unit `explain` answers for) can yield several commands, and each command
   carries app-side obligations (one outcome, executed at most once). A command is "an
   instruction derived from a decision" and carries its `decision_id`.

## Consequences
- Contract v0 (pre-release, so no version bump): `OutcomeStatus` gains `dismissed`
  (path must be `asked`); commands require `expires_at`.
- Runtime schedules an expiry timer per issued command (`TimerTrigger`); v0 timers are
  in-memory and lost on restart.
- "General silence handling" is removed from the open questions.
