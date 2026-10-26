"""P: protocol, identity and receipt contract cases (doc §21.2).

P01 round-trips every documented type; P02 rejects malformed envelopes, half pairs, bad ULIDs,
naive/non-UTC times and unknown fields as ``invalid_message``; P03 separates
``unsupported_version`` and ``unknown_type`` from ``invalid_message``. Every case parses a raw
wire dict, so a rejection can only be a parse result: there is no state, send or model call to
observe here, and the Core-side tests repeat these types through a handler that counts them.
"""

import json
from typing import Any

import pytest
from pydantic import ValidationError

from ppma.common.mission_protocol import (
    ContentKind,
    ContentRef,
    ControlOperation,
    DeliveryReceipt,
    DeliveryStatus,
    MissionErrorCode,
    MissionMessage,
    MissionProtocolError,
    MissionToCore,
    RouteOperation,
    RouteRequestPayload,
    RouteResultPayload,
    RouteState,
    SnapshotRead,
    SnapshotReadStatus,
    SubmitReceipt,
    SubmitStatus,
    TaskControlPayload,
    error_of,
    parse_mission_message,
    parse_mission_to_core,
)
from ppma_contracts.ids import new_ulid
from tests.mission_contract import fixtures


def _raw(message: MissionMessage) -> dict[str, Any]:
    """The wire form of ``message`` as a mutable dict."""
    raw: dict[str, Any] = json.loads(message.model_dump_json())
    return raw


# ---------------------------------------------------------------- P01


@pytest.mark.parametrize("sample", fixtures.SAMPLES)
def test_p01_every_to_core_type_round_trips(sample: MissionToCore) -> None:
    """P01: a legal typed message survives JSON round-trip with no field or ref lost."""
    raw = _raw(sample)
    parsed = parse_mission_message(raw)
    assert isinstance(parsed, MissionToCore)
    assert parsed == sample
    assert parsed.model_dump(mode="json") == raw


def test_p01_core_to_mission_types_round_trip() -> None:
    """P01: the four outbound types round-trip too, including labels and refs."""
    task_id = new_ulid()
    event_id = new_ulid()
    samples = (
        fixtures.task_control(
            task_id=task_id,
            operation=ControlOperation.PAUSE,
            dispatch_id=new_ulid(),
            attempt_id=new_ulid(),
        ),
        fixtures.task_snapshot_message(task_id=task_id),
        fixtures.route_result(task_id=task_id, request_message_id=new_ulid()),
        fixtures.event_input(task_id=task_id, event_id=event_id),
        fixtures.event_input(
            task_id=task_id,
            event_id=new_ulid(),
            dispatch_id=new_ulid(),
            attempt_id=new_ulid(),
        ),
    )
    for sample in samples:
        assert parse_mission_message(_raw(sample)) == sample


def test_p01_pair_and_task_scoped_distinctions() -> None:
    """P01: execution-scoped types carry a pair; task-scoped ones never do."""
    pair = (new_ulid(), new_ulid())
    to_core = fixtures.execution_status(dispatch_id=pair[0], attempt_id=pair[1], task_id=new_ulid())
    assert to_core.dispatch_id == pair[0]
    assert to_core.attempt_id == pair[1]
    task_scoped = fixtures.route_request()
    assert task_scoped.dispatch_id is None
    assert task_scoped.attempt_id is None
    revoke = fixtures.task_control(task_id=new_ulid(), operation=ControlOperation.REVOKE)
    assert revoke.dispatch_id is None
    assert revoke.attempt_id is None
    queued = fixtures.event_input(task_id=new_ulid(), event_id=new_ulid())
    assert queued.dispatch_id is None
    live = fixtures.event_input(
        task_id=new_ulid(), event_id=new_ulid(), dispatch_id=new_ulid(), attempt_id=new_ulid()
    )
    assert live.dispatch_id is not None


# ---------------------------------------------------------------- P02


def _mutate(message: MissionToCore, **changes: Any) -> dict[str, Any]:
    raw = _raw(message)
    raw.update(changes)
    return raw


def _payload(message: MissionToCore, **changes: Any) -> dict[str, Any]:
    raw = _raw(message)
    raw["payload"].update(changes)
    return raw


