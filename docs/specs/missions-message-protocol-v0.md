# Missions message protocol v0 — draft for #1030

- Status: Proposed; documentation only, not executable interfaces or a public API.
- Related: [ADR-0044](../adr/0044-missions-scoped-routes-and-confirmed-lifecycle.md),
  [parallel plan](../plans/missions-1030-parallel-development.md), #1030, #863.
- Goal: give Core/Host and Missions one contract for independent fake-peer development.

## 1. Boundary and three ports

Use in-process async Protocols wired by bootstrap. Proposed shared types belong in
common/mission_protocol.py, without imports from Core, Storage, Runtime or HyperAgent. Existing
HyperAgent DispatchEnvelope/DispatchResult remain at their current edge; do not duplicate them.
No new app ingress, HTTP routes or vendor adapter protocol is introduced.

| Proposed port | Caller -> implementation | Method and meaning |
|---|---|---|
| MissionGateway | Missions -> Host bridge | `async submit(message: MissionToCore) -> SubmitReceipt`; authenticate execution context, then use a typed variant of existing Core.handle |
| MissionInbox | Host -> Missions proxy | `async deliver(message: CoreToMission) -> DeliveryReceipt`; accept committed control, task snapshot, route outcome or authorized event input |
| TaskSnapshotReader | Missions -> Host bridge | `async get_snapshot(space, task_id, min_revision=None) -> SnapshotRead`; return an authorized committed view, never direct Storage/Core access |

The Host bridge does transport adaptation, not a second reasoning/commit path. All authoritative
changes pass through Core commit. Snapshot reads are mechanical and authorization checked;
requesting a minimum revision returns `not_ready` if unavailable, not an older view disguised
as current. Valid results are `ready`, `not_ready`, `not_found` and `denied`.

Neither side needs the other implementation: fake Gateway/Reader serve Missions tests, and fake
Inbox serves Host tests. Methods are new proposed names, not descriptions of current code.

## 2. Common envelope

| Field | Rule |
|---|---|
| `protocol_version` | Literal `0.1`; internal version, not north-contract package version |
| `message_id` | ULID; unchanged when retrying the same message |
| `type` | Discriminator of one documented typed payload; unknown types are rejected explicitly |
| `space`, `task_id` | Mandatory; task ID created by Core; task creation occurs before outbound start |
| `owner_epoch`, `task_revision` | Nonnegative integers; the committed owner generation and task revision the sender refers to |
| `dispatch_id`, `attempt_id` | Optional as a pair in the common envelope; both are required when a message targets a specific execution/attempt. Both are absent for task-scoped messages, including `route.request`, task-wide `revoke`, and queued task-inbox `event.input` |
| `correlation_id` | Original request/control ID for a response, otherwise absent |
| `causation_event_ids` | Ordered unique ledger IDs, empty when there is no external cause |
| `occurred_at` | Timezone-aware UTC; never used instead of ledger sequence for ordering |
| `payload` | Discriminated typed body, not arbitrary state patches |

Authenticated transport context establishes the actual sender; IDs in the body are assertions
to validate, not authentication. Provenance, engine identity and sensitivity use existing
representations at component adapters. Every content block/reference retains source event IDs
and labels; absent/unknown labels fail closed under existing flow policy. Missions cannot
self-declare a reference or engine as cleared. No credentials or vendor session objects cross
these messages.

`task_revision` is a reference to committed state. For commands that change specification,
routes or lifecycle, it is an optimistic precondition. Heartbeats do not advance it. For factual
reports, preserve evidence even if revision is stale; prevent stale reports from changing
current execution state. Normal in-flight execution telemetry may refer to its start revision
if attempt/epoch still match. Check deduplication before revision validation on an exact retry.

## 3. Missions -> Core messages

