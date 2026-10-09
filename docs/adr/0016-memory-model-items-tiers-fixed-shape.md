# ADR-0016: Memory model — one item shape, two tiers; the shape is fixed, the policies plug in

- Status: Proposed
- Date: 2026-10-10
- Supersedes: the "Baseline vs slow line" paragraph of the architecture doc (only that paragraph)

## Context

Memory maintenance is about 90% of PPMA; acting is the remaining 10%, and acting is only as good as
the surface it reads. Memory is the kernel, not an experiment.

The architecture doc's "Baseline vs slow line" paragraph made classification, consolidation and
forgetting pluggable experiments outside the kernel. The Route A demo already needs patterns with
evidence-based confidence, importance with decay, and resolution; ADR-0013 needs a learnable
playbook. Today memory is only "memory views of text statements" (`epistemic/records.py`).

Prior evidence: the founder's memory-categorization experiment (2026-08, MnemonicOS extraction
pipeline). Raw transcripts were extracted into 7 typed "contracts" (procedure, incident,
user_model, ambient, decision, concept, entity), each with a schema, an identity key used as the
merge criterion, boundary rules and a lifecycle. Extracted copies ("replicas") with the same
identity key were merged into one "exposed face": a representative is exposed and the replicas stay
attached as evidence. Retrieval indexed the replicas but returned faces; that raised the hit rate
from 50% to 100% on its probe queries. A known problem: 7 independent LLM calls per input named the
same thing differently across contracts, which needed fuzzy matching to repair.

## Decision

1. Three levels, raw to meaning:
   - **Ledger** (exists): every message in or out, append-only. The history. Never forgotten.
   - **Memory items**: what PPMA believes. Each item is a *face*: one identity, one current claim,
     with its evidence attached as *replicas*. A replica is one observation from one ledger event
     (with provenance to that event).
   - **Surface** (ADR-0018): attention over items.
2. Item shape (kernel, fixed): `item_id`; `category` (ADR-0017); `identity_key` (defined by the
   category; the merge criterion); `claim` (typed payload per the category schema, plus rendered
   text); `replicas[]` (ledger event id, observation, observed_at, source app); `confidence`
   (computed from evidence, see 5); `tier` (`stm` | `ltm`); `lifecycle` (`active` | `superseded` |
   `resolved` | `deactivated`); `supersedes` / `superseded_by`; `links[]` (typed relations to other
   items); `pinned`; `origin` (`user` | `app_fact` | `inferred` | `guide`); `created_at`,
   `last_reinforced_at`.
   Importance is NOT on the item; attention belongs to the surface (ADR-0018).
3. Two tiers, defined by how they change, not by scope (not "global vs per-project"):

   | | STM (working memory) | LTM (consolidated) |
   |---|---|---|
   | enters | from a single observation | only by `promote` (verb in 4, rule in 5) or a user statement |
   | changes | `replace`: a newer observation of the same identity overwrites the claim | only by evidence: support adds a replica; contradiction lowers confidence and past a threshold `supersede`s it with a new item; never overwritten in place |
   | forgets | decays: not reinforced within its category's TTL → `deactivate` | not by time; by `supersede` or `deactivate` |
   | examples | a tentative plan, "client dinner Thu", today's intake so far | "runs Mon–Sat ~07:00", tennis partners, the playbook |

   **Pinned** items are user-stated LTM items (`user.correction`, a goal). Learning never changes
   them (invariant 11). Contradicting evidence against a pinned item becomes a question to the user
   (a `ui.ask` decision), never an update.
4. A fixed set of lifecycle verbs. Every memory change is one of them and goes through
   `epistemic.commit` with provenance: `observe` (add a replica; create an STM item if no identity
   match), `replace` (STM only), `reinforce`, `contradict`, `promote` (STM → LTM), `supersede`
   (LTM), `link`, `resolve`, `deactivate`. There is no delete. Forgetting is `deactivate`; the
   ledger keeps the raw, so re-interpretation can revive an item.
5. Policies plug in; the shape does not. Per category, configured in `bootstrap`: the promotion
   rule (e.g. N independent replicas over at least M days), the STM TTL, the confidence estimator
   (default: a Beta posterior over supporting vs contradicting replicas, e.g. 34 of 36 mornings ≈
   0.92), the contradiction threshold. Future memory experiments are policy swaps, never shape
   changes.
6. Retrieval indexes replicas and returns items (the experiment's result). The index stays derived
   and rebuildable (`persistence.Index`).
7. Memory views on the wire (`about_me`, `project:{id}`) become renderings of active items. No
   contract change in v0.

## Consequences

- A pure package `ppma.memory` (types and lifecycle rules, no I/O, imports neither `persistence`
  nor `gateway`) sits below `epistemic`; the exact import-linter placement and the
  `tests/test_layout.py` update come with the implementing PR, as does the architecture doc update.
- `records.py` statements migrate to items. `explain` gains a richer basis (item + replicas).
- Demo mapping: the running pattern is an LTM `pattern` item with replicas; "watching heart rhythm"
  is an STM item.
- Cost: every belief now carries its replicas; replica retention per item may need a cap later
  (a policy, not a shape change).
