# Memory categories: cross-domain design walkthrough

> **Historical.** Written for the memory kernel of ADR-0016/0017 (items, identity keys, policies),
> removed with #278 S2. The categories themselves carry over as data the model reads
> (`epistemic-core-v0.md` §7.3).

Date: 2026-10-10. Scope: proposed ADR-0016–0018, especially ADR-0017 §3a.

This is a paper walkthrough of the proposed rules, not an executed demo, model evaluation or
acceptance of the ADRs. Sources are the [health demo plan](../plans/2026-10-09-route-a-health-demo.md)
§4, §6–7 and the architecture's handwritten-notes → midterm example (§5), expanded below into
an education scenario. The source plans are examples to test the abstraction; they do not define
kernel behavior. Domain correctness remains with apps under ADR-0013.

## What acceptance means

The check precedes maintainers changing ADR-0017's status from Proposed to Accepted. It does not
require a working health demo or education suite, and does not block merging a still-Proposed ADR
for discussion. Accepting an ADR chooses an architectural direction; an implementing PR must
still supply schemas, policy parameters, migration, fake-adapter tests and `make check`.

The design check asks whether the same admission, identity, merge and lifecycle rules work for
both scenarios. A new app name must not require a category, operation or conditional branch in
the kernel. Domain quantities enter as app facts; cross-app procedures enter as learnable memory.

## Category boundaries

Every non-user observation starts in STM. Any LTM promotion records its evidence and policy;
explicit user assertions instead use ADR-0016's pinned-LTM exception. Tier is independent of
category. Playbook procedures remain learnable even when seeded from user input (ADR-0013);
any explicit user goal or constraint is a separate pinned item the procedure must respect.
The examples below are illustrative inputs, not claims about a real person.

| Category | Admission and identity | Health example | Education example | Merge / lifecycle check |
|---|---|---|---|---|
| `fact` | Proposition outside the narrower roles; subject + predicate + scope | User's stated target is 70 kg by Dec 31 | Calendar says the midterm starts Thu 14:00 | A changed value addresses the same fact; STM replace or LTM evidence/supersede; user target remains pinned |
| `preference` | Desire/ranking; person + dimension + context | “I prefer morning runs” | “I prefer evening study” | User assertions pin; observed time alone does not establish preference; inferred preferences stay unpinned |
| `pattern` | Observed regularity; subject + behavior + context | Runs Mon–Sat around 07:00 | Usually reviews the night before a quiz | Recurrence is mutable claim data; support promotes, contrary evidence revises without rewriting a pin |
| `relation` | Connection between entities; subject + relation + object | Alex is a tennis partner | Lin is a lab partner | New observations reinforce the same relation; an ending is evidence for resolution, not silent deletion |
| `commitment` | An obligation; owner + stable obligation/occurrence id | Agreed tennis session with Alex | Assigned problem set due Fri | Rescheduling changes payload, not identity; completion/cancellation resolves; repeated sessions have distinct occurrence ids |
| `episode` | Bounded occurrence; source occurrence identity | One logged lunch or app-reported anomaly episode | One submitted quiz attempt | Redelivery adds no independent evidence; corrections retain the occurrence identity; TTL can deactivate working memory |
| `decision` | Recorded selection; stable decision id | User chooses Saturday tennis | User chooses an elective | Choice record links to resulting obligations; a standing ranking is a preference, not a decision |
| `procedure` | Reusable conditional rule; trigger + action + scope | After a meal log, consider an energy-balance query | After notes are saved, consider reading the page | Guide seed is learnable STM; outcomes may support promotion or contradiction; never pinned by a guide |
| `concept` | An idea; stable concept identity | Aerobic endurance | Gauss's law | Domain meaning comes from supplied content; learner weakness is a separate fact linked to the concept |

One event can establish distinct linked claims: a calendar event can establish the scheduled time
and, if it actually represents an obligation, a commitment. It must not store the same proposition
as both a generic fact and a narrower category. Evidence references can be shared across distinct
claims, but copying a replica cannot inflate confidence.

## Health walkthrough

