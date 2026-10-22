# ADR-0044: Missions scoped routes, state ownership and confirmed lifecycle

- Status: Proposed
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
and typed routing. This draft records five behavioral rules confirmed in the design discussion
and proposes their component boundaries. It is not project-level acceptance or an implementation
claim. Accepted ADRs remain in force until this proposal is accepted. If accepted, this record
extends ADR-0029's input/lifecycle rules and refines their relationship to ADR-0041/0042; it does
not replace those ADRs as a whole.

Alternatives considered: mission-installed routes without Core approval (rejected: authority and
state can diverge); full model ingestion for every subscription or heartbeat (rejected: latency
and token cost); diverting subscribed events away from Core (rejected: loss of world-state
updates); blanket exclusion of self-caused events (rejected: it also excludes needed CI results).

## Decision

The following rules are proposed for repository acceptance.

### 1. Commander grants scope; Missions requests specific routes

Commander grants the permitted data objects, event types and validity period. Missions requests
specific subscriptions through its proxy. Core validates the request against the committed grant
and commits an allowed route without a model decision. Requests outside that scope require
renewed authorization through Commander. Subscription permission does not grant tool/effect
permission or waive sensitivity and engine-clearance checks.

Ingress matches committed rules; it does not read surfaces or infer semantic relevance. A route
cannot operate before Core commits it. Host installation acknowledgement and recovery/backfill
must be specified in the boundary contract before implementation, so registration does not
silently lose inputs.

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
individual execution attempts must be specified before implementation. A multi-cycle task must
not silently turn a Worker into a persistent vendor session.

### 3. Pause completes only after execution has stopped

The externally meaningful progression is `running -> pausing -> paused`. Sending a pause request
does not establish that execution stopped. Only confirmation that the delegated agent has stopped
executing permits `paused`. A failure, timeout or unsupported stop operation is recorded
explicitly and must not be presented as a successful pause.

Confirmation must correspond to the current execution/control request; a stale acknowledgement
cannot pause a newer attempt. Pending-input retention, resume behavior, and checkpoint/reattachment
guarantees remain contract decisions. Stopping an execution does not imply that all external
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

## Consequences

Implementation follows #1030: review this proposal, accept an ADR and update the diagram, then
publish the module split under #863 before claiming implementation issues. This draft does not
authorize changes to existing accepted behavior before acceptance.

Developer A is proposed to own Core/Host: scope/route commits, typed routing, durable fan-out and
integration wiring. Developer B is proposed to own Missions: proxy/task_manager and execution/
lifecycle handling. Names and claims are not assigned by this document. Agree on boundary message
types and acknowledgement semantics first; both developers can then use fake peers independently.
Keep shared integration files under one owner. Guardrails belong in the relevant modules.

Offline acceptance must exercise duplicate/stale events, continued normal-Core routing, clearance
changes, delayed stop acknowledgements, unsupported injection/stop, durable pending inputs and
restart recovery. An actual issue-to-PR live acceptance requires the separate environment/tool
capabilities; this routing ADR alone does not provide them.

### Open implementation decisions

1. Exact task/Worker/execution identity, revision and ownership fields, and message type location.
2. Pause buffering, resume/new-attempt semantics and the permitted live-injection capability.
3. Installation/receipt/processing acknowledgements, durable cursors, recovery and deduplication.
4. Resource-version matching, timeout thresholds, ownership expiry and takeover reconciliation.
5. Exact matching vocabulary, route limits/overflow, diagnostic retention and report aggregation.

These details require review before interface freeze. No particular protocol class, schema,
timeout value or new public API is established by this draft.
