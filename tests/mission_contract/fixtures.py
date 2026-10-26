"""Fixed protocol fixtures shared by both peers' tests (doc §21.1, §21.2 P01).

Builders return valid typed messages for every documented type, so a Core test and a Missions-side
test compile and round-trip the same samples. Ids come from ``new_ulid`` unless a test pins them
for a duplicate/replay case.
"""

from datetime import UTC, datetime

from ppma.common.mission_protocol import (
    AttemptDisposition,
    ContentKind,
    ContentRef,
    ControlOperation,
    ControlResultPayload,
    ControlResultValue,
    CoreToMission,
    DecisionRequestPayload,
    EventInputPayload,
    ExecutionBinding,
    ExecutionCapabilities,
    ExecutionCondition,
    ExecutionStatusPayload,
    InputPhase,
    InputProgressPayload,
    MatchClause,
    MissionMatcher,
    MissionReportPayload,
    MissionToCore,
    ObservedResource,
    RouteOperation,
    RouteRef,
    RouteRequestPayload,
    RouteResultPayload,
    RouteState,
    RouteSummary,
    ScopeSummary,
    TaskControlPayload,
    TaskLifecycle,
    TaskSnapshot,
    TaskSnapshotPayload,
)
from ppma_contracts.flow import Sensitivity
from ppma_contracts.ids import new_ulid

SPACE = "me"
"""The space every fixture lives in."""

AT = datetime(2026, 10, 22, 12, 0, 0, tzinfo=UTC)
"""A fixed timezone-aware UTC instant."""


def ci_clause(resource_id: str = "42", **overrides: str | None) -> MatchClause:
    """A repo-A CI event clause, the running example of doc §10.1."""
    fields: dict[str, str | None] = {
        "app": "code",
        "event_type": "code.ci_finished",
        "group": "repo=A",
        "resource_id": resource_id,
    }
    fields.update(overrides)
    return MatchClause(**fields)


def snapshot(
    *,
    task_id: str | None = None,
    revision: int = 5,
    epoch: int = 1,
    lifecycle: TaskLifecycle = TaskLifecycle.RUNNING,
    execution: ExecutionCondition = ExecutionCondition.RUNNING,
    binding: ExecutionBinding | None = None,
    routes: tuple[RouteSummary, ...] = (),
) -> TaskSnapshot:
    """A committed task view; the pair inside ``binding`` is a real dispatch/attempt pair."""
    return TaskSnapshot(
        space=SPACE,
        task_id=task_id or new_ulid(),
        work_key="code://repo/A/pull/42",
        worker_key="worker-1",
        partition="code/repo=A/claude",
        task_revision=revision,
        owner_epoch=epoch,
        lifecycle=lifecycle,
        execution=execution,
        binding=binding,
        resource_locks=("code:repo/A:pr/42",),
        scopes=(ScopeSummary(scope_id="S1", owner_epoch=epoch, task_revision=revision),),
        routes=routes,
        pending_count=2,
        capabilities=ExecutionCapabilities(inspect=True, stop=True, inject=True),
        last_control_id=None,
    )


def binding(
    *,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    status: ExecutionCondition = ExecutionCondition.RUNNING,
    sequence: int = 2,
    start_revision: int = 4,
) -> ExecutionBinding:
    """The current execution pair of a task."""
    return ExecutionBinding(
        dispatch_id=dispatch_id or new_ulid(),
        attempt_id=attempt_id or new_ulid(),
        status=status,
        status_sequence=sequence,
        start_revision=start_revision,
        capabilities=ExecutionCapabilities(inspect=True, stop=True, inject=True),
    )


def route_summary(route_id: str = "R1", start_sequence: int = 80) -> RouteSummary:
    """One committed, installed route with its exact scan boundary."""
    return RouteSummary(
        route_id=route_id,
        scope_id="S1",
        route_revision=1,
        start_sequence=start_sequence,
        owner_epoch=1,
        state=RouteState.INSTALLED,
        installed=True,
    )


# ---------------------------------------------------------------- Missions -> Core


