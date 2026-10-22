# Missions #1030: two-developer implementation plan

Status: Proposed; documentation only. Part of #1030 and #863. Follow-up to PR #1080.
Design baseline: [ADR-0044](../adr/0044-missions-scoped-routes-and-confirmed-lifecycle.md),
including its first implementation contract in section 6. Merging a Proposed ADR document
does not change its status to Accepted or establish implementation issue claims.

## Review and contract first

Review and accept the ADR, update the architecture diagram, and agree on boundary message
types before feature implementation, as requested in #1030. The diagram needs the Worker,
Core-committed route publication and distinct Host scheduling/Core facade/Missions proxy names.

Proposed ownership, subject to agreement: Evelynn-V owns Missions; the other contributor owns
Core/Host. Do not interpret this suggestion as assignment or a claim on either contributor's work.

The Core/Host developer authors the narrow common boundary contract; the Missions developer
reviews it and supplies fake peers/examples. Agree on task identity, revisions/epochs, delivery
and processing acknowledgements, control/result messages, capabilities and errors. Reuse existing
types at the HyperAgent edge. Both implementations use the same contract baseline; neither waits
for the other's working implementation. Functional implementation starts after ADR acceptance.

## Five implementation modules

Each row is a proposed implementation issue under #863, linked to #1030. First post the agreed
ownership/module summary on #1030 as its author requests; then create or link individual
implementation issues under #863. Actual issue numbers, claims and developer assignments must
be agreed before implementation.

| Module | Owner | Files/responsibility | Independent offline acceptance |
|---|---|---|---|
| Route records, scope checks and Core lifecycle transactions | Core/Host | Core-owned task/route/resource locks, commit and Worker integration; storage-port changes if needed | Fake requests cover allowed/denied scopes, intersecting/unknown resource locks, revisions, epochs, atomic pause/revoke and restart state |
| Typed Core message routing | Core/Host | Core facade routing and decision dependencies | Fake reports/controls show mechanical updates need no model; new facts still reach ingestion |
| Missions proxy and task_manager | Missions | New modules under missions/ and tests/missions/; cache and delegation logic | Fake Core and execution peers cover subscriptions, cache reconciliation, duplicate input and reporting |
| Ingress fan-out and reliable mailbox transport | Core/Host | runtime/ingress/, Host delivery/recovery and guardrails; final bootstrap wiring | Fake inbox covers normal-Core copy, install gap, retry/dedup, revoked clearance and crash replay |
| Delegated execution and lifecycle | Missions | Missions worker/execution/lifecycle modules; minimal HyperAgent capability changes where necessary | Fake agents cover stop confirmation, unsupported inject/stop, queued inputs, resume and stale ACKs |

Guardrails are included in the relevant module, not deferred to a final separate task. Keep PRs
focused; a module may require several small PRs. Reuse or narrow existing #170/#279/#171 work
rather than filing duplicate feature issues.

## File ownership and integration

Core/Host alone edits Core, Storage changes needed by Core, runtime/service.py,
runtime/dispatches.py, runtime/ingress/, bootstrap/wiring.py and the shared protocol file.
Missions owns Missions internals and related HyperAgent execution capability work, supplying
stable constructors and injectable ports for Host integration. Neither side imports the sibling
component into Missions or writes authoritative state outside Core commit. If a new requirement
crosses these boundaries, request a change from the file owner rather than both editing it.

The shared protocol file is proposed at common/mission_protocol.py; it is not yet implemented.
The initial reviewable field and receipt contract is in
[Missions message protocol v0](../specs/missions-message-protocol-v0.md).
Core/Host owns tests under Core/Runtime and end-to-end wiring; Missions owns tests/missions/ and
execution capability tests. Architecture/contract changes have one author and the other reviews.

## Parallel order

1. Joint review: ADR acceptance, diagram and common protocol/examples. Publish module ownership.
2. In parallel: Core/Host builds route commits and typed routing; Missions builds proxy/manager.
3. In parallel: Core/Host builds reliable transport; Missions builds execution/lifecycle behavior.
4. Core/Host wires real peers while Missions runs execution fault cases; both verify end-to-end.
5. Each implementation PR follows assignment/claim and make check requirements; model calls stay
   out of offline tests. Live issue-to-PR acceptance requires separate environment/tool readiness.

The shared protocol is a short explicit prerequisite. Parallel development avoids waiting for
the other implementation, not all dependencies or the final joint integration step.

## Suggested coordination message

I opened a follow-up PR to fill in the five implementation groups left open in ADR-0044.
The ADR is still Proposed, so I would like us to review it before starting implementation.

I suggest that I take the Missions side: proxy, task_manager, delegated execution and lifecycle.
Would you take the Core/Host side: scoped route commits, typed routing, reliable event fan-out
and integration wiring?

First, we can agree on the shared message contract and examples. Then each of us can develop
against fake peers independently. You would own the shared protocol and Core/Host wiring;
I would own Missions internals, so we avoid editing the same files. Once we agree, we can post
the ownership/module summary on #1030, then create or link the implementation issues under #863
before claiming them. Please review the task/Worker identity, resume semantics and configurable
defaults first.
