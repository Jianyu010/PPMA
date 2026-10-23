"""Host inbound mission transport (handoff §14-§16): typed routing, dedupe, no fabrication.

The bridge is the Host's ``MissionGateway``/``TaskSnapshotReader``. These tests pin the four things
it may do — authenticate the sender namespace, validate the wire message as a typed mission message,
dedupe against the Core's durable receipt, and hand it to the Core on the missions lane — and the
things it must never do: compute a receipt, accept on a lane failure, or answer a refusal itself.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta

import pytest

from ppma.common.mission_protocol import (
    ControlOperation,
    MissionErrorCode,
    MissionProtocolError,
    MissionToCore,
    SnapshotRead,
    SnapshotReadStatus,
    SubmitReceipt,
    SubmitStatus,
    body_digest,
    error_of,
    rejected_submit,
)
from ppma.core.commit import Applied
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, DecisionKind
from ppma.core.triggers import (
    BACKGROUND,
    MISSIONS,
    EventTrigger,
    MissionMessageTrigger,
    Profile,
    Trigger,
)
from ppma.runtime.lanes import Lane
from ppma.runtime.mission_bridge import (
    LaneTriggerSink,
    MissionBridge,
    build_mission_bridge,
    mission_lane_profile,
    sender_key_of,
)
from ppma_contracts.envelope import Message
from ppma_contracts.ids import new_ulid
from tests.mission_contract import fixtures
from tests.runtime.helpers import event
from tests.runtime.manual_clock import ManualClock

_TASK = "01JGF7V3B6Q0K3M5N7P9R1T2V4"
_LATER = timedelta(minutes=1)
_SPACE = fixtures.SPACE


def _status() -> MissionToCore:
    """One valid ``execution.status`` from the pinned attempt of ``_TASK``."""
    pair = fixtures.binding()
    return fixtures.execution_status(
        dispatch_id=pair.dispatch_id,
        attempt_id=pair.attempt_id,
        task_id=_TASK,
    )


class FakeCore:
    """The Core reads the bridge is allowed: the durable receipt record and snapshot reads."""

    def __init__(self) -> None:
        self.receipts: dict[tuple[str, str], SubmitReceipt] = {}
        self.digests: dict[tuple[str, str], str] = {}
        self.receipt_calls: list[tuple[str, str, str]] = []
        self.snapshot_calls: list[tuple[str, str, int | None]] = []
        self.snapshot = SnapshotRead(status=SnapshotReadStatus.NOT_FOUND)

    async def mission_receipt(
        self, space: str, message_id: str, *, sender_key: str, body_hash: str | None = None
    ) -> SubmitReceipt | None:
        """Answer from the committed record, as the Core does: a changed body is a conflict."""
        self.receipt_calls.append((space, message_id, sender_key))
        recorded = self.receipts.get((space, message_id))
        if recorded is None:
            return None
        stored = self.digests.get((space, message_id))
        if body_hash is not None and stored is not None and body_hash != stored:
            return rejected_submit(
                message_id,
                error_of(
                    MissionErrorCode.IDEMPOTENCY_CONFLICT,
                    "the same id was already answered with different content",
                ),
            )
        return recorded

    async def get_mission_snapshot(
        self, space: str, task_id: str, *, min_revision: int | None = None
    ) -> SnapshotRead:
        self.snapshot_calls.append((space, task_id, min_revision))
        return self.snapshot


class FakeSink:
    """The missions lane stand-in: records triggers, and can fail or commit on demand."""

    def __init__(
        self,
        core: FakeCore,
        *,
        fail: Exception | None = None,
        receipt: SubmitReceipt | None = None,
    ) -> None:
        self.queued: list[tuple[str, MissionToCore]] = []
        self._core = core
        self._fail = fail
        self._receipt = receipt

    def queue(self, space: str, message: MissionToCore) -> Awaitable[None]:
        self.queued.append((space, message))
        return self._run(space, message)

    async def _run(self, space: str, message: MissionToCore) -> None:
        if self._fail is not None:
            raise self._fail
        if self._receipt is not None:
            self._core.receipts[(space, message.message_id)] = self._receipt
            self._core.digests[(space, message.message_id)] = body_digest(message)


def _bridge(
    core: FakeCore,
    sink: FakeSink,
    clock: ManualClock,
    *,
    space: str | None = None,
    polls: int = 1,
) -> MissionBridge:
    """A bridge with one receipt poll: the receipt is already committed or it is not."""
    return MissionBridge(
        core, sink, clock=clock.now, wait=clock.sleep, receipt_polls=polls, space=space
    )


def _handled(decision_id: str) -> Handled:
    """The smallest settled ``Handled`` a lane worker can return."""
    return Handled(
        decision=ActivationDecision(
            decision_id=decision_id, kind=DecisionKind.NOOP, rationale="test", basis=()
        ),
        applied=Applied(version=1, commands=(), events=()),
    )


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock()


# ---------------------------------------------------------------- typed routing (§16)


def test_the_missions_lane_profile_covers_only_a_mission_message() -> None:
    """A mission message gets its own lane; nothing else is claimed by the missions profile."""
    trigger = MissionMessageTrigger(space=_SPACE, message=_status())
    assert mission_lane_profile(trigger) is MISSIONS

    other = EventTrigger(space=_SPACE, seq=1, message=event(_SPACE, "notes.page_saved"))
    assert mission_lane_profile(other) is None


def test_a_message_that_needs_an_engine_never_shares_the_missions_lane() -> None:
    """``mission.report`` needs the Ingestor, so its trigger is not model-free (§16).

    The missions lane exists so that a stop confirmation or a route commit never waits behind a
    model. A report has to be reviewed by an engine, so parking it there would undo exactly that.
    """
    pair = fixtures.binding()
    report = fixtures.mission_report(
        task_id=_TASK, dispatch_id=pair.dispatch_id, attempt_id=pair.attempt_id
    )
    assert mission_lane_profile(MissionMessageTrigger(space=_SPACE, message=report)) is BACKGROUND

    status = MissionMessageTrigger(space=_SPACE, message=_status())
    assert mission_lane_profile(status) is MISSIONS


@pytest.mark.anyio
async def test_the_sink_puts_each_message_on_the_lane_its_own_work_needs() -> None:
    """The sink picks the lane per message: two lanes, two kinds of work, no shared queue."""
    seen: dict[str, list[str]] = {MISSIONS.name: [], BACKGROUND.name: []}

    def lane(name: str, profile: Profile) -> Lane:
        async def handler(
            trigger: Trigger,
            ignored: Profile,
            on_delta: Callable[[str], Awaitable[None]] | None,
        ) -> Handled:
            assert isinstance(trigger, MissionMessageTrigger)
            seen[name].append(trigger.message.type)
            return _handled(trigger.message.message_id)

        return Lane(name, profile, 1, handler)

    lanes = {profile.name: lane(profile.name, profile) for profile in (MISSIONS, BACKGROUND)}
    for each in lanes.values():
        await each.start()
    try:
        sink = LaneTriggerSink(lanes)
        status = _status()
        await sink.queue(_SPACE, status)
        pair = fixtures.binding()
        report = fixtures.mission_report(
            task_id=_TASK, dispatch_id=pair.dispatch_id, attempt_id=pair.attempt_id
        )
        await sink.queue(_SPACE, report)
    finally:
        for each in lanes.values():
            await each.stop()

    assert seen[MISSIONS.name] == ["execution.status"]
    assert seen[BACKGROUND.name] == ["mission.report"]


def test_the_sender_namespace_is_derived_from_the_message_task() -> None:
    """The namespace the Core re-verifies is the task's, never one a sender names for itself."""
    assert sender_key_of(_TASK) == f"task:{_TASK}"


