# Missions protocol adapter and remaining Host integration

Part of #1030 and #1152. Prerequisite: PR #1290's shared protocol v0.1, inspected at
`88b5c61ff59203eeca1515d946616e4c554a88ff`. This follow-up targets `integration/missions`.
It is a draft until its prerequisite is merged and the Host integration below is supplied.
It does not claim production wiring or end-to-end acceptance.

## Review coverage

The OpenCode review of #1290 at that head has five findings: scope-proof allocation (F1),
grant/route expiry (F2), retry backoff (F3), newly created spaces (F4), and logical-input evidence
serialization (F5). None covers the missing protocol-to-Missions adapter, historical-attempt
snapshot projection, authorized DispatchEnvelope resolution, or final composition-root wiring.
The earlier F13-F18 replies address lifecycle/transport defects, not these missing pieces.

## Implemented in the Missions follow-up

`ppma.missions.inbox.MissionProtocolInbox` implements the shared `MissionInbox` port over
`MissionProxy`. Its constructor takes Host-provided snapshot, envelope and content resolvers;
it never reads Core/storage. Snapshots refresh the manager without executing. Controls are
accepted asynchronously; TaskManager's report callback remains a separate obligation. Inputs
preserve Host's delivery key in the transport receipt and use the logical event key internally.
An inbox receipt does not report processing. Unconfigured route handling and unsupported `update`
return structured refusals. Same transport ID with different content is rejected within the
bounded receipt cache; duplicate controls reach the manager again so failed result submissions
can be retried without starting the attempt again.

`ppma.missions.protocol` supplies explicit snapshot, control, input and control-result mappings.
It requires the original binding epoch and retained attempt references from Host. It does not
infer that an old attempt belongs to the task's newly incremented epoch. It does not interpret
Core's `last_control_id` (committed intent) as Missions' `last_applied_control_id` (execution).

Core commits `running/starting` and a new binding before delivering start/resume. To handle that
view, Host can supply `pending_start_control_id` to the projection only after verifying that the
matching intent may still be launched and startup reconciliation has ruled out an orphaned live
execution. The projection checks that both execution/binding are `starting` and the ID matches
the committed last control. The manager permits that exact intent/pair and still blocks other
unreconciled attempts, unresolved revocations, known stopped pairs and repeated local launches.
Neither reading a snapshot nor merely seeing `last_control_id` grants launch authority.

The control-result encoder correlates to the original **message_id**, not the business control
ID. It preserves the fenced epoch on revoke results and requires matching stop confirmation
before encoding `stopped`. Host must persist the encoded message and retry its same ID/body;
the helper does not own durable transport. A `stale` local result maps to wire `unknown`, so it
cannot become a successful control or a fabricated stop.

## Required from the Core/Host owner

1. **Complete snapshot projection.** The shared `TaskSnapshot` and `ExecutionBinding` currently
   expose no original binding epoch or retained-attempt list. `MissionMessages._snapshot()` ignores
   historical `MissionAttempt` records. Supply the committed original epoch and up to 128 retained
   `(owner_epoch, dispatch_id, attempt_id)` references, including old epochs; overflow/missing
   records must hold execution rather than truncate evidence. These are the explicit arguments
   to `project_snapshot`, not values Missions can query directly.
2. **Authorized envelope/content resolution.** A control's pair does not contain the goal,
   workspace, budget, clearance or checkpoint needed by `DispatchEnvelope`. Resolve the actual
   committed envelope and preserve labeled event content in a stable reference. Do not fabricate
   either object from opaque IDs. Verify commit_ref and task/epoch/pair before invoking the inbox.
3. **Composition root and reporting.** Construct executor, manager, proxy and protocol inbox;
   inject the Host resolvers and gateway-backed report callback. Supply the inbox to
   `bootstrap.build_app(missions_inbox=...)`, which otherwise leaves the durable outbox unsent.
   Correlate each result with its original control envelope, persist/retry the encoded report,
   and wire terminal DispatchResult staging to the existing Core review path. The v0.1
   `mission.report` handler currently does not consume `dispatch_result_ref` or send report
   contents through ingestion; adding a schema field alone does not complete terminal review.
4. **Empty revoke results.** v0.1 requires a pair when `ControlResultPayload.attempts` is empty,
   while revoke is task-scoped. Missions intentionally returns `unknown` when no fenced attempt
   evidence is available. Extend the shared validation/Core reconciliation to represent that
   case without a fabricated pair. The current encoder raises `execution_unknown` explicitly;
   keep the revoke unconfirmed and block replacement.
5. **Startup reconciliation.** Inspect retained attempts before authorizing a fresh launch.
   Missing process handles remain unknown after restart. Re-delivering an old start control
   must not authorize a second live process merely because this manager has a fresh cache.

These changes stay with the Core/Host owner under the two-developer file ownership agreement.
The Missions follow-up provides injectable endpoints and documents requirements; it does not
take ownership of `core/`, `runtime/`, `bootstrap/` or the shared protocol file.

## Acceptance before leaving draft

Run the following after #1290's shared module is present:

```powershell
.venv/Scripts/python.exe -m pytest tests/missions/test_protocol_inbox.py tests/missions/test_task_manager.py tests/missions/test_revocation_epochs.py tests/missions/test_executor.py -q
.venv/Scripts/mypy.exe src/ppma/missions tests/missions/test_protocol_inbox.py
make check
```

The protocol tests use the real manager/proxy and fake execution/Host resolvers. They cover
committed-start mapping, duplicate delivery with failed report submission, multi-attempt fenced
revocation, unknown stop, unsupported updates, foreign snapshots and input receipt semantics.
They are not a substitute for a composed Host/Core/Missions system test. That acceptance must
add pause/resume, gateway outage/retry, terminal report review, retained attempts after restart,
and an unknown old process blocking a replacement. Existing Windows symlink/POSIX-mode failures
are to be reported, not skipped or represented as successful full-gate validation.
