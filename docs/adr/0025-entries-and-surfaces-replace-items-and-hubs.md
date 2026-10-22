# ADR-0025: Entries and surfaces replace memory items and hubs

- Status: Accepted (2026-10-16, owner, #305)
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

## Amendment 1 (Proposed 2026-10-22; #1122): an app's record stays until its app changes it

Context: on 2026-10-22 EventKit reported "Tennis match with friends" 16:30–17:30 (`origin: app`,
with its `event_id`). The user chose to move it to 17:30–18:30. Two `ingest.trim` passes then
retired the app's entry as "stale" hours before its `until`, although the calendar still held the
event and EventKit had reported no change. Point 5 let the Core retire any situation ("the Core
may retire attention"), so the trim's model could. The Commander, left with an extracted entry
and no `event_id`, could not issue `eventkit.move_block`.

1. **An app's record states what the app holds** (primitives rule 10). Neither the user nor
   another app retires an `origin: app` entry; only its own app does (or a typed rule acting on
   that app's report, such as rule 15's `closed`). The user's wish to change what the app holds
   is a request for a command to that app, not a retirement of the app's fact: a user's
   `supersede` of an app's record is applied as a `contradict`, so the user's words are kept as
   a new entry linked to the record, and the record stays.
2. **The Core lets go of an app's situation only after its `until`.** The exit check's let-go
   and a trim (the model's or `shrink`) may retire it once its `until` has passed, never
   earlier. Only the app gives its record an `until` it did not have, or brings its `until`
   forward or into the past (neither the Core nor the user's words may, or the next let-go would
   retire it early); a user's correction that carries such an `until` applies without it. The model's verbs that would are
   dropped and named in the rationale, as every refused primitive is.
3. User-stated and inferred situations are unchanged: the Core may still retire their attention
   at any time with a reason.
