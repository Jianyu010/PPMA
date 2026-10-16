# PPMA North Contract — v0

The north contract is the API between **apps** (education, research, …) and **a PPMA backend**.
It is the only thing app repos share with this repo. Any backend that honors it — real PPMA,
a Route-A agent backend, an Orbit facade — is interchangeable from the app's point of view.

- Source of truth: Pydantic models in `contracts/src/ppma_contracts/` (ADR-0003).
- Published as: `ppma-contracts` (Python, via git tag). The TS types (`@ppma/contracts`) are
  generated but not published for now (ADR-0015).
- Status: **v0, unstable.** Breaking changes allowed with a minor bump (0.3 → 0.4) + CHANGELOG entry.
- Decisions behind this document: ADR-0004, 0005, 0006, 0007.

The *south* side (PPMA ⇄ model providers / agent harnesses) is internal Python ports, not a
published contract yet. See `ARCHITECTURE.md` §South ports.

---

## 1. Roles

| | App | PPMA |
|---|---|---|
| Is | actuator + sensor | decision core + initiator |
| Owns | its UI, its data (calendar entries, note pages, …) | the user's living memory and project state |
| Sends | **events** (observations, outcomes, corrections) | **events** (state changed) and **commands** (act) |
| Decides | *whether to auto-execute or ask*, by applying execution policy | *what, when and how*, with calibrated confidence |
| Acts | user-/world-facing actions through its own tools | cognitive actions internally: memory upkeep, bounded dispatches |

Principles:
1. **Apps report facts; PPMA decides.** Apps never send commands to PPMA. A user's explicit
   request ("explore this idea") is an event (`user.request`); PPMA decides what it becomes.
2. **One ingestion path.** Everything an app tells PPMA is an event on one endpoint.
3. **Two-sided MCP.** PPMA → App is MCP-shaped (tools = commands, resources = reads).
   App → PPMA is a durable event stream, which MCP lacks (ADR-0005).

## 2. Space

A **space** is one living memory. v0: one space per user (`space` = user's space id).
Every message and every endpoint is scoped to a space. Shared spaces (teacher + class, lab) are open.

## 3. Message envelope

One envelope for both directions. `kind` distinguishes a fact from an intent because the
receiver's obligations differ (ADR-0004).

| Field | Type | Notes |
|---|---|---|
| `id` | string (ULID) | Producer-generated. Idempotency key. |
| `kind` | `"event"` \| `"command"` | Event = fact, past tense, may be ignored. Command = intent, must get an outcome. |
| `type` | string | Dotted, namespaced: `notes.page_saved`, `calendar.add_block`, `command.outcome`. |
| `space` | string | |
| `source` | `{app, app_version, device?}` | PPMA-originated messages use `app: "ppma"`. |
| `target` | string? | App id. **Required for commands.** Events without target go to all subscribed apps. |
| `occurred_at` | datetime (UTC) | When it happened at the source. |
| `causation_id` | string? | The message that directly caused this one (outcome → its command). |
| `correlation_id` | string? | Groups a chain (one converse turn, one dispatch). |
| `payload` | object | Validated against the schema declared for `type` (manifest or standard type). |
| `resources` | `[ResourceRef]` | References to app-owned content (`notes://page/123`) instead of bytes. |
| `confidence` | float [0,1] | *Command only, required.* Calibrated P(command is correct as issued). §6 |
| `rationale` | string | *Command only, required.* One human-readable line: why. |
| `decision_id` | string (ULID) | *Command only, required.* Handle for `explain`. |
| `expires_at` | datetime? | *Command only, required.* PPMA always sets a deadline; after it the app must not execute and reports `expired`. |

`ResourceRef = {uri, mime_type?, title?}`. Small content may be inlined in `payload`; files are
referenced, and PPMA reads them on demand (§5).

**Tolerant reader rule:** consumers MUST ignore unknown fields and unknown `type`s, and MUST accept
an unknown enum value, reading it as that enum's documented fallback (an enum without one reads as
if the field were absent). This is what makes additive changes, including a new enum value,
non-breaking (ADR-0024). Removing or renaming a value stays breaking.

PPMA-generated identifiers — `decision_id` (also on `converse.done`, `Explanation`), `dispatch_id` and
`DispatchView.dispatch_id` — are ULIDs. `Statement.id` stays a plain string: apps may supply it.