| Type | Required body | Core handling |
|---|---|---|
| `route.request` | `scope_id`, `operation: install/retire`, explicit matcher for install or `route_id` for retire, `reason`, requested expiry; optional `backfill_start_sequence` and bounded backfill range | Validate scope, revision, epoch and matcher; commit an in-scope request mechanically; an out-of-scope request creates a durable decision request, never an active route |
| `execution.status` | `status: starting/running/waiting/stopped/failed/unknown`, `status_sequence`, optional wait reason, observed resource refs | Validate current attempt, epoch, monotonic per-attempt sequence and allowed transition; commit operational state without model calls |
| `control.result` | `control_message_id`, `result: stopped/applied/unsupported/failed/unknown`, execution handle reference where applicable, bounded diagnostics ref. Execution-specific results require the target ID pair; a task-scoped revoke result omits the pair and includes the fenced `owner_epoch` plus per-attempt dispositions | Correlate to current control and attempt; only verified `stopped` resolves pause. Revoke is reconciled against every attempt in its fenced epoch; `applied` means the specific allowed control was applied, not external effects succeeded |
| `input.progress` | Stable delivery keys, `phase: received/processing/processed/failed/unknown`, evidence refs for processed, resource versions. Queued task-inbox progress before assignment omits execution IDs; progress for an assigned/executing input requires the target ID pair | Track input progress. `processed` is an agent claim accepted only after Core validation/review; it does not prove external effects or task completion |
| `mission.report` | `report_ref`, source/evidence refs, dispatch result reference when terminal, claimed processed input keys | Feed report/new facts through normal ingestion and review; reuse the existing staged DispatchResult path for terminal results |
| `decision.request` | `request_id`, question/reason, optional structured permission request, new observation refs, `requires_commits` | Persist request idempotently; ingest new facts first, then wake Commander when dependencies are committed; return request outcome on the normal committed control path |

Types are not authority bypasses. Execution status cannot change grants, task completion or
beliefs. Core issues `completed` only after deliverable review. Unknown semantic content is not
treated as a mechanical update. Observations in status that assert new facts must instead be
reported/ingested. Unverifiable processing remains unknown rather than silently successful.

For reports, the existing artifact/staging mechanism holds bounded content with provenance.
Core must be able to resolve a reference with the required authorization; unresolved refs yield
an explicit retryable block/rejection. References do not permit direct Missions storage access.

## 4. Core/Host -> Missions messages

| Type | Required body | Missions behavior |
|---|---|---|
| `task.control` | `operation: start/resume` requires a newly allocated `dispatch_id` and `attempt_id`; `pause/update` requires the exact active pair; task-scoped `revoke` omits both and fences its `owner_epoch`. All include `commit_ref`, `control_id` and committed snapshot/ref | Dedupe and reconcile committed revision. Start/resume only with authorized execution binding. Pause/update target that attempt. Revoke withdraws future authorization for the epoch and requests termination of its attempts |
| `task.snapshot` | Authorized TaskSnapshot | Refresh cache, preserve separate local progress, never execute merely because a snapshot was read/delivered |
| `route.result` | Original request ID, `scope_id`, `state: committed/installed/active/retired/rejected`, reason; `route_id` when allocated; route revision and committed `start_sequence` when a route record was committed (omitted for `rejected`) | Track rule activation and exact scan boundary; committed alone does not establish Host installation/active delivery |
| `event.input` | `delivery_key`, route IDs/revisions, `event_id`, ledger sequence, work/resource refs and versions, authorized labeled content/ref. Task-inbox queued inputs omit both execution IDs until assigned; immediate injection requires the target `dispatch_id` and `attempt_id` pair | Correlate task/epoch and, for live injection, the exact attempt; dedupe; inject only when supported/allowed or keep pending for a later turn; report progress separately |

Host derives task.control only from committed intent; Missions checks freshness but does not
accept arbitrary app-issued controls. Start/resume execution binding resolves through the Host
composition layer to an existing DispatchEnvelope, workspace and execution capabilities. No
common type imports HyperAgent to achieve this. The Host validates revision/epoch/clearance
again immediately before an actual engine send. A received start is not a completed start.

## 5. Snapshots and receipts