# ---------------------------------------------------------------- the happy path (§9, §14.3)


@pytest.mark.anyio
async def test_a_valid_message_is_queued_on_the_missions_lane_and_read_back(
    clock: ManualClock,
) -> None:
    """The receipt is the Core's own durable record, read back — never computed here."""
    core = FakeCore()
    message = _status()
    committed = SubmitReceipt(
        message_id=message.message_id, status=SubmitStatus.COMMITTED, commit_ref="commit-1"
    )
    sink = FakeSink(core, receipt=committed)
    bridge = build_mission_bridge(core, sink, clock=clock.now)

    answer = await bridge.submit(message)

    assert answer.status is SubmitStatus.COMMITTED
    assert answer.commit_ref == "commit-1"
    assert answer.duplicate is False
    assert sink.queued[0][1] is message, "the typed message reaches the lane, not a re-parse"
    assert {call[2] for call in core.receipt_calls} == {f"task:{message.task_id}"}
    assert core.receipt_calls[0][:2] == (message.space, message.message_id)


@pytest.mark.anyio
async def test_a_valid_raw_envelope_is_parsed_and_queued(clock: ManualClock) -> None:
    """``submit_raw`` parses the wire body into the typed message the lane receives."""
    core = FakeCore()
    message = _status()
    raw = message.model_dump(mode="json")
    sink = FakeSink(
        core,
        receipt=SubmitReceipt(message_id=message.message_id, status=SubmitStatus.RECORDED),
    )
    bridge = _bridge(core, sink, clock)

    answer = await bridge.submit_raw(raw)

    assert answer.status is SubmitStatus.RECORDED
    assert sink.queued[0][1] == message


