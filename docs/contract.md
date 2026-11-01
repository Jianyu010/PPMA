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

The north contract is platform-neutral. A connector's supported host platforms and installation
requirements are documented by that connector; sharing the contract does not imply every connector
runs on every operating system. The Obsidian connector is a local sensor for explicitly selected
Markdown vaults: it emits `obsidian.*` events labelled `personal` and keeps content excerpts
disabled unless the owner opts in (Issue #1000). It declares no write tools by default. When the
owner starts it with `--allow-writes`, its manifest additionally declares bounded note creation and
whole-note update tools; traversal, overwrites, stale updates and writes outside the selected
vaults are refused (Issue #1521).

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
| `resources` | `[ResourceRef]` | References to app-owned content (`notes://page/123`) instead of bytes. A small file may travel inline as a `data:` URI (e.g. the photo of a logged meal). PPMA looks at an attached picture to say what is in it; the app's own record still carries what the app measured (kcal, items). |
| `confidence` | float [0,1] | *Command only, required.* Calibrated P(command is correct as issued). §6 |
| `rationale` | string | *Command only, required.* One human-readable line: why. |
| `decision_id` | string (ULID) | *Command only, required.* Handle for `explain`. |
| `expires_at` | datetime? | *Command only, required.* PPMA always sets a deadline; after it the app must not execute and reports `expired`. |

`ResourceRef = {uri, mime_type?, title?}`. Small content may be inlined in `payload`; files are
referenced, and PPMA reads them on demand (§5).

**Tolerant reader rule:** consumers MUST ignore unknown fields and unknown `type`s, and MUST accept
an unknown enum value, reading it as that enum's documented fallback (an enum without one reads as
if the field were absent). This is what makes additive changes, including a new enum value,
non-breaking (ADR-0024). Removing or renaming a value stays breaking. Documented fallbacks:
`StatementOrigin` → `inferred`; `ToolEffect` → `send` (§5); `ClearanceLevel` → `ask` (§6a).
Only a well-formed unknown value
falls back: a lowercase letter, then lowercase letters, digits or `_` (`^[a-z][a-z0-9_]*$`,
`ppma_contracts.base.ENUM_VALUE_PATTERN`); a wrong-case, empty or non-string value still fails
validation. A reader logs each distinct fallback value once (a WARNING), not on every read.

PPMA-generated identifiers — `decision_id` (also on `converse.done`, `Explanation`), `dispatch_id` and
`DispatchView.dispatch_id` — are ULIDs. `Statement.id` stays a plain string: apps may supply it.

## 4. Standard message types (v0)

App-specific types (`notes.*`, `calendar.*`, …) are declared in that app's manifest.
These are reserved and defined by the contract:

**App → PPMA (events)**

| type | payload | meaning |
|---|---|---|
| `command.outcome` | `{status, path, result?, detail?, modified_args?}` | `status`: `executed` \| `rejected` \| `modified` \| `expired` \| `failed` \| `dismissed`. `path`: `auto` \| `asked`; `dismissed` ⇒ `path: asked`. `causation_id` = the command id. `result` = the tool's return value (MCP-style). |
| `user.correction` | `{text, statement_id?, structured?, action?}` | User asserts something about themselves/project. **User authority: PPMA must accept**, then propagate. With `statement_id` and `action` it acts on that statement: `replace` (`text` is what is true instead), `wrong` (the statement is false; `text` says so) or `forget` (let it go, nothing in its place); the next view shows the user's statement (`origin: user`) in its place. On an app's own record the record stays, `challenged_by` the user's statement (for `forget`, one saying not to rely on it), PPMA#1143. No app event changes the user's statement, with one exception: when the app that holds the record reports a changed record, that statement is retired in favour of the app's (spec §14 rule 19); an unchanged re-report does not retire it. An unknown `action` reads as none (ADR-0024): plain user input. |
| `user.request` | `{text, resources?}` | Explicit user ask. PPMA decides what it becomes (answer, command, dispatch). |
| `app.status` | `{state, reason, since}` | Upstream availability: `ok`, `degraded` or `disconnected`; `since` is timezone-aware. The authenticated source identifies the app. |
| `app.holder` | `{work, title?, holder, strength?, who?, offered?, closed?, until?, since?}` | Who holds one piece of the app's work now (ADR-0039): `holder` `user` \| `ppma` \| `other` \| `none` \| `unknown`, `strength` `hard` (default) \| `soft`; `who` only for `other`, `until` only for `soft`. Each report is the work's whole current state; an app that adopts it reports every open item it wants gated, `none` included. A hold caused by PPMA's claim names that command as `causation_id`. The source app is authoritative only for its own `work` URIs. |
| `policy.changed` | `{tool, threshold, always_ask, pinned}` | User edited an execution-policy entry in the app. |
| `import.started` | `{import_id, source, expected?}` | Opens an import session (below). `source` says what is imported, free text; `expected` is the item count if known. `correlation_id` = `import_id`. |
| `import.item` | `{text?}` | Material with no app event type (an uploaded file, a note, an export). The material travels in the envelope's `resources` (`ResourceRef`: URI + media type); `text` is an optional inline note. Inside a session it is a member like an app event and is read by batch intake. |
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

**PPMA → App (commands)** — standard tools every app implements (the `ui.*` ones unless its manifest lists `ui_commands`, §5), plus its own manifest tools:

| type | args | notes |
|---|---|---|
| `ui.notify` | `{title, body, link?, severity?}` | `severity ∈ info\|warning\|critical`, default `info`. PPMA maps its priority bands: high → `warning`, medium/low → `info`; `critical` is reserved for an app's own anomaly severity. Consumers that ignore the field keep working (tolerant reader, §3). |
| `ui.ask` | `{question, options?, allow_free_text}` | Answer comes back in `command.outcome.result`. |
| `ui.deliver_brief` | `{title, body_markdown, resources?}` | Dispatch results, digests. |
| `resources.read` | `{uri}` | Effect `none`, never asked. `result` = inline text or a short-lived URL. Binary content (a `mime_type` that is not `text/*` or JSON) is base64 in `text` (ADR-0036). |
| `policy.set_threshold` | `{tool, threshold, always_ask}` | PPMA's learned update. App rejects it for pinned entries. |

## 5. Manifest (MCP-shaped)

Each app registers what it can do. Field names follow MCP's Tool / Resource template shapes so
any app can be exposed as an MCP server by a generic bridge (useful for Route-A agent backends).
On the wire, names are snake_case; the MCP bridge maps them to MCP's camelCase (`input_schema` →
`inputSchema`, `uri_template` → `uriTemplate`, `mime_type` → `mimeType`).

```
AppManifest {
  app, version, display_name,
  emits:     [ { type, description, payload_schema, sensitivity?, responds_to_ppma? } ],
  tools:     [ { name, description, input_schema, output_schema?,
                 effect: none|create|update|delete|external|send,
                 reversible, requires_confirmation, default_threshold?,
                 holding?: claim|release } ],
  resources: [ { uri_template, name, description, mime_type? } ],
  acts_as?:  user|own_account,
  ui_commands?: [ "ui.notify", … ],
}
```

- `effect`, `reversible`, `requires_confirmation`, `default_threshold` are PPMA extensions.
  The MCP bridge derives tool annotations from them: `readOnlyHint = (effect == none)`;
  `destructiveHint = (effect == delete) or (effect == update and not reversible)`;
  `openWorldHint = (effect in (external, send))`; `idempotentHint` is not derived.
