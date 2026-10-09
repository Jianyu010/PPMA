# ADR-0017: Decomposition — memory categories and memory operations inside the one Deliberation

- Status: Proposed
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
   pipeline of four stages ending in **one atomic commit** (memory ops + surface ops + decision,
   with provenance):

   | stage | in | out |
   |---|---|---|
   | interpret | event / message content | observations |
   | decompose | observations + current items | memory operations (ADR-0016 verbs) |
   | maintain surface (ADR-0018) | memory operations + current surface | surface operations, timers |
   | decide | surface diff | `ActivationDecision` |

   Later stages read earlier stages' proposals through a staged overlay of state; nothing commits
   between stages. Where triggers enter: `EventTrigger` and `UserMessageTrigger` at interpret;
   `DispatchResultTrigger` at the gate, then interpret; `TimerTrigger` (threshold crossing, command
   expiry) at maintain surface. The stage order is kernel.
2. **Interpret** (rough extraction) outputs *observations*: domain-agnostic typed records
   (entities, time references, quantities copied from app facts, claims, resource references), each
   with provenance and confidence. Deterministic parsing of app facts first; `extract` / `perceive`
   only for unstructured content, and only after the Runtime router said "attend". **One extraction
   call per attended event** covers all categories (the category schemas go in one request). Not
   one call per category: the experiment showed independent per-category calls name the same thing
   differently.
3. **Decompose** turns observations into memory operations through two kinds of socket.
   a. **Memory categories** (nouns; the experiment's contracts). One module per category declaring:
      claim schema, identity key, admission rule (what qualifies, and the boundary against
      neighbouring categories), merge rule (support vs refine vs contradict), default tier and
      lifecycle, retrievable-text template, allowed link types. Initial set — a starting proposal,
      to be validated on the health demo and one education scenario before this ADR is accepted:

      | category | identity key | health example | education example | default tier |
      |---|---|---|---|---|
      | `fact` | fact signature | goal 70 kg by Dec 31 | midterm Thu 14:00 | LTM |
      | `preference` | (person, dimension) | prefers morning runs | studies late at night | LTM |
      | `pattern` | (subject, behaviour, recurrence) | runs Mon–Sat ~07:00 | reviews the night before quizzes | STM → LTM by promotion |
      | `relation` | (subject, relation, object) | Alex plays tennis with the user | Lin is the lab partner | LTM |
      | `commitment` | (owner, what, when) | tennis with Alex Sat 14:00 | problem set due Fri | STM |
      | `episode` | episode signature | over-budget lunch; a heart-rhythm episode | failed quiz | STM |
      | `decision` | decision signature | meetings outrank workouts | elective chosen | LTM, supersedable |
      | `procedure` | (trigger, action) | on `diet.meal_logged` consider `diet.energy_balance` | on `notes.page_saved` perceive the page | LTM; the ADR-0013 playbook lives here, seeded by the suite guide |
      | `concept` | concept signature | — | Gauss's law (weak topic) | LTM |

      (Map back to the experiment: ambient→fact, user_model→preference, entity→relation,
      incident→episode; pattern and commitment are new; procedure now holds the playbook.)
   b. **Memory operations** (verbs; goal-based processors). Each runs over observations and existing
      items and emits only ADR-0016 verbs. Initial set: *identity matcher* (find the item with the
      same identity key: exact first, then fuzzy), *support/conflict detector* (reinforce, refine or
      contradict), *preference recorder* (user statements and corrections → pinned items), *pattern
      miner* (repeated episodes over a ledger window → `pattern` item), *consolidator* (STM → LTM
      per policy; STM decay), *outcome learner* (`command.outcome` → reinforce or contradict the
      `procedure` items that produced the command), *missing-evidence recorder* (ADR-0013 §6).

   Categories say what a memory is and when two observations are the same thing. Operations say
   what happens when new evidence meets old memory.
4. **Scope rule for adding a category or an operation** (a maintainer gate, checked in review):
   (1) it names no app, suite or domain; (2) it has a concrete example in at least two suites;
   (3) a category defines identity key, admission rule, merge rule and lifecycle; an operation
   defines its inputs and the verbs it emits; (4) it emits only ADR-0016 verbs; (5) it has
   fake-adapter tests. Adding one is an ordinary core PR. It is not a plugin API, and suites never
   ship categories or operations. A suite that needs domain-specific memory puts the computation in
   its app's events (ADR-0013) or the relation in its guide.
5. Categories and operations are registered in `bootstrap` as lists, like adapters. Operations run
   in an order fixed by their declared dependencies (identity matcher first).
6. Categories and operations never commit, never talk to apps, and reach models only through
   gateway ports under the trigger's profile.

## Consequences

- ADR-0009 still holds (one entry, one commit); "Deliberation" now names the pipeline, and the
  reasoning that chooses commands is its decide stage. ADR-0013 is unchanged.
- Expected layout (set by the implementing PR): `epistemic/interpret`,
  `epistemic/decompose/{categories,operations}`.
- The category list changes by PR, with this ADR's scope rule as the review checklist.
- Risk: categories overlap at the boundaries (e.g. pattern vs preference); admission rules must say
  which wins, and the support/conflict detector must tolerate an observation that lands in two
  categories.
