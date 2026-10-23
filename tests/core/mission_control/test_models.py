"""Core-owned mission records: keys, parsing, versioning and the derived predicates (§11).

These tests pin the contract between three things that must never drift apart: the key
constants in :mod:`ppma.core.mission_control.keys`, the key prefixes in
:mod:`ppma.core.mission_control.models` and the record union ``parse_mission_record`` validates
against. A recovery path that reads a record it only half understood is worse than one that
stops (§17), so parsing is tested to fail loudly rather than partially.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from ppma.common.mission_protocol import (
    AttemptDisposition,
    ContentKind,
    ContentRef,
    ControlOperation,
    ControlResultValue,
    ExecutionBinding,
    ExecutionCapabilities,
    ExecutionCondition,
    InputPhase,
    MatchClause,
    MissionError,
    MissionErrorCode,
    MissionMatcher,
    ObservedResource,
    PermissionRequest,
    RouteState,
    SubmitReceipt,
    SubmitStatus,
    TaskLifecycle,
    TaskSpecUpdate,
)
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import (
    SCHEMA_VERSION,
    CommitRefKind,
    ControlState,
    DecisionStatus,
    DependencyState,
    InputDisposition,
    MissionAttempt,
    MissionControl,
    MissionDecisionRequest,
    MissionDependency,
    MissionInput,
    MissionInputAttempt,
    MissionOutbox,
    MissionQuota,
    MissionReceipt,
    MissionRecord,
    MissionResourceLock,
    MissionRoute,
    MissionScan,
    MissionScope,
    MissionTask,
    OutboxKind,
    OutboxState,
    is_supported_version,
    key_of,
    parse_mission_record,
    record_model,
)
from ppma_contracts.ids import new_ulid

AT = datetime(2026, 10, 22, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 10, 22, 12, 30, 0, tzinfo=UTC)

ULID_A = new_ulid()
ULID_B = new_ulid()
ULID_C = new_ulid()
ULID_D = new_ulid()


def _clause() -> MatchClause:
    return MatchClause(app="calendar", event_type="calendar.event.created")


def _matcher() -> MissionMatcher:
    return MissionMatcher(clauses=(_clause(),))


def _binding() -> ExecutionBinding:
    return ExecutionBinding(
        dispatch_id=ULID_A,
        attempt_id=ULID_B,
        status=ExecutionCondition.RUNNING,
        status_sequence=3,
        start_revision=7,
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
        liveness_at=AT,
    )


def _receipt() -> SubmitReceipt:
    return SubmitReceipt(
        message_id=ULID_C,
        status=SubmitStatus.COMMITTED,
        commit_ref="ledger:41",
        task_revision=7,
        owner_epoch=2,
    )


def mission_task() -> MissionTask:
    return MissionTask(
        task_id="task-1",
        space="me",
        work_key="work-1",
        worker_key="worker-1",
        partition="p-1",
        task_revision=7,
        owner_epoch=2,
        lifecycle=TaskLifecycle.RUNNING,
        execution=ExecutionCondition.RUNNING,
        binding=_binding(),
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
        scope_ids=("scope-1",),
        resource_locks=("calendar/evt-1",),
        last_control_id="control-1",
        checkpoint_ref="checkpoint-1",
        workspace_ref="workspace-1",
        deadline_at=LATER,
        budget_usd=1.5,
        created_at=AT,
        updated_at=LATER,
    )


def mission_scope() -> MissionScope:
    return MissionScope(
        scope_id="scope-1",
        task_id="task-1",
        owner_epoch=2,
        matcher=_matcher(),
        granted_decision_id="decision-1",
        authorization_refs=("ask:1",),
        expires_at=LATER,
        historical=True,
        history_start_sequence=10,
        history_end_sequence=40,
        task_quota_per_hour=120,
        created_at=AT,
    )


def mission_route() -> MissionRoute:
    return MissionRoute(
        route_id="route-1",
        task_id="task-1",
        scope_id="scope-1",
        owner_epoch=2,
        route_revision=1,
        matcher=_matcher(),
        reason="the task asked for new calendar events",
        about=("calendar",),
        state=RouteState.ACTIVE,
        start_sequence=41,
        installed_at=AT,
        activated_at=LATER,
        created_at=AT,
    )


def mission_attempt() -> MissionAttempt:
    return MissionAttempt(
        attempt_id=ULID_B,
        task_id="task-1",
        dispatch_id=ULID_A,
        owner_epoch=2,
        condition=ExecutionCondition.RUNNING,
        status_sequence=3,
        start_revision=7,
        capabilities=ExecutionCapabilities(inspect=True),
        handle_ref="handle-1",
        liveness_at=LATER,
        expected_resources=(ObservedResource(resource_id="evt-1", version="2"),),
        created_at=AT,
    )


def mission_input() -> MissionInput:
    return MissionInput(
        task_id="task-1",
        event_id=ULID_D,
        input_kind="event",
        ledger_seq=41,
        route_refs=("route-1",),
        content=ContentRef(kind=ContentKind.TEXT, text="a new event"),
        phase=InputPhase.PROCESSING,
        assignment="e2:" + ULID_A + ":" + ULID_B,
        registered_at=AT,
        updated_at=LATER,
    )


def mission_input_attempt() -> MissionInputAttempt:
    return MissionInputAttempt(
        input_key=keys.input_key("input-key-1", "event"),
        task_id="task-1",
        binding="e2:" + ULID_A + ":" + ULID_B,
        owner_epoch=2,
        dispatch_id=ULID_A,
        attempt_id=ULID_B,
        send_message_id=ULID_C,
        phase=InputPhase.PROCESSED,
        evidence_refs=(ContentRef(kind=ContentKind.URI, ref="file:///out/report.md"),),
        accepted_verdict="accepted",
        received_at=AT,
        processing_at=AT,
        processed_at=LATER,
        created_at=AT,
    )


def mission_control() -> MissionControl:
    return MissionControl(
        control_id="control-1",
        message_id=ULID_C,
        task_id="task-1",
        operation=ControlOperation.PAUSE,
        request_revision=7,
        current_epoch=2,
        target_epoch=2,
        dispatch_id=ULID_A,
        attempt_id=ULID_B,
        target_attempts=(ULID_B,),
        commit_ref="ledger:42",
        snapshot_ref="snapshot:1",
        spec=TaskSpecUpdate(work_key="work-2", reason="narrowed"),
        state=ControlState.DELIVERED,
        dispositions=(
            AttemptDisposition(
                dispatch_id=ULID_A,
                attempt_id=ULID_B,
                disposition=ControlResultValue.STOPPED,
            ),
        ),
        stop_deadline_at=LATER,
        inspects=1,
        created_at=AT,
        updated_at=LATER,
    )


def mission_outbox() -> MissionOutbox:
    return MissionOutbox(
        message_id=ULID_C,
        task_id="task-1",
        kind=OutboxKind.CONTROL,
        body={"type": "task.control", "control_id": "control-1"},
        body_hash="sha256:0",
        owner_epoch=2,
        dispatch_id=ULID_A,
        attempt_id=ULID_B,
        control_id="control-1",
        required_refs=("ledger:42",),
        state=OutboxState.SENT,
        attempts=1,
        next_due_at=LATER,
        sent_at=AT,
        created_at=AT,
        updated_at=LATER,
    )


def mission_receipt() -> MissionReceipt:
    return MissionReceipt(
        sender_key="mission:task-1",
        message_id=ULID_C,
        payload_type="task.control",
        body_hash="sha256:0",
        receipt=_receipt(),
        recorded_at=AT,
    )


def mission_decision_request() -> MissionDecisionRequest:
    return MissionDecisionRequest(
        request_id="request-1",
        task_id="task-1",
        question="may this task read the lab calendar?",
        reason="the route needs a grant",
        permission_request=PermissionRequest(
            about="calendar", action="read", resource_refs=("calendar/lab",)
        ),
        observation_event_ids=(ULID_D,),
        requires_commits=("ledger:41",),
        dependencies=(
            MissionDependency(ref="ledger:41", state=DependencyState.SATISFIED, resolved_at=AT),
        ),
        status=DecisionStatus.READY,
        wake_ref="wake-1",
        created_at=AT,
        updated_at=LATER,
    )


def mission_resource_lock() -> MissionResourceLock:
    return MissionResourceLock(
        canonical_key="calendar/evt-1",
        task_id="task-1",
        owner_epoch=2,
        reason="the task is editing this event",
        acquired_at=AT,
        handed_over_from="task-0",
    )


def mission_scan() -> MissionScan:
    return MissionScan(
        route_id="route-1",
        task_id="task-1",
        route_revision=1,
        boundary=40,
        cursor=41,
        backfill_until=41,
        unregistered=0,
        backlog_since=AT,
        live_joined=True,
        updated_at=LATER,
    )


def mission_quota() -> MissionQuota:
    return MissionQuota(
        task_id="task-1",
        burst_tokens=10.0,
        capacity=10,
        rate_per_hour=120,
        refilled_at=AT,
        delivered=3,
        created_at=AT,
    )


#: Every record a mission key can name, paired with a key built by the key module. The prefixes
#: are asserted against ``keys`` below, so this table cannot silently drift from the storage
#: layout: a new record type without a key fails, and a key without a record type fails too.
SAMPLES: tuple[tuple[str, MissionRecord], ...] = (
    (keys.task_key("task-1"), mission_task()),
    (keys.scope_key("scope-1"), mission_scope()),
    (keys.route_key("route-1"), mission_route()),
    (keys.attempt_key(ULID_B), mission_attempt()),
    (keys.input_record_key("task-1", ULID_D, "event"), mission_input()),
    (
        keys.input_attempt_key(
            keys.input_key("input-key-1", "event"), "e2:" + ULID_A + ":" + ULID_B
        ),
        mission_input_attempt(),
    ),
    (keys.control_key("control-1"), mission_control()),
    (keys.outbox_key(ULID_C), mission_outbox()),
    (keys.receipt_key("mission:task-1", ULID_C), mission_receipt()),
    (keys.decision_request_key("request-1"), mission_decision_request()),
    (keys.lock_key("calendar/evt-1"), mission_resource_lock()),
    (keys.scan_key("route-1"), mission_scan()),
    (keys.quota_key("task-1"), mission_quota()),
)

KEY_PREFIXES: tuple[str, ...] = (
    keys.TASKS_PREFIX,
    keys.SCOPES_PREFIX,
    keys.ROUTES_PREFIX,
    keys.ATTEMPTS_PREFIX,
    keys.INPUTS_PREFIX,
    keys.INPUT_ATTEMPTS_PREFIX,
    keys.CONTROLS_PREFIX,
    keys.OUTBOX_PREFIX,
    keys.RECEIPTS_PREFIX,
    keys.DECISION_REQUESTS_PREFIX,
    keys.LOCKS_PREFIX,
    keys.SCANS_PREFIX,
    keys.QUOTA_PREFIX,
)


def test_every_sample_round_trips_through_its_own_key() -> None:
    for key, record in SAMPLES:
        cast_back = parse_mission_record(key, record.model_dump())
        assert cast_back == record, key


def test_every_sample_key_names_its_own_record_type() -> None:
    for key, record in SAMPLES:
        assert record_model(key) is type(record), key


def test_every_sample_rebuilds_the_very_key_it_came_from() -> None:
    """``key_of`` is the inverse of ``parse_mission_record``'s key, so a plan need not name keys."""
    for key, record in SAMPLES:
        rebuilt = key_of(record)
        assert rebuilt == key
        assert parse_mission_record(rebuilt, record.model_dump()) == record


