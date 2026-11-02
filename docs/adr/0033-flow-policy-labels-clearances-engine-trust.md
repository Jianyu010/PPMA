# ADR-0033: Flow policy: sensitivity labels, clearances and engine trust

- Status: Accepted (owner, 2026-10-17)
- Amended: 2026-10-17 (Amendment 1, accepted by the owner, #428: `ui.*` back to the event's app);
  2026-10-18 (Amendment 2, accepted by the owner, #609: `ui.*` to the PPMA app's own inbox);
  2026-11-02 (Amendment 3, accepted by the owner, #447: one retry of a refused ask over the
  permitted view, with the withheld entries named in the basis)
- Date: 2026-10-17
- Issues: #178 (green light for real personal data), #137 phase 3 (flow policy), #159 (engine
  trust levels), #164 (missions outside PPMA's process)
- Related: ADR-0007 (provenance), ADR-0011 (silence), ADR-0025/0026 (entries, the Commander),
  ADR-0028 decision 8 (labels on the ports), ADR-0029 decisions 5 and 8, ADR-0030 (owner-only
  routes), ADR-0032 (withheld commands are recorded as unmet)

## Context

PPMA is the one place that sees every app, and every command it writes can carry information
from any app. That is the point of PPMA, and it is also a leak path (#137): a run booked as
"Run: weight up 2 kg" in a calendar shared with colleagues; a mail to a trainer that mentions a
blood pressure the user never chose to share. Relevance can't catch these, because the
information *is* relevant. The same holds toward engines: health context sent to a cloud model
vendor, or a dispatch envelope sent to a third-party harness, is egress too (#159). And a
tool-using harness must not run where it can read PPMA's database (#164).

Before a real person's data flows through a real connector or to a model vendor, PPMA must know
what may leave it and to whom (#178). Nothing on `main` knows that today: manifests carry no
sensitivity, entries do not record which apps shaped them, and every model question goes to the
configured agent whatever it holds.

Alternatives considered:

- **Taint every command with the whole surface the Commander saw.** Sound, but every command
  would carry every label on the surface, so the user would clear everything on day one and the
  policy would mean nothing.
- **Filter what the Commander sees per target app.** One Commander call decides for every app;
  per-target calls multiply the cost of every wake.
- **Reduce a command to a `limited` form** (times and generic titles, no values) instead of
  holding it. Needs a per-tool understanding of which arguments carry values; deferred (below).

## Decision

1. **Labels.** Four sensitivity labels: `health`, `financial`, `personal`, `general`. An app
   declares one per emitted event type in its manifest (`EventTypeDecl.sensitivity`, additive).
   The owner may set the label of any event type per space; that setting wins over the manifest.
   **Unknown is sensitive:** an event type with neither (an undeclared type, a standard type such
   as `user.*`, `command.outcome` or `import.item`, an unregistered app) counts as `health`,
   `financial` and `personal` at once. `general` never needs a clearance.

2. **Entries record what shaped them.** Every entry keeps the `(app, type)` of each event that
   created it, changed it or added evidence to it (`shaped_by`, Core-written, never rendered).
   Labels are resolved from it at check time, so a later manifest or owner label applies to
   entries already held. An entry's labels are its own sources' labels plus those of every entry
   it links to, transitively. The trimming pass, which saw both surfaces, records all their
   sources on what it changes; a mission report's entries record the sources its dispatch
   carried. An entry stored before this ADR (no record) counts as unknown.

3. **A command's flow.** The `(source app, label)` pairs of the entries it binds (`about`,
   `premises`), of the entries and answered work that woke the Commander (the wake is the Core's
   fact, not the model's claim), of every answer the Commander saw (an answered query is its
   app's information; a mission report carries its dispatch's entries), and, when the command
   binds no entry, of the whole external surface. A plan keeps what the decision that installed
   it carried beyond its `about` (`flow_sources`); each effect step is checked at install and
   again inside the commit of every fire, against the plan's entries as they are then plus that
   kept flow. An entry with no or an empty provenance record counts as unknown.

4. **Clearances.** Per space, per `(label, target app)`: `full`, `deny` or `ask`. `ask` is the
   default and means "not decided". A clearance is user-pinned state: set only by the owner
   through owner-only routes (ADR-0030), committed by the Core, never written by learning
   (invariant 11's rule). Defaults that need no setting: information from an app back to that
   same app, and `general` information to any app.

5. **The check.** Before a command is issued, every pair of its flow must be allowed: the pair's
   app is the target, its label is `general`, or the `(label, target)` clearance is `full`. A
   command with any other pair is **withheld as unmet** (ADR-0032's record), with a reason naming
   the label, the source app, the target and whether the owner denied it or has not decided. The
   other commands of the decision still issue. A pair held for `ask` is recorded as a **pending
   flow** per `(label, target)` (first and last time held, count, an example command type) and
   listed on the owner's flow route; the owner's answer (`full` or `deny`) is pinned and clears
   the pending record. The ask-once question renders that list once the inbox exists (#286); until then the
   owner answers on the route or in PPMA's app. Its wording names the direction: "Let PPMA use
   your health and financial information when acting in Calendar?" (the app reads nothing; the
   clearance lets PPMA build commands for it from that information). Pending pairs of one target
   are one question with a choice per label and Allow all / Never for all; each answer is still
   one per-`(label, target)` clearance (#812).

6. **Engines (#159).** Every ask and every dispatch envelope carries the union of the labels of
   everything that informed it (ADR-0028 decision 8); the Core stamps it. Each engine has a
   trust level, `local`, `approved-cloud` (a data-processing agreement, no retention) or
   `cloud`, which seeds the labels it is cleared for: all, `general` + `personal`, and `general`
   only. The owner sets an engine's level and its cleared labels in the install's configuration
   (`ppma serve --agent-trust`, `--agent-clear`); they are pinned config, never learned. The
   default level of a built-in agent: `fake` is `local`; every other engine is `cloud`, one on
   this machine too until the owner says `local` (a loopback address may be a tunnel to a
   vendor), and so is an engine configured in PPMA's app. HyperAgent checks each
   request against the engine that would answer it and refuses with `NotClearedError`
   (permanent) before anything is sent. The refusal is visible to the Core: it is recorded like
   any failed ask (spec §14 rule 11), naming the labels and the engine. The Core does not retry
   with less context in v0. Engine clearance lives in HyperAgent's configuration, not Core
   state, because HyperAgent is the layer that knows which engine answers a request.

7. **Missions are fenced (#164).** A tool-using mission runs in its own process, confined by the
   OS: it can read neither PPMA's config directory nor its data directory, it writes only inside
   its workspace (and the engine's own state), and the whole process group is killed at its
   deadline. Its envelope passes the engine check of decision 6 before the run starts.

8. **The bridge repeats the check** (#137 phase 3) on everything it sends to an app, from the
   same manifest labels; that lands with the bridge. Memory views, `explain` and converse stay
   owner-only (ADR-0030) until reads are filtered by flow policy.

9. **Not in v0.** The `limited` clearance (a reduced command instead of a held one) is a later
   additive enum value (ADR-0024). Retrying an engine-refused ask with less context is a later
   Core feature. A held command is not re-sent when the owner clears its flow; the next wake
   decides again. *(Note, #437: clearing a held pair to `full` is itself that wake: the
   clearance's decision commits a `flow_cleared` wake record, so the Commander decides again
   on the held work at once.)* *(Amendment, #446: the `limited` clearance lands as the additive
   enum value this decision allowed. A command whose uncleared pairs are all `limited` is
   issued without the arguments that carry values: a tool's `input_schema` property declaring
   `x-ppma-carries: time` or `title` is kept, `value` or no declaration is dropped — the hint
   fails closed — and a required property that would go, a command left with no argument, or
   any pair that is not `limited`, holds the command whole. A kept property whose text copies
   surface content behind an uncleared label is dropped as well, a plan step also drops the
   arguments recorded as copied at install, and a plan's install check reads the reduced form
   it will fire with. What was removed is a `flow_reduced` basis ref naming the arguments,
   recorded only for a command that is actually issued; a pair set to `full` after `limited`
   wakes the work its limited hold withheld, as `deny` does.)*

## Consequences

- The north contract gains, additively: `Sensitivity`, `EventTypeDecl.sensitivity`, and
  owner-only `GET /v0/spaces/{space}/flow`, `PUT /v0/spaces/{space}/flow/clearances/{label}/
  {target}` and `PUT /v0/spaces/{space}/flow/labels/{type}` (docs/contract.md).
- The ports change under ADR-0028 decision 2: `sensitivity` on `ContextBlock`, `Attachment`,
  `AskRequest`, `ContextItem` and `DispatchEnvelope`, and `NotClearedError` in `ports/errors`.
- **Known weakness: binding is the model's claim.** The Commander saw the whole external
  surface and could write an unrelated fact into a command bound elsewhere. The wake's own
  entries (decision 3) and the empty-binding rule narrow that, they do not close it; a content
  check is a later step. The provenance is also conservative (anything with a health ancestor
  counts as health), so the policy will over-block at first. Holds are recorded per pair, so how
  often it blocks is measurable from the ledger and the pending list. *(#437: each hold is a
  `flow_hold` basis ref; `/_local/status.flow` and the soak report count holds and engine
  refusals.)*
- Every live engine starts cleared for `general` only, and unlabelled apps carry every
  sensitive label, so a live install refuses most asks until the owner chooses. That is the
  gate working: the owner decides once, per engine, what it may see. Synthetic runs (`make soak`,
  live tests) clear all labels explicitly.
- Fixed Core rule 13 (spec §14): a command, dispatch or plan step never carries a label its
  target is not cleared for.
- The owner also sets engine trust in PPMA's app (#433): each configured engine slot (main,
  System-1) has its own level and cleared labels, saved with the non-secret engine settings and
  checked by its own `ClearedAgent`; the flags of decision 6 are the default of a slot with no
  pin. The app's Privacy area answers pending flows and edits clearances and labels on the
  owner routes until the inbox (#286) asks them.

## Amendment 1 (Accepted 2026-10-17, owner, #428)

**Context.** The live re-run of #262's replies beat on a default space (no clearances,
unlabelled suite apps) showed rule 13 withholding the model's every `ui.ask` and `ui.notify`:
their flow carries what the bound entries link to (an imported file, another app's mail), and
the model often sent them to a third app. The user only ever got the Core's fixed-text rule 12
notice, which skips the check because the Core wrote it and sends it to the event's own app.

**Decision.** A `ui.*` command (`ui.notify`, `ui.ask`, `ui.deliver_brief`) to an app that an
event of the waking commit came in is not checked by rule 13. Telling or asking the user in the
app where the thing happened is the user being told, as decision 4 already allows for that app's
own information. Every wake record names those apps (`from:<app>` refs, rendered as `came_in`
in `WOKE_BY`), and the decide framing tells the model to send `ui.*` there. A `ui.*` command to
any other app is checked as before, and so is every effect command. So is a plan's `ui.*`
step: it fires later, on a timer, where no event came in.

**Consequences.** The event's app may receive, in the model's wording, details from other
sources (another app's information, an import) that it was not cleared for. That is the price of
letting the model tell the user where they are; the owner accepted it over keeping the user on
the Core's canned notice. Rejected: exempting every `ui.*` (any linked app could be picked as a
channel for sensitive details), no change (the user never hears the model on a default space),
and an owner-chosen UI app (a new owner setting; can come later if real use asks for it).

## Amendment 2 (Accepted 2026-10-18, owner, #609)

**Context.** With #599 the PPMA app is an app itself: `inbox`, served by the PPMA process and
read only by the owner, through loopback, owner-only routes (ADR-0030). A live check (Claude
Code, a calendar clash plus a mail asking to move the event) showed the Commander following the
decide framing. It sent the one `ui.ask` to the app where the mail came in, `mail`, although the
question concerned two apps, and the inbox stayed empty. Under rule 13 as it stands, a `ui.*` to
`inbox` would also be withheld on a default space. The flow of almost any cross-app notice
carries a label (decision 1: unknown is sensitive), and the inbox is cleared for none.

**Decision.**

1. A `ui.*` command (`ui.notify`, `ui.ask`, `ui.deliver_brief`) to the PPMA app's own inbox
   (`records.INBOX_APP`) is not checked by rule 13. The same holds for a plan's `ui.*` step to the
   inbox, at install and at every fire. The inbox is PPMA's own process showing the owner what
   PPMA holds. Nothing leaves PPMA, so there is no app to clear. Effect commands are never sent
   to it (it has no tools), and every other app is checked as before. The exemption holds only
   while `inbox` is PPMA's own identity: no other app may register a manifest as `inbox`, and no
   app token is minted for it, so its stream reaches nobody but the PPMA process (#609).
2. The decide framing names where `ui.*` goes. It goes to the app the event came in (`came_in`)
   when the matter is that app's own. It goes to the inbox when the matter spans several apps or
   none (a timer, a plan, a mission's result), when there is no `came_in`, or when the `came_in`
   app cannot show it (no user, or not connected; TOOLS marks both). The Core does not enforce
   the choice. The model may still pick another app, which rule 13 then checks.
3. The Core's own notices (rule 12, the `user.request` acknowledgement) keep their target for
   now. Moving them to the inbox is a separate change once the routing above has been seen live.

**Consequences.** Cross-app notices and questions reach the user on a default space without the
owner clearing each label for each app. The owner sees details from every source in the inbox,
which is what `about_me` already shows them. If an inbox ever runs outside the owner's machine
(a phone, a shared space, the bridge serving other people), this exemption no longer holds and
needs revisiting. Rejected: clearing the inbox for every label by default, because a clearance
is user-pinned state (decision 4) and a default pin is not the owner's choice. Also rejected:
exempting every `ui.*`, for Amendment 1's reason, and keeping the framing as is, because the
live check shows cross-app questions going to whichever app the last event came from.

## Amendment 3 (Accepted 2026-11-02, owner, #447)

**Context.** Decision 6 says the Core does not retry with less context in v0, and decision 9
leaves "retrying an engine-refused ask with less context" as a later Core feature. Meanwhile
every live engine starts cleared for `general` only (the consequences above), so one uncleared
entry in a space's surface refuses the whole gate, jurisdiction or decide ask for that event —
even when the entries the engine may not see are a handful and the rest is general. The refusal
is correct, but it costs the user the answer to a question the permitted material could carry.
A retry is safe only if it is the same ask over a *permitted view* — whole entries left out and
their labels gone with them — not the same content with a lower stamp, and only if the decision
says it decided with less. This amendment activates decision 9's later feature under those
conditions.

**Decision.**

1. **The permitted view is rendered, not edited.** Each stage that asks over a space's surface
   hands the ask a part (`asking.Reducible`) that can render itself again from the entries whose
   provenance the engine's trust permits. Eligibility is per entry, from `shaped_by` and the
   entries it links to transitively (decision 2), computed by the same labeller as the stamp:
   an entry is permitted when its labels are all permitted, and a permitted entry that links a
   sensitive one is not. Nothing is deleted from rendered text, no block is dropped blind, and
   the rendering the retry carries is built by the stage's own renderer (`Surfaces.blocks`, the
   gate slice's selection, the Commander's external surface), so a retry never shows a subset
   the normal ask could not have produced. A retry is never rendered through a stable layout: an
   Ingestor stage wired with `SurfaceLayouts` re-renders the permitted entries plainly, so the
   layout's base is neither inherited by nor extended from the retry, and a later full ask still
   finds the base it built. The retry is wired only where a fresh subset rendering exists: gate,
   intake, jurisdiction (single, burst and batch) and the Commander's decide. A Commander with a
   stable `SurfaceLayouts` is not reducible — its one surface block *is* the layout, and that
   layout is not a rendering of a subset — and neither is any ask over an unstamped surface.
2. **Labels are recomputed from what the retry carries.** The retry's sensitivity is the union of
   every label the new request's material adds, recomputed exactly as the first request's was:
   the stage's fixed material (the event, the question, the records it asks about, open work's
   answers) plus the kept entries. The Core reduces only when the engine's missing labels are all
   ones the surface part added and every fixed label is permitted; a missing label the fixed
   material carries keeps the refusal. A part that would drop no entry, or a retry whose
   recomputed labels still exceed what the engine is cleared for, is not sent. The retry's own
   labels then go through the same `ClearedAgent` check as any ask, because a retry is a new
   request, not an exemption. Attachments and conversation history are never dropped, and a
   question the fixed material carries is never rewritten.
3. **One retry, after a pre-egress refusal only.** Only `NotClearedError` is caught — the engine
   never saw the first request, so nothing confidential left the process and the retry is a
   second first send. A second refusal propagates as the stage's refusal, and the Core retries at
   most once per ask. Routing, clearance checks, deadlines and budgets are untouched: the retry
   is an ordinary ask that pays its own call and obeys the same budget and deadline, and no retry
   happens when the ask has none.
4. **The decision records what it left out.** Once the retry answers, the stage records the
   withheld identities — the labels and the entry ids, machine-readable — and the committed
   decision's basis gains a `withheld` ref per ask that names them with the note
   `decided with less context` (`Withheld.basis`). Nothing confidential is recorded: names and
   ids only, never the content of a withheld entry. The record is the Core's basis ref, never a
   HyperAgent memory write — HyperAgent saw neither the first request nor the withheld material.
5. **Fail closed until the tests say otherwise.** Where the Core cannot prove the reduction safe
   — an unstamped ask, attachments, history, an uncleared or untraceable event, a sensitive
   open-work answer, a sensitive entry the wake names, a wake's model-written receipts, the
   Commander's stable layout — the refusal stands as it does today, with zero egress. Model text
   carries the labels of the ask that wrote it: the gate's reason is stamped with the `FILTERS`
   rows it was written over as well as the surface, and a resumed checkpoint records what its
   gate asked, counting as every sensitive label when an older record does not say. The offline
   negative matrix (`tests/core/ingestor/
   test_reduction.py`, `tests/core/commander/test_reduction.py`, `tests/core/test_asking.py`)
   covers the positive case — a mixed health/general surface answered by a general-only engine
   over the permitted entries, with the withheld entries named in the basis — and each refusal
   above, plus the one-retry cap and the engine check on the retry.

**Consequences.** On a live install whose engine is cleared for `general` only, a space with one
health entry no longer loses every ask: the gate, jurisdiction and decide questions are answered
from the general entries, and the decision names what it did not see. The user may read a
decision that lacked context it would have used; the basis ref makes that visible in `explain`
and the ledger rather than hidden. The model's answers may differ from what it would say with
the full surface, which is the accepted cost of answering at all. Rejected: lowering the stamp
on the same content (a label downgrade, decision 5's failure mode), retrying on any permanent
failure (a malformed answer or a timeout has nothing to do with what the engine may see, so the
retry would pay for the same failure), and dropping attachments or history to fit (those are not
the Core's to drop).

*Accepted by the owner on 2026-11-02 (#447). This amendment records an activation of decision 9's
later Core feature; the implementation ships with it and keeps today's fail-closed behaviour
wherever the reduction is not proven, so acceptance is a question of whether the permitted view is
the right reduction, not of whether refusals still hold.*
