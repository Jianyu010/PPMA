# ADR-0016: Memory model — one item shape, two tiers; the shape is fixed, the policies plug in

- Status: Superseded by ADR-0025 (2026-10-16); was Accepted (2026-10-11, #71)
- Date: 2026-10-10
- On acceptance, supersedes: the "Baseline vs slow line" paragraph of the architecture doc (only that paragraph)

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
   items); `pinned`; `origin` (`user` | `app` | `app_fact` | `inferred` | `guide`); `created_at`,
   `last_reinforced_at`.
   Importance is NOT on the item; attention belongs to the surface (ADR-0018).
3. Two tiers, defined by how they change, not by scope (not "global vs per-project"):

   | | STM (working memory) | LTM (consolidated) |
   |---|---|---|
   | enters | from a single observation | only by `promote` (verb in 4, rule in 5) or a user statement |
   | changes | `replace`: a newer verified value of the same identity overwrites the claim | support adds a replica; a new value `supersede`s the item with a new one; never overwritten in place (contradiction rule below) |
   | forgets | decays: not reinforced within its category's TTL → `deactivate` | not by time; by `supersede` or `deactivate` |
   | examples | a tentative plan, "client dinner Thu", today's intake so far | "runs Mon–Sat ~07:00", tennis partners, the playbook |

   **Pinned** items are explicit user assertions or corrections admitted as LTM (`user.correction`,
   an explicitly stated goal or preference). A question, quotation, hypothetical or inferred desire
   is not a user assertion. Learning never changes their claim, confidence, tier or lifecycle;
   only an explicit user revision can supersede or resolve them. Contradicting evidence stays
   separate and is settled only by the user (a `ui.ask`), never by a model; it never overwrites
   the pin. This extends the
   user-authority principle to memory; invariant 11 still protects execution-policy entries.
   The cross-app playbook is an exception: its `procedure` items are always learnable and never
   pinned, even when seeded from user input (ADR-0013). Preserve an explicit user goal, preference
   or constraint as a separate pinned item that constrains the learned procedure.

   An app-held goal (or any app-held record) is not pinned. Its app is the authoritative source,
   so its updates replace or supersede at once under the contradiction rule. Initial admission
   still records `observe` into STM. For a goal reported by its authoritative app with a stable
   source identity, the goal category's promotion policy passes immediately: record `promote`
   into unpinned LTM in the same transaction. Authority is the recorded promotion evidence,
   not an exception to the lifecycle verbs. The `app` origin is *derived* from that verified
   authority at admission, never accepted from extractor output: an observation proposing `app`
   is admitted as a plain `app_fact` and re-authenticated against the reporting app, so a model
   cannot forge an authoritative record for a user event, an inference or a mismatched source.
   Inferred goals remain STM until their own evidence-based promotion policy passes; an explicit
   user assertion instead creates pinned LTM.

   **Contradictions** follow one rule in both tiers, with no confidence threshold. A
   *single-valued* claim (a fact, commitment, relation, decision or user-stated preference) has
   one current value A. When a conflicting value B arrives:
   - **Verified** B replaces A at once: `replace` in STM, `supersede` in LTM, so A stays in
     history. Verified means B comes from the claim's authoritative source (the app updating its
     own record, matched by source identity) or is an explicit user assertion.
   - **Unverified** B (another source, an inference, extraction from free text) overwrites
     nothing. A and B both stay active, linked by `contradict`, and the pair always surfaces as
     contested (ADR-0018), even if A was quiet. A capable model settles it, never a System-1
     `decide` call alone. Exactly one value survives: A, B, or a new value C; the others are
     `supersede`d by it. If the model cannot settle it, or A is pinned, the user settles it
     through a `ui.ask`, and the answer is a user assertion.

   *Statistical* claims (`pattern`, an inferred `preference`) are different. One contrary
   observation is a data point, not a contradiction ("runs Mon–Sat" survives a skipped Tuesday).
   Their confidence stays count-based (5), and revising them follows the category's policy.