- `effect: send` is a message delivered to other people in the user's name (mail, a chat
  message). `external` is any other effect outside the app's own store (an upstream write, a
  private draft). Fallback (ADR-0024): an unknown, well-formed `effect` (§3: lowercase letters,
  digits and `_`) is read as `send`, so it is always asked; a malformed one fails validation. A reader from
  before `send` (contracts ≤ 0.6.0) rejects the tool rather than reading it as `external`.
- `default_threshold` seeds the app's execution-policy table (§6). A manifest that sets it keeps
  it; a tool that omits it gets its effect's default (ADR-0045).
- `sensitivity` (`health | financial | personal | general`, optional) labels the information an
  event type carries, for flow policy (§6a). An event type without one is unlabelled, which PPMA
  treats as `health`, `financial` and `personal` at once: a connector or app that wants its
  data to reach other apps declares it.
- `responds_to_ppma` (bool, default `true`): `false` says events of the type report activity the
  app observes (the user's, other people's, bots'), never a response to something PPMA did, so
  PPMA never tells the user it cannot place one (PPMA spec §14 rule 12, ADR-0032 Amendment 3).
- `x-ppma-carries` (in `input_schema`, optional, `time | title | value`) says what a tool's
  property carries, for the `limited` clearance (§6a, ADR-0033 decision 9): a property declaring
  `time` or `title` is kept in a reduced command, and anything else — `value` or no declaration at
  all — is dropped. It fails closed: an app that declares nothing keeps no property, and a
  command left with none is held whole, as one is when a required property would go.
- `holding` (optional) marks a tool that claims a piece of work for PPMA or releases it
  (ADR-0039). Its args name the work's URI; the app settles a race and answers `rejected` when
  the claim lost. An app that cannot say whether its claim was written answers `failed`, which
  the Core reads as an unknown result rather than a loss: the attempt may still be in force, so
  the work is held until `CLAIM_RETRY` has passed and rule 15 claims again, and a later
  `app.holder` caused by that command names the claim that actually won (ADR-0039 Amendment 2).
  A holding tool's `effect` is never `none`.
- `acts_as` (default `user`) says how PPMA's writes appear in the app: with the user's
  credential (`user`), or as PPMA's own account (`own_account`).
- `ui_commands` (optional) lists the standard `ui.*` commands the app shows its user. Absent, the
  app takes every one of them. PPMA sends an app no `ui.*` it does not list. In the owner's space
  PPMA sends it to its own inbox instead; elsewhere it is withheld. The App SDK fills
  `ui_commands` from the `ui.*` handlers the app registered.
- **Repository source reads (#1536):** the `code` app exposes
  `code.list_repository_files` (repo, optional directory path/ref/offset/limit) and
  `code.read_repository_file` (repo, file path, optional ref/start_line/start_column/max_lines) as tools
  with `effect: none`, not arbitrary local filesystem resources. Both use the linked GitHub
  account's existing access, including authorized private repositories. The listing reports
  `next_offset` and `incomplete` at GitHub's directory cap; source reads return a bounded
  UTF-8 line/column window, blob SHA, `total_lines`, `next_line`, `next_column`, and
  `truncated` (with zero-based metadata only for an empty file). Directory
  traversal, binary/oversize contents and missing or unauthorized repos fail as tool outcomes.
  This does not assert that a dispatched mission's worktree has been cloned.
- **Issue reads (#862):** `code.issue_status` (the issue's work URI, or repo and number) is a tool
  with `effect: none` returning an issue's title, description, state, labels, assignees and author
  through the linked account's access. The sensor reports an item's title and comments but never
  its description, so this is how a delegation learns what an issue asks for. The description is
  cut at 8000 characters with `truncated` saying so; a pull request's number is refused
  (`code.pr_status` reads those), and the tool writes nothing.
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
  `requires_confirmation`. Otherwise render as a suggestion (with `rationale`) and ask. A command
  that carries no confidence asks, whatever the threshold (the absence is a producer mistake, not
  a licence to run); `effect: none` still runs.
- Tools with `effect: none` (e.g. `resources.read`) are always auto-executed.
- Tools with `effect: send` are **always asked**, whatever the confidence, a learned threshold or
  a user-pinned entry (PPMA#1033, ADR-0006 Amendment 1: PPMA never sends in the user's name
  without asking). Like
  `requires_confirmation`, it is a hard floor no `policy.set_threshold` can lower. The threshold
  rule applies only to `create`, `update`, `delete` and `external`: any other effect is asked.
- Always report a `command.outcome`, including `path: auto|asked`. Outcomes are the labels
  PPMA calibrates confidence and learns thresholds from.
- Defaults by effect (ADR-0045 point 1): a manifest's `default_threshold` wins; a tool that
  omits it gets the effect's default.

  | effect | default threshold |
  |---|---|
  | `none` | 0.0 (always runs; the value is never consulted) |
  | `create` | 0.6 |
  | `update`, reversible | 0.7 |
  | `update`, irreversible | 0.85 |
  | `delete` | 0.85 |
  | `external` | 0.85 |
  | `send` | 0.85 (never consulted: a send is always asked) |

  A row still at `origin: default` follows a changed manifest default; `learned`, `user` and
  pinned rows do not. PPMA updates learned entries with `policy.set_threshold`. **User-pinned
  entries are never changed by PPMA**; `requires_confirmation` and `send` are hard floors.
- **Confidence semantics are part of the contract:** a calibrated probability that the command
  is correct as issued. A backend whose confidence is not calibrated (e.g. raw LLM self-report)
  must calibrate before emitting. This keeps user thresholds meaningful across backend swaps.

### Experimental early responses (#405)

With `PPMA_FAST_EVENTS=on` (default off), an admitted app event whose gate requests an early
response wakes the existing Commander before extraction and jurisdiction. The Commander sees
the original event and the external surface, under their usual privacy labels. Apps receive
ordinary commands with the same deadlines and outcome contract.

The Core permits only `ui.notify`, `ui.ask`, `resources.read` and registered `effect: none`
tools on that wake. Plans, dispatches and mutations wait for full ingestion. Fast commands use
an explicit calibration prior (`fast` in calibration TOML, default 0.25); it is learned only
from the labels of fast commands, so it stays that configured prior until they exist. The decision basis names `phase=fast`.

The gate checkpoint and unfinished ingestion are committed together. Recovery resumes without
repeating the gate, including when the switch has since been disabled. Full ingestion commits
its owed announcement/size-hook version alongside memory changes. Exact effect receipts keyed
by event, target, type and canonical arguments prevent duplicate delivery after work settles;
query-answer chains retain the event association. Reworded actions are outside this exact-match
guarantee. The opt-in rollout and its remaining measurement work are described below.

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
never treated as acceptance. PPMA's calibrator fits only judged outcomes (`path: asked` with
`executed`, `rejected`, `modified`, `dismissed` or `failed`); silence and `auto` outcomes are
recorded but neither raise nor lower a confidence. Every command therefore carries a required `expires_at`.

## 6a. Flow policy: what may leave PPMA, and to whom (ADR-0033)

Sensing is open: every app feeds one memory. Egress is cleared:

- **Labels.** Each event type carries a `sensitivity` (§5). The owner may set the label of any
  event type per space (`PUT /v0/spaces/{space}/flow/labels/{type}`); that wins over the
  manifest. An unlabelled event type counts as `health`, `financial` and `personal` at once.
  `general` needs no clearance.
- **Clearances.** Per space, per `(label, target app)`: `full`, `limited`, `deny` or `ask` (not
  decided, the default). `limited` (ADR-0033 decision 9, #446) keeps the values behind the label
  from the app and lets the rest of the command go: the Core drops every argument whose
  JSON-Schema property declares no `x-ppma-carries` of `time` or `title` — a property with no
  declaration carries a value, so it is dropped. A property that would be kept is still dropped
  when its text copies surface content behind a label the target is not cleared for, and a plan
  step also drops the arguments recorded as copied when the plan was installed. A required
  argument that would be dropped holds the command whole, and so do a command with any pair that
  is not `limited` and one left with no argument at all; what was removed is recorded in the
  decision basis as a `flow_reduced` ref. Set only by the owner
  (`PUT /v0/spaces/{space}/flow/clearances/{label}/{target}`);
  PPMA never changes them. Information from an app back to that same app needs none.
- **The check.** PPMA traces each command through its provenance to the apps and event types
  behind it. A command carrying a label its target is not cleared for is **not issued**: the
  decision records it as unmet with the reason (`explain`), and an undecided pair is listed as
  a pending flow in `GET /v0/spaces/{space}/flow` until the owner answers it. Apps see nothing
  of this on the wire: a held command is simply never sent.
- Model vendors and agent harnesses are checked the same way inside PPMA (engine trust levels);
  that is not part of the north contract.

## 7. Provenance

Recorded fully inside PPMA, always. On the wire: `rationale` + `decision_id` on commands; the
full basis on demand via `explain` (ADR-0007).

`explain` returns `Explanation{decision_id, rationale, basis[{kind, ref, note?}], summary?,
steps?[{kind, ref, summary}]}`. `basis` is the machine-readable evidence (at least one item;
`kind` is extensible). A decision that asked a model records a `cost` item (`calls=… in=… out=…`)
and one `model` item per agent that answered, `<adapter>/<model>`, marked `record:` for a live
answer recorded into a cassette and `replay:` for one played back from it (e.g.
`record:claude_code/claude-sonnet-5-5`); an early wake also records `phase` = `fast` (§6). `summary` is one readable paragraph: what woke the decision, what it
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
| `GET` | `/v0/spaces/{space}/memory/views` · `/memory/views/{view}` | Snapshot reads. `MemoryView{view, version, statements[{id, text, confidence, origin: user\|app\|inferred, editable, updated_at, challenged_by?}]}`; an unknown `origin` reads as `inferred`. `editable`: the owner may correct the statement with a `user.correction` naming it (held work is corrected in its app). `challenged_by`: the statement that prevails over this one (the user's correction of an app's record, or another app's newer record, PPMA#1143); the record stays, and a reader shows the prevailing one. Views: `about_me`, `project:{id}`. |
| `GET` | `/v0/spaces/{space}/dispatches` · `/dispatches/{id}` | Bounded dispatch status. |
| `GET` | `/v0/spaces/{space}/plans` | Owner only: `PlansResponse{space, items[{id, version, status: active\|stopped\|ended, title, about[text], ends?, next_step?{at?, what}, steps}]}`: the Commander's plans as the user reads them. `title` is derived from the `about` entries and the next step, never raw ids; `about` holds the entries' texts. |
| `GET` | `/v0/spaces/{space}/held-missions` | Owner only: `HeldMissionsResponse{space, items[{decision_id, title, about[text], waiting_on[{id, what, answerable}], created_at}]}`: missions the Core has decided but holds for the answers its own decision asked for (#252). Shown until the answer's wake dispatches the mission; `about` holds the entries' texts, `what` the question or read the mission waits on (never a raw id: a tool's own words for a read), and `answerable` says whether that item is the owner's to answer or PPMA's own read (#839 F2). |
| `GET` | `/v0/spaces/{space}/decisions/{decision_id}/explain` | `{decision_id, rationale, basis[{kind, ref, note}], summary?, steps?[{kind, ref, summary}]}` (§7). |
| `GET` | `/v0/spaces/{space}/flow` | Owner only: `FlowPolicy{space, clearances[{label, target, level, set_at}], labels[{type, sensitivity, set_at}], pending[{label, target, first_held_at, last_held_at, held, example}]}` (§6a). |
| `PUT` | `/v0/spaces/{space}/flow/clearances/{label}/{target}` | Owner only: `ClearanceRequest{level: full\|limited\|deny\|ask}` → `Clearance`; `ask` unpins the pair; any answer clears its pending flow. |
| `PUT` | `/v0/spaces/{space}/flow/labels/{type}` | Owner only: `LabelRequest{sensitivity}` → `LabelSetting`. |
| `GET` | `/v0/spaces/{space}/holding` | Owner only: `HoldingPolicy{space, default_take_open, apps[{app, take_open, pinned, set_at?, acts_as?}]}`: whether PPMA may take work nobody holds, per registered app (ADR-0039). |
| `PUT` | `/v0/spaces/{space}/holding/{app}` | Owner only: `TakeOpenRequest{take_open}` → `TakeOpenSetting`. `true` (teammate, the default): PPMA may claim work nobody holds; `false` (delegate): only work the user handed over. A pin is never changed by learning. |
| `GET` | `/v0/spaces/{space}/write-scope` | `WriteScope{space, apps[{app, targets[{id, title, group?, allowed, pinned, set_at?}]}]}`: what PPMA may change per app target (a calendar connector: each calendar, `group` = its account), ADR-0037 Amendment 1. The owner reads every app; an app token only its own. |
| `PUT` | `/v0/spaces/{space}/write-scope/{app}/targets` | An app (its own token; the owner gets 403) reports its targets: `WriteTargetsReport{targets[{id, title, group?}]}` → `WriteScope`. A list that did not change commits nothing. |
| `PUT` | `/v0/spaces/{space}/write-scope/{app}/targets/{target}` | Owner only: `WriteTargetRequest{allowed}` → `WriteTarget`. Every target is off until pinned; 404 for a target the app has not reported. A pin is never changed by learning. An app refuses writes to a target that is not on (`rejected`); its own space is always writable. |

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
  ids already seen (an id repeated inside one batch is recorded once: `accepted` lists it, `duplicates`
  its repeat). Duplicates are still a success (at-least-once delivery; PPMA dedupes on
  `id`). A batch containing any `kind: command` message is rejected as a whole (422) and nothing
  is recorded.
- Acceptance records an observation independently of model availability (#679). With configured
  engines, a disconnected main engine or a repairable provider outage leaves its handling pending;
  ingress continues accepting events. Reconnection resumes processing, and the existing ledger
  recovery retains pending observations across a server restart. Apps do not resend accepted ids
  to trigger recovery. No envelope or route shape changes.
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
  `ui.*`, `resources.*`, `converse.*`, `app.*`) must be a registered standard type with
  direction app→PPMA;
- a registered type's payload must validate against its model;
- `command.outcome` requires `causation_id`.

Unknown app-namespace types are accepted (tolerant reader, §3).

**Errors**

Every error response has one shape — `ErrorResponse{error, detail, ids[]}` — where `error` is a
machine-readable code. Codes: `bad_request` (400); `unauthorized` (401); `forbidden` (403);
`not_found` (404); `method_not_allowed` (405); `conflict` (409: the target's state no longer allows
the request, e.g. a question already closed or a filter already lifted); `payload_too_large` (413);
`unsupported_media_type` (415); `validation_error`, `commands_not_accepted`, `space_mismatch`,
`app_mismatch` (422); `internal_error` (500); `unavailable` (503); `timeout` (504). Any other 4xx
carries `bad_request` and any other 5xx `internal_error`. Codes are extensible (ADR-0024): a client
that meets a code it does not know acts on the HTTP status. `ids` carries the offending
message ids when relevant. The published spec exposes only `ErrorResponse`; framework validation
errors are translated to it server-side.

**Streams (SSE)**

- `/v0/spaces/{space}/stream?app={app}` responds `text/event-stream`. Each event is
  `id: <ledger seq>`, `event: <message kind>`, `data: <Message JSON>`. The stream carries only
  PPMA-originated messages (`source.app == "ppma"`); `?app=` selects those with `target == app`
  or no target. Apps never see other apps' raw events. Resume with `Last-Event-ID`.
- Without `Last-Event-ID` (or with a blank one) the stream starts at the beginning of the space's
  ledger; apps persist the last id they processed and resume from it.
- A `Last-Event-ID` that is not a stream event id (a non-negative integer that fits an int64) is
  refused with `422 validation_error` naming the header, before any event is sent. PPMA never
  silently replays the whole stream to a client whose stored cursor is wrong (#1481, #1500).
- `/v0/spaces/{space}/converse` responds `text/event-stream`. Each event is
  `event: <frame type>` (`converse.delta` / `converse.done` / `converse.error`),
  `data: <frame JSON>`. No ids — not resumable in v0. Commands issued during a reply are
  delivered on `/stream`, never inline.
- Core selects the read-only conversation view before asking a model (#1649, ADR-0052):
  standalone greetings omit memory, recent file artifacts and Mission listings. Clearly targeted
  factual replies may use complete relevant records with explicit partial-view framing; broad,
  temporal or unmatched turns retain the complete memory view. This changes no request/frame
  shape, stored memory, labels, deadline or action authority.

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
| flow policy (`/flow`, its clearances and labels) | yes | no (an app never widens its own clearance) |
| `take_open` (`/holding`) | yes | no (an app never lets PPMA take more of its work) |

A backend serves this **strict** mode with `ppma serve --auth strict`. The default `--auth dev`
(for app development against `ppma serve --profile fake`) accepts any non-empty token as the owner
and every app at once, and checks no binding. The local operational routes (`/_local/*`, §11) are
the owner's and serve loopback clients only, whatever `--auth` says. Not in v0: user accounts, several users per install, OAuth,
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
| `plans` | `PlanStatus`, `PlanNextStep`, `PlanView`, `PlansResponse` (the owner's read of the Commander's plans). |
| `held_missions` | `HeldMissionWaiting`, `HeldMissionView`, `HeldMissionsResponse` (missions decided but held for the owner's answers, #839). |
| `converse` | `ConverseRequest`, the `converse.*` frames, `ConverseFrame` and its `TypeAdapter`. |
| `manifest` | `AppManifest`, `ManifestReceipt`, execution policy and the auto-execute rule. |
| `memory` | `Statement`, `MemoryView`, `MemoryViewSummary`, `MemoryViewList`, view helpers. |
| `explain` | `BasisItem`, `ExplainStep`, `Explanation`. |
| `ingest` | `MessageBatch`, `IngestResult`. |
| `errors` | `ErrorResponse` and the error-code constants. |
| `http` | The declarative `Route` table (`ROUTES`, `ROUTES_BY_ID`). |
| `catalog` | `SCHEMA_MODELS` — every model exported to JSON Schema. |

## 11. Local operational surface (NOT part of the contract)

The `inference` block of `GET /_local/status` may include `local_savings` (#773):
`estimated_api_tokens_saved`, `local_only_answers`, and `unestimated_answers`. These are
process-local diagnostic counts, reset when PPMA restarts. Only direct live local answers with
an available HTTP API peer and no API attempt qualify; fallback, shadow and replay do not. The
token estimate uses single-call reported local input/output, and is separate from actual usage
and billing. Unknown usage or multiple-call totals count as unestimated answers. This remains
outside the versioned north contract; the GUI tolerates its absence on older installations.

`GET /_local/metrics/local-runtime` (#773) returns `{local_runtime: object | null}` for the
configured local service's cached CPU/RSS observation, behind the same loopback/owner guards.
The object carries `model`, `status`, nullable `cpu_percent`/`memory_bytes`/`sampled_at`, and
`scope: runtime_process_tree`, `cpu_basis: one_core`, `memory_basis: rss`. CPU 100% is one core;
RSS includes the daemon and descendants, including other clients of a shared runtime, and is
not disk size or complete GPU memory. No binding returns null; unsupported, first/stale/failed
readings have unknown gauges rather than invented zeros. This unversioned, read-only route
does no model calls or OS work itself; the separate sampler is described in
`docs/specs/hyperagent-runtime-settings.md`. The north contract is unchanged.

Every profile mounts the local operational routes under `/_local` (ADR-0031, ADR-0035),
next to the GUI's local routes (docs/specs/ppma-app.md). They are **outside the north
contract**: not in the route table, not versioned, not part of the published spec.
They serve loopback clients only and the owner only (the contract's owner bearer token;
any token under `--auth dev`). The observation routes are read-only; the explicit
`POST /_local/events/read-again` and `POST /_local/filters/{filter_id}/lift` operations below
commit an owner's request.
The space defaults to `me`, the PPMA app's space.

- `GET /_local/ledger?space=me&after=0&limit=200` → `{space, head, first, now, entries}`. A
  diagnostic, append-only tap of *actually committed* records since this server started (never
  authoritative state; the durable record is the ledger and the skeleton). `cursor` is per space and
  strictly ascending, and starts again at 1 after a restart. `head` is the highest cursor;
  `first` the oldest one still kept (a space keeps its newest 10 000 entries); `limit` is
  `1..10000`, `after` `>= 0`.
- `GET /_local/status?space=me` → `{space, now, state, current, waiting_for, failed_dispatches,
  head, recent, inference, flow, workers, …}`. `state` is `working` while a lane activity runs, else `waiting` while
  a command has no outcome yet (and is unexpired), a dispatch is still in flight, or a lane is
  backing off a transient model-call failure, else `idle`; `current` is the newest running activity
  (or `null`); `recent` is the last 20 activities oldest-first and `head` their newest `seq`. A
  `waiting_for` entry with `kind: retry` names the lane waiting out a transient failure (the
  exception class only, never its message). `failed_dispatches` lists the latest 20 terminal
  failures with `id`, `title`, `summary`, `updated_at` and bounded internal `diagnostics` (outcome,
  Gate reasons, harness report, evidence, worker log, source provenance; report/log bounds
  4096/2048 characters, at most eight evidence and Gate entries of 512 characters, truncation
  marked). `inference` reports the server's model calls (PPMA#324): `mode`
  (`live`/`record`/`replay`), `cassette` (`{path, records}` or `null`), `live` and `hits` (each
  `{asks, calls, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
  cache_unreported: {read, write}}`; `input_tokens` counts prompt-cache reads and writes too, the
  cache counts sum only the asks whose engine reported them, and `cache_unreported` counts the asks
  that did not (unknown, not zero; PPMA#776); a hit's calls and tokens are what the recorded call
  used, i.e. what the cassette saved, and a cassette keeps no cache counts; no dollar cost; a
  live OpenAI-compatible HTTP 400 compatibility resend counts as a second physical model call), `misses` (replay misses) and `failures`
  (`transient`, `permanent`, and `not_cleared`: the permanent ones an engine refused, ADR-0033),
  since the server started. `flow` measures the flow policy's over-blocking (ADR-0033, #437):
  `holds` (`{total, ask, deny, pairs: [{label, target, ask, deny}]}`, commands core rule 13
  withheld in the space, one per held label) and `refused`: `total` and `tasks: {task: n}` count
  the process's asks an engine was not cleared for (server-wide; `null` without a tally), and
  `recent` is the durable list of the newest such refusals per space (#559): each item has `at`,
  `task`, `engine`, `level`, `missing` (the labels refused), `trigger` (the concerned event or
  import), `decision_id`, `blocked` (`true`/`false`/`null` when no engine trust is known) and
  `blocked_labels` (the still-missing labels), marked against the current engine trust and read
  from committed state, so it survives a restart. The live `total`/`tasks` counters still reset
  with the process; the GUI reads `recent`. `inference.tasks` counts per task too, cache tokens
  included (`cache_read_tokens`, `cache_write_tokens`, `cache_read_unreported`,
  `cache_write_unreported`; #918). `inference.classes` splits the same asks by service class
  (#154, #161): `system1` and `system2` each carry `asks`, `calls`, `reasks` (calls beyond the
  first per ask), `mean_latency_ms` and `cost_usd` (over completed answers only; the cost is the
  provider-reported sum and is `null` while any answer's cost is unreported, never a smaller
  total), `refusals` (asks an engine was not cleared for, ADR-0033), `failures`
  (`{transient, permanent}`) and `fallbacks`/`fallback_rate` — `null` unless a runtime agent
  that can fall back is behind the tally, because a take with no System-1 slot cannot observe
  one, and an unmeasured rate never reads as zero. `workers` is the space's mission Workers
  (ADR-0041 point 10, #918), present with zeros when none exists: `enabled` (`PPMA_WORKERS`),
  `live`
  (`{idle, running, pending}`), `pending_inputs`, `retired_today` and `archived_today` (UTC),
  `compactions` (`{size, revival}`) and `resets` (`{model, trust, clearance, partition, drift}`)
  since the space began, `routing` (`{app_id, link, fresh, conflict}`), `track` (`{length,
  tokens}` of the delta track), `oldest_watermark` (`{behind, age_s}`: versions the oldest live
  watermark trails the space by, and seconds since the oldest track delta was written, `null`
  with none) and `mission_cache` (`{read_tokens, write_tokens, unreported: {read, write}}` of
  `mission.run` calls since the server started). Read only.
- `POST /_local/settle?space=me` (optional body `{timeout}` wall seconds, default 600) →
  `{space, head, issued, now}`. The acknowledge-then-settle barrier: the caller first makes its apps
  deliver what they hold (everything sent is accepted, `202`), then calls this. It returns once the
  lanes are empty, no dispatch or due timer is running, and no listening app still owes an outcome
  for a command (a `ui.ask` is not owed; neither is an expired command); `504` if that does not
  happen within `timeout`. No clock moves: a timer due later stays asleep. `issued` counts commands
  issued per target app, so an app can check that none is still on the wire to it.
- `GET /_local/events/refusals?space=me` → `{available: int, pending: int}`: `available` counts
  app events refused by an engine's `NotClearedError` during the last seven days that are still
  missed (eligible and not yet claimed); `pending` counts the ones already claimed and owed a
  re-read. The state is durable, unlike the live refusal tally.
- `POST /_local/events/read-again?space=me` (no body) → `{queued: int}`: claim
  every eligible refused event as persisted `queued` work, then send the
  original ledger events through the ordinary Runtime intake path in bounded waves (25 at a
  time) on the background lane, so a large re-read does not starve incoming app events. A new
  decision names the prior failure and the owner's re-read request. Repeated requests never
  re-ingest completed events (a claimed event is pending, not missed, so `queued` matches the
  count the owner saw); pending claims resume after restart. Re-reading does
  not bypass the engine's trust check and does not append a duplicate inbound event.
  Other permanent failures do not qualify. This is an **owner-triggered mutation**,
  not a read-only observation or a north contract extension.
- `GET /_local/filters?space=me` → `{space, filters}`: every intake filter (ADR-0042), active
  first: its record (`filter_id`, `match`, `exceptions`, `reason`, `status`, `set_by`,
  `installed_at`, `lifted_at`, `lifted_by`, `lifted_reason`, `released`, …), `holds` and `except`
  (the match and exceptions in the user's words) and `held` (what it held back, or `null`).
- `POST /_local/filters/{filter_id}/lift?space=me` (optional body `{reread}`, 0–50, default 0) →
  `{space, filter_id, decision_id, released}`: the owner's *Stop filtering* (ADR-0042 Amendment
  2). The Core commits one decision, with no model call, that lifts the filter and names the
  owner; the newest `reread` held events are queued again as ordinary background events.
  `409` when the filter is already lifted, `404` when there is none, `422` for `reread` outside
  0–50. An **owner-triggered mutation**, like the re-read above.
- `GET /_local/export?space=me` → `application/zip` (`Content-Disposition: attachment`,
  `X-PPMA-Export-Version`): the owner's readable, plaintext copy of the space, versioned by
  `export_version` and laid out as `docs/specs/export-format.md` says (#462). `ppma export <path>`
  writes the same zip from the data directory, while the server runs or not.

Ledger kinds and fields (common: `cursor`, `at`, `kind`):

- `event`: `message_id, type, source_app, occurred_at, payload`.
- `outcome`: `message_id, command_id, command_type|null, source_app, status, path, result?`
  (`auto`/`asked` is never invented; an unknown command type is `null`).
- `decision`: `decision_id, trigger{kind,ref}, activation, rationale, basis[], command_ids[]`.
  `trigger.kind` is `event` or `outcome` (ref: the message id), `timer` (`timer:<id>`),
  `dispatch` (`dispatch:<id>`) or `surface` (`surface:<version>`, an action pass).
- `command`: `command_id, decision_id, target, type, args, confidence (the emitted calibrated
  value), expires_at`.
- `memory`: `view, statement_id, op(added|updated|retired), text, confidence, origin, category?, tier?, decision_id?` (a surface entry renders with `view: about_me`).
- `dispatch`: `dispatch_id, decision_id, title, status, summary?, diagnostics?`.
- `failure`: `message_id, trigger, reason, decision_id, repeats?, since?` (a `ppma.trigger_failed`;
  a run of identical failures appends its 1st, 10th, 100th, … with `repeats` and `since`, #955).
- `plan`: `plan_id, version, status, steps, ends, decision_id`.

- `timer`: `timer_id, name, due_at, status, decision_id?`, from committed scheduler records.

The `demo` profile and its `/_demo/clock`, `/_demo/reset`, `/_demo/drain`, `/_demo/ledger` and
`/_demo/status` routes are gone (ADR-0031), with the virtual clock, the inbound sequencer and take
directories. A test with a model loads a prepared history through an import session and checks
errors, liveness and call counts; it does not replay a trace.

`--suite-guide <file>` (or `PPMA_SUITE_GUIDE`) loads a UTF-8 Markdown guide and registers it as
the guide plug-in: plug-in text in every Commander prompt, versioned in the skeleton and cited in
each decision's basis, never an entry or an `about_me` statement. Replicas (an event's raw text,
such as a mail body) never reach a surface or a view.
`--agent {fake,claude-code,openai}` names the agent behind every model question (default
`fake`; `--agent-model` for Claude Code; `openai` reads `PPMA_LLM_*`), `--agent-timeout <seconds>`
sets the per-ask wall limit of every ask that names none (default 120; a task with its own bound,
such as a dispatch's envelope, keeps it — #564), `--plugins <dir>` registers
a suite's plug-ins at startup, and `--inference record|replay --cassette <file>` records the
agent's answers or replays them with no model call (a miss fails the trigger loudly). `record`
starts a fresh cassette, so every answer is live; an existing cassette with records is refused
unless `--cassette-reuse` (then a repeated question is answered from it, marked `replay:` and
counted as a hit). A live answer's adapter reads `record:<agent>`, a cassette answer's
`replay:<agent>`; startup logs the mode and the cassette's record count (PPMA#324). A cassette
holds everything the model saw, so with no `--cassette` `record` writes
`<data dir>/cassettes/<UTC stamp>.json`, and a `--cassette` inside a git work tree is refused
unless `--synthetic` says the run's data is made up (written in the cassette's `synthetic`
header; PPMA#463, ADR-0035). `replay` always names its cassette.
`--fake-script <file>` loads a JSON object of answers by task — the fake agent's own script — so
a fake-profile run can decide and ask the user deterministically with no model; it applies to the
fake profile's fake agent only, never beside a handed-in agent, and replay inference never takes
one (#1293).

At the HyperAgent `Agent.ask` boundary, a `TextShape` answer must contain visible non-blank text:
blank results are re-asked once in plain text, then fail permanently. JSON arrays are checked
against `items: false` even when `prefixItems` is absent. This does not change the north wire.

Claude Code execution consumes output incrementally (#388), keeping the final answer and
attachment-read provenance instead of the full transcript. Individual stdout events are limited
to 32 MiB; an event past that limit is dropped with a warning and the stream carries on, so it
does not cost the answer. This does not change the north API or the answer format.

Commands include their decision ids for explanation; model provenance (`model`) and cost (`cost`)
are in the decision basis (§7). The Core calibrates every emitted confidence (`--calibration` loads the suite's priors,
ADR-0013), never a raw model number. App-side mail confirmation remains required.

### App availability (0.6.0; #391)

`app` is a reserved namespace. A connector reports upstream availability via `app.status`
on the ordinary `/messages` route, with its own app token; it cannot report for another
app. `reason` is a nonempty explanation without credentials; `since` is the UTC-normalized
instant the condition began. Unknown fields are ignored. Recovery is another `ok` event.

PPMA separately observes command streams. Loss of the last stream for 30 seconds records
an internal `ppma.app_stream_status` event; recovery records `ok`. This event is produced
only by PPMA, never accepted from HTTP ingress or delivered on the app stream. It uses
the same record, intake and Core commit machinery. Multiple streams count as one app;
a short reconnect does not produce a disconnection. After restart, previously observed
streams receive a fresh grace period. The Apps page combines the recorded observations:
a live stream cannot turn an upstream `degraded`/`disconnected` report green.
The first connection is a model-free skeleton observation; it does not itself change a
memory entry or wake the Commander. Confirmed outages and subsequent recoveries use
normal memory intake.

Availability observation retries transient recording failures, including during local
settle; repeated failures keep the settle barrier unsuccessful until its timeout.
The Apps projection can be read while a transition is being recorded. Its cursor is
in memory: each restart rebuilds the projection from the full ledger history of
known spaces; subsequent reads scan only new records.

### Experimental fast-event rollout (#405)

`PPMA_FAST_EVENTS=on` opts into early low-risk Commander responses; unset keeps normal intake.
Response work has one reserved worker independent of slow intake. The Commander reads at most
8 early events per round (16,000 text characters each, attachments through the usual mechanism),
with their original source privacy labels. Fast asks expire 30 seconds after the wake was committed;
this is an execution bound, not a measured response SLO. Calibration TOML accepts `fast = 0.25`
(the default fixed prior), independent of the ordinary per-type priors.

Full ingestion persists its owed post-commit hook version with the memory writes; recovery pays
those hooks without repeating extraction. Duplicate event triggers reuse their checkpoint.
Exact `(target, type, arguments)` receipts survive settled work and follow query-answer chains;
receipts are shown in later response context. Reworded actions are not semantic duplicates:
richer explicit intent amendments, admission/backpressure and measured rollout gates remain open.
The north wire schema is unchanged. ADR-0026 Amendment 1 is Proposed; keep this rollout opt-in.

### Copied content and flow policy (#448)

Commander commands and pre-approved plan effects supplement declared bindings with sources
of copied facts from the visible surface. Dispatch goals and context carry matched sources
and sensitivity to the existing engine trust check and mission records. Exact text matching
normalizes Unicode, case, surrounding punctuation and digit/letter spacing; structured values
shorter than eight characters are omitted unless they contain a quoted span or measurement.
Paraphrases and inferred facts remain outside this safeguard. No wire schema changes. The
owner's inbox is exempt. The waking event's app exemption (ADR-0033 Amendment 1) covers the
declared binding only: the app the event came in has that event's own data, never another
app's, so copied facts are still matched for a `ui.*` addressed to it.


### Local Missions supervision (#1030, #1152)

With managed execution enabled, the Commander can inspect existing Missions and propose pause,
resume or revoke from an ordinary owner request (#1560, part of #1492). Its `MISSIONS` context
shows up to 32 recent tasks, prioritizing live tasks, with bounded goals, lifecycle, execution,
revision and epoch. The context retains the original dispatch sensitivity, including on reduced
surface retries; it cannot be copied to an uncleared app through the waking-app UI exemption.
One lifecycle control is accepted per decision. The Core obtains authority from the committed
view, rechecks it at commit time, and publishes the existing control/outbox with the decision
atomically. Its inbox feedback says requested or refused, never claims an unconfirmed stop.
Resume retains the existing budget, deadline, grant and confirmed-pause checks. Fast wakes and
disabled managed execution cannot issue controls. This adds no public app command or HTTP route;
scope grants, task specification changes and unknown-execution reconciliation remain separate
follow-ups.

The owner request box's immediate reply reads the same labelled, read-only task evidence. Status
questions therefore receive current execution information before the later Commander wake, rather
than relying on a duplicate notification that the answered-request rule would suppress.

Managed execution and owner mutations require `PPMA_MISSIONS=on`; the default is off until
live acceptance and a later owner rollout decision (#1477). Reads and persisted artifacts remain
available with it off. Existing managed/unknown attempts are retained, never replayed through
the legacy runner. Explicit injected peers opt in unless the owner explicitly sets `off`.

`PPMA_MISSION_REPOS` (`{"owner/repo": "/absolute/worktree"}`, default none) approves local Git
work trees a mission workspace may check out (#862). A dispatch whose work is
`code://github/<owner>/<repo>/issues|pulls/<n>`, for an approved repository, starts with that
repository's tracked revision staged at `repo/`. The export starts with no Git history and no
credentials: the mission reads and edits it, and a shell tool lets it initialize its own local
Git history and commit inside the workspace; pushing or opening a pull request still requires
separate owner approval, and its result remains a proposal. The export runs inside the dispatch,
stops at its remaining
wall clock (300 s at most) and is refused past 512 MiB; it is moved into `repo/` only when
complete, so a resumed attempt keeps the checkout it was working on and never adopts a torn tree.
A staging failure — no such work tree, an unsafe entry, the bounds — is reviewed as a failed run
on both the managed and the legacy path; an unusable setting refuses to start.

The desktop can persist the same owner approvals as `mission_repos` (repository-to-absolute-path
object) and `mission_code` (boolean) in `~/.config/ppma/desktop.json` (#1878). It passes them
to the existing bootstrap settings when it starts a sidecar; an explicit, non-blank environment
value wins, and a blank one counts as unset (#2239).
These fields do not disable isolation, enable managed Missions or authorize publishing.
The backend still validates the Git worktrees; restart it after editing desktop settings.

`PPMA_MISSION_SECONDS` (default 600) is a mission's wall clock, in seconds (#2239). It is the
budget a `medium` dispatch gets — also the difficulty a missing or unreadable value falls back to
— and `hard` work gets twice it; a nearer deadline still bounds either. The desktop persists the
same setting as `mission_seconds` (a positive whole number) in `desktop.json`; a non-blank
environment value wins over it (a blank one counts as unset, as the backend reads it), and a
setting that is not a positive whole number refuses to start.

Claude Code missions use the CLI default native tools, including shell execution and supported
web tools, in every workspace (#1466, ADR-0047 Amendment 1). No Git checkout or per-task switch
is required: the mission's own framing authorizes commands in the workspace as a whole, and only
an engine without shell tools is told to stay file-only. Web fetch and search are approved only
for a dispatch whose sensitivity labels are
all general: a dispatch carrying a health, financial or personal label is denied them, and
unstamped content counts as sensitive (fail closed, ADR-0033). Shell commands still run with the
engine's network as the outer sandbox leaves it, so they can reach hosts the web tools cannot;
that residual is the owner-directed policy recorded in ADR-0047 Amendment 1, because none of the
supported sandbox backends can filter egress by host.
Dependencies must be installed inside the workspace (for example a local virtual
environment); host runtimes, network access and provider web support are not guaranteed.

Mission retries follow typed work links (#2165): only an `about` link can select an existing
Worker when the dispatch has no exact work key. A failure's contradiction of a broad management
goal is not work identity; that relation cannot queue an independent document task behind an
unrelated coding task. Explicitly keyed work still waits for its current execution and review.
When that happens, a companion inbox notification states that execution has not started and
names the prior dispatch. An unknown managed execution is never declared stopped to unblock it.

A new owner handover, or a renewed offer from the app, of work whose claim was refused permits
another claim attempt, not execution of the work. The successful claim outcome is still required.
The same handover's replay, ordinary wakes, and unchanged holder refreshes do not loop claims. A
refused claim retains the app's reported cause internally, so a refusal is not presented as proof
that someone else won the work, and a later outcome that names no cause keeps the one already
reported. Successful claims and hard holds by others retain their safeguards. A new handover or
offer received while a claim is pending is remembered without replacing that command; if that
command is refused, the newer invitation permits one replacement claim. A refusal with no newer
invitation stays lost and no model proposal retries it; an outcome the app never reported is
unsettled rather than lost (ADR-0039 Amendment 2, #2109), and rule 15's own path decides when to
try again.
A short `#number` names work for handover only if it identifies exactly one reported work URI
in the space; ambiguous numbers require the full URI or title.
Core inference stays tool-free except attachment reading. Host MCP servers, hooks and settings
are not inherited; the existing outer sandbox, clearance, deadlines and Core review still apply.

`PPMA_MISSION_CODE` (`on|off`, default `off`) controls Git staging and patch collection in an
approved checkout (#1466, ADR-0047). With `on`, the checkout is a shallow clone with its own `.git`, its own Git
identity and a `mission/<dispatch>` branch. Native tools are independent of this setting. The clone has no remote and no credentials: the mission may run
commands and commit locally, but cannot push or open a pull request. After the run PPMA collects
`mission.patch` (the work tree against the clone's base, untracked files included),
`mission-base.txt` (the base commit) and `mission-commits.txt` as artifacts, so the result stays a
proposal the Core reviews. An unreadable value refuses to start.

The default server exposes owner-only loopback endpoints (these are not app contract commands):
`GET /_local/missions?space=me`,
`POST /_local/missions/{task_id}/control/{operation}?space=me`, and
`POST /_local/missions/{task_id}/route-request?space=me`.
Controls accept `task_revision` and `owner_epoch`; stale or illegal operations return HTTP 409.
Operations are `pause`, `resume`, `revoke`, `grant` and `update`. Grants require an explicit matcher
and future `expires_at`; route requests still undergo the Core's subset proof. Updates require a
confirmed paused attempt; tool scope may only narrow. Engine/model overrides are explicitly
unsupported by this backend. See [local testing](plans/missions-integration-testing.md).
The public `/v0` app contract and generated schemas are unchanged.

Ordinary App events remain facts even if they use an internal Mission message type. The app
messages endpoint cannot authenticate a Mission peer or mutate its control state. Internal
protocol traffic uses only the trusted in-process gateway. Every input-progress phase, including
`received`, must belong to the current owner and a live task; assignment ACKs name the matching
dispatch/attempt. An unbound task with no possibly-live attempt can be paused or revoked by a
Core-only audited transition, with no fabricated execution pair or impossible remote stop ACK.
Missing stop evidence leaves revocation retryable and resources held.


### Local task artifact retrieval

The PPMA owner's GUI can retrieve a completed task artifact at
`GET /_local/artifacts/{dispatch_id}/{file_id}?space=me`. This local route is outside the
published north contract and requires loopback plus owner authentication. It returns an
attachment with `application/octet-stream`, `nosniff` and `no-store`, or 404 when the dispatch
is not completed, the artifact is not committed to that dispatch, or its bytes are unavailable
in that space. Paths on the owner's filesystem are not accepted. Request-box answers can cite
these links; the GUI downloads them with the owner header and never puts credentials in a URL.
Feed accepts both plain and Markdown-escaped artifact links and renders a download button.
Use that button: opening the internal URL directly does not supply the owner header.

### Local outbound delivery

After a mission's result is committed, the owner may deliver it to a target. This is
owner-triggered and never autonomous:

- `POST /_local/deliveries?space=me` with
  `{dispatch_id, target, title, body?}` confirms one delivery. `target` is a target URI
  (`github://<owner>/<repo>[?base=<branch>]` today). PPMA reads the completed dispatch's
  `mission.patch` and `mission-base.txt`, applies the patch to its base, pushes
  `ppma/mission/<dispatch>` and opens a **draft** pull request. It never merges or force-pushes.
  The response is the committed delivery record, `200` on success. `409` names a refusal (the
  dispatch did not complete, produced no patch, or the target names another repository); `503`
  means delivery is not wired in this build. `PPMA_GITHUB_TOKEN` must be set for the GitHub
  target; without it the request is refused, not retried blindly. The recorded base commit must
  already be on GitHub: an approved checkout can be ahead of the pushed repository, and that
  refusal says to push the base first (retrying cannot create it).
- `GET /_local/deliveries?space=me` → the committed records, newest first. A record under
  `deliveries/` carries `state` (`requested`, `succeeded`, `failed`), the repository, base,
  branch, attempts, and on success the pull-request `url` and `commit`; on failure the `error`
  and whether `retryable`.

The delivery id is derived from `(dispatch_id, target)`: repeating the same request returns the
recorded success instead of opening a second pull request, and a retry after a failure reuses the
same branch, commit date, title and body, so the target's commit stays identical. See ADR-0049.
The routes require loopback plus owner authentication and are outside the published `/v0`
contract.

Publication progression (#2003, ADR-0051) adds optional `update_of` to the local delivery request
and `inbox.deliver_mission`. It names a succeeded delivery in this space, fixing the same repository,
PR URL, branch and expected head. A later completed mission's patch must be based on that head;
the Feed shows these details and requires a new confirmation. The target verifies the current PR
and remote head, uses a normal fast-forward push, and never opens a replacement PR for an update.
Repairs should bind their work to `code://github/<owner>/<repo>/pulls/<number>`: when code execution
is enabled and the repository is approved, PPMA prepares that open same-repository PPMA PR's exact
head before the agent runs, without giving it credentials. Preparation and resume require the PR
URL, repository, branch and SHA to match a successful same-space delivery. Resuming preserves edits.

Delivery records add `requested_via` (`owner_api`, `feed_confirmation`, or `unknown` for old records),
`command_id`, `decision_id`, `patch_sha256`, `update_of`, `expected_head`, and `update_url`. These
are local fields, not a north-contract change. A successful direct API call does not establish
Commander causation. Only the Feed confirmation path supplies originating command/decision ids.

The code connector's additive `code.ready_for_review` tool takes repo, number and expected_head,
always requires confirmation, and reads back the open PR after promotion. `code.pr_status` accepts
optional `required_checks` and returns current-head `gate` evidence across check runs and commit
statuses. It cannot claim a gate pass with no named policy, a draft, missing/skipped/unknown checks,
incomplete pagination or a changed head. These names are supplied from the repository's actual
policy, never inferred from whatever checks happened to run. Neither tool merges a PR.

The native inbox manifest also exposes `inbox.list_deliverable_missions` (read-only, up to 20
results among the latest 100 dispatches, with at most 20 patch reads) and `inbox.deliver_mission` with
`{dispatch_id, target, title, body?, update_of?}` (#1952, #2003). The latter **prepares** a Feed confirmation; it
never publishes on receipt. These two native tools stay owner-local in `me` (ADR-0049),
so their previews need no clearance to an external app; no other inbox tool is exempt. The owner sees the repository, task id, exact title/body, base,
patch SHA-256 and downloadable persisted patch. `POST /_local/feed/{id}/confirm` uses the existing
`{action: allow|dont_allow|dismiss, digest}` shape and owner/loopback guard. It accepts no
replacement publication arguments. A stale digest returns 409; expired, cancelled or changed
artifacts cannot publish. An allowed unchanged proposal invokes the same idempotent delivery
service, then reports its real URL/error via the inbox's normal `command.outcome` ingestion.
The native tool accepts a canonical `github://owner/repo` without query or fragment; the direct
API retains its explicit base-branch form. The Feed lists durable publication receipts, including
a link to the actual PR. The latest 20 receipts have a 30-second process cache, invalidated
immediately on publication commits; cold reads still scan the delivery history. Recorded
successes remain readable without their old patch bytes.
Independent confirmation cards and Feed reads do not wait on another card's GitHub call. A repeated
confirmation returns the settled result; after restart, recorded successes are discovered
without another external write. A missing token remains an actionable delivery error; these
tools never provision credentials or merge PRs.

Completed legacy dispatches retain their result artifacts in the space-scoped file store
before review and workspace cleanup (#2128). Patch and base references remain discoverable
through the same artifact and delivery interfaces as managed Missions. If file persistence
fails, the result is reported as failed; a completed agent report alone cannot establish a
successful artifact handoff. Artifact-free results remain valid, including no-change work.

For linked-app confirmations, a transport or upstream response failure is an unknown result,
not proof that the operation was never sent. The Feed reports that the action may already have
run and refreshes its state; the owner should check the command outcome before retrying (#2109).

Blocked Mission route observations are retained as reference/reason only, without unauthorized
content. They do not consume the 1,000 pending-input capacity or eligible delivery batch (#1477).
Before disabling Missions, reconcile any live/UNKNOWN attempt: off preserves records but does
not hand those tasks to legacy execution, and legacy work does not consult managed locks.
The remaining owner reconciliation interface is tracked in #1492 L/A5.

For managed Mission report reviews, repeated failures are durably paced and stop automatically
after three failures per staged attempt (#1477 F22). The owner Mission snapshot exposes the
blocking reason for a current attempt; its proposal and receipt are retained for inspection.
A Host restart does not reset this cap. This is an internal review policy, not a new App command
or public wire schema. The broader owner reconciliation action remains #1492 L/A5.


PR #1477 review precision: only failures after Core enters report review consume the durable
three-failure budget; transient snapshot/version races and transport refusals are retried by
normal bounded polling. An explicitly injected Missions inbox has that polling even without a
Host. The owner-only mission listing omits unreadable task records instead of failing the whole
list; those records remain retained and blocked by recovery, not repaired or deleted.
The manual Missions acceptance observer requires Zhou's pending data check in the same subject
clause and rejects presentation completion percentages/first drafts as full completion (F25/F26).


### Optional local inference observations (#773)

Local task admission, API-only operation, 120-second interactive bounds and native performance
observations are specified by [ADR-0052](adr/0052-optional-local-model-task-routing.md) and
[the runtime settings spec](specs/hyperagent-runtime-settings.md). They use the existing south
`ask` boundary and owner-only local settings/metrics routes; no published north-contract endpoint,
message routing or Core commit authority changes.

### Local-first observations (#1672)

The optional local engine can answer qualified intake and Commander asks through the same south
`ask` boundary; permissions, north messages and Core commit authority do not change. Core retains
complete required evidence above its soft context budget. Local owner diagnostics now include
unqualified Core work (`not-qualified`) as API work, and the settings sheet refreshes local
connectivity/counts in place. Connectivity means that the service and selected model are reachable,
not that every inference succeeded. API-only still makes no local inference call.

### Internal continuing Missions (#170)

The published north HTTP/message schemas are unchanged. With `PPMA_MISSIONS=on`, a Core-approved
internal dispatch can carry an optional watch (owning active entry, lifetime, next review, exact
linked-app event matcher). Core alone commits and revises it. App facts continue through
`POST /v0/spaces/{space}/messages`; a subscription copies events and never bypasses ingestion.
A single reviewed cycle does not complete the continuing task. Commander may extend its time,
continue analysis after a confirmed stop, or end authorization through revoke. No new app-facing
command or route is introduced. See ADR-0044 and the prompts spec's Adaptive watches section.

A Mission start takes the space-wide lock an unresolvable resource implies. The owner's terminal
lifecycle is authoritative: a lock record whose owning task is gone, or is `revoked`, `completed`
or `failed`, does not block the start and is released by it, even when that task's execution was
never confirmed stopped (#1994). A revoke whose peer has not acknowledged the stop can leave an
execution that is still winding down; the Core accepts that overlap rather than let one
unreconciled revoke freeze the space, and every later cleanup of a task's locks matches on the
record's `task_id`, so a key another task has since taken is never deleted with it. A lock held by
a non-terminal task still blocks, exactly as before. A lock, attempt or grant record the Core
cannot parse is not evidence of retirement: the start waits with a warning instead of failing the
prepare, and the block names the unreadable record so its owner can repair it. A dispatch the
start commits is no longer marked as waiting and carries no block summary, on the prepare and the
resume path alike.