## 4. Standard message types (v0)

App-specific types (`notes.*`, `calendar.*`, …) are declared in that app's manifest.
These are reserved and defined by the contract:

**App → PPMA (events)**

| type | payload | meaning |
|---|---|---|
| `command.outcome` | `{status, path, result?, detail?, modified_args?}` | `status`: `executed` \| `rejected` \| `modified` \| `expired` \| `failed` \| `dismissed`. `path`: `auto` \| `asked`; `dismissed` ⇒ `path: asked`. `causation_id` = the command id. `result` = the tool's return value (MCP-style). |
| `user.correction` | `{text, statement_id?, structured?}` | User asserts something about themselves/project. **User authority: PPMA must accept**, then propagate. |
| `user.request` | `{text, resources?}` | Explicit user ask. PPMA decides what it becomes (answer, command, dispatch). |
| `policy.changed` | `{tool, threshold, always_ask, pinned}` | User edited an execution-policy entry in the app. |
| `import.started` | `{import_id, source, expected?}` | Opens an import session (below). `source` says what is imported, free text; `expected` is the item count if known. `correlation_id` = `import_id`. |
| `import.item` | `{text?}` | Material with no app event type (an uploaded file, a note, an export). The material travels in the envelope's `resources` (`ResourceRef`: URI + media type); `text` is an optional inline note. |
| `import.finished` | `{import_id, count?}` | Closes the session; PPMA runs batch intake. |

**PPMA → App (events)**

| type | payload | meaning |
|---|---|---|
| `ppma.memory_updated` | `{view, version}` | A memory view changed; refetch the snapshot. |
| `ppma.dispatch_updated` | `{dispatch_id, status, progress?}` | A bounded dispatch changed status. |
| `ppma.import_progress` | `{import_id, chunks_done, chunks_total}` | Progress of an import session, on the importing app's `/stream`. |
| `ppma.import_finished` | `{import_id, events, entries_created, failures[]}` | Ends an import session: how many messages it carried, how many memory entries were created, what failed. |

**Import session.** Anything handed to PPMA in bulk (an app's history, an export, uploaded
material) is an import, and an import stays on the one ingestion path: it is a session of
ordinary messages on `POST /v0/spaces/{space}/messages`, grouped by `correlation_id`.
`import.started` opens the session; its `correlation_id` is the `import_id`, and every message
carrying that `correlation_id` (the app's own event types with their usual payloads, or
`import.item` for material with no type) belongs to it. `import.finished` closes the session, or
an idle timeout does (default 10 min; PPMA records a note when it closes a session this way).
PPMA holds the session's messages for batch intake instead of handling each on its own, and
answers on the importing app's `/stream` with `ppma.import_progress` (per chunk) and
`ppma.import_finished` (once). `import` is a reserved namespace, so no app may use it as its id.

**PPMA → App (commands)** — standard tools every app implements, plus its own manifest tools:

| type | args | notes |
|---|---|---|
| `ui.notify` | `{title, body, link?, severity?}` | `severity ∈ info\|warning\|critical`, default `info`. PPMA maps its priority bands: high → `warning`, medium/low → `info`; `critical` is reserved for an app's own anomaly severity. Consumers that ignore the field keep working (tolerant reader, §3). |
| `ui.ask` | `{question, options?, allow_free_text}` | Answer comes back in `command.outcome.result`. |
| `ui.deliver_brief` | `{title, body_markdown, resources?}` | Dispatch results, digests. |
| `resources.read` | `{uri}` | Effect `none`, never asked. `result` = inline text or a short-lived URL. |
| `policy.set_threshold` | `{tool, threshold, always_ask}` | PPMA's learned update. App rejects it for pinned entries. |

## 5. Manifest (MCP-shaped)

Each app registers what it can do. Field names follow MCP's Tool / Resource template shapes so
any app can be exposed as an MCP server by a generic bridge (useful for Route-A agent backends).
On the wire, names are snake_case; the MCP bridge maps them to MCP's camelCase (`input_schema` →
`inputSchema`, `uri_template` → `uriTemplate`, `mime_type` → `mimeType`).

