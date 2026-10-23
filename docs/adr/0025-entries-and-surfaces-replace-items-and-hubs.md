# ADR-0025: Entries and surfaces replace memory items and hubs

- Status: Accepted (2026-10-16, owner, #305)
- Amended: 2026-10-22 (Amendment 1, accepted by the owner 2026-10-22, #1122, revised #1143:
  an app's record stays until its app changes it; a contradicted one is marked `challenged` by
  the claim stated last); 2026-10-22 (Amendment 2, accepted by the owner 2026-10-22, #1032: a
  correction that names its statement is applied by the Core; `about_me` statements are
  editable); 2026-10-23 by ADR-0046 (accepted by the owner, #1319: an entry keeps each
  reporting app's handle; rule 5 is read per handle)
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

## Amendment 1 (Accepted 2026-10-22; #1122, #1143): an app's record stays until its app changes it

Accepted by the owner: "Accept ADR-0025 Amendment 1 as revised in #1154."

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

**Revised 2026-10-22 (#1143).** The owner kept points 1–3 and weighed loosening
them so a correction retires the app's record, then decided against it: "user correction =
contradiction on the old item, but does not remove it. The old, challenged entry should be more
clearly marked, so the Commander makes fewer mistakes." Added:

4. **The claim stated last prevails** (primitives rule 11, `core/surface/challenges.py`). An
   entry's `times.stated` is when its claim was made or changed to something else; evidence, a
   link or an `until` never moves it. Of the user's explicit correction (an entry a
   `user.correction` shaped) and apps' records joined by an active `contradicts` link, the one
   stated last prevails; at the same moment the user's correction prevails over an app, and two
   apps leave the contradiction open. Every surface marks the other `challenged` (`by`, and a
   note telling the Commander to act on the prevailing claim and to use a challenged app record
   only for its ids, to bring that app in line). The mark is derived when entries are rendered,
   never stored; in the stable layout (#677) a newly marked line is appended after the base like
   any changed line. A user's wish (`user.request`, #1122) and PPMA's own extractions and
   inferences mark nothing.
5. **Another app's newer record** contradicts the older one and prevails over it; the older stays
   until its app changes it (then it is the newer claim).
6. **An app's changed report takes back the user's correction** (spec §14 rule 19,
   `core/ingestor/prevailing.py`, `give_way`): when the app states its record anew after the
   user's entry, the user's entry is retired, `replaced_by` the record. Restating the record
   unchanged adds evidence only: the user's correction keeps prevailing (rule 5's user half).
7. **Forget this on an app's record** is offered again: rule 18 puts a user entry "The user asked
   PPMA not to rely on this: …" beside the record, linked `contradicts`, so the record is
   challenged. PPMA's memory changes; the app does not, unless PPMA commands it, and the GUI says
   so. `about_me` statements carry `challenged_by` (contract, additive); *What PPMA knows* hides
   a statement another shown one prevails over and notes on the user's correction that the app
   itself is unchanged.
8. Rule 10 still protects only `origin: app`: missions' and plan steps' situations and every
   extracted, inferred or user situation stay retirable when the Core judges them stale.

**Exception (owner, 2026-10-22, #1148).** Rule 10 has one owner-decided exemption, once: the
startup migration `core/facade/episode_until.py` gives each app `episode` that existed without an
`until` one end, as a situation, at first seen + 7 days, through
`primitives.owner_backfill_until`. Episodes made before #1158 had no `until` and no way to leave
the surfaces. The rule itself is unchanged for every other record and every later change.

## Amendment 2 (Accepted 2026-10-22, owner, #1032)

Accepted by the owner: "Accept ADR-0025 Amendment 1 as proposed in #1109." (Proposed in #1109 as
Amendment 1; numbered 2 because #1122's Amendment 1 reached `main` first.)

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

**With Amendment 1 (#1122).** An app's own record (`origin: app`) states what its app holds and
stays until that app changes it (primitives rule 10), so rule 18 never retires one: `replace`
and `wrong` keep the app's record and add the user's entry beside it, linked `contradicts`, for
the Commander to bring the app in line by a command. Since Amendment 1's revision (#1143)
`forget` adds a user entry against the record too, so the record is marked `challenged`, and the
panel offers *Forget this* on it again. Everything above holds for every other statement.

**Consequences.** Spec §4 ("no pins") and §14 rule 18, `docs/contract.md` §4 and §8,
`ARCHITECTURE.md` and `docs/specs/ppma-app.md` describe the change.
