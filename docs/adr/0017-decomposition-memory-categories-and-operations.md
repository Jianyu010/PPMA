# ADR-0017: Decomposition — memory categories and memory operations inside the one Deliberation

- Status: Superseded by ADR-0026 (its scope rule also by ADR-0025) (2026-10-16); was Accepted (2026-10-11, #71)
- Date: 2026-10-10
- Refines: ADR-0009 (Deliberation's inside), ADR-0013 (unchanged; restated scope rule)

## Context

See ADR-0016 for why memory is the kernel.

The founder wants the processing layer highly modular and easy to extend. ADR-0009 says one
Deliberation entry point; ADR-0013 says no domain modules and no plugin API. Extending this layer
is a PPMA-maintainer action ("add a category to the core"), never an app suite tweaking the core to
serve itself, which would specialise the core and break other suites.

## Decision

1. `Deliberation.run(trigger, profile)` stays the single entry point. Inside, it is a fixed
   pipeline of four stages ending in **one atomic commit through `epistemic.commit`** (memory
   ops + lifecycle bookkeeping + surface ops + decision and outgoing command records, with
   provenance). Deliberation proposes; the Core gates and commits; Runtime delivers only after
   commit. This is one decision transaction, separate from recording the inbound event.
   (ADR-0019, proposed, moves decide into its own transaction: intake, then action.)

   | stage | in | out |
   |---|---|---|
   | interpret | event / message / state-changing timer | observations with provenance |
   | decompose | observations + current items and command/dispatch state | memory operations (ADR-0016 verbs), lifecycle bookkeeping proposals |
   | maintain surface (ADR-0018) | memory operations + lifecycle bookkeeping + current surface / attention timer | surface operations, timer intents |
   | decide | surface diff + trigger + relevant staged memory and lifecycle state | `ActivationDecision` |

   Later stages read earlier stages' proposals through a staged overlay of state; nothing commits
   between stages. Where triggers enter: `EventTrigger` and `UserMessageTrigger` at interpret;
   `DispatchResultTrigger` at the gate, then interpret. Timer routing depends on its purpose:
   - **Command expiry** enters interpret → decompose: check the command's outcome state and
     propose `no_outcome` only when due after the grace period and still unanswered (ADR-0011).
     Commit rechecks that condition so a concurrent outcome or duplicate timer cannot overwrite
     an existing label. The label carries command and timer provenance; it is an app-delivery
     signal, never a user rejection or acceptance.
   - **Memory lifecycle timers** (e.g. STM TTL) also enter interpret → decompose to propose
     `deactivate` or other permitted memory operations.
   - **Attention-only timers** (band crossing, hub resolve floor, hold-until) enter maintain
     surface; they cannot change a memory item's claim or lifecycle.

   Command outcomes and dispatch completion/status are lifecycle bookkeeping even if they create
   no memory item. They reach the surface maintainer so open command ids, waiting status and
   outcome-driven attention can change. Bookkeeping is not a new memory verb and is still written
   only by `epistemic.commit`. Runtime schedules committed timer intents, never staged ones.
   All proposals are checked against the state versions they read before commit; if stale,
   recompute rather than apply a decision based on an obsolete overlay. After decide, deterministic
   finalization assigns outgoing command/dispatch ids and links them to their originating hubs,
   updating pending status in the same commit. This is bookkeeping, not a fifth reasoning stage
   or a second call to decide. The stage order is kernel.
2. **Interpret** (rough extraction) outputs *observations*: domain-agnostic typed records
   (entities, time references, quantities copied from app facts, claims, resource references), each
   with provenance and confidence. Deterministic parsing of app facts first; `extract` / `perceive`
   only for unstructured content, and only after the Runtime router said "attend" for app events.
   **One shared extraction pass**, when needed, covers all categories (the category schemas go in
   one request); deterministic events need no model call. This rules out independent per-category
   extraction, not bounded retries or perception of separate resources. The experiment showed
   independent per-category calls name the same thing differently.
3. **Decompose** turns observations into memory operations through two kinds of socket.
   a. **Memory categories** (nouns; the experiment's contracts). One module per category declaring:
      claim schema, identity key, admission rule (what qualifies, and the boundary against
      neighbouring categories), merge rule (support vs refine vs contradict), promotion policy and
      lifecycle, retrievable-text template, allowed link types. Initial set:

      | category | identity key | health example | education example | admission / consolidation |
      |---|---|---|---|---|
      | `fact` | subject, predicate, scope | current weight 78.4 kg | midterm scheduled Thu 14:00 | STM → LTM by promotion; explicit user assertion → pinned LTM |
      | `goal` | owner, goal id from its source | 70 kg by Dec 31 | B+ in physics | authoritative app: observe STM → immediate promote to unpinned LTM; user assertion: pinned LTM; inferred: STM, never pinned |
      | `preference` | person, dimension, context | explicitly prefers morning runs | explicitly prefers evening study | user assertion → pinned LTM; evidenced inference → STM, promotable |
      | `pattern` | subject, behaviour, context | runs Mon–Sat ~07:00 | reviews the night before quizzes | STM → LTM by promotion; recurrence is claim data |
      | `relation` | (subject, relation, object) | Alex plays tennis with the user | Lin is the lab partner | STM → LTM by promotion |
      | `commitment` | owner, obligation id | tennis with Alex Sat 14:00 | problem set due Fri | STM; time is mutable claim data |
      | `episode` | episode signature | over-budget lunch; a heart-rhythm episode | failed quiz | STM |
      | `decision` | decision id | Saturday tennis selected from options | elective chosen | STM → LTM by promotion |
      | `procedure` | trigger, action, scope | on `diet.meal_logged` consider `diet.energy_balance` | on `notes.page_saved` perceive the page | STM → LTM by promotion; guides seed learnable STM (ADR-0013) |
      | `concept` | concept id | aerobic endurance | Gauss's law | STM → LTM by promotion |

      PPMA's own proposals (e.g. tentative blocks) are action-phase command state (ADR-0019),
      never memory items.

      Non-user observations always enter STM via `observe`. A promotion may occur in the same
      transaction only if its evidence-based category policy already passes; record both verbs.
      For an authoritative-app `goal`, a stable source identity and the app's authority are
      sufficient promotion evidence (ADR-0016 §3); `observe` and `promote` are both recorded.
      The identity includes the source app and its stable goal id within the owner/space scope.
      ADR-0016's user-authority exception applies except to the always-learnable playbook
      procedures (ADR-0013); user goals or constraints remain separate pinned items. Identity keys are scoped
      to the space and category and exclude mutable values; a moved deadline updates the same
      obligation. Matching must preserve source identity and provenance, not equate claims solely
      because their generated wording is similar.

      **Admission boundaries:** `pattern` describes observed regularity; `preference` asserts a
      desire or ranking. Repeated morning runs or late study alone support only a pattern, not
      "prefers mornings/evenings". An inferred preference needs choice evidence and a recorded
      inference, stays unpinned, and never gains user authority by promotion. A user-stated
      preference can coexist with a different observed pattern; the difference is not automatically
      a contradiction. Reclassifying or duplicating the same evidence cannot multiply its support.
      `commitment` is an obligation; `decision` records a choice; `procedure` is a reusable
      conditional rule; `episode` is a bounded occurrence; `relation` connects entities; `concept`
      names an idea. `fact` covers propositions outside those narrower roles. `goal` is an aim: not
      an obligation to someone at a time (`commitment`), not a desire or ranking (`preference`), not
      observed behaviour (`pattern`). A goal and a pattern can diverge ("plans to run Mon–Sat" vs
      "runs Mon–Sat"); that divergence is a surface signal, never a contradiction. For example,
      "meetings outrank workouts" is a preference, and "Gauss's law is a weak topic for me" is a
      fact about the learner linked to the concept. One event may support distinct linked claims,
      but should not create duplicate claims in several categories. A `relation` needs a recorded
      interaction or a user statement; a plan or an invitation is not relation evidence. When an
      event yields a `commitment`, its time is the commitment's claim data; no separate
      scheduled-time `fact` is written. A time `fact` is used only when no obligation exists.

      **Acceptance scope:** this ADR is Proposed until explicitly accepted by maintainers; merging
      a PR containing a proposal does not accept it. The health-demo and education walkthroughs
      test the category abstraction before that status change: can both use the same admission,
      identity and lifecycle rules without suite-specific code? They are design examples, not a
      dependency on demo completion, domain expertise in the kernel, or medical/educational
      correctness. The recorded [category walkthrough](../specs/2026-10-10-memory-category-validation.md)
      supplies this design check. It does not itself accept the ADR or substitute for implementation
      tests. The initial list remains revisable through the scope rule below.

      (Map back to the experiment: ambient→fact, user_model→preference, entity→relation,
      incident→episode; pattern and commitment are new; procedure now holds the playbook.)
   b. **Memory operations** (verbs; goal-based processors). Each runs over observations and existing
      items and emits only ADR-0016 verbs. Initial set: *identity matcher* (find the item with the
      same identity key: exact first, then fuzzy), *support/conflict detector* (reinforce, refine or
      contradict, by ADR-0016's contradiction rule: a verified value replaces or supersedes; an
      unverified one links both items as contested; settling a contested pair runs on a capable
      model under an escalated profile), *user-assertion recorder* (eligible explicit assertions and corrections → pinned
      items, preserving the playbook exception), *pattern miner* (repeated episodes over a ledger
      window → `pattern` item), *consolidator* (STM → LTM
      per policy; STM decay), *outcome learner* (`command.outcome` → reinforce or contradict the
      `procedure` items that produced the command, according to what the outcome actually evidences;
      app silence is not preference evidence), *missing-evidence recorder* (ADR-0013 §6).

   Categories say what a memory is and when two observations are the same thing. Operations say
   what happens when new evidence meets old memory.
4. **Scope rule for adding a category or an operation** (a maintainer gate, checked in review):
   (1) it names no app, suite or domain; (2) it has a concrete example in at least two suites;
   (3) a category defines identity key, admission rule, merge rule and lifecycle; an operation
   defines its inputs and the verbs it emits; (4) memory mutations use only ADR-0016 verbs;
   lifecycle bookkeeping uses the Core's typed proposals from decision 1; (5) it has
   fake-adapter tests. Adding one is an ordinary core PR. It is not a plugin API, and suites never
   ship categories or operations. A suite that needs domain-specific memory puts the computation in
   its app's events (ADR-0013) or the relation in its guide.
5. Categories and operations are registered in `bootstrap` as lists, like adapters. Operations run
   in an order fixed by their declared dependencies (identity matcher first).
6. Categories and operations never commit, never talk to apps, and reach models only through
   gateway ports under the trigger's profile.

## Consequences

- ADR-0009 still holds (one reasoning entry); "Deliberation" now names the pipeline, and the
  reasoning that chooses commands is its decide stage. ADR-0013 is unchanged.
- Expected layout (set by the implementing PR): `epistemic/interpret`,
  `epistemic/decompose/{categories,operations}`.
- The category list changes by PR, with this ADR's scope rule as the review checklist.
- Risk: categories overlap at the boundaries. Admission rules must distinguish claims, and the
  support/conflict detector must preserve shared provenance without counting one observation twice.