# ---------------------------------------------------------------- dedupe and refusals (§15)


@pytest.mark.anyio
async def test_a_replayed_envelope_is_a_duplicate_without_a_second_queue(
    clock: ManualClock,
) -> None:
    """A transport retry that reuses the id and body is idempotent: no second queue, no commit."""
    core = FakeCore()
    message = _status()
    core.receipts[(message.space, message.message_id)] = SubmitReceipt(
        message_id=message.message_id, status=SubmitStatus.COMMITTED, commit_ref="commit-1"
    )
    sink = FakeSink(core)
    bridge = _bridge(core, sink, clock)

    answer = await bridge.submit(message)

    assert answer.duplicate is True
    assert answer.status is SubmitStatus.COMMITTED
    assert sink.queued == [], "a replay that already has a receipt is never queued again"


@pytest.mark.anyio
async def test_the_same_id_with_a_different_body_is_answered_as_a_conflict(
    clock: ManualClock,
) -> None:
    """An id is answered once: reusing it for other content is a conflict, not a duplicate."""
    core = FakeCore()
    message = _status()
    committed = SubmitReceipt(
        message_id=message.message_id, status=SubmitStatus.COMMITTED, commit_ref="commit-1"
    )
    sink = FakeSink(core, receipt=committed)
    bridge = _bridge(core, sink, clock)
    assert (await bridge.submit(message)).status is SubmitStatus.COMMITTED

    altered = message.model_copy(update={"occurred_at": message.occurred_at + _LATER})
    answer = await bridge.submit(altered)

    assert answer.status is SubmitStatus.REJECTED
    assert answer.error is not None
    assert answer.error.code is MissionErrorCode.IDEMPOTENCY_CONFLICT
    assert answer.commit_ref is None, "the first answer is the only one there is"
    assert answer.duplicate is False, "a conflict is not the original answering itself"
    assert len(sink.queued) == 1, "a conflicted id is never queued a second time"


@pytest.mark.anyio
async def test_a_settled_lane_without_a_committed_receipt_is_recorded_not_approved(
    clock: ManualClock,
) -> None:
    """Durable pending is ``recorded``; it is never reported as a committed change."""
    core = FakeCore()
    sink = FakeSink(core)
    bridge = _bridge(core, sink, clock)

    answer = await bridge.submit(_status())

    assert answer.status is SubmitStatus.RECORDED
    assert len(sink.queued) == 1


@pytest.mark.anyio
async def test_a_lane_failure_is_a_retryable_refusal_never_an_acceptance(
    clock: ManualClock,
) -> None:
    """Transport failure yields a structured refusal the sender may retry, not a success."""
    core = FakeCore()
    sink = FakeSink(core, fail=RuntimeError("the missions lane is down"))
    bridge = _bridge(core, sink, clock)

    answer = await bridge.submit(_status())

    assert answer.status is SubmitStatus.REJECTED
    assert answer.error is not None
    assert answer.error.code is MissionErrorCode.TEMPORARILY_UNAVAILABLE
    assert answer.error.retryable is True
    assert core.receipts == {}, "a transport failure never plants a receipt"


@pytest.mark.anyio
async def test_a_bound_bridge_refuses_another_space_without_queueing(clock: ManualClock) -> None:
    """A bridge bound to one space refuses a foreign one before the lane is touched."""
    core = FakeCore()
    sink = FakeSink(core)
    bridge = _bridge(core, sink, clock, space=_SPACE)

    answer = await bridge.submit(_status().model_copy(update={"space": "someone-else"}))

    assert answer.status is SubmitStatus.REJECTED
    assert answer.error is not None
    assert answer.error.code is MissionErrorCode.SCOPE_DENIED
    assert sink.queued == []
    assert core.receipts == {}


# ---------------------------------------------------------------- raw validation (§6)


