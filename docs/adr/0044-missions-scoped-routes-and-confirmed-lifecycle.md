# ADR-0044: Missions scoped routes, state ownership and confirmed lifecycle

- Status: Accepted (owner, 2026-10-26; rollout and implementation gaps below)
- Date: 2026-10-22
- Issues: #1030 (design review), #863 (Missions tracker), #170 (long-lived work),
  #279 (running inputs), #171 (restart)
- Related: ADR-0029 (Missions), ADR-0041 (Worker checkpoints), ADR-0042 (intake filters),
  ADR-0028 (HyperAgent), ADR-0033 (flow policy)

## Context

A running mission needs timely inputs without waiting for full semantic ingestion. The ingress
cannot read surfaces or judge relevance. Missions may discover which events it needs while
working, but cannot grant itself access or maintain a second authoritative task state.

#1030 proposes Commander-granted subscription scope, deterministic Core approval, event fan-out
and typed routing. This record adopts the five behavioral rules and component boundaries below.
The owner accepted it on 2026-10-26 while reviewing PR #1477, with the rollout limits and explicit
implementation gaps recorded below. Acceptance is a design decision, not a claim that every
requirement is implemented. It extends ADR-0029's input/lifecycle rules and refines their
relationship to ADR-0041/0042; it does not replace those ADRs as a whole.

Alternatives considered: mission-installed routes without Core approval (rejected: authority and
state can diverge); full model ingestion for every subscription or heartbeat (rejected: latency
and token cost); diverting subscribed events away from Core (rejected: loss of world-state
updates); blanket exclusion of self-caused events (rejected: it also excludes needed CI results).

## Decision

The following rules are accepted design requirements, with implementation gaps recorded below.

### 1. Commander grants scope; Missions requests specific routes

Commander grants the permitted data objects, event types and validity period. Missions requests
specific subscriptions through its proxy. Core validates the request against the committed grant
and commits an allowed route without a model decision. Requests outside that scope require
renewed authorization through Commander. Subscription permission does not grant tool/effect
permission or waive sensitivity and engine-clearance checks.

Ingress matches committed rules; it does not read surfaces or infer semantic relevance. A route
cannot operate before Core commits it. Host installation acknowledgement and recovery/backfill
follow section 6 below, so registration does not silently lose inputs.

### 2. Core owns state; Missions owns execution

Core is the only authority for committed task state, grants, routes and delivery progress.
task_manager holds committed-state caches and run-local progress, and proposes updates through
the Host/Core boundary. Missions imports neither Core nor Storage and never writes authoritative
state directly. Mechanical status updates still go through Core validation and commit.

The four Missions roles are:

| Role | Responsibility |
|---|---|
| proxy | Exchange subscription requests, observations, reports and committed controls |
| task_manager | Track cached task specifications, revisions, ownership and local progress; drive execution |
| task_executer | Delegate through existing HyperAgent capabilities and return handles, observations and results |
| lifecycle runtime role | Advance waits, deadlines and lifecycle transitions using Host scheduling |

These are modular roles, not four required processes or a second top-level Runtime. The Core
boundary remains its facade. Vendor integration remains in HyperAgent; Missions does not add a
parallel vendor-adapter layer. Within Missions, task_executer exchanges task business messages
with task_manager; injected execution/environment ports remain implementation dependencies.

Worker remains a Core-owned data checkpoint, not a live session (ADR-0041). Its pending list is
not itself an implemented live-injection channel. The mapping between work, task, Worker and
individual execution attempts follows section 6 below. A multi-cycle task must
not silently turn a Worker into a persistent vendor session.

### 3. Pause completes only after execution has stopped

The externally meaningful progression is `running -> pausing -> paused`. Sending a pause request
does not establish that execution stopped. Only confirmation that the delegated agent has stopped
executing permits `paused`. A failure, timeout or unsupported stop operation is recorded
explicitly and must not be presented as a successful pause.

Confirmation must correspond to the current execution/control request; a stale acknowledgement
cannot pause a newer attempt. Pending-input retention, resume behavior, and checkpoint/reattachment
follow section 6 below. Stopping an execution does not imply that all external
effects it already initiated were cancelled. Revocation withdraws future authorization, but must
not falsely assert that an unconfirmed remote execution has stopped.

### 4. Copy events; distinguish delivery from processing