def route_request(
    *,
    message_id: str | None = None,
    task_id: str | None = None,
    revision: int = 4,
    epoch: int = 1,
    operation: RouteOperation = RouteOperation.INSTALL,
    clause: MatchClause | None = None,
    excepts: tuple[MatchClause, ...] = (),
    scope_id: str = "S1",
    route_id: str | None = None,
) -> MissionToCore:
    """``route.request`` for the running CI example."""
    matcher = (
        MissionMatcher(clauses=(clause or ci_clause(),), except_=excepts)
        if operation is RouteOperation.INSTALL
        else None
    )
    return MissionToCore(
        message_id=message_id or new_ulid(),
        space=SPACE,
        task_id=task_id or new_ulid(),
        owner_epoch=epoch,
        task_revision=revision,
        occurred_at=AT,
        type="route.request",
        payload=RouteRequestPayload(
            scope_id=scope_id,
            operation=operation,
            matcher=matcher,
            route_id=route_id,
            reason="watch this pull request's CI",
        ),
    )


def execution_status(
    *,
    dispatch_id: str,
    attempt_id: str,
    task_id: str,
    sequence: int = 1,
    status: ExecutionCondition = ExecutionCondition.RUNNING,
    epoch: int = 1,
    revision: int = 4,
    wait_reason: str | None = None,
) -> MissionToCore:
    """``execution.status`` for one attempt, always with its pair."""
    return MissionToCore(
        message_id=new_ulid(),
        space=SPACE,
        task_id=task_id,
        owner_epoch=epoch,
        task_revision=revision,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        occurred_at=AT,
        type="execution.status",
        payload=ExecutionStatusPayload(
            status=status,
            status_sequence=sequence,
            wait_reason=wait_reason,
            observed_resources=(ObservedResource(resource_id="repo/A/pull/42", version="sha-abc"),),
        ),
    )


def control_result(
    *,
    control_message_id: str,
    task_id: str,
    result: ControlResultValue = ControlResultValue.STOPPED,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    epoch: int = 1,
    revision: int = 6,
    attempts: tuple[AttemptDisposition, ...] = (),
) -> MissionToCore:
    """``control.result``: execution-scoped with a pair, or task-wide with dispositions."""
    return MissionToCore(
        message_id=new_ulid(),
        space=SPACE,
        task_id=task_id,
        owner_epoch=epoch,
        task_revision=revision,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        correlation_id=control_message_id,
        occurred_at=AT,
        type="control.result",
        payload=ControlResultPayload(
            control_message_id=control_message_id,
            result=result,
            attempts=attempts,
        ),
    )


def input_progress(
    *,
    task_id: str,
    delivery_key: str = "input-1",
    phase: InputPhase = InputPhase.RECEIVED,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    epoch: int = 1,
    revision: int = 4,
) -> MissionToCore:
    """``input.progress`` for a queued input (received, no pair) or an assigned one (with pair)."""
    return MissionToCore(
        message_id=new_ulid(),
        space=SPACE,
        task_id=task_id,
        owner_epoch=epoch,
        task_revision=revision,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        occurred_at=AT,
        type="input.progress",
        payload=InputProgressPayload(
            delivery_keys=(delivery_key,),
            phase=phase,
            evidence_refs=(
                ContentRef(
                    kind=ContentKind.TEXT,
                    text="ran the failing job again",
                    labels=(Sensitivity.GENERAL,),
                ),
            ),
            resource_versions=(ObservedResource(resource_id="repo/A/pull/42", version="sha-abc"),),
        ),
    )


def mission_report(
    *,
    task_id: str,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    report_ref: str = "files://sha256/deadbeef",
    epoch: int = 1,
    revision: int = 4,
) -> MissionToCore:
    """``mission.report`` with bounded evidence references."""
    return MissionToCore(
        message_id=new_ulid(),
        space=SPACE,
        task_id=task_id,
        owner_epoch=epoch,
        task_revision=revision,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        occurred_at=AT,
        type="mission.report",
        payload=MissionReportPayload(
            report_ref=report_ref,
            evidence_refs=(
                ContentRef(
                    kind=ContentKind.URI,
                    ref="files://sha256/deadbeef",
                    labels=(Sensitivity.GENERAL,),
                ),
            ),
            claimed_processed_input_keys=("input-1",),
        ),
    )


def decision_request(
    *,
    task_id: str,
    request_id: str | None = None,
    observation_event_ids: tuple[str, ...] = (),
    requires_commits: tuple[str, ...] = (),
    epoch: int = 1,
    revision: int = 4,
) -> MissionToCore:
    """``decision.request`` whose declared dependencies gate the wake."""
    return MissionToCore(
        message_id=new_ulid(),
        space=SPACE,
        task_id=task_id,
        owner_epoch=epoch,
        task_revision=revision,
        occurred_at=AT,
        type="decision.request",
        payload=DecisionRequestPayload(
            request_id=request_id or new_ulid(),
            question="the venue was cancelled; move the review to Saturday?",
            reason="a new fact arrived that changes the plan",
            observation_event_ids=observation_event_ids,
            requires_commits=requires_commits,
        ),
    )