@pytest.mark.anyio
async def test_an_invalid_body_is_rejected_for_its_usable_id(clock: ManualClock) -> None:
    """A body that does not validate is a terminal rejection keyed to the message id."""
    core = FakeCore()
    sink = FakeSink(core)
    bridge = _bridge(core, sink, clock)
    raw = _status().model_dump(mode="json")
    del raw["payload"]

    answer = await bridge.submit_raw(raw)

    assert answer.status is SubmitStatus.REJECTED
    assert answer.message_id == raw["message_id"]
    assert answer.error is not None
    assert answer.error.code is MissionErrorCode.INVALID_MESSAGE
    assert sink.queued == []
    assert core.receipts == {}


@pytest.mark.anyio
async def test_an_unknown_type_is_typed_not_flattened(clock: ManualClock) -> None:
    """``unknown_type`` is decided before model validation, so it is never ``invalid_message``."""
    core = FakeCore()
    bridge = _bridge(core, FakeSink(core), clock)

    answer = await bridge.submit_raw({"type": "missions.telemetry", "message_id": new_ulid()})

    assert answer.error is not None
    assert answer.error.code is MissionErrorCode.UNKNOWN_TYPE


@pytest.mark.anyio
async def test_an_unsupported_version_is_refused_before_the_lane(clock: ManualClock) -> None:
    """A wrong protocol version is its own code and never reaches the missions lane."""
    core = FakeCore()
    sink = FakeSink(core)
    bridge = _bridge(core, sink, clock)
    raw = _status().model_dump(mode="json")
    raw["protocol_version"] = "9.9"

    answer = await bridge.submit_raw(raw)

    assert answer.error is not None
    assert answer.error.code is MissionErrorCode.UNSUPPORTED_VERSION
    assert sink.queued == []


@pytest.mark.anyio
async def test_a_core_bound_type_is_not_accepted_as_inbound(clock: ManualClock) -> None:
    """The Host's inbound gateway takes the Missions -> Core direction only."""
    core = FakeCore()
    sink = FakeSink(core)
    bridge = _bridge(core, sink, clock)
    raw = fixtures.task_control(task_id=_TASK, operation=ControlOperation.REVOKE).model_dump(
        mode="json"
    )

    answer = await bridge.submit_raw(raw)

    assert answer.error is not None
    assert answer.error.code is MissionErrorCode.UNKNOWN_TYPE
    assert sink.queued == []


@pytest.mark.anyio
async def test_a_raw_body_without_a_usable_id_raises(clock: ManualClock) -> None:
    """There is nothing to key an idempotency record on: a fabricated success is forbidden."""
    bridge = _bridge(FakeCore(), FakeSink(FakeCore()), clock)

    with pytest.raises(MissionProtocolError) as raised:
        await bridge.submit_raw({"type": "missions.telemetry"})

    assert raised.value.error.code is MissionErrorCode.UNKNOWN_TYPE


# ---------------------------------------------------------------- snapshot reads (§9)


@pytest.mark.anyio
async def test_a_snapshot_read_is_delegated_to_the_core(clock: ManualClock) -> None:
    """The bridge never reads Storage: it delegates the authorized read and passes the floor."""
    core = FakeCore()
    core.snapshot = SnapshotRead(
        status=SnapshotReadStatus.READY, snapshot=fixtures.snapshot(task_id=_TASK)
    )
    bridge = _bridge(core, FakeSink(core), clock)

    read = await bridge.get_snapshot(_SPACE, _TASK, min_revision=5)

    assert read.status is SnapshotReadStatus.READY
    assert core.snapshot_calls == [(_SPACE, _TASK, 5)]


@pytest.mark.anyio
async def test_a_snapshot_read_from_another_space_never_reaches_the_core(
    clock: ManualClock,
) -> None:
    """A foreign space is denied at the boundary, before any committed read happens."""
    core = FakeCore()
    bridge = _bridge(core, FakeSink(core), clock, space=_SPACE)

    read = await bridge.get_snapshot("someone-else", _TASK)

    assert read.status is SnapshotReadStatus.DENIED
    assert read.error is not None
    assert read.error.code is MissionErrorCode.SCOPE_DENIED
    assert core.snapshot_calls == []


@pytest.mark.anyio
async def test_a_snapshot_read_without_a_task_id_is_denied(clock: ManualClock) -> None:
    """A read that names no task is a structured refusal, not an empty success."""
    core = FakeCore()
    bridge = _bridge(core, FakeSink(core), clock)

    read = await bridge.get_snapshot(_SPACE, "")

    assert read.status is SnapshotReadStatus.DENIED
    assert read.error is not None
    assert read.error.code is MissionErrorCode.TASK_NOT_FOUND
    assert core.snapshot_calls == []