After ingress authentication and recording, a subscribed event is copied to the authorized
Missions path and continues through the normal IntakeFilter/Core path. Subscription is not a
reason to skip ingestion. Existing filters may still hold/probe events according to ADR-0042;
fan-out does not require every event to incur a model call. Subscription routes and noise filters
remain distinct policies even if they share matching or publication machinery.

A receipt records delivery, not agent processing or external success. Commander must not suppress
intervention solely because an event was delivered. It checks who owns the work, whether the
execution handles the same resource version, its processing status and whether it has timed out.
A timeout initiates status reconciliation before a takeover decision, not immediate duplicate
execution. Missing information must not be guessed into a completed or stopped state.

Preserve CI and success/failure outcomes caused by the mission's own actions. Filter only
identified duplicates and echoes; causal origin alone is not a discard rule. In particular, the
mission's own push may produce the CI event needed to verify its work. Third-party auto-fix can
remain delegated; PPMA does not start a competing repair loop merely on an old CI event.

Reliable delivery follows ADR-0029's at-least-once and event-ID deduplication direction. Core
commits durable pending intent before delivery; acknowledgements and replay must distinguish
receipt from processing. Each actual delivery to an engine rechecks flow clearance. Route
limits/debounce must not silently lose necessary outcomes, and are distinct from engine-call
rate limits. Unstructured semantic conditions use the normal Core reasoning path.

### 5. Separate status, new facts and decision requests

| Content | Handling |
|---|---|
| Operational status and control acknowledgements | Typed validation and deterministic Core commit, without model calls |
| New facts and evidence-bearing observations | Ingestor reconciliation; mission deliverables remain proposals subject to Core review |
| Requests requiring a decision | Commander, after any new facts in the request have been ingested and required commits are visible |
| Ordinary execution logs | Bounded diagnostics, not line-by-line Core submissions or Worker transcript replay |

Message types are not an authority bypass: a mission cannot label a new belief, permission
change or deliverable as mechanical status to make it authoritative. Operational updates need
identity, provenance, allowed-transition and revision checks. Diagnostic storage retains applicable
labels and access controls. Important new observations must not be buried only in logs.

### 6. First implementation contract

The following choices close the five implementation groups raised in the first draft. They are
accepted design decisions, not a claim of complete existing APIs. Numeric defaults are engineering
starting points, not measured performance guarantees or authority for a mission to expand a grant.

#### 6.1 Identity, revision and protocol ownership

Use the app-reported exact work URI (or the existing entry fallback) as `work_key`, following
ADR-0041. A Core-created `task_id` identifies a continuing assignment; it survives pause/resume
and several bounded dispatches. It references the existing Worker by its key and partition; do
not create another transcript/checkpoint store. Core serializes tasks by canonical resource lock,
not only by work_key. The connector supplies stable resource identities and explicit aliases;
aliases that identify the same app object map to the same lock key. A task obtains every lock for
resources it may affect. A second task queues if its lock set intersects an active task's locks,
even if it has a different work_key or claims a disjoint effect scope. If resource identity is
unknown or cannot be canonicalized, the task takes a space-wide unknown-resource lock, which
conflicts with every active task. This deliberately conservative first version avoids racing on
one PR reported under two URI forms. Disjoint known resource lock sets can run independently;
only Core grants/releases locks as task ownership changes.

Retain `dispatch_id` for each bounded delegation. Add `attempt_id` for an actual start/reattachment
record, not a replacement wire term called job. Resume normally uses a new dispatch and attempt
after Core authorizes it; recovery first inspects a previously recorded attempt. Only confirmed
absence permits a replacement. This does not add an automatic mission retry loop.

Each control/request carries `message_id`, `task_id`, `expected_task_revision`, `owner_epoch`,
UTC time and provenance. Execution-specific messages also carry dispatch/attempt IDs. Core checks
the expected revision on a mutation; a conflict returns the current revision for reconciliation.
It deduplicates message IDs before applying changes. `task_revision` changes on specification,
authorization and lifecycle changes, not on every heartbeat. `owner_epoch` increases when Core
replaces an owner or revokes its authorization; stale epochs cannot authorize new actions.
Late evidence remains available to Core review but cannot mutate the current execution state.

