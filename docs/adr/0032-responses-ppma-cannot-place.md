# ADR-0032: Responses PPMA cannot place, and premises on commands

- Status: Accepted (owner, 2026-10-17)
- Date: 2026-10-17
- Amended: 2026-10-17 (Amendment 1, accepted by the owner, #262 live check: a `ui.*` premise,
  the episode text, one Core notice per wake; the existing-entries point is deferred)

## Context

PPMA#262: in the 2026-10-15 rehearsal two replies arrived to an invitation PPMA had never sent.
Intake said so in its rationale, but the rationale is not state: the action phase re-derived the
situation, ran the guide's accept path, confirmed a slot and told the user it was confirmed. The
decline led to nothing and the user was never told. v0 (ADR-0025, ADR-0026) closed part of it: an
outcome or answer is correlated by `causation_id` to its command's open work. Still open:

1. a response to something PPMA never did is ingested like any event;
2. intake's finding does not reach the Commander as committed state;
3. a command does not say what must be true for it to be right, so nothing can check it;
4. the user is not told about an event PPMA cannot place.

The fix must hold on any suite and any model without a guide line saying it (#258, #259).

Alternatives considered: (a) a mechanical check only (an event whose `causation_id` names no PPMA
command): it misses the common case, a mail reply carries no PPMA id; (b) a separate correlation
ask per event: one more model call on every event for a rare case; (c) guide prose ("only after
the invite was sent"): not a guarantee, and exactly what failed.

## Decision

1. **Jurisdiction judges, the Core records.** Single-event jurisdiction answers one more optional
   field, `unplaced`: what the event takes for granted that PPMA did, when neither surface nor the
   open work shows it. No extra call. On an app event (never `user.*`, an outcome or a mission
   report) the Core marks each entry the event created with `unplaced: {presupposes, app}`, or
   creates an `episode` situation that carries the mark, and wakes the Commander (`unplaced`).
   The mark is entry state, rendered on the surface and in `WOKE_BY`; it is never cleared in place.
   An entry that supersedes it (the user or a record accounted for it) starts placed.
2. **Commands declare premises.** A Commander command may name `premises`: entries or open work
   that must be true for it to be right. Each must resolve to an active, placed entry or a work
   record in view, or the command is withheld as unmet with the premise named.
3. **Fixed Core rule 12.** An unplaced entry may only be told or asked about: a non-`ui.*`
   command, a dispatch or an effect plan bound to it (`about` or `premises`) is withheld as unmet;
   on a wake about one, such an effect with no `about` is withheld too; when no `ui.*` command names
   it on the wake of the commit that marked it, the Core adds a `ui.notify` to the app the event
   came in, once ("…presupposes X, which PPMA has no record of. Did you do this yourself?"). An
   unregistered app is recorded as unmet; the notice never goes to another app (clarified in the
   #393 review).

No contract change: `unplaced` and `premises` are fields of the Core's internal answer shapes and
state. The action plan schema (prompts doc §3, §5) gains the two optional fields.

## Consequences

- The S1 symptom cannot recur when jurisdiction notices it: the confirmation is withheld and the
  user gets one honest notice. When jurisdiction misses it, behaviour is as before; premises give
  the Commander a second, model-declared check.
- `premises` is optional, so a model that omits it is not checked by it; rule 12 does not depend
  on it.
- A `ui.ask` about the unplaced entry is the model's better answer and suppresses the Core notice.
- Not covered: an outcome whose `causation_id` names no PPMA command (left to ingress), batch
  intake (history is not a response), and the perturbed-world check (#261).
- Enforced by `core/ingestor/applying.py` (`mark_unplaced`), `core/commander/assemble.py` and
  `tests/api/test_unplaced.py`.

## Amendment 1 (Accepted 2026-10-17, owner, #262 live check)

The live check of the S1 replies (#262) found the decision inconsistent. Point 2 withholds any
premise that is not "an active, placed entry", so a `ui.ask` naming the unplaced entry in
`premises` was withheld; point 3 and the Consequences say such an ask is the model's better
answer and suppresses the Core notice. Live models do name the entry in `premises` (all three
decide answers did), so the user got the Core fallback instead of the model's question.

1. **Point 2, for `ui.*` commands:** an unplaced entry is a resolved premise. Telling or asking
   the user about it is what point 3 allows. A premise that resolves to nothing still withholds
   the command, `ui.*` or not.
2. **Point 1, existing entries: deferred (owner).** The live check saw an unplaced response
   reinforce a relation, replace an entry and resolve an episode on the same intake, although the
   prompt says not to apply verbs as if the earlier action had happened. A Core rule dropping every
   verb that touches an existing entry was built in PR #395 and taken out again: PPMA starts by
   learning from every event, and a constraint is added only if real use shows this going wrong.
   Only the entries an unplaced response creates are marked; an existing entry it changes is not.
3. **Point 1, the episode:** the episode the Core creates when the event left no entry claims what
   the event says (its records, else its summary), not a generic line. `unplaced` holds a short
   noun phrase of what the event takes for granted; the reasoning goes in the rationale. The
   notice reads "<claim>. PPMA has no record of <presupposes>. Did you do this yourself?".

4. **One Core notice per wake (owner, for now).** The Core's notice is a backstop for a silent
   model. It already groups the entries newly unplaced in one wake into one notice per app; it
   does not merge across wakes, so two responses ingested as two wakes may give two notices.
   Batching across events (batched processing and batched notices) is later work, to be
   decided from real use.

## Amendment 2 (2026-10-22, live calendar showcase)

Point 1 says an entry that supersedes the unplaced one starts placed when "the user … accounted
for it". Live, the user was asked about an unplaced meeting invitation, answered "move the tennis
match", and every move was still withheld by point 3: an answer creates no superseding entry, and
the answered ask, retired once answered (rule 14), was not a premise on record either.

1. **A user's answer accounts for what was asked.** An unplaced entry named in the `about` of a
   `ui.ask` the user answered (it ended `answered`) with an answer that does not deny it counts as
   placed for point 2 and point 3. A denial ("No, I never sent that", "don't book it") answers
   the ask but accounts for nothing (#1119 F1). It is read deterministically and fails closed: any
   negated clause denies, except a reassuring idiom ("No problem, book it") and a contrast after a
   clause that goes ahead ("Move it to 5:30, not 4:30"); a mixed answer denies, so PPMA holds back
   rather than act on a refusal (#1119 F2-F5); a contraction typed without its apostrophe or a
   bare "Nope" denies too (#1119 F6). The latest answer about an entry, in the order answers
   came in, decides it, so a later denial takes back an earlier go-ahead (#1119 F7, F9); an
   answer with no text decides nothing (#1119 F10). A dismissed, expired, silent or
   rejected ask places nothing.
2. **An answered ask is a premise on record.** A command may name such an answered ask's id in
   `premises`; a denied one resolves to nothing.

The mark itself stays on the entry (point 1: never cleared in place); only the Commander's checks
read it as accounted for. Enforced by `core/commander/assemble.py` and `tests/api/test_unplaced.py`.