```
AppManifest {
  app, version, display_name,
  emits:     [ { type, description, payload_schema } ],
  tools:     [ { name, description, input_schema, output_schema?,
                 effect: none|create|update|delete|external,
                 reversible, requires_confirmation, default_threshold } ],
  resources: [ { uri_template, name, description, mime_type? } ],
}
```

- `effect`, `reversible`, `requires_confirmation`, `default_threshold` are PPMA extensions.
  The MCP bridge derives tool annotations from them: `readOnlyHint = (effect == none)`;
  `destructiveHint = (effect == delete) or (effect == update and not reversible)`;
  `openWorldHint = (effect == external)`; `idempotentHint` is not derived.
- **One tool per effect.** `calendar.add_block` and `calendar.delete_block`, not one tool with a
  mode flag — execution thresholds key on the tool name.
- Resource reads travel over the command channel (`resources.read`), so an app needs no
  inbound server: one outbound POST + one SSE stream is enough.
- **App id shape:** `^[a-z][a-z0-9]*$` — lowercase, no underscore. An app id is also its resource
  URI scheme (`notes://`) and `_` is illegal in URI schemes (RFC 3986). Message-type segments
  *after* the namespace still allow `_` (`notes.page_saved`).

## 6. Execution policy (app-side) and confidence

PPMA emits instructions + confidence. **The app decides auto-execute vs ask** (ADR-0006).

- Policy table per (space, app, tool): `threshold ∈ [0,1]`, `always_ask`, `pinned`, `origin: default|learned|user`.
- Rule: auto-execute iff `confidence ≥ threshold` and not `always_ask` and not the tool's
  `requires_confirmation`. Otherwise render as a suggestion (with `rationale`) and ask.
- Tools with `effect: none` (e.g. `resources.read`) are always auto-executed.
- Always report a `command.outcome`, including `path: auto|asked`. Outcomes are the labels
  PPMA calibrates confidence and learns thresholds from.
- Defaults come from the manifest. PPMA updates learned entries with `policy.set_threshold`.
  **User-pinned entries are never changed by PPMA**; `requires_confirmation` is a hard floor.
- **Confidence semantics are part of the contract:** a calibrated probability that the command
  is correct as issued. A backend whose confidence is not calibrated (e.g. raw LLM self-report)
  must calibrate before emitting. This keeps user thresholds meaningful across backend swaps.

### Silence (ADR-0011)

PPMA's only actionable output is a decision, delivered as commands with a deadline. Silence is
read from the command's outcome:

- **ignored** — `command.outcome{status: expired, path: asked}`: the ask was shown and its deadline
  passed without an answer;
- **dismissed** — `command.outcome{status: dismissed, path: asked}`: the user closed the ask
  without accepting or rejecting it (`rejected` remains an explicit "no");
- **app silence** — no `command.outcome` at all by `expires_at` (+ grace): a delivery/app problem,
  not a user signal. PPMA's own timer fires and records `no_outcome`.

Silence outcomes are calibration labels and Core inputs like any other outcome; they are
never treated as acceptance. Every command therefore carries a required `expires_at`.

## 7. Provenance

Recorded fully inside PPMA, always. On the wire: `rationale` + `decision_id` on commands; the
full basis on demand via `explain` (ADR-0007).

`explain` returns `Explanation{decision_id, rationale, basis[{kind, ref, note?}], summary?,
steps?[{kind, ref, summary}]}`. `basis` is the machine-readable evidence (at least one item;
`kind` is extensible). `summary` is one readable paragraph: what woke the decision, what it
decided, what it relied on, what it issued. `steps` is one hop of the decision's provenance,
each step one readable line about one thing the decision is linked to (an event, a memory entry,
a command, …). Both are optional and may be absent or empty; consumers tolerate that (§3).

## 8. HTTP binding (v0)

