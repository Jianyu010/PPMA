# Changelog — ppma-contracts

Semver. While on 0.x, a breaking change bumps the minor version. Consumers must ignore unknown
fields and message types (tolerant reader), so additive changes are non-breaking.

## Unreleased
Additive (PPMA#839): `GET /v0/spaces/{space}/held-missions` is the owner's read of missions the
Core has decided but holds for the answers its own decision asked for (#252). It returns
`HeldMissionsResponse{space, items[{decision_id, title, about[text], waiting_on[{id, what,
answerable}], created_at}]}` until the answer's wake dispatches the mission; no existing model
changes. `answerable` is additive: a waiting item that is a question the owner can answer is
`true`; a read PPMA itself waits on is `false`, so a reader no longer tells the owner to answer
a read (#839 F2).

Fix (PPMA#1497, ADR-0024): one rule for a well-formed unknown enum value.
- `StatementOrigin` and `ToolEffect` share `ENUM_VALUE_PATTERN` (`^[a-z][a-z0-9_]*$`): an
  unknown value with digits (`app_v2`) now falls back (`inferred`, `send`) instead of failing
  validation. A wrong-case, empty or non-string value still fails.
- Each distinct fallback value is logged at WARNING once per process, later reads at DEBUG, so
  a view polled repeatedly no longer logs one warning per statement per read.

## 0.7.0 — 2026-10-26
Minor bump (0.x): execution-policy defaults by effect (ADR-0045, PPMA#1102).
- `ToolDecl.default_threshold` is optional: a tool that omits it gets its effect's default —
  `create` 0.6; reversible `update` 0.7; irreversible `update`, `delete` and `external` 0.85;
  `none` 0.0; `send` 0.85 (never consulted: a send is always asked). An explicit value wins.
- The bridge refreshes a policy row still at `origin: default` when its manifest default changes;
  `learned` and `user` rows stay. A command without a confidence is asked, whatever the threshold.
- Pydantic floor raised to `>=2.10`: the computed default uses a `default_factory` that reads the
  validated manifest data, which 2.9 treats as a zero-argument factory and fails on.

Additive (PPMA#1482): every HTTP status has its own `ErrorResponse.error` code.
- New code constants in `ppma_contracts.errors`: `BAD_REQUEST` (`bad_request`, 400 and any
  other 4xx), `METHOD_NOT_ALLOWED` (405), `CONFLICT` (409), `PAYLOAD_TOO_LARGE` (413),
  `UNSUPPORTED_MEDIA_TYPE` (415), `INTERNAL` (`internal_error`, 500 and any other 5xx),
  `UNAVAILABLE` (503), `TIMEOUT` (504). These statuses used to carry `validation_error`.
  Additive: codes are extensible (ADR-0024); a client acts on the status for a code it does not
  know.

Behaviour (PPMA#1481): a `Last-Event-ID` on `/stream` that is not a non-negative integer is
refused with 422 `validation_error` naming the header, instead of silently replaying the whole
stream. A blank header still means "from the start".

Fix (PPMA#1480, ADR-0024): an unknown `Statement.origin` reads as `inferred`, as documented.
- A well-formed origin this reader does not know (lowercase letters and `_`) is read as
  `inferred` and logged, instead of failing validation; a wrong-case, empty or non-string origin
  still fails, as for `ToolEffect`. Readers accept more; nothing they accepted before changes.

Additive (PPMA#1278, ADR-0032 Amendment 3): an event type may say it never responds to PPMA.
- `EventTypeDecl.responds_to_ppma` (bool, default `true`): `false` marks activity the app
  observes, never a response to something PPMA did; PPMA then never treats such an event as one
  it cannot place. Additive.

Additive (PPMA#1143): a statement says which one prevails over it.
- `Statement.challenged_by` (optional id): the statement that prevails over this one, the
  user's correction of an app's record or another app's newer record. The challenged record
  stays in the view; a reader shows the prevailing one. Additive.
- `user.correction` semantics on an app's own record: the record stays, `challenged_by` the
  user's statement (`forget` too). The user's statement is retired when that app later reports
  a changed record (PPMA spec §14 rule 19); an unchanged re-report does not retire it.

Additive (PPMA#1032): a correction can name what it does to its statement.
- `UserCorrectionPayload.action` (optional `CorrectionAction`: `replace`, `wrong`, `forget`).
  With `statement_id` PPMA applies it to that statement; absent, or an unknown value (read as
  absent, ADR-0024), the correction is plain user input as before. New model:
  `CorrectionAction`. Additive.

Additive (PPMA#1033, ADR-0006 Amendment 1): `ToolEffect.send`, a message delivered to other
people in the user's name.
- `ToolDecl.effect` may be `send`; MCP `openWorldHint` covers it as it covers `external`.
- `should_auto_execute` never auto-executes a `send` tool: it is a hard floor like
  `requires_confirmation`, whatever the confidence or the policy entry (learned or pinned).
  `external` stays threshold-routed.
- `ToolEffect`'s ADR-0024 fallback is `send`: an unknown effect is read as `send` and asked.

Additive (ADR-0037 Amendment 1, PPMA#1094): what PPMA may change, per app target.
- `GET /v0/spaces/{space}/write-scope` → `WriteScope{space, apps[AppWriteScope{app,
  targets[WriteTarget{id, title, group?, allowed, pinned, set_at?}]}]}`: the owner sees every
  app, an app token only its own.
- `PUT /v0/spaces/{space}/write-scope/{app}/targets` (`WriteTargetsReport{targets[{id, title,
  group?}]}`): an app reports where its writes could land (its own token only).
- Owner-only `PUT /v0/spaces/{space}/write-scope/{app}/targets/{target}`
  (`WriteTargetRequest{allowed}` → `WriteTarget`): off until the owner pins it. New models:
  `WriteTargetInfo`, `WriteTargetsReport`, `WriteTarget`, `AppWriteScope`, `WriteScope`,
  `WriteTargetRequest`. Additive.

Additive (PPMA#781): the owner's read of the Commander's plans.
- Owner-only route `GET /v0/spaces/{space}/plans` → `PlansResponse{space, items[PlanView]}`.
  `PlanView{id?, version?, status?: active | stopped | ended, title?, about?: [text], ends?,
  next_step?: PlanNextStep{at?, what?}, steps?, updated_at?}` is the plan as the user reads it:
  `title` is derived from the `about` entries and the next step, never raw ids; `about` holds the
  entries' texts. An app token gets 403. New models: `PlanStatus`, `PlanNextStep`, `PlanView`,
  `PlansResponse`. Additive.

Additive (ADR-0039, PPMA#732): who holds the work.
- `app.holder {work, title?, holder: user | ppma | other | none | unknown, strength?: hard |
  soft, who?, offered?, closed?, until?, since?}`: an app reports who holds one piece of its work.
- `ToolDecl.holding` (optional `claim | release`): a tool that claims a piece of work for PPMA
  or releases it; its `effect` is never `none`.
- `AppManifest.acts_as` (`user`, default, or `own_account`): how PPMA's writes appear in the app.
- Owner-only routes (ADR-0039 point 7, PPMA#733): `GET /v0/spaces/{space}/holding` →
  `HoldingPolicy{space, default_take_open, apps[TakeOpenSetting]}`; `PUT
  /v0/spaces/{space}/holding/{app}` (`TakeOpenRequest{take_open}` → `TakeOpenSetting{app,
  take_open, pinned, set_at?, acts_as?}`). An app token gets 403.
- `AppManifest.ui_commands` (optional list of `ui.*` types, PPMA#738): the standard `ui.*`
  commands the app shows its user. Absent means all of them, as before; PPMA sends an app no
  `ui.*` it does not list. Additive.

## 0.6.0 — 2026-10-17
Minor bump (0.x): app availability (#391, #290), released after contracts-v0.5.0.
- `app.status {state: ok | degraded | disconnected, reason, since}` reports upstream
  availability through ordinary app-authenticated ingress.
- Reserve `app` as a standard namespace; an app id of `app` is no longer accepted.
  Transport observations remain PPMA-internal events.

## 0.5.0 — 2026-10-17
Minor bump (0.x): flow policy (ADR-0033, PPMA#178); new owner routes, as 0.4.0 did for its routes.
Every addition is additive for a tolerant reader.
- `EventTypeDecl.sensitivity` (optional `Sensitivity`: `health`, `financial`, `personal`,
  `general`). Absent means unlabelled, which PPMA treats as every sensitive label.
- Owner-only routes: `GET /v0/spaces/{space}/flow` → `FlowPolicy{space, clearances, labels,
  pending}`; `PUT /v0/spaces/{space}/flow/clearances/{label}/{target}` (`ClearanceRequest{level:
  ask|full|deny}` → `Clearance`); `PUT /v0/spaces/{space}/flow/labels/{type}` (`LabelRequest` →
  `LabelSetting`). New models: `Sensitivity`, `ClearanceLevel`, `ClearanceRequest`, `Clearance`,
  `LabelRequest`, `LabelSetting`, `PendingFlow`, `FlowPolicy`. An app token gets 403.

## 0.4.0 — 2026-10-17
Minor bump (0.x): auth v0 (ADR-0030, PPMA#332). Every addition is additive for a tolerant reader;
the minor bump marks the new routes and that a strict backend now refuses what dev auth allowed.
- `POST /v0/apps/{app}/token` (owner only) mints an app's bearer token and returns it once
  (`AppTokenRequest{revoke_previous}` → `AppToken{app, token, issued_at, previous_valid_until}`).
  Calling it again rotates: the previous tokens stay valid for a short grace period, or end at once
  with `revoke_previous: true`. The app must have a registered manifest (404 otherwise).
- `DELETE /v0/apps/{app}/token` (owner only) revokes every token of the app at once
  (`AppTokenRevocation{app, revoked, revoked_at}`); a revoked token gets 401.
- Error code `forbidden` (403): a message whose `source.app` is not the token's app (the whole
  batch is rejected and nothing is recorded), another app's stream or manifest, an app token on an
  owner-only route (memory views, dispatches, explain, converse, the token routes), or app traffic
  sent with the owner token. Every authenticated route lists 403.
- The HTTP route table's `Method` gains `DELETE`.

## 0.3.0 — 2026-10-16
Minor bump: the reserved `import` namespace makes an app id that 0.2.0 accepted (`import`)
invalid at manifest registration and ingress. No app uses it; the wire shapes are additive.
- `StatementOrigin` gains `app`: a memory statement an app reports as its own authoritative record
  (e.g. a goal its owner app holds). Additive and non-breaking (tolerant reader); `user` and
  `inferred` keep their meaning. PPMA#87.
- Tolerant reader covers enum values: a consumer reads an unknown enum value as the enum's
  documented fallback (`StatementOrigin` → `inferred`), so adding a value is additive. Removing or
  renaming a value stays breaking. ADR-0024.
- `import.*` is a reserved namespace (an app may no longer use `import` as its id; none does).
  Import sessions on the one ingestion path (docs/contract.md §4): app → PPMA `import.started`
  (`ImportStartedPayload`), `import.item` (`ImportItemPayload`), `import.finished`
  (`ImportFinishedPayload`); PPMA → app `ppma.import_progress` (`ImportProgressPayload`),
  `ppma.import_finished` (`ImportFinishedResultPayload`). All five are registered in
  `STANDARD_TYPES`, so `check_inbound` validates the three app-sent payloads at ingress. Additive
  and non-breaking (tolerant reader). PPMA#281.
- `Explanation` gains optional `summary: str | None` (one readable paragraph) and
  `steps: list[ExplainStep]` (one hop of provenance; `ExplainStep{kind, ref, summary}`), both
  absent by default. `basis` keeps its minimum of one item. Additive and non-breaking (tolerant
  reader). PPMA#255, PPMA#281.

## 0.2.0 — 2026-10-11
- `ui.notify` gains an optional `severity: info|warning|critical` (default `info`). Additive and
  non-breaking (tolerant reader). PPMA maps its priority bands: high -> `warning`, medium/low ->
  `info`; `critical` is reserved for an app's own anomaly severity.

## 0.1.0 — 2026-10-10
- Renamed job -> dispatch on the wire and in models (ADR-0014).
- `base.Probability` rejects booleans (JSON `true`/`false` are not coerced to 1.0/0.0).
- `APP_ID_PATTERN` tightened to `^[a-z][a-z0-9]*$` (no underscore: an app id is its URI scheme).
- ULID-typed ids: `Message.decision_id`, `ConverseDone.decision_id`, `Explanation.decision_id`,
  `DispatchView.dispatch_id`, `DispatchView.decision_id`, `DispatchUpdatedPayload.dispatch_id`;
  `Statement.id` stays `str`.
- `ids.new_ulid(now)` raises `ValueError` for a naive `now`.
- Commands require `expires_at` (ADR-0011); `OutcomeStatus.dismissed` (path must be `asked`).
- `Explanation.basis` requires at least one item (no decision without a basis).
- `AppManifest.emits/tools/resources` and `MemoryView.statements` are tuples (immutable).
- `standard.check_inbound` — the contract's ingress rules for any backend (docs/contract.md §8).
- `ids.py` — ULID identifier type and a dependency-free generator.
- `envelope.py` — `Message`, `Kind`, `Source`, `ResourceRef` with command/event validation.
- `dispatches.py` — `DispatchStatus`, `DispatchView`, `DispatchList`.
- `standard.py` — payload/args/result models and the registry for the §4 reserved types.
- `converse.py` — `ConverseRequest` and streamed `converse.*` frames.
- `manifest.py`: `AppManifest`, `EventTypeDecl`, `ToolDecl`, `ResourceDecl`, `ManifestReceipt`;
  execution policy (`PolicyOrigin`, `PolicyEntry`) and the app-side auto-execute rule
  (`should_auto_execute`, `apply_learned_threshold`).
- `memory.py`: `Statement`, `MemoryView`, `MemoryViewSummary`, `MemoryViewList`; view-name helpers.
- `explain.py`: `BasisItem`, `Explanation`.
- `ingest.py`: `MessageBatch` (batch-only body, 1..100 messages) and `IngestResult`
  (`accepted`/`duplicates`; duplicates are a success).
- `errors.py`: `ErrorResponse` and the six machine-readable error-code constants.
- `http.py`: the nine-route declarative table (`Route`, `Param`, `ROUTES`, `ROUTES_BY_ID`).
- OpenAPI export: query/header params, `ErrorResponse` errors, `text/event-stream` stream
  responses, and a per-route `bearerAuth` HTTP bearer security scheme.