# ---------------------------------------------------------------- Core/Host -> Missions


def task_control(
    *,
    task_id: str,
    operation: ControlOperation = ControlOperation.START,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    control_id: str | None = None,
    commit_ref: str = "commit-1",
    epoch: int = 1,
    revision: int = 5,
) -> CoreToMission:
    """``task.control``; start/resume/pause/update carry the pair, revoke does not."""
    return CoreToMission(
        message_id=new_ulid(),
        space=SPACE,
        task_id=task_id,
        owner_epoch=epoch,
        task_revision=revision,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        occurred_at=AT,
        type="task.control",
        payload=TaskControlPayload(
            operation=operation,
            control_id=control_id or new_ulid(),
            commit_ref=commit_ref,
            snapshot=snapshot(task_id=task_id, revision=revision, epoch=epoch),
        ),
    )


def task_snapshot_message(*, task_id: str, revision: int = 5, epoch: int = 1) -> CoreToMission:
    """``task.snapshot``: task-scoped, never an instruction to execute."""
    return CoreToMission(
        message_id=new_ulid(),
        space=SPACE,
        task_id=task_id,
        owner_epoch=epoch,
        task_revision=revision,
        occurred_at=AT,
        type="task.snapshot",
        payload=TaskSnapshotPayload(snapshot=snapshot(task_id=task_id, revision=revision)),
    )


def route_result(
    *,
    task_id: str,
    request_message_id: str,
    state: RouteState = RouteState.COMMITTED,
    route_id: str | None = "R1",
    route_revision: int | None = 1,
    start_sequence: int | None = 80,
    revision: int = 5,
) -> CoreToMission:
    """``route.result``: committed installs carry route id, revision and boundary."""
    return CoreToMission(
        message_id=new_ulid(),
        space=SPACE,
        task_id=task_id,
        owner_epoch=1,
        task_revision=revision,
        occurred_at=AT,
        type="route.result",
        payload=RouteResultPayload(
            request_message_id=request_message_id,
            scope_id="S1",
            state=state,
            route_id=route_id,
            route_revision=route_revision,
            start_sequence=start_sequence,
        ),
    )


def event_input(
    *,
    task_id: str,
    event_id: str,
    ledger_seq: int = 80,
    delivery_key: str | None = None,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    route_id: str = "R1",
    revision: int = 5,
) -> CoreToMission:
    """``event.input``: a queued task-inbox input, or a live injection with the pair."""
    return CoreToMission(
        message_id=new_ulid(),
        space=SPACE,
        task_id=task_id,
        owner_epoch=1,
        task_revision=revision,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        occurred_at=AT,
        type="event.input",
        payload=EventInputPayload(
            delivery_key=delivery_key or f"{task_id}:{event_id}:event",
            routes=(RouteRef(route_id=route_id, route_revision=1),),
            event_id=event_id,
            ledger_seq=ledger_seq,
            work_key="code://repo/A/pull/42",
            resources=(ObservedResource(resource_id="repo/A/pull/42", version="sha-abc"),),
            content=(
                ContentRef(
                    kind=ContentKind.TEXT,
                    text="CI failed on job lint",
                    labels=(Sensitivity.GENERAL,),
                    source_event_ids=(event_id,),
                ),
            ),
        ),
    )


SAMPLES: tuple[MissionToCore, ...] = (
    route_request(),
    execution_status(dispatch_id=new_ulid(), attempt_id=new_ulid(), task_id=new_ulid()),
    control_result(
        control_message_id=new_ulid(),
        task_id=new_ulid(),
        dispatch_id=new_ulid(),
        attempt_id=new_ulid(),
    ),
    control_result(
        control_message_id=new_ulid(),
        task_id=new_ulid(),
        result=ControlResultValue.UNKNOWN,
        attempts=(
            AttemptDisposition(
                dispatch_id=new_ulid(),
                attempt_id=new_ulid(),
                disposition=ControlResultValue.STOPPED,
            ),
        ),
    ),
    input_progress(task_id=new_ulid()),
    input_progress(
        task_id=new_ulid(),
        phase=InputPhase.PROCESSED,
        dispatch_id=new_ulid(),
        attempt_id=new_ulid(),
    ),
    mission_report(task_id=new_ulid()),
    decision_request(task_id=new_ulid()),
)
"""One valid sample of every Missions -> Core type, shape and pair rule (P01)."""