def test_the_record_union_covers_exactly_the_key_prefixes() -> None:
    assert len(KEY_PREFIXES) == len(SAMPLES)
    for prefix in KEY_PREFIXES:
        assert record_model(prefix + "x") is not None, prefix


def test_the_longest_prefix_wins_for_input_attempts() -> None:
    """``mission_inputs/`` is a prefix of ``mission_input_attempts/``; order must protect it."""
    key = keys.input_attempt_key("input-key-1", "e2:" + ULID_A + ":" + ULID_B)
    assert key.startswith(keys.INPUT_ATTEMPTS_PREFIX)
    assert record_model(key) is MissionInputAttempt


def test_a_key_that_is_not_a_mission_record_is_refused() -> None:
    with pytest.raises(ValueError, match="not a mission record key"):
        parse_mission_record("workers/worker-1", {"schema_version": 1})


def test_a_value_that_is_the_wrong_record_for_its_key_is_refused() -> None:
    """A route-shaped value under a task key must fail, not parse as a route."""
    with pytest.raises(ValueError, match="names MissionTask"):
        parse_mission_record(keys.task_key("task-1"), mission_route().model_dump())


def test_parse_input_key_inverts_the_composer_even_for_a_key_holding_a_colon() -> None:
    """The composer quotes each part, so a composed key holds exactly one literal ``:``."""
    composed = keys.input_key("input:7", "event")
    assert composed == "input%3A7:event"
    assert keys.parse_input_key(composed) == ("input:7", "event")


