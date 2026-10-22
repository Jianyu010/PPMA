# ADR-0025: Entries and surfaces replace memory items and hubs

- Status: Accepted (2026-10-16, owner, #305)
- Amended: 2026-10-22 (Amendment 1, accepted by the owner 2026-10-22, #1032: a correction that
  names its statement is applied by the Core; `about_me` statements are editable)
- Date: 2026-10-16
- Supersedes: ADR-0016 (memory model: items, tiers, fixed shape), ADR-0018 (the
  surface: hubs and attention); amends ADR-0013 and ADR-0017's scope rule (categories and verbs
  are extension-only plug-ins, never overrides)
- Spec: `docs/specs/epistemic-core-v0.md` §4, §5, §7, §9–§12

## Context

ADR-0016 and ADR-0018 gave memory a fixed item shape (identity key, claim, replicas, support,
tiers, pins) and a surface of hubs with an importance curve, decay and threshold timers. The
real-model rehearsals (#197–#253) showed that almost every failure was the model not *seeing* the
right state: each question got a flat pile of records rationed by a priority list, and the fixes
kept re-ranking that pile; decay crossings and support arithmetic cost model calls where nothing
epistemic happened (#225, #254). Epistemic Core v0 (#256, #281) was built beside the pipeline and
is the default since #307; the pipeline and its memory kernel go with #278.

## Decision

1. **One kind of thing: the entry.** An entry holds one claim (text plus structured data), its
   category, origin (`user`, `app`, `extracted`, `inferred`), a confidence the model sets (1 for
   what the user or an app stated), a tier (`profile` or `situation`), an `until` for situations,
   typed links, a lifecycle (`active` or `retired`, with the replacing entry) and its evidence as
   replicas. There are no hubs, no identity keys, no support arithmetic, no importance score and
   no pins: a `user.correction` is user input at confidence 1.
2. **Two surfaces, derived by confidence.** The external surface is every active entry at or
   above the threshold (default 0.5; a category plug-in may override); the internal surface is
   the rest, held as hypotheses. The split is a view, not state. The external surface is what the
   Commander acts on and the only thing an outsider sees; `about_me` renders it.
3. **Evidence stays inside.** Replicas are never rendered on a surface and never reach an
   outsider (spec §14 rule 6). The surface is kept small by design (no replicas, situations
   leave when they stop mattering), never by a budget; size is a trigger for a trimming pass.
4. **Attention is `until`, decided by the model.** Every situation carries an `until`; when it
   passes the model decides keep (a new `until`), act, or let go. There is no decay curve and no
   threshold timer.
5. **Nine primitives are the only memory rules**, enforced in pure code (`core/surface/`): ids
   must exist, a retired entry is read-only, origin derives from the event's real source, an
   app's or the user's own record changes only by them (the Core may retire attention), `until`
   only on situations, links need their target, every change is stamped. Nine verbs are data over
   the primitives; ten categories are data the model reads. Suites extend both as namespaced
   plug-ins and never replace a built-in or another app's.

## Consequences

- `core/memory/` (items, hubs, reducer, policies, support) is removed (#278 S2) with the
  "Memory is pure" import-linter contract; `core/surface/` keeps the purity contract.
- The wire shape of memory views is unchanged: `about_me` statements come from the external
  surface, `editable` is always false (there is nothing to pin), origins map `user`/`app`
  as stated and everything else to `inferred` (ADR-0024's tolerant reader covers the values).
- ARCHITECTURE.md §4–§5 (memory, surface) are rewritten around entries and surfaces (#278 S5).

## Amendment 1 (Accepted 2026-10-22, owner, #1032)

Accepted by the owner: "Accept ADR-0025 Amendment 1 as proposed in #1109."

**Context.** Decision 1 says "no pins: a `user.correction` is user input at confidence 1", and the
consequences keep `editable` always false. The owner now corrects memory from *What PPMA knows*
(Edit, That's wrong, Forget this on one `about_me` statement), and #1032's acceptance criterion
is that the correction shows as `origin: user` on the next view and PPMA never overrides it.
Weighed by the model alone, a correction may not reach that state: the rule 5 test shows a
model's `replace` on an app's entry keeps it `origin: app`, an empty or failed answer changes
nothing, and nothing in the contract told *forget* apart from *wrong*.

**Decision.**
1. `user.correction` gains an optional `action` (`replace | wrong | forget`, contract
   `CorrectionAction`, additive; an unknown value reads as none, ADR-0024).
2. A correction with `statement_id` (an active entry) and `action` is applied by the Core after
   the model's verbs, whatever they were, and when the model failed for good (spec §14 rule 18,
   `core/ingestor/corrections.py`): `replace`/`wrong` retire the entry, `replaced_by` a user entry
   holding the correction's text (confidence 1, same category and tier); `forget` retires it with
   nothing in its place. No new write path: the event goes through intake and the `Committer`
   like any other, and the GUI only reports it (`POST /_local/corrections`, posted by `inbox`).
3. Protection is decision 5 as it stands: a user entry changes only by the user. There is still
   no pin flag and no separate pinned state; "pinned" is the user origin.
4. `about_me` statements are `editable` unless they are work an app holds (ADR-0039 rule 9).

**Unchanged.** A correction with no `action` stays plain user input weighed by the model. An app
that later reports the old fact again creates its own entry beside the user's; it never changes
the user's.

**Consequences.** Spec §4 ("no pins") and §14 rule 18, `docs/contract.md` §4 and §8,
`ARCHITECTURE.md` and `docs/specs/ppma-app.md` describe the change.
