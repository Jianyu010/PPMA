# ADR-0053: A withheld publication is activated by the owner's policy, per target scheme

- Status: Proposed
- Date: 2026-10-31
- Issue: #2211
- Extends: ADR-0049 (delivery is an owner-confirmed target port); ADR-0051 (reviewed mission
  repairs advance the same PR, and draft→ready binds to the published head)

## Context

Every GitHub delivery opens its pull request as a draft (`runtime/outbound_github.py`,
ADR-0049). Plenty of repositories run no CI on draft PRs, so PPMA can deliver a patch that then
sits indefinitely without a check, and the only way to start CI is the code connector's
`code.ready_for_review` tool, which a model has to choose to call after an owner confirmation
(ADR-0051). Nothing deterministic connects "delivery succeeded" to "the artifact is active".

The same shape is not specific to GitHub. A delivery target may publish something without
activating it: a document shared with no one, a message saved unsent, a calendar hold not
confirmed, a package uploaded to a staging lane. Activation is a second, outward-facing act —
CI starts, reviewers are notified, a recipient sees the file — so it deserves its own owner
rule rather than a model prompt. PPMA is a proactive daily assistant; GitHub is the first
scenario that can verify the mechanism, not its design centre.

Alternatives considered and rejected: promote unconditionally at delivery time (the owner loses
the chance to review the patch before CI and reviewers see it); let the Commander model decide
per delivery (inward-facing, unauditable, and subject to the same model-prompt gap as today);
add a promotion vocabulary per target (nothing is shared, and every new scenario re-invents the
policy and record).

## Decision