TaskSnapshot contains `space`, `task_id`, `work_key`, Worker key/partition reference,
`task_revision`, `owner_epoch`, task lifecycle, current dispatch/attempt binding if any,
Core-owned resource lock references, scope/route summaries including each route's revision and
committed `start_sequence`, pending count/backlog indicator, execution capabilities and last applied
control ID. Lifecycle is `ready/running/waiting/pausing/paused/revoked/completed/failed`;
`unknown` is a separate execution condition, not a successful pause or a terminal task status.
Worker's existing status enum is not silently replaced with this task enum. Scope summaries
do not expose other Workers' transcripts or authorize new data access.

| Return | Mandatory meaning |
|---|---|
| SubmitReceipt | `message_id`, `status: recorded/committed/rejected`, `duplicate`, optional `commit_ref`, current revision/epoch, typed reason. `recorded` means a durable pending request, not approval |
| DeliveryReceipt | `message_id`, stable delivery key where relevant, `status: received/rejected`, `duplicate`, reason. `received` is only inbox receipt, not durable agent processing |

Gateway returns `recorded` or `committed` only after Core durably records the matching receipt
and pending work/state. Transient inability to record returns a retryable transport failure,
not false acceptance. For an out-of-scope route, `recorded` plus `authorization_required` is
appropriate; no route activates until a later committed approval. Rejected terminal receipt is
also recorded for idempotent retry. Exact duplicate message ID/body replays its original result;
same ID/different body is `idempotency_conflict`. A separately labeled current-state view can
accompany a duplicate result without rewriting what the original receipt meant.

Missions may ACK receipt before durable processing; Core's pending input remains until explicit
accepted processing/disposition. A crash after ACK cannot lose the input: recovery inspects
attempt state, then reoffers the same delivery key when safe. It never blindly replays an
uncertain external side effect. Controls likewise remain pending until control.result, not
merely DeliveryReceipt. Overlapping subscriptions use `(task_id, event_id, input_kind)` as the
input key; each send is bound to an owner epoch and attempt. Old-attempt ACK cannot clear
new-attempt work.

## 6. Errors, ordering and integration behavior

Structured reason codes: `invalid_message`, `unsupported_version`, `unknown_type`,
`idempotency_conflict`, `task_not_found`, `revision_conflict`, `stale_owner`, `stale_attempt`,
`scope_denied`, `authorization_required`, `clearance_denied`, `capability_unsupported`,
`reference_unavailable`, `dependency_pending`, `not_ready`, `execution_unknown` and
`temporarily_unavailable`. Include a safe human-readable explanation and retryability; never
return an empty success in place of unsupported injection/stop.

Retry a transport failure with the same ID and body. A revision conflict requires rereading the
snapshot and issuing a new ID for a revised proposal; never rewrite the body under the old ID.
Ordering follows committed task revisions for controls and ledger sequence for event inputs;
wall-clock timestamps do not resolve concurrency. Missing predecessors cause reconciliation,
not guessed state. Snapshot application cannot itself replay actions. Replayed controls compare
last applied control/attempt and persisted intent before starting or stopping anything again.

Decision request dependencies use actual Core-issued commit references and observation event
IDs. The caller cannot fabricate a dependency as satisfied. Core owns ingestion completion,
deduplicates already-ingested observations and permits wake only after all required facts are
available under the relevant revision. New permission decisions still come from Commander.

### Revocation across owner epochs (#1152)

For task-scoped `task.control/revoke`, the envelope's `owner_epoch` names the **fenced epoch**,
and the corresponding task-scoped `control.result` echoes that same epoch. The committed
TaskSnapshot's `owner_epoch` is the **current epoch** after revocation. For example, revoking
epoch 5 advances the authoritative snapshot to epoch 6 while the revoke message and result
both carry `owner_epoch: 5`. Neither may relabel the old attempt as an epoch-6 execution.

Core atomically withdraws the old authorization, advances the current epoch, retires its routes
and records the revoke control intent. That intent binds the control ID, task, fenced epoch,
original committed task revision, commit reference and target attempt records. Host verifies
this binding against committed state before forwarding the control to Missions; the presence
of a string called `commit_ref` alone is not authorization. The current snapshot must be at
least as new as the intent's revision and have an epoch strictly greater than the fenced epoch.
An unavailable/newer required revision is `not_ready`; a missing or invalid intent is rejected.