| Method | Path | Purpose |
|---|---|---|
| `PUT` | `/v0/apps/{app}/manifest` | Register / update an app manifest. Never issues a credential. |
| `POST` | `/v0/apps/{app}/token` | Owner only: mint (or rotate) the app's bearer token; returned once. |
| `DELETE` | `/v0/apps/{app}/token` | Owner only: revoke every token of the app at once. |
| `POST` | `/v0/spaces/{space}/messages` | App → PPMA events, always as a `MessageBatch` (batch-only, even for one). `202 IngestResult`. Rejects `kind: command`. |
| `GET` | `/v0/spaces/{space}/stream?app={app}` | PPMA → App events + commands over SSE. SSE id = ledger cursor; resume with `Last-Event-ID`. |
| `POST` | `/v0/spaces/{space}/converse` | User ↔ PPMA chat. Streams `converse.delta` … `converse.done{decision_id}`. Commands issued during a reply are delivered on `/stream`, never inline. |
| `GET` | `/v0/spaces/{space}/memory/views` · `/memory/views/{view}` | Snapshot reads. `MemoryView{view, version, statements[{id, text, confidence, origin: user\|app\|inferred, editable, updated_at}]}`; an unknown `origin` reads as `inferred`. Views: `about_me`, `project:{id}`. |
| `GET` | `/v0/spaces/{space}/dispatches` · `/dispatches/{id}` | Bounded dispatch status. |
| `GET` | `/v0/spaces/{space}/decisions/{decision_id}/explain` | `{decision_id, rationale, basis[{kind, ref, note}], summary?, steps?[{kind, ref, summary}]}` (§7). |

Corrections are not an endpoint: they are `user.correction` events on `/messages`.

**Request / response bodies**

- `PUT /v0/apps/{app}/manifest` takes an `AppManifest` and returns `200 ManifestReceipt`.
- `POST /v0/apps/{app}/token` takes `AppTokenRequest{revoke_previous=false}` and returns `200
  AppToken{app, token, issued_at, previous_valid_until?}`; `404 not_found` when the app has no
  registered manifest. `DELETE /v0/apps/{app}/token` returns `200 AppTokenRevocation{app,
  revoked, revoked_at}`.
- `POST /v0/spaces/{space}/messages` takes a `MessageBatch` — always a batch of 1..100
  `Message`s, never a bare `Message` (one schema, no union). It returns `202
  IngestResult{accepted, duplicates}`: `accepted` lists ids newly recorded, `duplicates` lists
  ids already seen. Duplicates are still a success (at-least-once delivery; PPMA dedupes on
  `id`). A batch containing any `kind: command` message is rejected as a whole (422) and nothing
  is recorded.
- The snapshot, status and explain endpoints return `MemoryViewList`, `MemoryView`, `DispatchList`,
  `DispatchView`, or `Explanation` as `application/json`.

**Ingress validation**

Every backend applies the contract's ingress rules to every message of a `POST /messages` batch
*before recording anything*, and rejects the whole batch (422 `validation_error`, offending ids in
`ErrorResponse.ids`) if any message fails. `ppma_contracts.standard.check_inbound(message)` is the
reference implementation; empty list = acceptable:

- `kind` must be `event`;
- `source.app` must not be `ppma`;
- a `type` in a reserved namespace (`ppma.*`, `command.*`, `user.*`, `policy.*`, `import.*`,
  `ui.*`, `resources.*`, `converse.*`) must be a registered standard type with direction
  app→PPMA;
- a registered type's payload must validate against its model;
- `command.outcome` requires `causation_id`.

Unknown app-namespace types are accepted (tolerant reader, §3).

**Errors**

Every error response has one shape — `ErrorResponse{error, detail, ids[]}` — where `error` is a
machine-readable code. Codes: `unauthorized` (401); `forbidden` (403); `not_found` (404); `validation_error`,
`commands_not_accepted`, `space_mismatch`, `app_mismatch` (422). `ids` carries the offending
message ids when relevant. The published spec exposes only `ErrorResponse`; framework validation
errors are translated to it server-side.

**Streams (SSE)**

- `/v0/spaces/{space}/stream?app={app}` responds `text/event-stream`. Each event is
  `id: <ledger seq>`, `event: <message kind>`, `data: <Message JSON>`. The stream carries only
  PPMA-originated messages (`source.app == "ppma"`); `?app=` selects those with `target == app`
  or no target. Apps never see other apps' raw events. Resume with `Last-Event-ID`.
- Without `Last-Event-ID` the stream starts at the beginning of the space's ledger; apps persist
  the last id they processed and resume from it.
- `/v0/spaces/{space}/converse` responds `text/event-stream`. Each event is
  `event: <frame type>` (`converse.delta` / `converse.done` / `converse.error`),
  `data: <frame JSON>`. No ids — not resumable in v0. Commands issued during a reply are
  delivered on `/stream`, never inline.

