# Scenario 2: memory retrieval and Commander interaction

**Status: proposed Memory–Commander interface design, 2026-11-02; not implemented.**
The owner accepted one consistency principle: decide from committed memory,
recheck before dispatch, and accept that memory may change after that check.
This does not accept the proposed routes, fields, tokens or recovery mechanisms
as a complete contract. No executable conformance suite or implementation exists.

Read [scenario 1: memory event submission](observation-submission.md) for the
accepted submission contract. This document extends that path with retrieval
(MEM-02), committed-change replay (MEM-04), action-status publication (MEM-05)
and the Commander–Backend handoff. It follows the
[reviewed Linkie branch baseline](https://github.com/Jianyu010/PPMA/tree/25badfa6e487f6f9de96cd9cd9e4ec5c0620e7f4);
submission v1 remains unchanged.

Read [memory boundaries](../../protocols/memory-service.md),
[data ownership](../../protocols/data-ownership.md) and
[package dependencies](../../protocols/package-dependencies.md) for the
architectural baseline.

## 1. Operation and meaning

The consumer reads a complete permitted menu, selects exact references, obtains
full permitted details and retains the basis for its decision. Commander uses
that basis with its own authoritative action records and current host authority.
Memory owns knowledge and exposes reported action status as a separate projection;
it does not decide or execute product actions.

The submission path remains source app → connector → backend → memory.
Backend retains source/event identity and the original payload before first send.
Memory acknowledges durable receipt of the event, attachments and recoverable
processing obligation. Receipt does not imply ingestion completion, a visible
surface change or action completion.

Submission retains its identity-only deduplication by (source_id, event_id),
indefinite receipt retention and original duplicate receipt. Its JSON/multipart,
time-attribution, attachment-extraction, sensitivity and error rules remain
defined by scenario 1. The operations below do not replace or extend submit's
accepted envelope.

| Caller → provider | Logical operation | Transport binding | Successful result |
|---|---|---|---|
| Backend → Memory | `submit_event` | Accepted: `POST /api/memory/v1/submit` | Event, files and processing obligation are recoverable |
| Commander / DM → Memory | `get_menu` | Proposed: `GET /api/memory/v1/menu` | One page of the permitted menu; all pages establish complete coverage |
| Commander / DM → Memory | `get_details` | Proposed: `POST /api/memory/v1/details` | Full permitted details for exact references, or explicit unavailable results |
| Commander → Memory | `validate_context` | Proposed: `POST /api/memory/v1/validate-context` | The context is current at the check |
| Backend / DM → Memory | `follow_changes` | Proposed: `GET /api/memory/v1/changes` | Recoverable committed changes and a continuation position |
| Proactivity → Memory | `publish_action_status` | Proposed: `PUT /api/memory/v1/action-status/{action_id}` | A durable projection update, or an equal/newer version already retained |
| Backend → Proactivity | `enqueue_wake` | Host-internal port | Wake durably recorded |
| Proactivity → Backend | `deliver_command` | Host-internal port | Backend durably assumes delivery responsibility |
| Backend → Proactivity | `prepare_delivery` | Host-internal port | Recheck result for this attempt, not a permanent permission |
| Backend → Proactivity | `accept_outcome` | Host-internal port | Outcome deduplicated and action state updated according to evidence |

Only submit has an accepted wire contract. Host ports do not introduce public
HTTP endpoints. `read_context` is consumer-side composition of menu, selection,
details and model context; it is not another Memory query API.

One Memory instance owns one scope, without `space_id`. Linkie and DM reuse the
package and contract with separate instances/data. Memory must not require a
running Commander or import Backend, Proactivity, Bridge or Missions.

## 2. Shared values and wire defaults

| Value | Producer | Meaning and preservation responsibility |
|---|---|---|
| `(source_id, event_id)` | Source namespace and Backend's stable ingress identity | Backend persists identity and payload before first send; retries preserve both |
| `MemoryRevision = {epoch, sequence}` | Memory | Submission's instance-scoped UUID epoch and positive decimal sequence; retain with read evidence, not as an ingestion watermark |
| `EntryRef = {kind: "entry", id}` | Memory | A real entry ID; never substitute source item_id, preview text or a similar entry |
| `ActionRef = {kind: "action_status", owner_id, id}` | Configured owner identity and action owner | An action-projection identity, never reused; distinct from an EntryRef |
| `menu_token / context_token` | Memory | Opaque binding to instance, reader, permitted view, format, revision and coverage; not credentials, history access or locks |
| `cursor` | Memory | Opaque position bound to instance epoch and subscription view; Backend advances it only after durable handoff |
| `action_version` | Proactivity | Positive decimal version of one action in an owner epoch; persist with the transition and preserve same-version content |
| `owner_epoch` | Configured action owner | Recovery generation; unchanged on ordinary restart, explicitly reconciled after rollback |
| `command_id / attempt_id` | Proactivity / Backend | Stable command identity / delivery-attempt identity, persisted before sending |
| `updated_at / projected_at` | Action owner / Memory | Owner's state-change time / first reception of that projected version; neither proves current owner availability |

Sequences have no leading zeroes and compare numerically. Tokens and cursors
remain opaque. Authentication is checked independently; possession of a token or
knowledge of an ID cannot expand current authority.

Proposed initial bounds: menu pages default to 100 items and allow at most 500;
detail requests contain 0–64 references; validation accepts 1–64 context tokens;
the default and maximum detail-response budget is 1 MiB. These are draft defaults,
not measured capacity limits, and do not change submission's accepted limits.

Use UTF-8 JSON. ID syntax, UTC timestamps and basic JSON encoding constraints
follow scenario 1. Reject unknown request envelope fields; responses permit
additive fields. Fields are required unless explicitly marked optional or
conditional. Services return actual token/cursor expiry times; deployment
retention choices remain in section 9.

### 2a. Field ownership and propagation

```mermaid
flowchart LR
    A["App / Connector"]
    subgraph H["Linkie host process"]
        B["Backend<br/>Ingress, authority, routing and delivery"]
        C["Proactivity / Commander<br/>Decisions, action records and completion criteria"]
        X["Missions<br/>Execution attempts and evidence"]
        C -->|"Delivery intent"| B
        B -->|"Wake / outcome / dispatch recheck"| C
        B -->|"Controlled execution"| X
        X -->|"Report"| B
    end
    subgraph S["Memory service process"]
        M["Public Memory interface"]
        K["Authoritative knowledge,<br/>receipts and processing obligations"]
        P["Separate action-status region<br/>Read projection of reported work"]
        M --> K
        M --> P
    end
    A -->|"Source event / outcome"| B
    B -->|"Authorized command"| A
    B -->|"submit / changes"| M
    C -->|"menu / details / validate / publish status"| M
    D["DM Backend"] -->|"Same API contract"| DM["DM Memory instance<br/>Separate data; no Commander"]
    M -.->|"Shared package and contract"| DM
```

Solid arrows represent calls; the dotted arrow represents package/contract reuse.
They do not imply shared instances or reverse implementation dependencies.
Commander denotes Proactivity's controlled decision path, not model output with
direct write authority. Missions receives controlled work and context, not a
Memory client.

| State or rule | Authoritative owner | Published boundary |
|---|---|---|
| Accepted events, attachments, receipts and processing obligations | Memory | Submission receipt |
| Knowledge, evidence associations, origin explanations and revisions | Memory | Menu, exact details and bounded origin summaries |
| Actions, plans, completion criteria, decision evidence and business work keys | Proactivity | Host ports; Memory exposes a status projection |
| Current authority, ingress, routes, delivery records and calibrated emission policy | Backend | Injected host ports |
| Execution attempts, checkpoints and execution evidence | Missions / relevant executor | Bound outcome reports |
| Reminder times, plan deadlines and action cancellation | Proactivity | Action transitions and delivery intents |
| Knowledge validity, maintenance and retention | Memory | Committed view changes |

“The source deleted the event” is evidence for Memory. “Stop its reminder” is an
action for Commander. Memory does not issue application commands; Commander does
not edit private memory tables or make a plan true by writing it as knowledge.
Visibility of action status does not grant the right to claim that action.

### 2b. End-to-end propagation

Use scenario 1's EventKit deletion of `calendar-event-219`.
**Illustrative assumption:** a reminder for that event already exists.
This exercises the boundary without introducing a calendar-specific API.

```mermaid
sequenceDiagram
    participant A as App / Connector
    participant B as Backend
    participant M as Memory
    participant C as Proactivity / Commander
    A->>B: Calendar deletion and stable source identity
    B->>B: Persist ingress and delivery obligations
    B->>M: submit_event (same key and payload)
    M->>M: Persist event, files, receipt and pending work
    M-->>B: 202 received / repeat returns 200 original receipt
    Note over B,M: Receipt does not mean knowledge has changed
    M->>M: Process asynchronously<br/>Commit knowledge and change record
    B->>M: follow_changes(after)
    M-->>B: changes + next_cursor
    B->>C: enqueue_wake (durable deduplication)
    C-->>B: recorded
    B->>B: Then persist the consumption cursor
    C->>M: get_menu (collect every page)
    C->>M: get_details (exact refs)
    M-->>C: Permitted details + context_token
    C->>C: Propose using action records<br/>and current host capabilities
    C->>M: validate_context
    M-->>C: current (otherwise reread or hold)
    C->>C: Conditional commit of action and basis<br/>with both outboxes
    C->>B: deliver_command
    B-->>C: Delivery responsibility durably accepted
    B->>C: prepare_delivery immediately before sending
    C->>M: validate_context again
    M-->>C: current
    C-->>B: ready (attempt recorded)
    B->>B: Check current authority, expiry and emission policy
    B->>A: Stable command_id and target preconditions
    A->>B: outcome
    B->>B: Persist outcome and independent handoff obligations
    B->>C: accept_outcome
    C->>C: Evaluate action completion against evidence
    C->>M: publish_action_status (recoverable outbox)
    opt Outcome also carries source evidence selected for Memory
        B->>M: submit_event (preserve outcome lineage)
    end
```

Proactivity commits command-intent and status-projection outboxes with its local
state. The diagram shows the final projection after outcome handling; registration,
execution and waiting may also publish newer status versions. Commands and
projections are delivered asynchronously, without a cross-service atomic commit.

One outcome may require both Proactivity settlement and Memory evidence processing.
Backend first persists ingress and independent delivery obligations. If one owner
accepts and the other fails, retry the outstanding obligation. Outcome recording,
Memory receipt, knowledge formation and action success remain separate results.

## 3. Menu and exact-detail retrieval

### 3a. Menu request and response

`GET /api/memory/v1/menu`. Logical operation: `get_menu`.

| Field | Required | Meaning |
|---|---|---|
| `view` | No | Defaults to external, the only view defined initially; does not select or expand authority |
| `page_size` | No | Positive item bound, default 100 and maximum 500 |
| `page_token` | Conditional | Opaque continuation returned as next_page_token; omit on the first request and preserve view/page_size on later pages |

Example request: `GET /api/memory/v1/menu?view=external&page_size=100`.

```json
{
  "format": "menu-v1",
  "memory_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"42"},
  "menu_token": "opaque-menu-42",
  "expires_at": "2026-11-02T08:10:00Z",
  "resume_cursor": "opaque-position-42",
  "cursor_expires_at": "2026-11-03T08:00:00Z",
  "items": [
    {
      "ref": {"kind":"entry","id":"entry-219"},
      "category": "episode",
      "app": ["eventkit"],
      "preview": "The source reports that this calendar event was deleted."
    }
  ],
  "action_statuses": [
    {
      "ref": {"kind":"action_status","owner_id":"linkie-proactivity","id":"reminder-219"},
      "preview": "The reminder is registered and has not been dispatched.",
      "action_version": "3",
      "state": "pending",
      "updated_at": "2026-11-02T07:59:00Z",
      "projected_at": "2026-11-02T07:59:02Z"
    }
  ],
  "complete": true
}
```

Memory produces the response; action previews derive from accepted projections
under section 6. `items` and `action_statuses` are separate regions. Do not invent
Entries to represent actions. Standalone Memory without an action publisher returns
an empty action_statuses array and requires no running Commander.

`category` retains Entry categories; it does not imply completion of the fact/act
migration. `app` preserves permitted multi-source associations and is empty when
none exist or none can be disclosed.

Pagination covers **every permitted item** across both regions. The total number
of items per page is bounded by page_size; Memory keeps ordering stable within
the menu round. Before the end, return `complete=false` and `next_page_token`.
At the end, return complete=true and omit next_page_token. Complete coverage
requires every page from the first page under the same menu_token. Top-k results
cannot substitute for the full permitted menu.

Proposed initial behavior reads current committed state without historical
snapshots. A round preserves revision, reader scope, format, menu_token and
resume_cursor. If current revision, visibility or representation changes, or the
token expires, return `menu_changed` and restart the round. Continuous writes may
repeatedly interrupt a large menu read; this cost remains to be measured.

menu_token binds the complete permitted member set. Read resume_cursor consistently
with the menu basis, meaning “continue after this point.” cursor_expires_at is the
earliest normal retention expiry for that position. Normal retention cannot evict
it early; restore/epoch or authority changes may explicitly require resync.

### 3b. Detail request and response

`POST /api/memory/v1/details`. Logical operation: `get_details`.

| Field | Required | Meaning |
|---|---|---|
| `menu_token` | Yes | Token for the menu round from which references were selected |
| `refs` | Yes | Array of 0–64 distinct EntryRef or ActionRef values |
| `max_bytes` | No | Positive bound on the entire successful response, default and maximum 1 MiB |

```json
{
  "menu_token": "opaque-menu-42",
  "refs": [{"kind":"entry","id":"entry-219"}],
  "max_bytes": 65536
}
```

References select real identities permitted by this menu. Memory checks menu
membership and current authority. For an empty menu or a decision based only on
menu membership, refs may be empty: return empty details/unavailable arrays and a
context_token bound to the menu. This provides no full-detail coverage, but allows
revalidation of an earlier conclusion that no relevant entry existed.

max_bytes bounds the entire successful response, not only text. The service does
not produce another model-generated summary.

```json
{
  "format": "details-v1",
  "memory_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"42"},
  "context_token": "opaque-context-42-a",
  "expires_at": "2026-11-02T08:10:00Z",
  "details": [
    {
      "ref": {"kind":"entry","id":"entry-219"},
      "text": "EventKit reports that calendar-event-219 was deleted. The source record was removed; this alone does not establish that all related arrangements were cancelled.",
      "sensitivity": ["personal"]
    }
  ],
  "unavailable": []
}
```

On success, details and unavailable together cover the requested refs exactly,
without duplicates. An EntryRef detail contains ref, the full permitted `text`
rendering and effective `sensitivity`. Text preserves permitted attribution,
qualifications, validity and conflict information, without exposing private
Skeleton data. The example illustrates shape, not a guaranteed ingestion result.

An ActionRef detail contains `ref`, `projection`, `projected_at` and effective
`sensitivity`. Projection is the complete request body defined in section 6.
Consumers distinguish the forms by ref.kind; owner-reported action status is
not a belief inferred by Memory.

Unknown, disallowed or unavailable references appear in the unavailable Ref array,
without specific reasons, neighboring IDs or private history. Check whole-menu
consistency first: an entry changing or retiring after the menu changes the
revision and returns menu_changed. Do not silently mix old menus with new details
or redirect to a successor entry.

If required details exceed the response budget, fail the entire request with
`required_context_too_large`. Consumers may split reads into batches at the same
menu basis and retain every context_token; the last batch cannot replace earlier
evidence. Reads access committed data without model calls or waiting for pending
ingestion. No general semantic search API is introduced.

Commander may expose only part of the menu to its model, but retains the actual
menu fragments, full-detail refs, versions and text or immutable copies provided.
A preview is not full-detail coverage. If context trimming removes required
evidence, narrow the decision or read more; do not record unseen content as read.

## 4. Context validation and revision behavior

`POST /api/memory/v1/validate-context`. Logical operation: `validate_context`.
Validate all detail batches against the same current state.

| Field | Required | Meaning |
|---|---|---|
| `context_tokens` | Yes | Array of 1–64 opaque tokens for the decision's read batches |

```json
{"context_tokens":["opaque-context-42-a","opaque-context-42-b"]}
```

```json
{
  "status": "current",
  "checked_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"42"}
}
```

| Status | Meaning | Consumer responsibility |
|---|---|---|
| `current` | All tokens remain valid at the check and share one menu basis, reader and view | Continue the decision or this dispatch recheck |
| `changed` | Recognizable context has changed dependencies, visibility or revision; also returned for mixed menu bases | Reread and reconsider; do not merely replace the token |
| `unavailable` | Context cannot be recognized or validated, has expired or belongs to an old epoch | Obtain a fresh basis; hold new effects requiring that basis while it cannot be read |

Only current includes checked_revision. Authentication/authorization failures
return 401/403 independently, without disclosing old token details.

The proposed first version conservatively checks the whole Memory revision,
current read authority, representation and time validity. This detects new
entries that invalidate a negative conclusion; checking only previously returned
IDs is insufficient. Unrelated receipt or action-projection commits may also
invalidate the context and require rereads. Known time-based visibility boundaries
must invalidate tokens; an unchanged sequence alone cannot authorize stale content.

Memory need not retain historical views, but must validate the token's issuance
context, permitted set and coverage. A token records what Memory supplied, not
what the model actually used. Proactivity retains the actual decision basis.

### 4a. Pre-dispatch recheck and the accepted race window

```mermaid
sequenceDiagram
    participant C as Proactivity
    participant M as Memory
    participant B as Backend
    participant A as App
    C->>M: Read R and form command intent
    C->>B: Durable delivery intent
    Note over C,B: R may change while the command is queued
    B->>C: prepare_delivery(command_id, attempt_id)
    C->>M: validate_context
    alt Context already changed at the check
        M-->>C: changed
        C-->>B: stale - hold this send
        C->>M: Reread and reconsider the action
    else Context is still current at R
        M-->>C: current(R)
        C->>C: Check action<br/>and record this attempt
        C-->>B: ready
        M->>M: May commit R+1
        Note over C,B: Accepted window: memory can change after recheck
        B->>B: Check current authority<br/>and target preconditions
        B->>A: Deliver stable command_id
    end
```

The owner-selected principle does not atomically order Memory commits with action
release. A common ordering/atomic-release protocol is an alternative with
coordination, recovery and availability costs; it is not the accepted first-version
guarantee. Putting two checks in one function does not create cross-service atomicity.

A received but unprocessed calendar deletion may not yet appear in knowledge.
receipt_revision is not an ingestion-completion barrier. If an effect requires
immediate source-state protection, carry target-verifiable source versions or
preconditions in the command. This API does not supply that separate guarantee.
Authority revocation and safety stops use the host control path without waiting
for semantic ingestion.

## 5. Committed changes and reconnect

`GET /api/memory/v1/changes`. Logical operation: `follow_changes`.

| Field | Required | Meaning |
|---|---|---|
| `after` | Yes | Opaque continuation position; initially the menu's resume_cursor |
| `limit` | No | Positive page bound, default 100 and maximum 500 |

Example request: `GET /api/memory/v1/changes?after=opaque-position-42&limit=100`.

```json
{
  "changes": [
    {
      "change_id": "change-43",
      "cursor": "opaque-position-43",
      "memory_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"43"},
      "kind": "knowledge_changed",
      "refs": [{"kind":"entry","id":"entry-219"}],
      "origin": {"kind":"memory"}
    }
  ],
  "next_cursor": "opaque-position-43",
  "cursor_expires_at": "2026-11-03T08:01:00Z",
  "has_more": false
}
```

Memory assigns stable change_id values, unique within an instance epoch and
preserved on replay. cursor denotes position; memory_revision denotes the
associated commit. Neither can substitute for the other.

For knowledge_changed, origin is `{kind:"memory"}`. For action_status_changed it is
`{kind:"action_owner",owner_id,owner_epoch}`, with the owner derived from the
authenticated publication. refs are reread hints, not complete deltas or commands.
Each change supplies at most 64 permitted hints, which may be empty or a subset.
Consumers still reread the complete permitted menu and cannot infer that unlisted
entries were unchanged.

The visible state and recoverable change record are published in one Memory
commit. Receipt/processing without a surface change need not emit knowledge_changed,
so revision sequences may skip in this feed. Delivery is at least once, ordered
by service cursor position rather than source occurrence time. Permission filtering
may leave refs empty; origin, counts and previews must not expose disallowed data.

Backend consumption obligations:

1. After collecting the initial menu, use its resume_cursor as the continuation
   point. If initial decision work is required, durably record an initial wake first.
2. Derive a stable wake_id from Memory instance identity, epoch and change_id.
3. Call enqueue_wake and wait for durable acceptance before saving its cursor.
   Do not save the cursor before a best-effort wake call.
4. Save next_cursor only after handling the batch. A crash after wake persistence
   may replay the change; Proactivity deduplicates by wake_id.
5. Continue from next_cursor. Filtering may return an empty page with an advanced
   cursor; has_more is not a count of undisclosed entries.
6. Expired cursors, epoch changes, changed authorization views or log gaps return
   `resync_required`. Collect a new complete menu, durably register a recovery wake
   with stable identity, then save its resume_cursor. Do not interpret a gap as
   “nothing changed.”

Normal operation retains the position until cursor_expires_at; availability after
that time is not promised. Change-log retention is separate from submission's
indefinite receipt retention. The first version proposes pull pagination, without
SSE or a per-submission processing-completion query.

A Proactivity consumer may suppress decision wakes caused **only by its own
action-status publication**, while Backend still advances the cursor. This does
not discard knowledge changes or other owners' status. Notifications trigger
rereading; they cannot directly become external commands.

## 6. Action-status publication

`PUT /api/memory/v1/action-status/{action_id}`.
Logical operation: `publish_action_status`.

| Field | Required | Meaning |
|---|---|---|
| `action_id` | Yes, path | Stable action identity assigned by Proactivity; owner_id comes from authenticated configuration |
| `owner_epoch` | Yes | Configured recovery generation, unchanged by ordinary restart |
| `action_version` | Yes | Positive decimal version of the complete owner-authored projection |
| `state` | Yes | Reported lifecycle state defined in section 6a |
| `summary` | Yes | Nonempty permitted status description |
| `about` | Yes | Distinct EntryRef associations; may be empty and cannot grant read authority |
| `sensitivity` | Yes | Effective restrictions of the projection and its supporting evidence |
| `updated_at` | Yes | Owner-reported UTC time of the state change |

Example request: `PUT /api/memory/v1/action-status/reminder-219`.

```json
{
  "owner_epoch": "proactivity-generation-1",
  "action_version": "4",
  "state": "running",
  "summary": "Cancelling the reminder for this event.",
  "about": [{"kind":"entry","id":"entry-219"}],
  "sensitivity": ["personal"],
  "updated_at": "2026-11-02T08:02:00Z"
}
```

Proactivity produces the request fields. The authenticated publisher binding
supplies owner_id; a request cannot select another owner. This is a full replacement
projection, not a partial patch or an instruction to mutate authoritative knowledge.

sensitivity is general alone, or a nonempty subset of personal/health/financial.
Unknown sensitivity conservatively requires all three clearances without asserting
that the content belongs to all categories. The publisher propagates restrictions
from its actual decision evidence; Memory combines known source restrictions and
does not downgrade because the request supplies general. Summary text is protected
too; hiding about references cannot sanitize sensitive text. Withhold a projection
from a reader when safe exposure cannot be established.

Successful updates and ignored repeats return 200:

```json
{
  "result": "applied",
  "ref": {"kind":"action_status","owner_id":"linkie-proactivity","id":"reminder-219"},
  "owner_epoch": "proactivity-generation-1",
  "stored_action_version": "4",
  "projected_at": "2026-11-02T08:02:01Z",
  "memory_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"44"}
}
```

result is applied or ignored. ignored means an equal or higher version already
exists; return that retained version and its original projected_at and
memory_revision, without advancing revision. Here memory_revision identifies
the projection's publication commit. Menu/detail responses instead identify the
whole read basis.

Within the configured owner_epoch, accept only a higher action_version. An older
arrival cannot overwrite a newer version. Equal-version changed payloads are also
ignored; the publisher owns same-version payload consistency. This is not an
action-correction interface. Reject owner_epoch mismatches: requests cannot switch
the configured recovery generation.

Acknowledge only after projection, revision and change record are durably committed
together. Publication does not wait for model-based extraction.

### 6a. Reported states and transitions

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> active: Begin controlled execution or delivery
    pending --> cancelled: Confirm not sent and stopped
    pending --> failed: Confirm unable to complete
    state "Execution and reconciliation (group)" as active {
        [*] --> running
        running --> waiting: Await result or stop confirmation
        waiting --> running: Resume execution
        running --> unknown: Possible effect with result lost
        waiting --> unknown: Execution result cannot be established
        unknown --> running: Confirm still executing
    }
    active --> succeeded: Evidence satisfies completion criteria
    active --> failed: Evidence confirms failure
    active --> cancelled: Evidence confirms stopped
    succeeded --> [*]
    failed --> [*]
    cancelled --> [*]
```

These are proposed projection states, not a required complete internal Commander
state machine. The active box is a diagram grouping, not a wire state; any state
inside it needs the corresponding evidence to reach a terminal state.

pending means work is registered; running means controlled execution/delivery has
started; waiting means dependencies or confirmation are outstanding; unknown
preserves uncertainty about execution results. Progress may publish a higher
version without changing the state.

Only evidence satisfying completion criteria can produce succeeded. ACK, answered
or settled cannot directly imply success. A cancellation request does not prove
cancelled; timeout does not directly prove failed. Terminal actions are not reopened
as running: a new business attempt gets a new action_id and retains its explanatory
relationship to the previous action. Proactivity enforces these rules; Memory
neither owns settlement nor requires delivery of every intermediate version.

### 6b. Freshness, claims and self-invalidation

Commit action state and its projection outbox in one Proactivity transaction.
When Memory is unavailable, retain the outbox; do not roll back an action that
already happened. updated_at/projected_at say what was reported and when. They
cannot establish the owner's latest state, total publication lag or availability.
Readers must not present a stored running projection as proof of execution now.

Duplicate prevention uses Proactivity's conditional claim on a business work key,
not the presence of pending in Memory. Cross-owner claims between independent
actors are outside this version's guarantee.

Whole-revision validation may be invalidated by the action's own projection:
read R → commit action and publish R+1 → detect a stale basis before dispatch.
Reread and reconsider the **existing action**; update only its decision basis
when appropriate. A basis refresh alone does not increment the business action
version or republish unchanged status. This prevents a refresh/publication loop.
If write pressure still starves dispatch, measure and refine validation coverage;
do not silently skip the check.

This version adds no action-status DELETE, generic Memory mutation or private
provenance API. Terminal retention and owner recovery remain lifecycle work in
section 9.

## 7. Host handoff and outcomes

These are logical ports. Shared payloads belong to contract definitions;
consumers depend on injected ports rather than another package's implementation.
A durable handoff is distinct from business completion.

| Operation | Input and producer | Result and recovery obligation |
|---|---|---|
| `enqueue_wake` | Backend: wake_id, cause, refs; cause identifies memory_change/user_request/outcome/schedule/resync and its source identity | recorded/duplicate + wake_id; durable deduplication, without creating another wake on replay |
| `deliver_command` | Proactivity: the complete intent below | accepted/duplicate + command_id; Backend persists delivery responsibility before confirming |
| `prepare_delivery` | Backend: command_id and attempt_id, persisted beforehand | ready/held/stale + the same IDs; only this attempt's current ready result allows continuation |
| `accept_outcome` | Backend: outcome_id, action_id, command_id, attempt_id, source_id, report and source time or complete observation attribution | recorded/duplicate/rejected + outcome_id; reject unbound sources/attempts without changing the action |

Cause identities use the corresponding stable event/change/occurrence ID.
A schedule retry cannot invent a new occurrence. Host deduplication keys are
wake_id, command_id and outcome_id in the relevant host instance.
Different intents under the same key return identity_conflict and preserve the
original record; they cannot modify an accepted command. This Host rule does not
change submission's identity-only, changed-payload-ignored behavior.

### 7a. Command intent

Proposed deliver_command payload:

```json
{
  "command_id": "command-219-cancel",
  "action_id": "reminder-219",
  "action_version": "4",
  "target": {"source_id":"eventkit-account-1","operation":"cancel_reminder"},
  "args": {"reminder_id":"source-reminder-219"},
  "basis": {
    "decision_id": "decision-219-4",
    "context_tokens": ["opaque-context-42-a"],
    "memory_revision": {"epoch":"9b7de990-24db-4acd-a2ba-d60f551ec092","sequence":"42"},
    "detail_refs": [{"kind":"entry","id":"entry-219"}]
  },
  "authority": {"grant_id":"grant-calendar-1","observed_version":"12"},
  "expires_at": "2026-11-02T08:05:00Z",
  "preconditions": {"source_item_version":"7"}
}
```

Proactivity persists command_id, action_id and action_version. target and args come
from a validated intent; the relevant tool contract defines operation, args and
target preconditions, illustrated here rather than standardized by this example.

authority references Backend-owned authority and its observed version; Proactivity
cannot grant itself permission. basis references the committed decision record,
which preserves what the model actually received. Deterministic control commands
without Memory dependencies may omit the three Memory fields in basis. Trusted
host rules, not the model, decide whether that exception applies; decision_id
remains required.

Proactivity's conditional local commit includes consumed wakes, decision evidence,
action/plan changes, the business work-key claim, command outbox and projection
outbox. A competing loser rereads authoritative state. Backend separately claims
its delivery record conditionally so concurrent workers cannot start the same
send attempt.

### 7b. Dispatch and outcome obligations

prepare_delivery must:

- Check that the command still matches the current action version, is not
  cancelled or expired and has no conflicting attempt. Validate Memory-dependent
  context, then conditionally record the attempt in Proactivity's own state.
- Return stale for changed context or a superseded action and durably register
  reconsideration work. Backend stops this send; it cannot replace tokens or
  arguments and continue the same command by itself.
- Return held when current conditions cannot temporarily be checked. Preserve
  command identity and recheck on recovery. ready is not a permanently replayable
  permission; worker restart or rescheduling requires a new check.
- Prevent sends when cancellation precedes attempt registration. Cancellation
  afterward may race with delivery in flight; preserve the attempt and reconcile
  the outcome instead of deleting the record and claiming the action stopped.

At actual dispatch, Backend checks current authority, target capability, expiry
and calibrated emission policy. The target also enforces its contractual authority
and source-object preconditions. Memory read access and context_token are not
execution authority.

An ambiguous result does not create a new command_id automatically. If the
provider supports idempotency, reuse the stable identity under that contract.
Otherwise query/reconcile first and retain unknown. No exactly-once guarantee
across arbitrary applications is claimed.

accept_outcome verifies source, command and attempt binding. A report from an old
attempt cannot complete a later action. Persist trusted reports as evidence;
Proactivity evaluates completion criteria while Memory independently processes
their factual meaning.

## 8. Errors and retry obligations

The following proposed error profile applies only to the new Memory operations.
Submission keeps its own error codes, diagnostic request_id and historical
acceptance semantics under scenario 1.

```json
{"error":{"code":"menu_changed","message":"Read the menu again."}}
```

code is machine-readable; message is safe explanatory text for people.

| HTTP | Code | Meaning / action |
|---|---|---|
| 401 | `unauthenticated` | Supply valid credentials; old tokens do not bypass current authentication |
| 403 | `forbidden` | Resolve authority; do not expand scope by reusing an old token |
| 422 | `invalid_request` | Fix shape, types, cardinality or unknown reference kind; do not retry unchanged indefinitely |
| 413 | `request_too_large` | Reduce the request; the service does not truncate and accept |
| 409 | `menu_changed` | Discard the affected menu/detail round and reread |
| 422 | `required_context_too_large` | Increase the permitted budget or split batches; do not mark truncated content complete |
| 409 | `resync_required` | Read a complete menu and reliably register recovery work |
| 409 | `owner_epoch_mismatch` | Stop projection retries and enter controlled owner recovery |
| 429 | `overloaded` | Back off, honoring Retry-After when supplied; preserve identity and payload |
| 503 | `temporarily_unavailable` | Back off, honoring Retry-After when supplied; preserve identity and payload |

Apply permission filtering before exposing previews, details, notifications or
origin summaries. validate_context uses HTTP 200 for current/changed/unavailable
business results; authentication and service failures remain distinct.

| Failure timeline | Required observable behavior | Responsibility |
|---|---|---|
| Submit committed, reply lost | Same source/event identity recovers the original receipt, without another ingestion | Backend / Memory, unchanged submission v1 |
| Entry changes or retires after the menu | details returns menu_changed; reread instead of mixing versions | Memory / consumer |
| A new constraint appears during reading or reasoning | Validation detects change; checking old IDs alone is insufficient | Memory / Proactivity |
| Memory changes after validation returns current | A command may use an older basis; this is the accepted race window | No distributed atomic-release claim |
| Source deletion received but not processed | The surface may remain old; receipt is not a completion barrier | Target preconditions when immediate protection is required |
| Change committed, notification lost | Replay from cursor; explicitly resync if expired | Memory / Backend |
| Crash after durable wake, before cursor persistence | Replay and deduplicate wake_id without losing the wake | Backend / Proactivity |
| Two wakes compete for the same work | One conditional work-key claim takes effect | Proactivity |
| Basis, action or authority changes while command is queued | Dispatch recheck/final authorization holds, reconsiders or stops it | Proactivity / Backend |
| Projection delivery is reordered or its reply is lost | Retry the original version; an older version cannot overwrite a newer one | Proactivity / Memory |
| Outcome settled while Memory is unavailable | Do not roll back the action; recover evidence and projection publication independently | Backend / Proactivity |
| Application may have executed but outcome is lost | Retain unknown, query/reconcile, then settle from evidence | Delivery owner / Proactivity |

## 9. Acceptance and deferred scope

**Owner-accepted consistency principle, 2026-11-02:** decisions use committed
memory, recheck before actual dispatch and accept changes after that recheck.
If a check finds changed evidence, reread and reconsider. A queue-time check alone
does not satisfy this principle.

Only that principle is accepted in this proposal. Submission v1 remains accepted
under its own specification. New wire fields, routes, bounds, tokens, publication
rules and Host ports remain proposals. Acceptance of the principle does not
authorize implementation or imply preservation of every monolithic concurrency
guarantee.

| Proposed choice | Reason | Alternative and cost |
|---|---|---|
| Current-revision paging, restarting on change | Avoids historical snapshot retention responsibilities | Stable paging snapshots reduce restarts but need retention, authority-change and expiry rules |
| Whole-revision and current-authority validation | Detects new entries and invalidated negative conclusions with a simple initial rule | Fine-grained dependencies reduce rereads but must cover membership, rendering, time and authority |
| Explicit action-status projection | Avoids model latency, preserves operational ownership and supports standalone Memory | Sending every status through submit adds extraction delay; making Memory own actions changes authority |
| Local transactions and recoverable delivery obligations | Supports replay while preserving separate state owners | Common cross-service ordering offers stronger release guarantees with coordination and recovery costs outside the selected consistency goal |

| Roadmap item | Proposed contract here | Remaining work |
|---|---|---|
| MEM-01 submission | Reference the existing contract without changes | Implement separately against that specification |
| MEM-02 menu/details | Separate action region, paging, exact reads, coverage and validation | Accept concrete fields/routes/bounds; measure large-menu and high-write workloads |
| MEM-04 changes | Pull pagination, stable IDs, cursor, durable wake handoff and resync | Deployment retention window; restore and authority-epoch propagation |
| MEM-05 action status | Publisher binding, version ordering, terminal states, freshness and outbox | Owner restore alignment; terminal retention/deletion; separate multi-actor coordination |
| Commander / Backend | Four Host ports, decision evidence, final recheck and outcome binding | Concrete tool/authority integration and product-specific completion criteria |
| MEM-08 lifecycle | Token/cursor/owner-epoch invalidation responsibilities | Startup, drain, compatible upgrades, resource configuration and recovery |

Token lifetime and change-log retention are configured by the service, which
returns actual expiry times. Deployment must choose values covering its expected
reconnect interval. Owner-epoch changes require a lifecycle protocol; an
implementation cannot silently let the newest request replace configured ownership.

## 10. Eventual conformance cases

- Submit receipt, deduplication, original payload identity and error behavior
  remain compatible with scenario 1.
- An entry changing or retiring between menu and details forces an explicit reread.
- Empty-menu context becomes stale when a new entry appears.
- New constraints invalidate an earlier negative conclusion, even when previously
  read entry IDs remain unchanged.
- Menu paging provides complete permitted coverage without silent truncation;
  oversized required details fail instead of becoming partial “complete” evidence.
- Self-published action status can invalidate the basis without causing an
  unbounded refresh/publication loop.
- A crash between durable wake acceptance and cursor persistence replays safely.
- Concurrent workers cannot independently send the same claimed command attempt.
- Cancellation before attempt registration prevents sending; cancellation after
  registration preserves the in-flight attempt and its uncertain outcome.
- Lost outcomes remain unknown until evidence supports settlement.
- Expired or incompatible cursors require resync rather than an empty success.
- Owner recovery rejects outboxes from an incompatible owner epoch.
- Changed authority prevents old tokens from expanding current read or execution
  permission.
- Standalone Memory works without Proactivity, and reads do not invoke a model or
  wait for pending ingestion.
- A post-validation Memory commit remains possible within the explicitly accepted
  race window.

These are future conformance cases, not executed runtime tests. Document checks
cover examples, links and rendered diagrams; they do not establish protocol
implementation, runtime correctness or performance.