@pytest.mark.parametrize("value", ["input-9", "input-9:", ":event", "a:b:c", ""])
def test_parse_input_key_refuses_a_value_that_is_not_the_composed_form(value: str) -> None:
    with pytest.raises(ValueError, match="an input key is '<event>:<kind>'"):
        keys.parse_input_key(value)


@pytest.mark.parametrize("value", ["a b:event", "input%2D4:event", "a/b:event", "a+b:event"])
def test_parse_input_key_refuses_a_key_the_composer_would_not_produce(value: str) -> None:
    """Having two parts is not enough: an unencoded part composes a different logical key.

    A raw space or a stray ``+`` still splits into two non-empty parts, but
    :func:`keys.input_key` would encode it, so the value addresses a record that never exists and a
    settlement would silently no-op. A raw ``/`` additionally adds a path segment to a state key.
    """
    with pytest.raises(ValueError, match="is not a composed input key"):
        keys.parse_input_key(value)


def test_an_attempt_refuses_an_input_key_the_composer_would_not_produce() -> None:
    """The canonical check reaches the model boundary, where the invariant has to hold."""
    value = mission_input_attempt().model_dump()
    value["input_key"] = "a b:event"
    with pytest.raises(ValidationError, match="is not a composed input key"):
        MissionInputAttempt.model_validate(value)