def test_p02_half_pair_is_invalid() -> None:
    """P02: a lone dispatch_id or attempt_id cannot reach a handler."""
    paired = fixtures.execution_status(
        dispatch_id=new_ulid(), attempt_id=new_ulid(), task_id=new_ulid()
    )
    raw = _mutate(paired, attempt_id=None)
    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_message(raw)
    assert caught.value.error.code is MissionErrorCode.INVALID_MESSAGE

    raw = _mutate(fixtures.route_request(), dispatch_id=new_ulid(), attempt_id=None)
    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_message(raw)
    assert caught.value.error.code is MissionErrorCode.INVALID_MESSAGE


def test_p02_negative_revision_and_epoch_are_invalid() -> None:
    """P02: revisions and epochs are non-negative."""
    for changes in ({"task_revision": -1}, {"owner_epoch": -3}):
        with pytest.raises(MissionProtocolError) as caught:
            parse_mission_message(_mutate(fixtures.route_request(), **changes))
        assert caught.value.error.code is MissionErrorCode.INVALID_MESSAGE


def test_p02_naive_or_non_utc_time_is_invalid() -> None:
    """P02: ``occurred_at`` must be timezone-aware UTC."""
    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_message(_mutate(fixtures.route_request(), occurred_at="2026-10-22T12:00:00"))
    assert caught.value.error.code is MissionErrorCode.INVALID_MESSAGE

    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_message(
            _mutate(fixtures.route_request(), occurred_at="2026-10-22T12:00:00+08:00")
        )
    assert caught.value.error.code is MissionErrorCode.INVALID_MESSAGE


def test_p02_bad_ulid_is_invalid() -> None:
    """P02: message ids, task ids and correlation ids are ULIDs."""
    for changes in (
        {"message_id": "not-a-ulid"},
        {"task_id": "01M5HSQ9ZKTM3J4SZ5JZ19KWEI"},
        {"correlation_id": "1234"},
    ):
        with pytest.raises(MissionProtocolError) as caught:
            parse_mission_message(_mutate(fixtures.route_request(), **changes))
        assert caught.value.error.code is MissionErrorCode.INVALID_MESSAGE


def test_p02_unknown_payload_field_is_invalid() -> None:
    """P02: an unknown field is not silently treated as authority."""
    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_message(_payload(fixtures.route_request(), matcher_override="everything"))
    assert caught.value.error.code is MissionErrorCode.INVALID_MESSAGE

    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_message(_mutate(fixtures.route_request(), granted=True))
    assert caught.value.error.code is MissionErrorCode.INVALID_MESSAGE


def test_p02_duplicate_causation_ids_are_invalid() -> None:
    """P02: ``causation_event_ids`` is an ordered unique list."""
    event_id = new_ulid()
    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_message(
            _mutate(fixtures.route_request(), causation_event_ids=[event_id, event_id])
        )
    assert caught.value.error.code is MissionErrorCode.INVALID_MESSAGE


def test_p02_operation_shapes_are_enforced() -> None:
    """P02: install needs a matcher, retire needs a route id, backfill needs both bounds."""
    with pytest.raises(ValidationError):
        RouteRequestPayload(scope_id="S1", operation=RouteOperation.INSTALL, reason="x")
    with pytest.raises(ValidationError):
        RouteRequestPayload(scope_id="S1", operation=RouteOperation.RETIRE, reason="x")
    with pytest.raises(ValidationError):
        RouteRequestPayload(
            scope_id="S1",
            operation=RouteOperation.RETIRE,
            route_id="R1",
            reason="x",
            backfill_start_sequence=3,
        )


def test_p02_content_ref_requires_its_value() -> None:
    """P02: a typed content reference carries text or a ref, never neither."""
    with pytest.raises(ValidationError):
        ContentRef(kind=ContentKind.TEXT, ref="files://x")
    with pytest.raises(ValidationError):
        ContentRef(kind=ContentKind.URI, text="inline")


def test_p02_route_result_shapes() -> None:
    """P02: a committed route result carries id/revision/boundary; a rejection carries none."""
    with pytest.raises(ValidationError):
        RouteResultPayload(request_message_id=new_ulid(), scope_id="S1", state=RouteState.COMMITTED)
    with pytest.raises(ValidationError):
        RouteResultPayload(
            request_message_id=new_ulid(),
            scope_id="S1",
            state=RouteState.REJECTED,
            route_id="R1",
            route_revision=1,
        )


