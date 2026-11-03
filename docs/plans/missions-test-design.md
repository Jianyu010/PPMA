# Missions test design: proving the design's invariants

- Status: proposed; this document describes how the managed Missions stack is verified, what each
  suite is allowed to claim, and which proof obligations are still open.
- Related: [ADR-0029](../adr/0029-missions-scope-and-the-harness-edge.md),
  [ADR-0044](../adr/0044-missions-scoped-routes-and-confirmed-lifecycle.md),
  [protocol v0](../specs/missions-message-protocol-v0.md),
  [integration testing](missions-integration-testing.md),
  [acceptance use case](missions-acceptance-use-case.md).

The stack is opt-in (`PPMA_MISSIONS=on`). Its correctness is not "the chat answered": it is that a
committed record, a committed control and a committed receipt always agree, and that no failure
between them can duplicate or lose an effect.

## 1. What is under test

| Layer | Code | Sole responsibility | Peer needed |
|---|---|---|---|
| Protocol | `common/mission_protocol.py` | Envelopes, typed payloads, receipts, error codes, the three ports | none |
| Record | `core/mission_control/models.py` | Authoritative `mission_*` state, `SCHEMA_VERSION=1` | none |
| Transition | `core/mission_control/lifecycle.py` | `next_step(lifecycle, execution, action)`, pure | none |
| Commit | `core/mission_control/operations.py`, `core/facade/mission_messages.py` | Authorize, decide, publish state + receipt in one commit | fake ledger/committer |
| Scope and locks | `core/mission_control/scope.py`, `locks.py` | Deterministic subset proof; canonical resource locks | none |
| Recovery | `core/facade/mission_recovery.py` | Reattach or fence a claimed attempt after a restart | SQLite fixture |
| Runtime | `missions/*` | Run attempts, deliver inputs, report proposals | fake `Harness` |
| Rollout | `bootstrap/missions.py` | Opt-in wiring, no replay into legacy | full bootstrap |

## 2. Invariants and where each is proven

`L0` pure, `L1` record + commit, `L2` port contract, `L3` Missions runtime, `L4` Host integration,
`L5` scenario reservoir, `L6` static.

| ID | Invariant | Proven at | Suite |
|---|---|---|---|
| I1 | Missions propose, never commit; one commit authority | L6, L4 | import-linter contract; `tests/api/test_missions_integration_loop.py` |
| I2 | The record is Core state; Missions keeps only a cache and run-local scratch | L0, L1, L3 | `test_models`, `test_mission_messages`, `test_task_manager` |
| I3 | A receipt is not the effect (`recorded`/`received`/`committed`/`rejected`) | L1, L2, L3 | `test_mission_messages`, `test_protocol`, `test_protocol_inbox` |
| I4 | Lifecycle and execution condition are orthogonal; a timeout is never a pause | L1, L4, L5 | `test_mission_messages` (status/control), `mission pause-then-resume` |
| I5 | Only a verified stop reaches `paused`; `unknown` blocks a new start | L0, L3, L4, L5 | `test_lifecycle`, `test_task_manager`, `mission pause-then-resume` |
| I6 | A completion report is not acceptance | L0, L1 | `test_lifecycle`, `test_mission_messages` |
| I7 | Terminal lifecycles are absorbing and idempotent | L0, L1 | `test_lifecycle`, `test_mission_messages` |
| I8 | Transport idempotency by `message_id` + body digest | L1, L2, L3 | `test_mission_messages`, `test_protocol`, `test_protocol_inbox` |
| I9 | Input dedupe by `(task_id, event_id, input_kind)` | L1, L3, L5 | `test_inputs`, `test_task_manager`, `mission route-grant-copy` |
| I10 | Owner-epoch fencing, including the fenced-epoch return path | L0, L1, L3, L4, L5 | `test_revocation_epochs` (both sides), `mission revoke-running` |
| I11 | Ordering follows committed revisions and ledger sequence, never wall-clock time | L1, L4 | `test_mission_messages`, `test_mission_delivery` |
| I12 | Canonical resource locks; an unknown resource blocks the space | L0 | `test_locks` |
| I13 | Scope is a deterministic subset proof; out-of-scope never activates | L0, L1 | `test_scope`, `test_mission_messages` |
| I14 | The mechanical path calls no model; a status is telemetry | L1, L4 | `test_mission_messages`, integration loop |
| I15 | Default off; managed attempts are retained, never replayed into legacy | L4 | `tests/bootstrap/test_missions_rollout.py` |
| I16 | Bounded resources (attempts, receipts, pending refs, data rate, stream size) | L1, L3 | `test_models`, `test_task_manager`, `test_mission_delivery` |

The data-budget rule (120 an hour, burst 10) lives in `runtime/mission_delivery.py`, not under
`core/mission_control`; `tests/runtime/test_mission_delivery.py` already proves the burst, the
30-second refill, the held-not-dropped eleventh send and the restart balance. Do not look for it
in the mission-control suites.

## 3. What each layer may claim

A test at one layer must not assert a property only another layer can establish; the protocol
spec says so explicitly for revocation (§6.6).

- **L0** proves a decision for its arguments. It proves nothing about storage, ordering or
  concurrency.
- **L1** proves that a message's effect and its receipt are one commit, that a replay is answered
  from the committed receipt, and that a failure to commit is a retryable transport failure. It
  does not prove that an execution stopped.
- **L2** proves the wire contract against a fake peer: envelope rules, half-pair rejection,
  version and type refusal, the error-code table. It proves neither implementation.