Revoke is the narrow exception to ordinary stale-epoch rejection. A verified pending revoke
remains actionable after later task revisions or owner changes, since it only withdraws the
fenced epoch's authorization and stops that epoch's attempts. Retries preserve the original ID,
revision, epoch and body. Ordinary start/resume/update/pause and live inputs still require
current authorization and the exact attempt binding. Receipt or a snapshot's last applied
control ID is not proof of termination and cannot skip stop reconciliation.

Every retained attempt reference preserves the epoch under which it started, separately from
the snapshot's current epoch. Recovery must provide the committed attempt references and their
original owner epochs to Missions. Missions selects only attempts belonging to the fenced epoch;
newer-epoch attempts are not stop targets. Missing target references or unverifiable termination
produce `unknown`, never a successful empty stop result. Unknown execution blocks a conflicting
replacement until the committed recovery/inspection path resolves it.

Core enforces the same line on the way back. A `control.result` is accepted only when its
envelope carries the fenced epoch, so a result stamped with the current epoch cannot confirm a
stop of the attempt the revoke replaced. Each disposition must also name an attempt of that same
epoch: a task-wide control names no attempt, so the envelope alone cannot say which execution a
disposition is confirming, and without the check a stale control could end the execution that
took over. A control resolves once: a later result for a control that already ended is
`invalid_message`, and the attempt it names is left alone, so a resolved control's state and
dispositions are never regressed by a claim arriving after the fact. The single exception is an
`unknown` left open for missing evidence, which a later result may still settle — but only by
*proving* the stop, with every target of the control answered `stopped`. The aggregate `result`
is the sender's word: a follow-up that names only some of the targets, or calls one of them
`unknown`, is `invalid_message` rather than a weaker record replacing a proven one.

`route.request` retirement is fenced the same way: the sender must hold the task's current owner
epoch, because withdrawing a subscription is only safe as the decision of the owner that relies
on it. The fence is the sender's epoch, not the route's own commit epoch, so an owner that
reattached under a newer epoch can still retire a route an older epoch installed. Retirement is
recorded once with the cause that ended it; a second retire is `invalid_message` and never
replaces `owner revoke` or a lifecycle cause with a later claim.

The internal `TaskSnapshot` projection carries up to 128 `retained_attempts`, each containing
`owner_epoch`, `dispatch_id` and `attempt_id`, in addition to its legacy current-attempt fields.
The Host adapter maps these references from committed recovery state; they are not a new wire
envelope. `paused` and `completed` account for their explicitly bound current attempt, but do not
prove that retained attempts from prior owners have stopped. A `failed` lifecycle is not stop
evidence even for its bound attempt; it still requires stop reconciliation. Snapshots at one
revision may add attempt references, but may not change other fields; an oversized merged reference
set is rejected without replacing cached state.

Core reconciles a revoke result against the original pending revoke intent and each attempt's
identity/epoch, rather than requiring its fenced epoch to equal the current snapshot epoch.
Thus an epoch-5 stop confirmation may be accepted while current epoch is 6. This only records
the old attempt's disposition; it cannot restore authorization or update an epoch-6 attempt.
Unsolicited or mismatched ACKs are rejected. Late ordinary epoch-5 status/effects remain evidence
for review and cannot mutate current execution state or revive authorization. A result reporting
`unsupported`, `failed` or `unknown` does not establish termination.

Offline acceptance covers advancement to epoch 6 before receipt of the epoch-5 revoke; a delayed
revoke after further revisions; coexisting attempt references from epochs 5 and 6; late ordinary
messages; correlated old-epoch stop confirmation; unsupported/unknown termination; and recovery
with missing attempt references. Missions tests cover local selection/fencing and result
correlation. Core/Host tests must additionally prove the atomic commit and durable intent/ACK
validation; Missions-only tests do not establish those properties.

## 7. Example: subscribe and pause