4. A fixed set of lifecycle verbs. Every memory change is one of them and goes through
   `epistemic.commit` with provenance: `observe` (add a replica; create an STM item if no identity
   match; an eligible explicit user assertion instead creates pinned LTM as in 3), `replace` (STM only),
   `reinforce`, `contradict`, `promote` (STM → LTM), `supersede`
   (LTM), `link`, `resolve`, `deactivate`. There is no delete. Forgetting is `deactivate`; the
   ledger keeps the event and its resource references (app-owned raw stays in the app, ADR-0013).
   Re-interpretation uses `observe` to create a new active item linked to the inactive predecessor;
   it does not silently reactivate or mutate historical items. User revisions use the same verbs
   with user provenance; ordinary observations cannot revise a pin.
5. Policies plug in; the shape does not. Per category, configured in `bootstrap`: the promotion
   rule (e.g. N independent replicas over at least M days), the STM TTL, the confidence estimator
   (default: a Beta posterior over supporting vs contrary replicas, e.g. 34 of 36 mornings ≈
   0.92; for single-valued claims it ranks support and never triggers a change). There is no
   contradiction threshold (3). Future memory experiments are policy swaps, never shape
   changes. Replicas of the same evidence do not count as independent support. Item confidence is
   belief support, not P(command correct as issued); emitted commands still pass through the
   separate calibration layer required by ADR-0006. Command confidence comes from the `decide`
   port, not from item support: action proposes candidate commands, and each is scored by `decide`
   over the supporting items (claims, support, provenance) and the surface diff, with the question
   "issue <tool>(<args>) now?" and yes/no options. A JEV-class adapter returns a calibrated
   probability (`calibrated=True`); LLM or rule adapters return `calibrated=False`. The calibration
   layer maps that to the command's confidence. Only already-calibrated adapter values pass
   through unchanged. Without outcome labels, an uncalibrated source uses a configured
   conservative default/per-tool mapping (the current `FixedCalibrator`), never its raw score;
   this fallback does not establish empirical calibration and must not be presented as such.
   The demo emits only calibrated JEV values or their replay/fixtures; uncalibrated LLM
   self-reports never reach apps (demo plan §3). Learned calibration per (app, tool) from
   `command.outcome` labels follows when sufficient labels exist; the app's
   execution-policy threshold decides auto vs ask (ADR-0006). Item support is an input to `decide`,
   never itself the command confidence. A guide seeds learnable STM `procedure` items;
   any promotion needs its own recorded evidence and policy, not confidence assigned by the guide.
6. Retrieval indexes replicas and returns items (the experiment's result). The index stays derived
   and rebuildable (`persistence.Index`).
7. Memory views on the wire (`about_me`, `project:{id}`) render active items relevant to that
   view, whether or not a hub references them. Hub membership or importance never filters out an
   otherwise relevant active item. Surface summaries do not become extra memory statements.
   The existing v0 statement fields remain: stable item identity maps to statement `id`, rendered
   claim to `text`, and internal `user` origin to wire `user`, an app's own authoritative record
   (internal `app`) to wire `app`; `app_fact`, `inferred` and `guide` map to wire `inferred`
   (PPMA's adopted belief; `app` joined the wire origin in PPMA#87). Richer provenance remains in
   `explain`.
   User corrections still target statement ids. A changed view increments its version and emits
   `ppma.memory_updated` as today. No contract change in v0.

## Consequences

- A pure package `ppma.memory` (types and lifecycle rules, no I/O, imports neither `persistence`
  nor `gateway`) sits below `epistemic`; the exact import-linter placement and the
  `tests/test_layout.py` update come with the implementing PR, as does the architecture doc update.
- `records.py` statements migrate to items. `explain` gains a richer basis (item + replicas).
- Demo mapping: the running pattern is an LTM `pattern` item with replicas; "watching heart rhythm"
  is an STM item.
- Cost: every belief now carries its replicas; replica retention per item may need a cap later
  (a policy, not a shape change).