**Delivery semantics**
- App → PPMA: at-least-once; PPMA dedupes on `id`.
- PPMA → App: at-least-once; the app dedupes on `id` and executes each command **at most once**
  (persist executed command ids).
- Ordering: per-space, by PPMA ledger sequence.

**Auth (v0, ADR-0030)**

Every route takes `Authorization: Bearer <token>`; a missing, unknown or revoked token gets `401
unauthorized`. There are two principals:

- the **owner** of the install (one space per install). Its token is the per-install owner
  secret: `PPMA_OWNER_TOKEN` if set, else `~/.config/ppma/setup-token`, created owner-only (0600)
  on first start. Only the owner registers apps, mints and revokes their tokens.
- an **app**, holding a token minted for its app id by `POST /v0/apps/{app}/token`. PPMA stores
  only a hash. Calling the route again rotates: the previous tokens stay valid for a short grace
  period (`previous_valid_until`, 5 minutes) so a bridge can swap without dropping events;
  `revoke_previous: true` (a lost or leaked token) ends them at once. `DELETE` revokes them all
  and ends the app's open streams (checked on every frame and heartbeat). Credentials are
  committed state: over durable storage a rotation or revocation survives a restart; the
  in-memory `fake` profile keeps nothing across a restart, tokens included (it warns at start).

What each may do (`403 forbidden` otherwise):