def test_p02_task_control_shapes() -> None:
    """P02: only update carries a whitelisted spec change."""
    with pytest.raises(ValidationError):
        TaskControlPayload(operation="update", control_id="c", commit_ref="r")
    with pytest.raises(ValidationError):
        TaskControlPayload(
            operation="start", control_id="c", commit_ref="r", spec={"budget_usd": 1}
        )


# ---------------------------------------------------------------- P03


def test_p03_unsupported_version() -> None:
    """P03: a wrong protocol version is ``unsupported_version``, not a generic error."""
    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_message(_mutate(fixtures.route_request(), protocol_version="0.2"))
    assert caught.value.error.code is MissionErrorCode.UNSUPPORTED_VERSION
    assert caught.value.error.retryable is False


def test_p03_unknown_type() -> None:
    """P03: an unknown discriminator is ``unknown_type``, never a status or a success."""
    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_message(_mutate(fixtures.route_request(), type="route.install"))
    assert caught.value.error.code is MissionErrorCode.UNKNOWN_TYPE

    raw = _raw(fixtures.task_snapshot_message(task_id=new_ulid()))
    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_to_core(raw)
    assert caught.value.error.code is MissionErrorCode.UNKNOWN_TYPE


def test_p03_rejections_never_echo_the_payload() -> None:
    """P03: a safe explanation never repeats the offending input."""
    secret = "sk-should-never-be-echoed"
    with pytest.raises(MissionProtocolError) as caught:
        parse_mission_message(_mutate(fixtures.route_request(), space=secret, unknown=1))
    assert secret not in caught.value.error.explanation


# ---------------------------------------------------------------- receipts


def test_submit_receipt_shape() -> None:
    """§5/P05: a rejection carries a structured error; an acceptance does not."""
    error = error_of(MissionErrorCode.SCOPE_DENIED, "outside the committed scope")
    receipt = SubmitReceipt(
        message_id=new_ulid(), status=SubmitStatus.RECORDED, error=None, duplicate=False
    )
    assert receipt.status is SubmitStatus.RECORDED
    with pytest.raises(ValidationError):
        SubmitReceipt(message_id=new_ulid(), status=SubmitStatus.REJECTED)
    rejected = SubmitReceipt(message_id=new_ulid(), status=SubmitStatus.REJECTED, error=error)
    assert rejected.error is not None
    assert rejected.error.retryable is False
    recorded = SubmitReceipt(
        message_id=new_ulid(),
        status=SubmitStatus.RECORDED,
        error=error_of(MissionErrorCode.AUTHORIZATION_REQUIRED, "needs a renewed grant"),
    )
    assert recorded.error is not None
    assert recorded.error.code is MissionErrorCode.AUTHORIZATION_REQUIRED


def test_delivery_receipt_shape() -> None:
    """§5: received is only inbox receipt."""
    with pytest.raises(ValidationError):
        DeliveryReceipt(message_id=new_ulid(), status=DeliveryStatus.REJECTED)
    receipt = DeliveryReceipt(
        message_id=new_ulid(),
        status=DeliveryStatus.RECEIVED,
        delivery_key="input-1",
        duplicate=True,
    )
    assert receipt.status is DeliveryStatus.RECEIVED
    assert receipt.duplicate


def test_snapshot_read_shape() -> None:
    """§5/P07: ready always carries the snapshot; not_ready/denied explain themselves."""
    with pytest.raises(ValidationError):
        SnapshotRead(status=SnapshotReadStatus.READY)
    with pytest.raises(ValidationError):
        SnapshotRead(status=SnapshotReadStatus.NOT_READY)
    read = SnapshotRead(status=SnapshotReadStatus.READY, snapshot=fixtures.snapshot())
    assert read.snapshot is not None
    assert (
        SnapshotRead(
            status=SnapshotReadStatus.NOT_READY,
            error=error_of(MissionErrorCode.NOT_READY, "revision 9 is not committed yet"),
        ).status
        is SnapshotReadStatus.NOT_READY
    )


def test_retryability_follows_the_code_table() -> None:
    """§6: pending/transient codes are retryable, terminal refusals are not."""
    assert error_of(MissionErrorCode.NOT_READY, "later").retryable is True
    assert error_of(MissionErrorCode.TEMPORARILY_UNAVAILABLE, "later").retryable is True
    assert error_of(MissionErrorCode.IDEMPOTENCY_CONFLICT, "no").retryable is False
    assert error_of(MissionErrorCode.STALE_ATTEMPT, "no").retryable is False