Revocation uses two distinct epochs (#1152): the revoke request/result's `owner_epoch` is the
old epoch being fenced; the committed snapshot carries the new current epoch. Core atomically
advances the current epoch and records the revoke intent and its target attempt references.
Host validates that committed intent before delivery. Missions accepts this verified stop-only
control for an older epoch even after later revisions, without authorizing new work under it.
Each attempt retains its original epoch across revocation and recovery. Core accepts a correlated
old-epoch revocation acknowledgement only against that pending intent and attempt; ordinary
stale-epoch messages cannot mutate current execution state. Missing references or uncertain
termination stay unknown and block conflicting replacement. Detailed validation and ACK rules
are in the [message protocol's revocation section](../specs/missions-message-protocol-v0.md#revocation-across-owner-epochs-1152).

Use frozen Pydantic boundary messages and Protocols in the proposed
`common/mission_protocol.py`, wired by bootstrap. That file contains data/contracts only and
imports no component. This is a narrow addition, not the full #152 migration. Reuse
DispatchEnvelope/DispatchResult at the HyperAgent edge; do not duplicate them in common. The
Core/Host developer owns the shared file; the Missions developer reviews it. Internal types
remain internal; no new public HTTP API or vendor SDK is introduced by this choice.

#### 6.2 Pause, buffering, resume and live input

Core commits `pausing` and a control request together. From that commit, no new dispatch or
live input is sent for the task; matching events continue to be recorded as durable pending
input. An in-flight operation may already have left PPMA, so pause remains unconfirmed until
the matching attempt is known stopped. Successful confirmation commits `paused`; deadline or
unsupported stop leaves the task `pausing` with an explicit blocked/unknown execution condition.

Pending input is Core-owned and ordered by ledger sequence. Reuse the Worker's event references
for next-turn input, with a separate typed delivery record for transport state; do not treat the
current `PendingInput.request` shape as already accepting arbitrary live events. Materialize at
most 1,000 pending event references per task. Beyond that, retain a durable scan position and
backlog indicator and stop advancing the scan cursor past unregistered matches. Replay from the
ledger in bounded pages; never silently drop events to satisfy the materialization limit. Events
needed for replay must remain retained until consumed or explicitly disposed of by Core.

An explicit committed resume authorizes a new bounded dispatch from the last Core-accepted
checkpoint and workspace reference, after old execution termination is confirmed. Revalidate
grant expiry, clearance and partition first. Do not assume vendor session or process-memory
restoration. Consume pending inputs in ledger order with bounded batches; only documented
superseding resource versions may coalesce. Review a stopped attempt's partial result before
using it as an accepted checkpoint. Execution ending does not itself complete the task.

Execution capability metadata declares `inspect`, `stop` and `inject` support independently.
While running, supported injection uses the reliable delivery protocol; otherwise queue the
event for the next Core-authorized turn. Receipt alone is not evidence that an injected message
was processed. Revoke atomically retires routes and fences new sends; unconsumed references
return to normal Core consideration as a bounded wake referencing the backlog, without
re-ingesting or re-executing already processed events.

#### 6.3 Registration, acknowledgements and recovery

Use route states `committed -> installed -> active`; pending input has separate durable
`pending -> delivered -> processed` progress, plus explicit blocked/rejected disposition.
Core commits route revision and `start_sequence` with its publication intent. For a route
approved in the request's own commit, the default start boundary is that commit's ledger
sequence. If Commander approval is deferred, the boundary is the later approval/activation
commit's sequence; the original request-recording sequence never authorizes historical delivery.
Older backfill is an explicit scope-bounded request with an explicit historical-access grant,
not an implicit whole-history scan. Host installs the committed
revision, records acknowledgement through Core, and scans from the boundary before joining
live delivery. Use the same deduplication for backfill and live events. One atomic Host handoff
or overlapping scan/live readers prevents a registration gap; merely catching up once is not
sufficient. Recovery reconstructs unfinished installation and delivery from committed records.

Use a stable delivery key `(task_id, event_id, input_kind)`; overlapping routes do not inject the
same input twice. Route matches are retained as provenance; owner epoch and attempt are recorded
on each send and acknowledgement. ACK of an old owner cannot clear new-owner work. An ACK
means inbox receipt, not model consumption or external success. `processed` requires an explicit
execution report correlated to input IDs and accepted by Core; a run ending without that
evidence does not mark all its inputs processed. Delivery retries reuse the same ID, with
1/2/4/8/16/30-second delays, then 30 seconds, while authorized; blocked permissions or terminal
tasks stop sending and retain an explicit disposition. These are transport retries, not agent
execution retries. Unknown processing of an external effect requires reconciliation before
replay; at-least-once delivery cannot guarantee exactly-once external effects.

Core persists state changes and pending publication/delivery intent in the same commit boundary.
Host sends only committed intent, rechecks lifecycle/epoch/clearance immediately before egress,
and submits progress through Core. Neither Missions nor Host writes authoritative records through
a new storage side channel. An event's normal Core path and each task's delivery have separate
progress, so failure of one consumer does not falsely complete the other.

#### 6.4 Ownership, versions, timeouts and takeover

Track the work URI, effect scope (for example PR42 code repair), dispatch/attempt, owner epoch,
expected resource version and input processing state. CI uses the reported commit SHA and check
run identity, not arrival time. Old-SHA outcomes remain evidence but do not start a repair of the
current head. Compare versions through the connector's exact identifiers/order; opaque SHAs
are not sortable. If the current version or owner is unknown, inspect or ask for a new observation
instead of guessing. Concurrency follows canonical resource locks from §6.1, not string equality
of work_key or a mission-declared effect scope.

For inspectable execution, the local supervisor emits a 30-second liveness heartbeat without
model calls. After 90 seconds without evidence of liveness, mark the execution suspect and
inspect it. A live but unproductive process is not failed just because no semantic progress
occurred; use the committed deadline/budget and explicit waiting condition. Stop confirmation
has a 30-second initial timeout. On timeout, inspect at most three times, 10 seconds apart;
if termination remains unknown, retain `execution_unknown` and block conflicting replacement.
After a PPMA restart, inspect immediately rather than waiting 90 seconds. A backend without
inspection reports unknown; it does not fabricate a heartbeat or successful stop.

Commander may take over only after reconciliation, a new committed owner epoch and scope, and
confirmation that the previous conflicting execution cannot continue. With unmanaged remote
credentials, epoch checks fence PPMA sends but cannot stop an already independent agent. Do not
automatically launch a conflicting replacement in that case; escalate the blocked decision to
the user. Lease/heartbeat expiry alone is never proof of termination. Core handles these checks
deterministically where possible; model reasoning is used only for the actual decision.

#### 6.5 Matching, limits, diagnostics and reporting

First-version fast routes use exact app/type and existing deterministic `patterns_of` grouping
fields, plus app-reported work URI, PR/issue ID and resource version when declared by the event
schema. Match is conjunction within a clause, disjunction across clauses; exceptions remove
matches. No free-text semantic match or arbitrary model-generated code. Extra fields require
a defined schema; missing identity does not trigger a heuristic cross-work match. Core checks
subset authorization including exceptions; supported route expressions must permit a sound
deterministic scope check. Reject expressions the checker cannot prove in scope.

The default maximum data delivery rate is 120 per task per hour, burst 10, with a lower explicit
grant taking precedence. Task-wide accounting prevents adding routes to multiply the quota.
Controls, revocation and operational ACKs do not wait behind data quota. Excess data remains
pending; a deterministic 5-second window can combine repeated observations of the same exact
resource/version. Preserve original event IDs and distinct terminal outcomes; do not substitute
debouncing for dropping a CI result. Fair bounded replay prevents one noisy task monopolizing
delivery. These caps do not impose a new HyperAgent model-call rate limit.

Report state transitions, accepted input-processing claims, permission/deadline blocks and
deliverable evidence promptly. Periodic liveness is a compact update at most once per 30 seconds;
coalesce identical updates and keep only current liveness fields, not an unbounded heartbeat
history. All authoritative updates still pass through Core commit. Use existing approximately
200-word Worker report framing; evidence is referenced rather than truncated away. A mixed
decision request carries evidence IDs and required commit revisions: Core ingests the new facts
first, then wakes Commander after they commit, and does not reinterpret its own action as a new
fact. Noncritical progress can be coalesced for 30 seconds without delaying new critical facts.

Keep the existing bounded stdout/stderr capture (64 KiB per stream); do not introduce full raw
tool-output replay. First-version diagnostic retention defaults to seven days, at most 10 MiB
per task and 100 MiB total, oldest diagnostics first, configurable by the owner. Retention never
deletes authoritative provenance, pending input, accepted checkpoints, deliverables or referenced
review evidence; preserve needed evidence separately under the existing labeled artifact policy.
No unbounded raw logging is required. Paused/live workspaces are retained under task lifetime,
not deleted just because an individual dispatch stopped; cleanup requires terminal task state
and committed artifact/checkpoint references. Credentials and permissions are revalidated on reuse.

## Consequences

Implementation follows #1030 and the accepted boundaries above. The diagram, ownership summary
and remaining implementation issues under #863 still need the closure tracked in #1492. Claim
the individual follow-up issues before starting. The acceptance and rollout limits below govern
the minimal implementation in PR #1477.

Developer A is proposed to own Core/Host: scope/route commits, typed routing, durable fan-out and
integration wiring. Developer B is proposed to own Missions: proxy/task_manager and execution/
lifecycle handling. Names and claims are not assigned by this document. Agree on boundary message
types and acknowledgement semantics first; both developers can then use fake peers independently.
Keep shared integration files under one owner. Guardrails belong in the relevant modules.
The proposed module and file ownership is recorded in the
[two-developer plan](../plans/missions-1030-parallel-development.md).

Offline acceptance must exercise duplicate/stale events, continued normal-Core routing, clearance
changes, delayed stop acknowledgements, unsupported injection/stop, durable pending inputs and
restart recovery. An actual issue-to-PR live acceptance requires the separate environment/tool
capabilities; this routing ADR alone does not provide them.

### Review before interface freeze

The proposed message fields, ports and receipt semantics are specified in the
[Missions message protocol v0 draft](../specs/missions-message-protocol-v0.md).

The five groups above are the accepted design baseline. Function/class names and concrete schema
definitions must preserve these semantics. The internal message protocol remains distinct from
the public north contract; accepting this ADR does not itself publish a new public API. Performance experiments may tune the
configurable numeric defaults without weakening authorization, retention or takeover guarantees.


### Acceptance and staged rollout (2026-10-26, PR #1477 B7/B8)

The owner explicitly accepted ADR-0044 during the PR repair, with these implementation gaps
recorded rather than treated as completed requirements. The minimal offline loop may be merged
once its blocking correctness findings are fixed; acceptance does not waive those findings.

- `PPMA_MISSIONS=on|off` controls the managed execution stack. The product default is **off**:
  ordinary dispatches keep the existing `DispatchRunner` path. Explicit in-process peer injection
  opts in for integration/testing unless the owner explicitly sets `off`.
- Disabling Missions preserves existing managed task, attempt, lock and workspace records. It
  neither reconciles an unknown process as stopped nor replays it through the legacy runner.
  Managed recovery and owner controls require Missions to be enabled again.
- Default-on remains a separate owner decision. The measurable graduation and dated legacy
  sunset plan below replaces the earlier one-night minimum; no flag flip is made by this PR.
- Canonical resource locking is not complete: the current implementation uses the conservative
  space-wide `unknown-resource` lock, so tasks may serialize. Per-resource identities and aliases
  remain work in #1492, not a relaxation permitting conflicting execution.
- Egress does not yet implement the full rule-13 clearance recheck immediately before every
  send. Existing claim-time and engine-selection checks remain; the missing recheck is tracked
  in #1492 and must be completed before claiming full §6.3 compliance.
- Commander pause/resume/revoke and a labelled task view are implemented in #1560. Scope-grant
  tools, out-of-scope escalation and the complete decision-response channel
  remain incomplete (§1/§5, #1492). Owner-only controls do not fulfill those requirements.
- The observer export and real-engine north-star acceptance remain outstanding (#1492). No
  fake-model integration test, accepted ADR or successful static gate proves live completion.

These are explicit implementation gaps against the accepted design, not silent changes to its
security, provenance, confirmed-stop or Core-only commit requirements. The remaining protocol,
routing, supervision, UX and code-health gaps are itemized in #1492.

### Graduation and legacy sunset plan (A1, 2026-10-26)

Delivery owner: Evelynn-V; rollout approval remains with the owner. The first target default-on
review is **2026-11-17**. These are scheduled review/removal targets, not a claim of live proof.

1. **Every nightly**, `nightly.yml` runs its `missions-fake` job with `backend=fake`,
   `tier=nightly`, and `PPMA_MISSIONS=on`. Eight in-suite reservoir cases cover pause/resume,
   revoke, killed-process SQLite recovery, route copy, uncleared-event capacity, forged App
   controls, durable artifacts and coalesced decision races. Their failure fails the nightly
   report and prevents its tag. The runner exports committed-state observations and evaluates
   the YAML `missions` predicates; a skipped test or absent observation fails closed.
2. **Every Tuesday at 15:00 UTC**, `cadence-evidence.yml` runs its independent `missions-weekly` job on the authenticated
   green Nightly SHA for the weekly
   `missions-dispatch-kinds/dispatch-with-review` case with the real OpenAI-compatible engine
   and `PPMA_MISSIONS=on`. Its single real `mission.run` proposal traverses the managed peer and
   deterministic Core review. A manual `claude-code` weekly row exercises the same entrypoint.
   This bounded smoke does not claim Commander tooling, sandbox/workspace acceptance or the
   complete issue-to-PR story. The broader generic cadence runner/evidence gates remain separate.
3. **Default-on exit criteria:** at least 14 consecutive green fake nightlies and **three
   consecutive green real-engine weeklies on the same case hash**, a green current nightly
   including `make live`, real north-star acceptance evidence (#1492 I), and closed default-on
   safety gaps: egress clearance, authorized Commander controls plus a live routed use case,
   and supported owner reconciliation/status for UNKNOWN attempts. A3/A4 must have delivered
   their invariant/state-machine checks (#1518, #1519). The owner reviews the evidence and
   enables the new default in a separate PR. Missing evidence leaves the product default off.
4. **Legacy retirement target: 2026-12-01**, after at least 14 green default-on days. Remove the
   legacy DispatchRunner execution route and dual routing tests in a dedicated PR; retain only
   reusable lower-level execution code still needed by Missions. Delivery owner: Evelynn-V.
   If graduation is not achieved by the target, open a dated ADR rollout amendment before
   **2026-11-30**, naming the blocking issues and a replacement removal date. Do not silently
   extend the duplicate paths or remove the fallback before supported migration/reconciliation.

Until one real routed user capability lands, freeze expansion of the current 13 record types.
The next capability increment is Commander Mission tools plus “watch CI on my PR” end to end,
not another protocol layer (#1492 L/A2). The ownership and single-state-machine follow-ups are
filed and assigned to Evelynn-V in #1518 and #1519. No new public API is authorized here.

## Implementation refinement: continuing watches (#170, 2026-10-27)

A Commander that already knows an exact subscription may include it with the initial dispatch,
alongside the grant, instead of requiring a redundant mission round trip for the identical
matcher. Core validates exact app/event pairs against linked manifests, stamps their sensitivity,
and commits the task, grant, installed route and outbox at the same ledger boundary. This uses
the existing route-result and Host installation acknowledgement; no new protocol type is added.
Missions may still request narrower routes through the existing deterministic scope check.

The current surface entry is the owner of a watch (ADR-0025 superseded the older hub shape).
`watch.until` bounds authorization; `watch.review_at` requests a Core decision. A bounded
execution's deadline remains separate. Core's accepted result review confirms the attempt stopped
and leaves the task `waiting/stopped`, keeping its routes and workspace. Extend alters only
expiry/review dates with a recorded reason; continue runs a newly bound attempt after reviewed
stop evidence; finish uses revoke and does not assert successful fulfillment. A new attempt's
snapshot includes the previous reviewed checkpoint's stop evidence, so the Missions cache can
retire the old execution fence without guessing. Unknown executions still block a second start.

The existing Host drain checks committed watch times and ingested input sequences. A due review
or new ingested subscribed input commits a durable, deduplicated Commander wake. This is neither
a parallel reasoning path nor a new scheduler. Expiry or owner retirement revokes authorization;
no domain duration, silence-to-success rule or automatic model-owned extension exists. Legacy
one-shot requests remain unchanged and Missions stays opt-in. Monetary/token capped envelopes
still cannot resume with unknown aggregate spend; #171 remains responsible for that recovery.

Watch owner validity is rechecked under the authorizing Core CAS and again at the execution
launch claim. A missing, retired or unplaced owning entry refuses extension and a new attempt
even before the periodic revocation drain runs. No lifecycle receipt substitutes for this check.