| Route | Owner | App token for `X` |
|---|---|---|
| `PUT /apps/{app}/manifest` | any app (registers or updates) | `app == X` (updates) |
| `POST`/`DELETE /apps/{app}/token` | yes | no |
| `POST /messages` | no (not an app) | every message's `source.app == X`, else the whole batch is rejected and nothing is recorded |
| `GET /stream?app=` | no | `app == X` |
| memory views, dispatches, explain, `converse` | yes | no (they draw on every app's data) |

A backend serves this **strict** mode with `ppma serve --auth strict`. The default `--auth dev`
(for app development against `ppma serve --profile fake`) accepts any non-empty token as the owner
and every app at once, and checks no binding. Demo-only operational routes (`/_demo/*`) carry no
app auth: a server that mounts them binds a loopback address only and serves loopback clients
only, whatever `--auth` says. Not in v0: user accounts, several users per install, OAuth,
per-tool scopes on app tokens.

## 9. Out of scope for v0 (open questions)

Accounts and several users per install (auth v0 is §8) · offline sync · shared spaces · silence beyond `expired` outcomes and PPMA's
own timers · Route-A / Orbit binding · publishing the south contract.

## 10. Python package map

One line per module of `ppma_contracts`:

| Module | Contents |
|---|---|
| `base` | `ContractModel` base and constrained field types (`NonEmptyStr`, `AppId`, `Probability`, …). |
| `ids` | `Ulid` field type and `new_ulid()` generator. |
| `envelope` | `Message`, `Kind`, `Source`, `ResourceRef`. |
| `standard` | Payloads of the reserved message types and the `STANDARD_TYPES` registry. |
| `dispatches` | `DispatchStatus`, `DispatchView`, `DispatchList`. |
| `converse` | `ConverseRequest`, the `converse.*` frames, `ConverseFrame` and its `TypeAdapter`. |
| `manifest` | `AppManifest`, `ManifestReceipt`, execution policy and the auto-execute rule. |
| `memory` | `Statement`, `MemoryView`, `MemoryViewSummary`, `MemoryViewList`, view helpers. |
| `explain` | `BasisItem`, `ExplainStep`, `Explanation`. |
| `ingest` | `MessageBatch`, `IngestResult`. |
| `errors` | `ErrorResponse` and the error-code constants. |
| `http` | The declarative `Route` table (`ROUTES`, `ROUTES_BY_ID`). |
| `catalog` | `SCHEMA_MODELS` — every model exported to JSON Schema. |

## 11. Demo-only operational surface (NOT part of the contract)

The `demo` profile (`ppma serve --profile demo`) mounts five routes under `/_demo` for the suite
director and the PPMA stage. They are **outside the north contract**: not in the route table, not
versioned, not part of the published spec, and they carry **no auth** (the demo runs behind a
loopback proxy). The `fake` profile mounts none of them. Contract routes keep their auth.

- `GET /_demo/clock` → `{now, epoch}`.
- `POST /_demo/clock` → body exactly one of `{now: ISO-8601}` (jump) or
  `{advance_seconds: number}` (forward step); returns `{now, epoch}`. Naive timestamps, negative
  advances, both/neither fields are rejected `422`. A backward move is rejected `409` (see policy).
- `POST /_demo/reset` → starts a fresh take (new clock, runtime, stores, core, views, lanes, expiry
  and dispatch tasks, manifests cleared, memory and decisions cleared) and returns `{epoch, now}`.
  Tests and rehearsals reset rather than rewind.
- `GET /_demo/ledger?space=demo&after=0&limit=200` →
  `{space, head, clock, epoch, entries}`. `head` is the highest cursor for the space; `limit` is
  bounded `1..10000`; `after` is `>= 0`; `head` is reported even for an empty or truncated page.
- `GET /_demo/status?space=demo` →
  `{space, epoch, clock, state, current, waiting_for, head, recent}`. Diagnostic and read-only:
  `state` is `working` while a lane activity runs, else `waiting` while a command has no outcome
  yet (and is unexpired), a dispatch is still in flight, or a lane is backing off a transient
  model-call failure, else `idle`; `current` is the newest running activity (or `null`); `recent` is
  the last 20 activities oldest-first and `head` their newest `seq` in this take. A `waiting_for`
  entry with `kind: retry` names the lane waiting out a transient failure (the exception class only,
  never its message). It never changes state and never adds a ledger entry.
  `failed_dispatches` adds the latest 20 terminal failures with their `id`, `title`, combined
  `summary`, `updated_at` and bounded internal `diagnostics`: outcome, Gate reasons, harness report,
  evidence, worker log and source provenance. They do not count as waiting work. Report/log bounds
  are 4096/2048 characters, evidence and Gate reasons at most eight entries of 512 characters;
  truncation is marked explicitly. The demo ledger's dispatch rows retain the same diagnostics.
  These fields are demo/internal provenance only; published north schemas are unchanged (#253).
  `inference` reports the take's model calls (PPMA#324): `mode` (`live`/`record`/`replay`),
  `cassette` (`{path, records}` or `null`), `live` and `hits` (each `{asks, calls, input_tokens,
  output_tokens}`; a hit's calls and tokens are what the recorded call used, i.e. what the
  cassette saved; no dollar cost is reported) and `misses` (replay misses). It counts since the
  take started; a reset starts it again.

- `POST /_demo/drain` (optional body `{timeout}` wall seconds) → `{head, issued, now, epoch,
  unsettled}`. The acknowledge-then-settle barrier (PPMA#224): the director first makes every app
  deliver what it holds (so everything sent is admitted, `202`), then calls this. PPMA records the
  held messages without the 0.1 s quiet window and returns once they and the work they caused are
  done or parked on the clock; `504` if the take does not go idle within `timeout` (default: the
  settle bound). `issued` counts commands issued per target app, so an app can check that none is
  still on the wire to it. `unsettled` (also on `/_demo/clock`) counts settle waits that gave up
  in this take: anything above 0 means its ledger order is not firm, and a gate must fail it.

**Time policy.** The clock is UTC and freezes between director moves. Forward moves are always
allowed. Exactly one initial rewind is allowed — from the deterministic default
`2026-10-13T06:00:00Z` back to the history date — and only before any move, recorded activity or pending sleeper;
after that, a backward move needs `POST /_demo/reset`. Virtual `sleep` wakes when a move reaches its
target and removes itself on cancellation, so command-expiry and dispatch timers follow sim time.
A move steps through due sleepers in deadline order: the clock stands at each sleeper's target
while the work it woke runs to quiescence (bounded by `--settle-timeout`, default 5 s, 600 s with
`--inference llm|record`), then lands on the requested instant. The
`POST` returns after that work. Before moving, a move lets the current instant finish: it waits
until the take has been quiet for 0.1 s of wall time, so an event an app posted just before the
move is recorded at the instant it was sent. While a move steps, the apps already live at its
destination, so PPMA never issues a command whose `expires_at` is not after the destination; the
decision records it as not issued instead (core-wide, a command already past its deadline at the
decision's own time is never issued). A long jump therefore records the same ledger as several
short moves, except for commands that would only ever have reached the apps expired.

**Inbound order.** Apps answer commands concurrently, so in the demo profile accepted messages are
held (the `POST` still answers `202` with `accepted`/`duplicates` at once) and recorded one at a
time, each once the take is idle and inbound has been quiet for 0.1 s, so a message's processing
always lands before the next message. The next message is the canonical first of those held: each
app's messages keep their arrival order, and apps interleave by `(occurred_at, app)`. Two takes
of one scenario therefore record the same ledger whatever order the apps' posts raced in. A held
message is staged durably in the take's store before the `202`, so `accepted` still means kept: a
failed record is retried, and a message staged when the process stopped is recovered by the next
run over the same store (ledger dedupe on `id` makes the recovery idempotent).

**Ledger.** A diagnostic, append-only tap of *actually committed* records (never authoritative
state). Common fields are `cursor`, `at` (demo time) and `kind`; `cursor` is per space, strictly
ascending, within a take. Reset clears the head to zero and restarts cursors; the fresh string
`epoch` identifies each take, including across server restarts. Reset ends existing SSE streams
and sends an empty SSE id to clear the resume cursor; clients reconnect to the new take.
Finite requests are serialized with reset. Kinds and fields:

- `event`: `message_id, type, source_app, occurred_at, payload`.
- `outcome`: `message_id, command_id, command_type|null, source_app, status, path, result?`
  (`auto`/`asked` is never invented; an unknown command type is `null`).
- `decision`: `decision_id, trigger{kind,ref}, activation, rationale, basis[], command_ids[]`.
  `trigger.kind` is `event` or `outcome` (ref: the message id), `timer` (`timer:<id>`),
  `dispatch` (`dispatch:<id>`) or `surface` (`surface:<version>`, an action pass).
- `command`: `command_id, decision_id, target, type, args, confidence (the emitted calibrated
  value), expires_at`.
- `memory`: `view, statement_id, op(added|updated|retired), text, confidence, origin, decision_id?`.
- `dispatch`: `dispatch_id, decision_id, title, status, summary?`.
- `failure`: `message_id, trigger, reason, decision_id`, from a `ppma.trigger_failed` (a trigger
  PPMA could not decide on, PPMA#109).

- `timer`: `timer_id, name, due_at, status, decision_id?`, from committed scheduler records.

Memory entries preserve intermediate updates and retirements. Timer entries describe committed
intents rather than invented future decisions. Command-expiry tasks themselves are ephemeral.
Manifest registration does not consume the one initial history rewind. For a continuous S1/S2
run, initialize history once (`demo-fresh`), then advance chronologically; do not reload the S2
history or rewind between scenes. Core clock semantics need no relaxation.

The demo loads a UTF-8 Markdown guide (including frontmatter) from `--suite-guide` or
`PPMA_SUITE_GUIDE` and registers it as the guide plug-in: plug-in text in every Commander prompt,
versioned in the skeleton and cited in each decision's basis, never an entry or an `about_me`
statement. Replicas (an event's raw text, such as a mail body) never reach a surface or a view.

`--demo-epoch`
(or `PPMA_DEMO_EPOCH`, date default 2026-10-13) must match the suite epoch configuration. It sets
the initial demo clock to that date at 06:00 UTC.
`--agent {fake,claude-code,openai}` names the agent behind every model question (default
`fake`; `--agent-model` for Claude Code; `openai` reads `PPMA_LLM_*`), `--plugins <dir>` registers
a suite's plug-ins at startup, and `--inference record|replay --cassette <file>` records the
agent's answers or replays them with no model call (a miss fails the trigger loudly). `record`
starts a fresh cassette, so every answer is live until the first `/_demo/reset`; an existing
cassette with records is refused unless `--cassette-reuse` (then a repeated question is answered
from it). One cassette spans the server's run: after a reset, a question already recorded in an
earlier take is answered from it, marked `replay:` and counted as a hit. A live answer's adapter
reads `record:<agent>`, a cassette answer's `replay:<agent>`; startup logs the mode and the
cassette's record count (PPMA#324). The
hand-written fixture inference of the legacy pipeline is gone (#278 S1, S3).

Commands include their decision ids for explanation; model provenance and cost are in the decision
basis. The Core calibrates every emitted confidence (`--calibration` loads the suite's priors,
ADR-0013), never a raw model number. App-side mail confirmation remains required.