Core chooses the default `start_sequence` at the commit that authorizes and activates the route,
not when it first records a request awaiting Commander approval. For an in-scope route these
commits may be one transaction. For a deferred request, the approval commit's ledger sequence is
the boundary; events before approval are excluded unless explicit backfill is authorized. Host
never infers the boundary from wall-clock time. Older history requires `backfill_start_sequence`
and a bounded range covered by a grant that explicitly permits historical access. Core stores
the chosen sequence in the route record and includes it in the later `route.result` and
TaskSnapshot, not in the synchronous SubmitReceipt. No whole-history scan is implicit.

To avoid a gap while installing the route, Host establishes an atomic handoff from the committed
sequence to live delivery, or starts overlapping ledger-scan and live readers from that same
sequence. It deduplicates both streams by `(task_id, event_id, input_kind)` before accepting an
input. A scan-then-subscribe sequence without overlap or a durable buffer is invalid: an event
could arrive between the two and be lost. Recovery reconstructs both consumers and resumes from
the committed cursor.

Concurrency uses Core-owned canonical resource locks, not just task/work key string equality.
The app connector supplies stable resource identities and explicit aliases; identical app objects
must normalize to the same lock key. A task acquires all locks for resources it can affect. Tasks
with intersecting locks queue, even when their work keys differ or they claim disjoint effects.
Unknown/un-normalizable identities take a space-wide unknown-resource lock that conflicts with
every active task. Known disjoint lock sets may proceed independently. Missions cannot declare
their own lock sets disjoint.

Every execution-scoped control and message carries both execution IDs; task-scoped messages omit
both. `start` and `resume` name the new pair allocated by Core/Host before delivery. A pause or
execution-specific update names the pair it targets. `execution.status` always names its pair.
`input.progress` and `control.result` carry the pair when execution-scoped; queued-input progress
and a task-wide revoke result are task-scoped. A revoke result names the owner epoch it fences
and includes each attempt's disposition, so Core can reconcile termination without inventing a
single execution target. Live-targeted `event.input` names the pair; queued task-inbox input
remains task-scoped until a later authorized turn. Old controls and ACKs therefore cannot be
mistaken for work on a newer attempt.

The first version serializes all assignments sharing one exact `work_key`, even when their
proposed effect scopes appear disjoint. Such assignments queue. There is no trusted effect-scope
registry yet; different work keys may proceed independently when their app-reported resource
identities are distinct.

The following values are illustrative aliases; production IDs use the envelope's ULID rule.

1. Core has committed task T, revision 4, owner epoch 1 and scope G allowing repo A CI events.
   Missions submits route.request M1 for PR42. SubmitReceipt returns committed, commit C5 and
   task revision 5. A separate route.result later carries route R and `start_sequence: 80`.
2. Host later reports the committed route result with R and sequence 80. It uses an atomic handoff
   or overlapping readers from 80, deduplicates their inputs, and announces active only after
   installation/recovery reaches the live tail.
   CI event E arrives normally at Core and independently as event.input D to Missions.
3. Missions returns received for D. It later submits input.progress processing/processed with
   actual evidence. The receipt alone does not cause Commander to assume the CI was handled.
4. Core commits pausing at revision 6 and sends task.control P for current attempt A1. Missions
   receipts P and calls stop. The task is still pausing; incoming events stay pending in Core.
5. Missions submits control.result stopped for P/A1/epoch 1. Core validates confirmation and
   commits paused at revision 7. A late stopped result for a previous attempt cannot do this.

## 8. Required fake-peer contract cases

1. In-scope route commits without a model; out-of-scope request is recorded but never activated.
2. Exact retries return original receipts; changed-body retries and stale owner/control are rejected.
3. Crash after inbox receipt preserves pending work; stop receipt alone never marks paused.
4. Mixed new facts and decision request wait for ingestion commits; mechanical status stays model-free.
5. Unsupported inject queues for a later authorized turn; uncertain stop blocks a competing start.
6. A deferred route starts at its approval commit unless bounded historical access is granted.
7. Install-time events are not lost between scan and live delivery; overlap is deduplicated.
8. Duplicate URI aliases and unknown resource identities cannot create conflicting concurrent tasks.

Review this draft with both developers before freezing types. It does not claim executable
Pydantic schemas, fake peers, tests or production behavior have been implemented. The contract
implementation PR should add those types and meaningful offline conformance tests together.