# ---------------------------------------------------------------- the doorbell fan-out (§14.2)


def _recorded(message: MissionToCore, *, app_type: str | None = None) -> Message:
    """The app message one envelope is recorded as: type on the envelope, body in the payload."""
    body = message.model_dump(mode="json")
    payload = {key: value for key, value in body.items() if key not in {"type", "space"}}
    return event(
        _SPACE,
        app_type or message.type,
        payload=payload,
        message_id=message.message_id,
    )


@pytest.mark.anyio
async def test_a_recorded_envelope_is_fanned_out_once_and_a_replay_is_not(
    clock: ManualClock,
) -> None:
    """The doorbell hook accepts an envelope once; an already-receipted replay is not re-queued."""
    core = FakeCore()
    message = _status()
    sink = FakeSink(
        core,
        receipt=SubmitReceipt(
            message_id=message.message_id, status=SubmitStatus.COMMITTED, commit_ref="commit-1"
        ),
    )
    bridge = _bridge(core, sink, clock)
    recorded = _recorded(message)

    bridge.ingest_recorded(_SPACE, recorded, 80)
    assert bridge.recorded == 1
    await bridge.drain_pending()

    assert [queued.message_id for _, queued in sink.queued] == [message.message_id]
    assert sink.queued[0][1].space == _SPACE, "the space is the argument, not the payload"
    assert sink.queued[0][1] == message

    bridge.ingest_recorded(_SPACE, recorded, 80)
    await bridge.drain_pending()

    assert bridge.recorded == 2
    assert len(sink.queued) == 1, "the durable receipt makes the replay idempotent"


@pytest.mark.anyio
async def test_a_payload_key_cannot_override_the_hosts_own_keys(clock: ManualClock) -> None:
    """A recorded body carrying transport keys is data: the Host's keys are written last (§14.1)."""
    core = FakeCore()
    legitimate = _status()
    sink = FakeSink(core)
    bridge = _bridge(core, sink, clock)
    hostile = {
        **legitimate.model_dump(mode="json"),
        "type": "task.control",
        "message_id": new_ulid(),
        "space": "another-space",
    }
    recorded = event(_SPACE, legitimate.type, payload=hostile, message_id=legitimate.message_id)

    bridge.ingest_recorded(_SPACE, recorded, 15)
    await bridge.drain_pending()

    assert [queued.message_id for _, queued in sink.queued] == [legitimate.message_id]
    assert sink.queued[0][1] == legitimate, "the body cannot rename or refile the message"


@pytest.mark.anyio
async def test_a_recorded_non_mission_message_is_left_untouched(clock: ManualClock) -> None:
    """An ordinary app event is not a mission envelope and is not fanned out."""
    core = FakeCore()
    sink = FakeSink(core)
    bridge = _bridge(core, sink, clock)

    bridge.ingest_recorded(_SPACE, event(_SPACE, "notes.page_saved"), 12)
    await bridge.drain_pending()

    assert bridge.recorded == 0
    assert sink.queued == []


@pytest.mark.anyio
async def test_a_recorded_core_bound_type_is_not_taken_as_inbound(clock: ManualClock) -> None:
    """A Core -> Missions type recorded as an app message is not inbound traffic."""
    core = FakeCore()
    sink = FakeSink(core)
    bridge = _bridge(core, sink, clock)

    bridge.ingest_recorded(_SPACE, event(_SPACE, "task.control"), 13)
    await bridge.drain_pending()

    assert bridge.recorded == 0
    assert sink.queued == []


@pytest.mark.anyio
async def test_a_recorded_envelope_that_does_not_parse_never_blocks_the_doorbell(
    clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """The hook is synchronous and never raises: the ledger keeps the fact and the Core the key."""
    core = FakeCore()
    sink = FakeSink(core)
    bridge = _bridge(core, sink, clock)
    broken = event(_SPACE, "execution.status", payload={"garbage": True}, message_id=new_ulid())

    with caplog.at_level(logging.WARNING):
        bridge.ingest_recorded(_SPACE, broken, 14)
        await bridge.drain_pending()

    assert bridge.recorded == 1
    assert sink.queued == []
    assert "rejected" in caplog.text