1. Import the workout history (demo §4). Each session is an episode; repeated timing supports a
   `pattern` candidate. `observe` creates STM and the promotion policy may later emit `promote`.
   No event says the user prefers mornings: do not create that preference or pin it.
2. The user explicitly says “I prefer evening runs.” Create pinned LTM `preference`. The morning
   pattern remains an observation about actual behavior; both can be true. Repetition does not
   overturn the stated preference or constitute permission to schedule a run. Commands still
   require decision-level calibration and app execution policy.
3. The user states the weight target. Admit a pinned `fact` representing a desired target, not a
   claim that the target weight has been reached. Current weight remains a separate app fact.
   Diet/workout/health apps compute quantities; PPMA connects their facts and learns procedures.
4. A lunch episode and app-computed balance may attach to a hub about progress toward the goal.
   The cross-app procedure remains memory, with tool names as data; no calorie calculation or
   health category is added to PPMA. A low-salience fact can remain in memory without spawning a hub.
5. Tennis is agreed for Saturday 14:00, then moved to 15:00. The same source occurrence/obligation
   id selects the existing commitment, so `replace` (STM) or evidence-backed `supersede` (LTM)
   updates the time. A later Saturday's session has a different occurrence id. The hub replaces
   stale pointers without bumping merely because an item was retired.
6. An app reports an anomaly; PPMA holds an attention hub until wake time. An ask is issued with
   its command-to-hub link recorded in the same commit. An `expired/asked` outcome may change
   attention under policy. A command-expiry timer with no outcome instead records `no_outcome`,
   closes command tracking and does not infer a user preference or increase importance.
7. A hub falling below its attention floor retires attention only. It cannot manufacture “all
   clear,” erase the anomaly fact, or resolve a pinned goal. New app evidence and the relevant
   lifecycle policy must independently justify any memory resolution or monitoring decision.

## Education walkthrough

1. A Notes app supplies a page on Gauss's law; a Calendar app supplies a midterm time. Interpret
   creates observations with provenance; decompose can admit a `concept` and scheduled-time `fact`
   in STM. If the calendar entry also establishes the student's obligation to attend, create a
   separate linked commitment. App origin alone does not bypass promotion.
2. Quiz/review episodes support “usually reviews the night before quizzes” as a `pattern`. They
   do not establish “prefers last-minute study.” A user's “I prefer to review a week ahead” is a
   separate pinned preference. An app assessment that Gauss's law needs review becomes a `fact`
   about the learner, linked to the concept, not a new concept identity.
3. A procedure seeded from manifests/guide relates saved notes, evidence of difficulty and
   scheduling tools. It remains learnable STM until a documented promotion policy passes.
   A hub can organize the approaching exam, relevant concepts and review commitments; decide
   proposes review blocks using the same pipeline as health. No education branch enters the core.
4. The deadline moves. Keep the same fact and obligation identity and change the time claim.
   On completion, resolve the commitment and detach its active pointer. Do not bump a hub for
   completing work; preserve the completion diff so decide can cancel obsolete reminders.
5. A relevant active preference or concept with no hub still appears in its applicable memory
   view. Hub resolution alone does not remove it. A user correction still addresses its statement
   id, and any memory-view change emits the existing versioned invalidation event.

## Result and implementation obligations

The walkthrough supports the proposed separation of memory items, attention hubs and one
Deliberation pipeline without domain code. It exposed and clarifies these boundaries: observed
behavior versus desire, stable identity versus mutable schedule, tier versus category, belief
lifecycle versus attention, and command bookkeeping versus memory operations.

This is limited evidence for the initial taxonomy, not proof that nine categories are exhaustive
or that classification models are accurate. Maintainers can revise categories under ADR-0017's
scope rule. Before implementation is accepted, turn these transitions into fake-adapter tests,
including duplicate evidence, concurrent outcome/expiry, stale timers, pinned corrections,
terminal-item detachment, quiet-item view visibility and command-to-hub finalization. Define typed
claim schemas and exact policy parameters in that implementation; do not infer medical or
educational correctness from this walkthrough.

See also the beat-by-beat [health demo trace](2026-10-10-health-demo-category-trace.md), which runs
every demo message through these rules and lists the remaining fixes.