1. **The port names publication and activation separately.**
   `common/delivery.DeliveryReceipt` gains `withheld: Withheld | None` — a `kind` (`draft`), a URL
   (where the withheld publication lives, when the receipt's URL does not name it), and the head
   the target published. A target that publishes active artifacts reports `None` and needs
   nothing else. `PromotableDelivery.promote(PromotionRequest) -> PromotionReceipt` is the one
   extra method a withholding target implements. Neither names a pull request.

2. **The owner sets one policy per target.** `PromotionPolicy` is `auto | ask | never`, and
   `PromotionRules` resolves it for a whole target: its own rule decides, otherwise its scheme's,
   else it asks. The rules come from `~/.config/ppma/promotion.json` — beside `engines.json`,
   `{"schema_version": 1, "promotion": {"<selector>": "<policy>"}}` — and from
   `PPMA_DELIVERY_PROMOTION` (`<selector>=<policy>` pairs, e.g. `github=auto`), both read in
   `bootstrap`. A selector is a scheme (`github`) or a whole target (`github://owner/repo`), so
   one repository can be activated while the rest of its scheme keeps asking. A rule that names a
   GitHub repository decides that repository's deliveries whatever base they name — a base query
   refines the revision, not the destination, exactly as the Runtime locks and adopts the two
   spellings as one publication — and a rule that names the base itself is more specific, so it
   wins. The environment overrides the file for the same selector — an operator's act for one run
   must not be silently defeated by a saved setting — while a more specific selector still beats a
   broader one. A selector folds exactly like the record's target, so `GitHub://Owner/Repo` and
   `github://owner/repo` are one rule and a rule can never name a publication the record does not
   have. A mistyped entry, a selector that names nothing, a file of another schema version and
   two rules that fold into one each fail before serving starts; a missing file means nothing is
   configured, so every target asks. The policy is never chosen by a model, a mission, or a
   connector.

3. **Activation is committed state, separate from the delivery.**
   `DeliveryRecord` gains `promotion` (`none | pending | promoted | failed | skipped`),
   `promotion_kind`, `promotion_head`, `promotion_url`, `promotion_error` and `promotion_at`,
   all defaulted so records written before this change keep parsing. `promotion_head` is one
   opaque revision token — a commit, a version, a document revision — not a SHA, so a target
   without git binds what it published. `promotion_url` is the `Withheld.url` the target named,
   falling back to the receipt's URL, and it is what the promotion addresses. Values a target
   reports are bounded to what the record holds — the whole value is checked before it is
   bounded, so nothing is truncated into a different revision — and every commit re-validates the
   record: a target's own revision must never write a record `list()` then skips. A success
   receipt whose URL the record cannot hold is recorded as a failed delivery with that reason,
   never raised from a delivery that has already been published, and a revision too long for the
   record is simply left off it. A promotion failure leaves the delivery `succeeded`: the
   artifact is published either way, and a retry is a promotion, not a second delivery. The
   record says one thing: `none` carries no kind, head or URL, and the record validator refuses
   that combination, so a reader can never take a binding out of an active publication.

4. **The order is delivery commit → activation.** The Runtime commits the succeeded delivery
   (and its pending or skipped promotion) first, then, under `auto`, calls the target. A crash
   between them leaves a recorded `pending` promotion; the owner route finishes it, and a
   repeated confirmed request finishes it too under `auto`. Nothing is ever an unrecorded
   external write. Both entry points take the same per-delivery lock key, derived from the
   record rather than from whichever spelling the caller used, so one delivery is activated
   once. A target's identity folds its scheme for every scheme, and below that only where the
   scheme says case carries no meaning — a GitHub repository name; a mail or document path keeps
   the case the owner wrote. `GitHub://owner/repo` and `github://owner/repo` are therefore one
   publication, one record and one lock.

5. **The only execution paths are the policy and the owner route.**
   `POST /_local/deliveries/{id}/promote` (loopback, owner-authenticated) activates a `pending`
   or `failed` promotion; it is idempotent per delivery and never promotes a different head than
   the recorded `promotion_head`. A `skipped` (`never`) record refuses the route. A target that
   cannot activate what it published is a typed refusal on that route; under `auto` the same fact
   is recorded as a `failed` promotion with its reason, never raised out of a delivery that has
   already succeeded. The owner's Feed is the surface for this route: a `pending` record is listed
   as a card that waits for the owner and carries its own `delivery_id`, `target`, `promotion` and
   `promotion_kind`, so the page activates exactly the record it names through that same route,
   and the card follows the committed record (#2223). `ppma deliveries` and `ppma promote <id>`
   are the same surface on a command line (#2229): they are clients of the running server's owner
   routes, not a second writer of the data directory, and the token they read is the server's
   own.

6. **GitHub binds the promotion to the published head and verifies by read-back.**
   The target refuses a URL outside the target's repository, a kind other than `draft`, or a
   missing head; it reads the PR (open, same repository, head equal to `promotion_head`), calls
   `markPullRequestReadyForReview` by node id, then reads the PR again. Success is only what the
   read-back establishes (ADR-0051: the mutation takes no expected SHA). An already-ready PR is
   a no-op success. The target never merges, never force-pushes and never promotes a foreign PR.

7. **The code connector is unchanged.** `code.ready_for_review` remains the model-mediated,
   owner-confirmed path inside a conversation (ADR-0051). This decision adds a deterministic,
   owner-policy path beside it; both obey the same head binding and the same no-merge rule.

## Consequences

- A repository that skips draft PRs can be wired with `PPMA_DELIVERY_PROMOTION=github=auto`, or
  saved as `"promotion": {"github": "ask", "github://owner/repo": "auto"}` in `promotion.json`
  when only that repository should activate on its own. A delivered patch starts CI without a
  model asking. Left unset, behaviour is exactly what it was: the PR stays a draft, recorded as
  `pending`, and the owner promotes it explicitly.
- Every scenario that wants activation shares the receipt field, the record, the policy map and
  the owner route; it implements one method and reports its own `kind`.
- The Feed can show a publication that is waiting for the owner (`pending`) or one PPMA could
  not activate (`failed`) without a second record type.
- Such a card is not only visible but *announced* where the owner asked for announcements
  (#2232): the release timer takes a source of items that ask the owner for something, supplied
  at the composition point, so a delivery waiting on a person obeys the same quiet hours, the
  same daily cap and the same one-reservation-per-id rule as a question. The Core still sees no
  delivery store; the surface that holds the records reports them.
- Promotion adds at most one committed record update and one target call per delivery; `ask`
  and `never` add none.
- Not covered here: the deterministic CI observer, per-repository `required_checks`, automatic
  repair dispatch, and merging. They stay separate work.
