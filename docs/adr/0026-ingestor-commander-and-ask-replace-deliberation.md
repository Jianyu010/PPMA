# ADR-0026: The Ingestor and the Commander replace Deliberation; `ask` is the one south boundary

- Status: Accepted (2026-10-16, owner, #305)
- Amended: 2026-10-18 (Amendment 1, proposed, #405: one commit *per trigger*, not per event — the
  early wake and the durable continuation it owes); 2026-10-19 (Amendment 2, proposed, #858: one
  ask for a user's own event); 2026-10-19 (Amendment 3, proposed, #859: one jurisdiction per
  burst of app events, gate and extract before the ingest lock)
- Date: 2026-10-16
- Supersedes: ADR-0017 (decomposition inside the one Deliberation), ADR-0019
  (intake and action as phases of Deliberation), ADR-0022 (the demo's temporary inference
  ladder); amends ADR-0009 (the single entry point is `EpistemicCore.handle`, not
  `Deliberation.run`) and ADR-0008 (`ask` replaces the six capability ports, removed with
  #278 S3)
- Spec: `docs/specs/epistemic-core-v0.md` §3, §6, §8, §13–§15

## Context

ADR-0009 made `Deliberation.run(trigger, profile)` the single reasoning entry point and ADR-0019
split it into an intake phase and an action phase, each a pass over fixture or LLM adapters behind
six capability ports (`decide`, `extract`, `perceive`, `generate`, `embed`, `Harness`). The model
wrote memory operations and whole action plans and the Core only gated them, so an engine swap
changed the Core, not the model (spec §1). v0 rebuilt the Core as two modules over one call shape
and is the default since #307; the pipeline goes with #278.

## Decision

1. **Two modules, one entry point.** The **Ingestor** turns an event into surface changes in
   three stages, each one `ask`: gate (noise or digest, which categories) → extract (records
   from the event only) → jurisdiction (verbs over both surfaces); one commit per event; batch
   intake (an import session) chunks a history and runs extract and jurisdiction per chunk. The
   **Commander** wakes on an external surface change, an answer or outcome, a due plan step, an
   entry's `until` or a finished batch; one `ask` returns commands, a dispatch, plans or silence;
   per-command validation records an unknown tool as an unmet capability and issues the rest;
   plans are committed timers whose pre-approved steps run with no model call. The facade
   `EpistemicCore.handle(trigger, profile)` routes every trigger to one of them and commits
   exactly once per call through the `Committer`. **Never add a second reasoning path:** add a
   `Trigger` variant, a wake kind, or a Runtime lane/profile (ADR-0009's rule, restated).
2. **One boundary south: `ask`.** Every model question is an `AskRequest` (task, instructions,
   question, labelled context blocks, attachments, tools, budget, an answer shape: text, JSON
   schema or closed options) answered by an `Agent`. Validation and the one re-ask on a malformed
   answer live behind `ask`; the Core never puts CLI flags, chat roles or model names in a
   request. Routing by task and media class is configuration in `bootstrap`. Missions run as one
   `mission.run` ask behind the unchanged `Harness` port. Route A and Route B run the same Core;
   only the agents differ.
3. **No triage in front of the Core.** The Runtime's router sorts by kind only (`user.*` to the
   interactive lane, standard types and app events to the background lane, import members to no
   lane); whether an event matters is the Ingestor's gate.
4. **Eleven fixed rules hold whatever the model answers** (spec §14): user events, answers,
   outcomes and mission reports are never noise; a `user.request` reaches the surface and gets a
   user-facing answer; an answered ask wakes the Commander; origin derives from the event's real
   source; an app's record changes only by that app or the user; replicas never leave; every
   decision, command, entry change and plug-in version is recorded with provenance; emitted
   confidence is always calibrated; a command past its deadline is never issued and an unknown
   tool is recorded; a plan's steps run only while it is active; no model failure crashes PPMA.
5. **Verification is functional** (spec §17): unit and system tests on the fake agent in
   `make check`, the same system flows live under `@pytest.mark.live`. The scenario gate
   (ADR-0021 tier 3) plays the suite's takes on the fake agent against invariants, not a golden
   trace (#278 S4).

## Consequences

- `core/deliberation.py`, `core/gate.py`, `core/pipeline/` and the legacy facade are removed
  (#278 S1); the six model ports, their adapters and the hand-written fixtures with S3.
- AGENTS.md §7 names `EpistemicCore.handle` and `ask`; ARCHITECTURE.md §6 (action) is
  rewritten around the Commander (S5).
- The demo profile keeps its runtime (clock, director, sequencer, `/_demo`) and runs the same
  Core on `--agent fake|claude-code|openai`, optionally recorded and replayed through a cassette.

## Amendment 1 (Proposed 2026-10-18, #405)

**Context.** Decision 1 says the Ingestor turns an event into surface changes with "one commit per
event", and the facade "commits exactly once per call". That assumed an event's whole ingestion is
one pass. It is three model asks, though, and the gate — the first of them — already knows whether
the user is waiting on the event; the latency the user feels is everything after it. #405 asks the
Commander to be woken on that verdict. Decision 1's wording cannot express the state that needs:
the verdict and the early answer are durable, the ingestion is still owed, and a crash between
them must lose neither — a single commit per event either re-asks the gate after a restart or drops
the event, and the open-work record cannot carry it, because the early wake's work is settled long
before the ingestion finishes.

**Decision.** An event's handling may commit more than once, **once per trigger**: the invariant
becomes one commit per `handle` call (unchanged) plus "a trigger never commits twice for the same
work". With the early path on (`PPMA_FAST_EVENTS=on`; **off by default**, and with it off a gate
verdict marked `fast` is an ordinary digest verdict and an event is one trigger and one commit):

1. A gate answer with `fast: true` on a digest verdict ends the first `handle` at the gate. Its
   commit writes the decision, the early wake record, and one durable per-event progress record
   (`ingest/<event_id>`: the gate checkpoint, the early branch's status, the ingestion's status); a
   plan, a dispatch, a brief or a mutation proposed there is recorded as unmet (allowlist, below).
2. That commit returns a typed `ContinuationTrigger` owed for the same event. The Runtime queues it
   after the surface change that runs the early wake, and re-queues it on `start` for every event
   whose record still says ingestion is unfinished — alongside a dedicated response worker so slow extraction cannot occupy its capacity. The continuation resumes from the checkpoint:
   extract and jurisdiction, no second gate ask, and it commits the ingestion's completion in its
   own call.
3. Durable event-linked receipts (`receipts/<event_id>/<digest>`, written in the same commit that
   issues the command) withhold an effect an event already caused from every later wake about that
   event, however settled the earlier work record is — including the wake that follows the
   ingestion the early wake could not wait for. The read is no less safe than the write: commands
   are issued only from `facade/wake.py`, which only `_surface_changed` reaches, under the space's
   command lock. A receipt is committed before that lock is released, and a wake arriving meanwhile
   joins the holder for another round instead of deciding beside it.
4. An early wake may issue `ui.notify`, `ui.ask`, `resources.read` or a manifest tool declared
   `effect: none` — checked against the registered manifests, never against the model's answer.
   Never a plan, a dispatch or an effect command. Its emitted confidence comes from a separate
   calibration prior for the `fast` phase, and the decision's basis carries `phase`.

**Consequences.** Decision 1 reads "one commit per trigger": nothing else about it changes — the
Ingestor still owns the ingestion, the Commander still decides in one `ask`, `ask` is still the one
south boundary, and rules 1–11 hold (a user event, an answer or an outcome still never stops at the
gate; a failed continuation is recorded and settled rather than retried forever). Rules 12 and 13
are unchanged but a fast wake is *stricter* than either: it runs before the surface exists, so it is
limited by the allowlist rather than by what the surface says. The Core gains two small record
kinds (`core/ingestor/progress.py`, `core/commander/receipts.py`) under the deliberately inert
`ingest/` and `receipts/` prefixes, the Runtime gains one trigger variant and one `start` step, and
`Calibrator.calibrate` gains a keyword-only `phase` (a default of `normal` keeps every existing
implementation valid). Recovery now distinguishes "an early answer is out, the rest is owed" from
"this event is done". Full-ingestion commits also keep the owed announcement/size-hook version;
a follow-up trigger pays it and clears it only afterwards. The response worker is independent
of the ingestion workers, and fast asks carry a 30-second deadline measured from their wake.
The fixed fast prior defaults to 0.25 and can be set by calibration TOML; it is not learned.
Remaining rollout work: richer intent amendments beyond exact effect receipts, admission and
backpressure, a shadow-classification mode, and adapter-specific latency/cost measurements (#407).
This amendment remains Proposed; the early branch is experimental and off by default.

## Amendment 2 (Proposed 2026-10-19, #858)

**Context.** Decision 1 fixes the Ingestor's stages as "gate → extract → jurisdiction, each one
`ask`", and extract's context is the event alone — no surface. A `user.*` event is never noise
(rule 1), so it always pays both asks: extract over the event, then jurisdiction over the records
and both surfaces. The user is waiting while this happens, and the two calls are serial: on #858's
offline replay (DeepSeek-V4.1-Flash) the pair answered a user request in 12.7 s p50 where one
merged call answered the same requests in 6.8 s with the same results. The split exists for the
app-event path, where extract must not see the surfaces (ADR-0033: the event's own labels alone
stamp it); a user's own words carry the user's labels either way, and the two calls send the same
event twice.

**Decision.** A `user.*` event that answers no command (`command` is `None`) and resumes from no
gate checkpoint is asked once — task `ingest.intake` — with the event (and its attachments), both
surfaces, the verbs and the full categories as context, and no `RECORDS` block. Its answer shape
is extract's and jurisdiction's merged: `records`, `other_categories`, `apply`, `deviations`, and
no `unplaced` (rule 12: the user's own words are never a response PPMA must place). A verb's
`record` argument indexes the answer's own `records` list; the Core drops records of unknown
categories, remaps each application's index to what stayed, and drops an application whose record
was dropped. A non-empty `other_categories` is noted, never given a second pass: every registered
category was offered already. Extract no longer always runs without the surfaces — on this one
path it does not run at all. The output budget is `INTAKE_BUDGET` (`max_tokens` 8192, effort
`low`): extract's and jurisdiction's runaway caps together.

**Scope.** Everything else keeps the two calls: app events, outcomes (a `command` is set),
continuations resuming from a gate checkpoint (Amendment 1), and batch imports. A permanent
failure of the intake ask fails the ingestion for good, and rule 2 still surfaces a
`user.request`, the failure basis naming stage `ingest.intake`.

## Amendment 3 (Proposed 2026-10-19, #859)

**Context.** Decision 1 fixes the stages as "gate → extract → jurisdiction, each one `ask`", and
the facade holds the space's ingest lock across all of them, so app events that arrive together
(a sync, a batch of notifications) pay their model calls one after another. Measured offline
(DeepSeek-V4.1-Flash, issue #859), one jurisdiction call over the records of three events
answered in 22.4 s what three calls in a row answered in 41.5 s — same verbs, same deviations,
`unplaced` still attributed to its own event — because the serialisation, not the model, was the
cost. Spec §6 always let gate run ahead; extract needs no surface either.

**Decision.** A plain app event's gate and extract run *before* the ingest lock, and the ready
events of a space are judged together: one `ingest.burst_jurisdiction` ask per burst, at most 8
events, in ledger order. Each eligible event registers with its ledger `seq` before preparing;
the first lock-taker gathers every `ready` event below the lowest `seq` still preparing, so a
later event is never judged before an earlier one, and a member another holder took is never
handled twice. A burst of one asks exactly today's `ingest.jurisdiction` (byte-identical
request). The burst is one commit: the burst's decision for the first member, a decision record
naming every other member as its trigger, and every member's durable progress record, so a
restart owes nothing. An application bound to a record acts as that record's event's actor, else
as the first event's; `unplaced` is answered per event. A permanent failure of the burst ask
falls back to today's single-event path per member, in order, under the same lock hold; any
other exception releases the members to handle themselves.

**Scope.** Only plain app events (not `user.*` events, outcomes, holder facts, first `ok`
stream statuses, checkpointed events, picture-held events, import markers or members), and only
with the early-wake setting off (`PPMA_FAST_EVENTS=on` keeps Amendment 1's path). The ingest
lock itself is unchanged — urgent work still goes first — and the background lane grows to 4
workers so app events prepare in parallel. Batch imports (§6.5) and every other caller of the
two-call path are untouched.