- **L3** proves local fencing, dedupe, stop confirmation and budgeting inside Missions. It cannot
  prove Core's atomic commit.
- **L4** proves the assembled path: real bootstrap, real SQLite, owner HTTP, fake engine.
- **L5** proves orchestration end to end and exports observations; it does not manufacture
  release attestations.
- **L6** proves the dependency direction that makes I1 structural.

## 4. Case-design rules

1. **Table, then completeness check.** Each state machine keeps an explicit expected table plus a
   test that the table covers every input. `test_matrix_is_complete` and
   `test_full_lifecycle_action_matrix` check the table itself over 8 lifecycles x 8 actions at one
   canonical execution condition per lifecycle (64 cells). The full enumeration over all 7
   execution conditions (448 cells) is done by two property tests:
   `test_l13_no_action_completes_a_task_except_deliverable_acceptance` (only acceptance reaches
   `completed`) and `test_applying_an_action_twice_never_moves_the_pair_again` (replay safety). A
   new action without a table change fails the completeness test. Observations and timeouts are
   status evidence, not actions, so their L02/L04 guards are proven by
   `test_mission_messages`'s status/control cases rather than by this table.
2. **Properties over examples where the property is the contract.** Refusal echoes the input pair
   and clears every flag; a second identical action never moves the pair again; only
   `DELIVERABLE_ACCEPTED` reaches `completed` (over every input).
3. **Every error code has a trigger.** A code with no constructing case is a hole, not a
   documentation gap.
4. **Named crash seams.** `after_inbox_ack`, `before_commit`, `after_commit_before_receipt`,
   `after_lock_release`. Each seam gets a case whose assertion is "either nothing happened, or
   everything can be replayed".
5. **Deterministic concurrency.** `asyncio.Event`/`gather` at a named point and an injected clock;
   no `sleep` as a synchronization device.
6. **Traceable names.** Test docstrings cite the clause (`L03`, `I08`, `P02`, `S06`) and the
   section of ADR-0044 or the protocol it protects.
7. **Never hand-author evidence.** Scenario output directories must be new, and an observer trace
   must be derived from real boundary events. A hand-written trace invalidates the acceptance.

## 5. Case groups

`implemented` means the behaviour has at least one committed case today; the named gaps are the
new cases added with this document or still open.

| Group | Scope | State |
|---|---|---|
| G1 envelope and payloads | P01 round-trips, P02 shape refusals, P03 version/type, no payload echo, retryable table | implemented |
| G2 lifecycle | full matrix, refusal echo, L01/L03/L12/L13, `possibly_live`; the L02/L04 guards live in the status/control handling cases | implemented |
| G2b replay safety | applying one action twice never moves the pair (448 cells) | implemented |
| G3 records | schema version, unknown fields fail loudly, key routing | implemented |
| G4 Core handling | 80+ cases across status, control, input, route, report, decision request | implemented |
| G4b commit seam | a lost commit writes nothing and returns a transport failure; the retry commits once; a second delivery arriving mid-commit waits outside it and is answered from the receipt | implemented |
| G4c error-code triggers | one constructing case per `MissionErrorCode`, so a new code cannot stay unreachable | **open** |
| G5 Missions runtime | task manager, executor, worker, sandbox, checkout, inbox receipts | implemented |
| G6 revocation and epochs | fenced epoch, dispositions, inspections, retained attempts | implemented |
| G7 locks and ordering | canonical keys, unknown resource, takeover preconditions | implemented |
| G8 Host integration | launch, pause/resume, revoke, update fence, fresh Host, unreadable records | implemented |
| G9 scenarios | nine nightly fake cases plus one weekly case (`adaptive-watch`) | implemented |
| G9b observer trace | `--mission-trace` export from real events | **open (#1492)** |
| G10 limits | data budget, pending refs, stream cap, retention | budget implemented; stream cap and retention partially covered |
| G11 authorization | scope subset, clearance recheck, app token denial, snapshot states | mostly implemented; app-token denial belongs to L4 |
| G12 static | import-linter, mypy strict, no vendor objects in the protocol | implemented |

## 6. Running

```sh
uv run pytest tests/api/test_missions_integration_loop.py -q
uv run pytest tests/mission_contract tests/core/mission_control \
  tests/core/facade/test_mission_messages.py tests/core/facade/test_mission_recovery.py \
  tests/runtime/test_mission_delivery.py tests/missions -q
uv run python -m tests.scenarios check
```

The weekly real-engine scenario is paid and manual; it never runs in `make check`. `make check` on
Linux is the gate (executable-mode and symlink cases are Linux-only).

## 7. Open obligations

1. **Observer trace (#1492).** `scripts/missions_acceptance.py` needs a trace derived from actual
   boundary events. Until the Host emits it, the acceptance driver can only report blocked, and
   the integration test's own export uses a different schema. This is the one gap that keeps the
   north-star acceptance manual.
2. **App-token denial at L4.** `/_local/missions/*` controls must refuse an app token; today this
   is covered by construction, not by a case in the integration loop.
3. **Stream-size and diagnostic-retention bounds.** The 64 KiB stream cap and the 7-day/10 MiB/
   100 MiB diagnostics bounds have no dedicated case; see ADR-0044 §6.5.
4. **Off-path retention inside the loop.** `PPMA_MISSIONS=off` retention is proven in
   `tests/bootstrap/test_missions_rollout.py`; an integration-loop case would exercise the same
   rule through the real Host.
5. **Error-code trigger map.** `MissionErrorCode` has 17 members; some have no constructing case in
   the mission suites. A map from code to the case that produces it (G4c) would make a newly added
   code fail until it is reachable.