def test_an_attempt_refuses_an_input_key_that_is_not_the_composed_form() -> None:
    """An attempt derives the logical key from its own, so a bare id would address nothing."""
    value = mission_input_attempt().model_dump()
    value["input_key"] = "input-9"
    with pytest.raises(ValidationError, match="an input key is '<event>:<kind>'"):
        MissionInputAttempt.model_validate(value)


def test_a_record_with_an_unknown_field_is_refused() -> None:
    value = mission_task().model_dump()
    value["second_transcript"] = "no component keeps a second transcript (§11)"
    with pytest.raises(ValidationError):
        parse_mission_record(keys.task_key("task-1"), value)


def test_records_are_frozen() -> None:
    record = mission_task()
    with pytest.raises(ValidationError):
        record.owner_epoch = 3  # frozen records are the point here


def test_a_stored_record_declares_its_schema_version() -> None:
    assert mission_task().model_dump()["schema_version"] == SCHEMA_VERSION


def test_a_future_schema_version_is_not_supported() -> None:
    assert is_supported_version({"schema_version": SCHEMA_VERSION})
    assert not is_supported_version({"schema_version": SCHEMA_VERSION + 1})
    assert not is_supported_version({})


@pytest.mark.parametrize(
    ("state", "resolved"),
    [
        (ControlState.COMMITTED, False),
        (ControlState.DELIVERED, False),
        (ControlState.APPLIED, False),
        (ControlState.STOPPED, True),
        (ControlState.UNSUPPORTED, True),
        (ControlState.FAILED, True),
        (ControlState.UNKNOWN, True),
    ],
)
def test_control_state_resolution(state: ControlState, resolved: bool) -> None:
    """An ACK or a delivery receipt never resolves a control on its own (§13.2)."""
    assert state.resolved is resolved


def test_task_predicates_keep_revocation_and_execution_apart() -> None:
    task = mission_task()
    assert task.alive
    assert not task.startable
    assert task.current_pair == (ULID_A, ULID_B)

    revoked = task.model_copy(
        update={"lifecycle": TaskLifecycle.REVOKED, "execution": ExecutionCondition.UNKNOWN}
    )
    assert revoked.alive
    assert not revoked.startable
    assert revoked.current_pair == (ULID_A, ULID_B)

    # A task paused before it ever ran has nothing to stop, so a resume is lawful.
    never_started = task.model_copy(
        update={
            "lifecycle": TaskLifecycle.PAUSED,
            "execution": None,
            "binding": None,
            "capabilities": ExecutionCapabilities(),
        }
    )
    assert never_started.startable
    assert never_started.current_pair is None
    # ...but a paused task whose recorded attempt has no proven end must not be restarted: a
    # second start would double-execute the work (§19.2).
    for unproven in (None, ExecutionCondition.UNKNOWN, ExecutionCondition.RUNNING):
        assert not task.model_copy(
            update={"lifecycle": TaskLifecycle.PAUSED, "execution": unproven}
        ).startable
    # Only a confirmed stop unblocks the resume.
    stopped = task.model_copy(
        update={"lifecycle": TaskLifecycle.PAUSED, "execution": ExecutionCondition.STOPPED}
    )
    assert stopped.startable
    assert not task.model_copy(update={"lifecycle": TaskLifecycle.PAUSING}).startable
    # A task that never ran at all is startable.
    ready = task.model_copy(
        update={
            "lifecycle": TaskLifecycle.READY,
            "execution": None,
            "binding": None,
            "capabilities": ExecutionCapabilities(),
        }
    )
    assert ready.startable

    done = task.model_copy(update={"lifecycle": TaskLifecycle.COMPLETED})
    assert not done.alive


def test_scope_and_route_and_attempt_predicates() -> None:
    assert mission_scope().live
    assert not mission_scope().model_copy(update={"revoked_at": AT}).live

    assert mission_route().delivering
    for retired in (RouteState.COMMITTED, RouteState.RETIRED):
        assert not mission_route().model_copy(update={"state": retired}).delivering

    assert mission_attempt().live
    assert not mission_attempt().model_copy(update={"condition": ExecutionCondition.STOPPED}).live


def test_input_is_open_until_it_is_disposed_or_rejected() -> None:
    assert mission_input().open
    for closed in (InputDisposition.DISPOSED, InputDisposition.REJECTED):
        assert not mission_input().model_copy(update={"disposition": closed}).open
    assert mission_input().model_copy(update={"disposition": InputDisposition.BLOCKED}).open


def test_control_is_fenced_to_the_epoch_it_targets() -> None:
    assert mission_control().fenced_epoch == 2


def test_a_decision_request_is_blocked_only_by_a_provably_lost_dependency() -> None:
    request = mission_decision_request()
    assert not request.blocked
    for state in (DependencyState.PENDING, DependencyState.SATISFIED):
        assert not request.model_copy(
            update={"dependencies": (MissionDependency(ref="x", state=state),)}
        ).blocked
    for state in (DependencyState.FAILED, DependencyState.UNAVAILABLE):
        assert request.model_copy(
            update={"dependencies": (MissionDependency(ref="x", state=state),)}
        ).blocked


def test_commit_ref_kinds_name_the_core_owned_sources() -> None:
    assert {kind.value for kind in CommitRefKind} == {"ledger", "decision", "entry"}


def test_a_rejected_receipt_needs_an_error_and_a_committed_one_forbids_it() -> None:
    with pytest.raises(ValidationError):
        SubmitReceipt(message_id=new_ulid(), status=SubmitStatus.REJECTED)
    with pytest.raises(ValidationError):
        SubmitReceipt(
            message_id=new_ulid(),
            status=SubmitStatus.COMMITTED,
            error=MissionError(code=MissionErrorCode.NOT_READY, explanation="no"),
        )


def test_a_record_only_accepts_a_payload_its_own_kind_permits() -> None:
    """The body of a durable send intent is opaque JSON, but the hash and kind are not."""
    raw: dict[str, Any] = mission_outbox().model_dump()
    raw["kind"] = "telepathy"
    with pytest.raises(ValidationError):
        parse_mission_record(keys.outbox_key(ULID_C), raw)
