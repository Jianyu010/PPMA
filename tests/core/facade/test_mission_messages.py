"""Core handles one inbound mission message per ``handle`` (handoff 2026-10-22 §16).

These tests drive ``MissionMessages`` against the in-memory adapter triple and the real
``Committer``, so a message exercises the same path production takes: authorize the sender, apply
only what the message is entitled to, and record the durable receipt in the SAME commit. The
acceptance cases they cover are the I group of §21.7, plus the snapshot and receipt reads of §5.

The point of most of them is a negative: a status line is not a new fact (I04), a delivery ACK is
not processing (I08), a request still waiting on something is recorded rather than decided (I06),
and none of it asks a model or needs an engine (I10).
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.common.mission_protocol import (
    AttemptDisposition,
    ContentKind,
    ContentRef,
    ControlOperation,
    ControlResultPayload,
    ControlResultValue,
    DecisionRequestPayload,
    ExecutionCondition,
    ExecutionStatusPayload,
    InputPhase,
    InputProgressPayload,
    MatchClause,
    MissionErrorCode,
    MissionMatcher,
    MissionReportPayload,
    MissionToCore,
    MissionTransportError,
    RouteOperation,
    RouteRequestPayload,
    RouteState,
    SnapshotReadStatus,
    SubmitStatus,
    TaskLifecycle,
    body_digest,
)
from ppma.core.commit import Committer, MissionCommitted
from ppma.core.core import Handled
from ppma.core.decisions import DecisionKind
from ppma.core.facade.mission_messages import MissionMessages, sender_key
from ppma.core.mission_control import inputs, keys
from ppma.core.mission_control.models import (
    ControlState,
    DecisionStatus,
    DependencyState,
    MissionAttempt,
    MissionControl,
    MissionDecisionRequest,
    MissionInput,
    MissionInputAttempt,
    MissionRecord,
    MissionResourceLock,
    MissionRoute,
    MissionScope,
    MissionTask,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.triggers import MissionMessageTrigger
from ppma.storage.adapters.memory import in_memory_storage
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from tests.mission_contract import fixtures

AT = datetime(2026, 10, 22, 12, 0, 0, tzinfo=UTC)
SPACE = "me"
TASK_ID = new_ulid()
DISPATCH_ID = new_ulid()
ATTEMPT_ID = new_ulid()
CONTROL_ID = new_ulid()
CONTROL_MESSAGE_ID = new_ulid()
SCOPE_ID = "scope-calendar"
OTHER_TASK_ID = new_ulid()
OTHER_ATTEMPT_ID = new_ulid()
SECOND_ATTEMPT_ID = new_ulid()


def _now() -> datetime:
    return AT


def _matcher(
    *, app: str = "calendar", event_type: str = "calendar.event.created"
) -> MissionMatcher:
    return MissionMatcher(clauses=(MatchClause(app=app, event_type=event_type),))


class Harness:
    """The in-memory adapter triple with the real committer and one committed task."""

    def __init__(self) -> None:
        ledger, state, boundary = in_memory_storage(clock=_now)
        self.ledger = ledger
        self.state = state
        self.boundary = boundary
        self.committer = Committer(ledger, state, clock=_now, boundary=boundary)
        self.ids = iter(new_ulid() for _ in range(10_000))
        self.messages = MissionMessages(
            self.committer,
            state,
            ids=lambda: next(self.ids),
            clock=_now,
        )

    async def seed(self, *records: MissionRecord) -> None:
        """Commit the records a later message is authorized against."""
        await self.committer.commit_mission(
            SPACE, MissionCommit(records=tuple(records)), trigger="test.seed"
        )

    async def task(self, **overrides: object) -> MissionTask:
        """A committed task row, bound to a live attempt when ``overrides`` asks for one."""
        fields: dict[str, object] = {
            "task_id": TASK_ID,
            "space": SPACE,
            "work_key": "thesis",
            "worker_key": "worker-1",
            "partition": "p1",
            "task_revision": 0,
            "owner_epoch": 0,
            "lifecycle": TaskLifecycle.RUNNING,
            "execution": ExecutionCondition.RUNNING,
            "created_at": AT,
            "updated_at": AT,
        }
        fields.update(overrides)
        return MissionTask(**fields)

    async def attempt(self, **overrides: object) -> MissionAttempt:
        """A committed attempt row for the bound dispatch."""
        fields: dict[str, object] = {
            "attempt_id": ATTEMPT_ID,
            "task_id": TASK_ID,
            "dispatch_id": DISPATCH_ID,
            "owner_epoch": 0,
            "condition": ExecutionCondition.RUNNING,
            "status_sequence": 1,
            "start_revision": 0,
            "created_at": AT,
        }
        fields.update(overrides)
        return MissionAttempt(**fields)

    async def handle(self, message: MissionToCore) -> Handled:
        return await self.messages.handle(
            MissionMessageTrigger(space=message.space, message=message)
        )

    async def stored(self, key: str, *, space: str = SPACE) -> dict[str, Any]:
        """One committed record's body; a missing record fails the test, it is not ``None``."""
        found = await self.state.get(space, key)
        assert found is not None, f"{key} was never committed"
        return dict(found.value)

    async def absent(self, key: str, *, space: str = SPACE) -> bool:
        """Whether nothing is committed under ``key``, for absence assertions."""
        return await self.state.get(space, key) is None

    async def keys(self) -> tuple[str, ...]:
        return tuple(stored.key for stored in await self.state.list(SPACE))


def _needs_pair(payload: object) -> bool:
    """Whether the wire format requires the target dispatch/attempt pair for ``payload``."""
    if isinstance(payload, ExecutionStatusPayload):
        return True
    if isinstance(payload, InputProgressPayload):
        return True
    if isinstance(payload, ControlResultPayload):
        return not payload.attempts
    return False


def _message(
    payload: object,
    *,
    task_id: str = TASK_ID,
    owner_epoch: int = 0,
    task_revision: int = 0,
    attempt_id: str | None = None,
    dispatch_id: str | None = None,
    space: str = SPACE,
) -> MissionToCore:
    """One inbound envelope carrying ``payload``, with the pair only when it is asked for."""
    if attempt_id is None and dispatch_id is None and _needs_pair(payload):
        attempt_id, dispatch_id = ATTEMPT_ID, DISPATCH_ID
    return MissionToCore(
        message_id=new_ulid(),
        space=space,
        task_id=task_id,
        owner_epoch=owner_epoch,
        task_revision=task_revision,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        occurred_at=AT,
        type=payload.type,  # type: ignore[attr-defined]
        payload=payload,
    )


def _status(
    sequence: int = 2, *, status: ExecutionCondition = ExecutionCondition.RUNNING
) -> object:
    return ExecutionStatusPayload(status=status, status_sequence=sequence)


def _event() -> Message:
    """One ledger event, so an installed route has a real boundary to start at."""
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="calendar.event.created",
        space=SPACE,
        source=Source(app="calendar", app_version="0.1.0"),
        occurred_at=AT,
        payload={},
    )


def _run(coroutine: object) -> object:
    return asyncio.run(coroutine)  # type: ignore[arg-type]


# ------------------------------------------------------------------ receipts and idempotency


def test_a_first_message_is_committed_and_its_receipt_is_readable() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(_status(), attempt_id=ATTEMPT_ID, dispatch_id=DISPATCH_ID)
        await harness.handle(message)
        receipt = await harness.messages.receipt(
            SPACE, message.message_id, sender_key=sender_key(TASK_ID)
        )
        assert receipt is not None
        assert receipt.status is SubmitStatus.COMMITTED
        assert receipt.task_revision == 0

    _run(scenario())


def test_a_duplicate_message_returns_the_recorded_receipt_without_a_second_commit() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(_status(), attempt_id=ATTEMPT_ID, dispatch_id=DISPATCH_ID)
        await harness.handle(message)
        settled = await harness.state.version(SPACE)
        again = await harness.handle(message)
        # A resend answers from what was committed, so the space does not move at all.
        assert await harness.state.version(SPACE) == settled
        assert again.applied.version == settled
        assert again.decision.kind is DecisionKind.NOOP
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded is not None

    _run(scenario())


def test_the_same_id_with_a_different_body_is_a_conflict_and_the_first_receipt_stands() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(_status(2), attempt_id=ATTEMPT_ID, dispatch_id=DISPATCH_ID)
        await harness.handle(message)
        key = keys.receipt_key(sender_key(TASK_ID), message.message_id)
        recorded = await harness.stored(key)
        settled = await harness.state.version(SPACE)

        altered = message.model_copy(
            update={"occurred_at": message.occurred_at + timedelta(minutes=1)}
        )
        conflict = await harness.messages.receipt(
            SPACE,
            message.message_id,
            sender_key=sender_key(TASK_ID),
            body_hash=body_digest(altered),
        )

        # The id was answered once, so other content under it is a conflict, and answering it
        # commits nothing: 原记录不改, the first receipt is still the receipt (§9.1, §21 P06).
        assert conflict is not None
        assert conflict.status is SubmitStatus.REJECTED
        assert conflict.error is not None
        assert conflict.error.code is MissionErrorCode.IDEMPOTENCY_CONFLICT
        assert await harness.stored(key) == recorded
        assert await harness.state.version(SPACE) == settled

        # The same body is still the message that was answered, and reads back as committed.
        same = await harness.messages.receipt(
            SPACE,
            message.message_id,
            sender_key=sender_key(TASK_ID),
            body_hash=body_digest(message),
        )
        assert same is not None
        assert same.status is SubmitStatus.COMMITTED
        assert same.commit_ref == conflict.commit_ref

    _run(scenario())


def test_an_unknown_task_is_refused_and_the_refusal_is_recorded() -> None:
    harness = Harness()

    async def scenario() -> None:
        message = _message(_status())
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded is not None
        assert recorded["receipt"]["status"] == SubmitStatus.REJECTED.value

    _run(scenario())


def test_a_refusal_is_not_read_as_an_answered_task() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(_status(1), attempt_id=ATTEMPT_ID, dispatch_id=DISPATCH_ID)
        first = await harness.handle(message)
        # A stale sequence is refused, and the refusal is durable rather than lost.
        stale = _message(_status(0), attempt_id=ATTEMPT_ID, dispatch_id=DISPATCH_ID)
        await harness.handle(stale)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), stale.message_id))
        assert recorded is not None
        assert recorded["receipt"]["status"] == SubmitStatus.REJECTED.value
        assert first.decision.kind is DecisionKind.NOOP

    _run(scenario())


# ------------------------------------------------------------------ I04: status is telemetry


def test_i04_a_status_updates_the_attempt_and_never_commits_a_belief() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(
            _status(3, status=ExecutionCondition.WAITING),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
        )
        handled = await harness.handle(message)
        # Nothing was issued: no command, no dispatch, no state delta beyond the mission records.
        assert handled.decision.kind is DecisionKind.NOOP
        assert handled.decision.commands == ()
        assert handled.dispatches() == ()
        assert handled.applied.events == ()
        assert all(key.startswith("mission_") for key in await harness.keys())
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["condition"] == ExecutionCondition.WAITING.value
        assert attempt["status_sequence"] == 3

    _run(scenario())


def test_a_status_from_a_foreign_epoch_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(
            _status(3),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
            owner_epoch=7,
        )
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "stale_owner"

    _run(scenario())


def test_a_status_out_of_order_is_refused_rather_than_applied_backwards() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt(status_sequence=5))
        message = _message(_status(4), attempt_id=ATTEMPT_ID, dispatch_id=DISPATCH_ID)
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "stale_attempt"
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["status_sequence"] == 5

    _run(scenario())


def test_a_late_status_cannot_reopen_an_attempt_that_stopped() -> None:
    """An attempt that stopped does not come back; a later status may only restate it (F18).

    The reopen was not cosmetic: a paused task's resume waits until its bound attempt is known to
    be over, so a stale ``running`` status silently blocked the resume forever (§13.2 L02).
    """
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(
                condition=ExecutionCondition.STOPPED, status_sequence=2, stop_confirmed_at=AT
            ),
        )
        message = _message(_status(3))
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded is not None, "every status is answered, even the one that is refused"

        error = recorded["error"]
        assert error is not None, "a reopening status is refused, not accepted"
        assert error["code"] == "stale_attempt"
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["condition"] == ExecutionCondition.STOPPED.value
        assert attempt["status_sequence"] == 2, "the refused status moved nothing"

        restated = _message(_status(4, status=ExecutionCondition.STOPPED))
        await harness.handle(restated)
        again = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert again["status_sequence"] == 4, "restating the same end is still evidence"

    _run(scenario())


# ------------------------------------------------------------------ I08: ACK is not processing


def test_i08_an_acknowledgement_alone_does_not_advance_an_input() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        delivery = keys.input_attempt_key(keys.input_key("input-1", "event"), "binding-1")
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-1", "event"),
                task_id=TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                send_message_id=new_ulid(),
                created_at=AT,
            )
        )
        message = _message(
            InputProgressPayload(delivery_keys=(delivery,), phase=InputPhase.RECEIVED)
        )
        await harness.handle(message)
        recorded = await harness.stored(delivery)
        # The ACK was accepted, and the input is still where it was.
        assert recorded["phase"] == InputPhase.RECEIVED.value
        assert recorded["processed_at"] is None

    _run(scenario())


def test_i08_verified_processing_evidence_advances_the_input() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        delivery = keys.input_attempt_key(keys.input_key("input-2", "event"), "binding-1")
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-2", "event"),
                task_id=TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                send_message_id=new_ulid(),
                created_at=AT,
            )
        )
        message = _message(
            InputProgressPayload(delivery_keys=(delivery,), phase=InputPhase.PROCESSED)
        )
        await harness.handle(message)
        recorded = await harness.stored(delivery)
        assert recorded["phase"] == InputPhase.PROCESSED.value
        assert recorded["processed_at"] is not None

    _run(scenario())


def test_a_processed_claim_on_the_logical_input_is_refused_not_silently_dropped() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        logical = keys.input_record_key(TASK_ID, "input-3", "event")
        await harness.seed(
            MissionInput(
                task_id=TASK_ID,
                event_id="input-3",
                ledger_seq=1,
                phase=InputPhase.PROCESSING,
                registered_at=AT,
                updated_at=AT,
            )
        )
        message = _message(
            InputProgressPayload(
                delivery_keys=(logical,),
                phase=InputPhase.PROCESSED,
                evidence_refs=(ContentRef(kind=ContentKind.URI, ref="file:///out/report.md"),),
            )
        )
        await harness.handle(message)
        # §11 keeps the claim, its evidence and the accepted verdict on
        # `mission_input_attempts/…`; `mission_inputs/…` carries only the logical input's status,
        # so a PROCESSED claim naming it has nowhere to keep the proof. Dropping the evidence was
        # the old behaviour: the status moved and the record looked processed with no evidence.
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == MissionErrorCode.INVALID_MESSAGE.value
        input_record = await harness.stored(logical)
        assert input_record["phase"] == InputPhase.PROCESSING.value

    _run(scenario())


def test_an_accepted_attempt_settles_the_logical_input_it_was_assigned() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        logical = keys.input_record_key(TASK_ID, "input-4", "event")
        assigned = keys.input_attempt_key(keys.input_key("input-4", "event"), "binding-1")
        await harness.seed(
            MissionInput(
                task_id=TASK_ID,
                event_id="input-4",
                ledger_seq=1,
                phase=InputPhase.PROCESSING,
                registered_at=AT,
                updated_at=AT,
            )
        )
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-4", "event"),
                task_id=TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                send_message_id=new_ulid(),
                created_at=AT,
            )
        )
        message = _message(
            InputProgressPayload(
                delivery_keys=(assigned,),
                phase=InputPhase.PROCESSED,
                evidence_refs=(ContentRef(kind=ContentKind.URI, ref="file:///out/report.md"),),
            )
        )
        await harness.handle(message)
        # §11 gives the claim and its evidence to the assignment's record, and §321 gives the
        # logical input its queue and processing status. The assignment is the only record a
        # processed claim may name, so if settling stopped there the logical input could never
        # leave the pending set: it would be counted as backlog forever (§247).
        recorded = await harness.stored(logical)
        assert recorded["phase"] == InputPhase.PROCESSED.value
        assert recorded["updated_at"] is not None
        attempt = await harness.stored(assigned)
        assert attempt["evidence_refs"][0]["ref"] == "file:///out/report.md"
        read = await harness.messages.get_snapshot(SPACE, TASK_ID)
        assert read.status is SnapshotReadStatus.READY, "the task is committed, so it is readable"
        assert read.snapshot is not None
        assert read.snapshot.pending_count == 0
        assert read.snapshot.pending_oldest_at is None
        assert read.snapshot.backlog is False

    _run(scenario())


def test_a_failed_attempt_leaves_the_logical_input_still_owed() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        logical = keys.input_record_key(TASK_ID, "input-5", "event")
        assigned = keys.input_attempt_key(keys.input_key("input-5", "event"), "binding-1")
        await harness.seed(
            MissionInput(
                task_id=TASK_ID,
                event_id="input-5",
                ledger_seq=1,
                phase=InputPhase.PROCESSING,
                registered_at=AT,
                updated_at=AT,
            )
        )
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-5", "event"),
                task_id=TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                send_message_id=new_ulid(),
                created_at=AT,
            )
        )
        message = _message(InputProgressPayload(delivery_keys=(assigned,), phase=InputPhase.FAILED))
        await harness.handle(message)
        # A failed assignment is not a verdict on the input: the work is still owed and a retry
        # re-opens it, so settling it here would hide real backlog (§247, §487).
        recorded = await harness.stored(logical)
        assert recorded["phase"] == InputPhase.PROCESSING.value
        read = await harness.messages.get_snapshot(SPACE, TASK_ID)
        assert read.snapshot is not None
        assert read.snapshot.pending_count == 1, "the input is still owed, so it is still pending"

    _run(scenario())


def test_an_already_processed_assignment_still_settles_its_logical_input() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        logical = keys.input_record_key(TASK_ID, "input-15", "event")
        assigned = keys.input_attempt_key(keys.input_key("input-15", "event"), "binding-1")
        await harness.seed(
            MissionInput(
                task_id=TASK_ID,
                event_id="input-15",
                ledger_seq=1,
                phase=InputPhase.RECEIVED,
                registered_at=AT,
                updated_at=AT,
            )
        )
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-15", "event"),
                task_id=TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                send_message_id=new_ulid(),
                phase=InputPhase.PROCESSED,
                processed_at=AT,
                created_at=AT,
            )
        )
        message = _message(
            InputProgressPayload(delivery_keys=(assigned,), phase=InputPhase.PROCESSED)
        )
        await harness.handle(message)
        # A processed assignment is terminal, so the resent claim changes no phase of its own: the
        # claim may have landed before the logical record existed, or before settlement existed. If
        # settlement only ran on a transition, no message could ever clear that input, and the
        # snapshot would report a finished input as owed for the task's life (§247, §487).
        recorded = await harness.stored(logical)
        assert recorded["phase"] == InputPhase.PROCESSED.value
        read = await harness.messages.get_snapshot(SPACE, TASK_ID)
        assert read.snapshot is not None
        assert read.snapshot.pending_count == 0
        assert read.snapshot.backlog is False

    _run(scenario())


def test_a_resettled_input_wins_over_the_reports_own_stale_phase() -> None:
    """One message may name the logical input and the assignment that already accepted it.

    The report's own phase is the older word: the assignment is processed, so the settlement is the
    further verdict and must not lose to the report's `processing` by the order of delivery keys.
    """
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        logical = keys.input_record_key(TASK_ID, "input-16", "event")
        assigned = keys.input_attempt_key(keys.input_key("input-16", "event"), "binding-1")
        await harness.seed(
            MissionInput(
                task_id=TASK_ID,
                event_id="input-16",
                ledger_seq=1,
                phase=InputPhase.RECEIVED,
                registered_at=AT,
                updated_at=AT,
            )
        )
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-16", "event"),
                task_id=TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                send_message_id=new_ulid(),
                phase=InputPhase.PROCESSED,
                processed_at=AT,
                created_at=AT,
            )
        )
        message = _message(
            InputProgressPayload(
                delivery_keys=(assigned, logical),
                phase=InputPhase.PROCESSING,
            )
        )
        await harness.handle(message)
        recorded = await harness.stored(logical)
        assert recorded["phase"] == InputPhase.PROCESSED.value
        read = await harness.messages.get_snapshot(SPACE, TASK_ID)
        assert read.snapshot is not None
        assert read.snapshot.pending_count == 0

    _run(scenario())


def test_one_report_settling_two_assignments_of_one_input_commits_once() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        logical = keys.input_record_key(TASK_ID, "input-6", "event")
        first = keys.input_attempt_key(keys.input_key("input-6", "event"), "binding-1")
        second = keys.input_attempt_key(keys.input_key("input-6", "event"), "binding-2")
        await harness.seed(
            MissionInput(
                task_id=TASK_ID,
                event_id="input-6",
                ledger_seq=1,
                phase=InputPhase.PROCESSING,
                registered_at=AT,
                updated_at=AT,
            )
        )
        for binding in ("binding-1", "binding-2"):
            await harness.seed(
                MissionInputAttempt(
                    input_key=keys.input_key("input-6", "event"),
                    task_id=TASK_ID,
                    binding=binding,
                    owner_epoch=0,
                    dispatch_id=DISPATCH_ID,
                    attempt_id=ATTEMPT_ID,
                    send_message_id=new_ulid(),
                    created_at=AT,
                )
            )
        message = _message(
            InputProgressPayload(delivery_keys=(first, second), phase=InputPhase.PROCESSED)
        )
        await harness.handle(message)
        # A retried input has more than one binding (§322), and settling each one writes the same
        # logical record. A plan that wrote that key twice would be refused outright ("its order
        # would matter"), so the settlement has to collapse into one write.
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert not recorded.get("error"), recorded.get("error")
        settled = await harness.stored(logical)
        assert settled["phase"] == InputPhase.PROCESSED.value
        read = await harness.messages.get_snapshot(SPACE, TASK_ID)
        assert read.snapshot is not None
        assert read.snapshot.pending_count == 0

    _run(scenario())


def test_evidence_at_the_logical_input_is_refused_rather_than_dropped() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        logical = keys.input_record_key(TASK_ID, "input-7", "event")
        await harness.seed(
            MissionInput(
                task_id=TASK_ID,
                event_id="input-7",
                ledger_seq=1,
                phase=InputPhase.RECEIVED,
                registered_at=AT,
                updated_at=AT,
            )
        )
        message = _message(
            InputProgressPayload(
                delivery_keys=(logical,),
                phase=InputPhase.PROCESSING,
                evidence_refs=(ContentRef(kind=ContentKind.URI, ref="file:///out/partial.md"),),
            )
        )
        await harness.handle(message)
        # §322 keeps a claim's evidence on `mission_input_attempts/…`; §321 gives the logical
        # record its queue and processing status only, so `_advanced` has nowhere to put the
        # evidence. Accepting the claim would move the phase and lose the proof silently, which
        # is the loss the processed guard closes — the same loss for the phases that used to be
        # let through. The status stays reachable: without evidence it still advances.
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == MissionErrorCode.INVALID_MESSAGE.value
        input_record = await harness.stored(logical)
        assert input_record["phase"] == InputPhase.RECEIVED.value, "the refused claim moved it"

    _run(scenario())


def test_the_same_status_without_evidence_still_advances_the_logical_input() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        logical = keys.input_record_key(TASK_ID, "input-8", "event")
        await harness.seed(
            MissionInput(
                task_id=TASK_ID,
                event_id="input-8",
                ledger_seq=1,
                phase=InputPhase.RECEIVED,
                registered_at=AT,
                updated_at=AT,
            )
        )
        message = _message(
            InputProgressPayload(delivery_keys=(logical,), phase=InputPhase.PROCESSING)
        )
        await harness.handle(message)
        # Refusing the evidence must not refuse the status: an unassigned input's processing
        # claim is still what §247 records on the logical input, and it carries no proof to lose.
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert not recorded.get("error"), recorded.get("error")
        input_record = await harness.stored(logical)
        assert input_record["phase"] == InputPhase.PROCESSING.value

    _run(scenario())


def test_evidence_at_the_logical_input_is_kept_when_the_same_report_names_its_assignment() -> None:
    """One report may settle both records; the evidence then has a home on the assignment (§322).

    The logical record is still named, which is what a sender that knows one input by both of its
    keys does. Refusing the whole report because of that would drop a claim whose proof the same
    message carries, so the guard defers to the assignment.
    """
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        logical = keys.input_record_key(TASK_ID, "input-13", "event")
        delivery = keys.input_attempt_key(keys.input_key("input-13", "event"), "binding-1")
        await harness.seed(
            MissionInput(
                task_id=TASK_ID,
                event_id="input-13",
                ledger_seq=1,
                phase=InputPhase.RECEIVED,
                registered_at=AT,
                updated_at=AT,
            )
        )
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-13", "event"),
                task_id=TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                send_message_id=new_ulid(),
                created_at=AT,
            )
        )
        evidence = (ContentRef(kind=ContentKind.URI, ref="file:///out/partial.md"),)
        message = _message(
            InputProgressPayload(
                delivery_keys=(logical, delivery),
                phase=InputPhase.PROCESSING,
                evidence_refs=evidence,
            )
        )
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert not recorded.get("error"), recorded.get("error")
        attempt_record = await harness.stored(delivery)
        assert [ref["ref"] for ref in attempt_record["evidence_refs"]] == [
            "file:///out/partial.md"
        ], "the evidence the report carried was kept"
        input_record = await harness.stored(logical)
        assert input_record["phase"] == InputPhase.PROCESSING.value

    _run(scenario())


def test_an_acknowledgement_with_evidence_at_the_logical_input_changes_nothing() -> None:
    """An ACK moves no phase, so there is no claim to lose: refusing it would only drop the ACK."""
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        logical = keys.input_record_key(TASK_ID, "input-14", "event")
        await harness.seed(
            MissionInput(
                task_id=TASK_ID,
                event_id="input-14",
                ledger_seq=1,
                phase=InputPhase.RECEIVED,
                registered_at=AT,
                updated_at=AT,
            )
        )
        message = _message(
            InputProgressPayload(
                delivery_keys=(logical,),
                phase=InputPhase.RECEIVED,
                evidence_refs=(ContentRef(kind=ContentKind.URI, ref="file:///out/partial.md"),),
            )
        )
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert not recorded.get("error"), recorded.get("error")
        input_record = await harness.stored(logical)
        assert input_record["phase"] == InputPhase.RECEIVED.value

    _run(scenario())


def test_a_progress_report_for_no_known_input_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task())
        message = _message(
            InputProgressPayload(
                delivery_keys=("mission_delivery/nothing",), phase=InputPhase.PROCESSING
            )
        )
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["receipt"]["status"] == SubmitStatus.REJECTED.value

    _run(scenario())


# ------------------------------------------------------------------ I05/I06: decision requests


def test_i06_a_request_waiting_on_an_unmet_reference_is_recorded_not_decided() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task())
        message = _message(
            DecisionRequestPayload(
                request_id="request-1",
                question="may I file the chapter?",
                requires_commits=("ledger:42",),
            )
        )
        await harness.handle(message)
        # No model was consulted and nothing was decided: the obligation is durable instead.
        assert message.message_id is not None
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["receipt"]["status"] == SubmitStatus.RECORDED.value
        request = await harness.stored(keys.decision_request_key("request-1"))
        assert request is not None
        assert request["status"] == DecisionStatus.RECORDED.value
        assert request["dependencies"][0]["state"] == DependencyState.PENDING.value
        assert request["blocked_reason"] is not None

    _run(scenario())


def test_i05_a_forged_reference_fails_its_dependency() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task())
        message = _message(
            DecisionRequestPayload(
                request_id="request-2",
                question="may I proceed?",
                requires_commits=("cassette:42",),
            )
        )
        await harness.handle(message)
        request = await harness.stored(keys.decision_request_key("request-2"))
        # A scheme Core does not own is a routing error, never a maybe-that-arrives.
        assert request["dependencies"][0]["state"] == DependencyState.UNAVAILABLE.value

    _run(scenario())


def test_a_request_id_cannot_be_rebound_to_a_different_question() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task())
        first = _message(DecisionRequestPayload(request_id="request-3", question="first wording?"))
        second = _message(
            DecisionRequestPayload(request_id="request-3", question="second wording?")
        )
        await harness.handle(first)
        created_at = (await harness.stored(keys.decision_request_key("request-3")))["created_at"]
        await harness.handle(second)
        rejected = await harness.messages.receipt(
            SPACE, second.message_id, sender_key="task:" + second.task_id
        )
        assert rejected is not None
        assert rejected.status is SubmitStatus.REJECTED
        # The original question is immutable under its correlated request identity.
        request = await harness.stored(keys.decision_request_key("request-3"))
        assert request["question"] == "first wording?"
        assert request["created_at"] == created_at

    _run(scenario())


def test_a_resubmitted_resolved_request_keeps_its_resolution() -> None:
    """F17: a resolved obligation is not reopened as READY with an already-fired wake."""
    harness = Harness()

    async def scenario() -> None:
        task = await harness.task()
        resolved = MissionDecisionRequest(
            request_id="request-resolved",
            task_id=TASK_ID,
            owner_epoch=0,
            task_revision=0,
            question="may I file the chapter?",
            status=DecisionStatus.RESOLVED,
            wake_ref="mission/wake-1",
            resolution_ref="decision:dec-1",
            created_at=AT,
            updated_at=AT,
        )
        await harness.seed(task, resolved)
        message = _message(
            DecisionRequestPayload(
                request_id="request-resolved", question="may I file the chapter?"
            )
        )
        await harness.handle(message)
        request = await harness.stored(keys.decision_request_key("request-resolved"))
        assert request["status"] == DecisionStatus.RESOLVED.value
        assert request["resolution_ref"] == "decision:dec-1"
        assert request["wake_ref"] == "mission/wake-1"

    _run(scenario())


# ------------------------------------------------------------------ route grants


def _scope(*, historical: bool = False, expires_at: datetime | None = None) -> MissionScope:
    return MissionScope(
        scope_id=SCOPE_ID,
        task_id=TASK_ID,
        owner_epoch=0,
        matcher=_matcher(),
        granted_decision_id=new_ulid(),
        historical=historical,
        expires_at=expires_at,
        created_at=AT,
    )


def test_a_route_inside_the_grant_installs_at_the_committed_boundary() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), _scope())
        await harness.ledger.append(
            SPACE,
            _event(),
        )
        message = _message(
            RouteRequestPayload(
                scope_id=SCOPE_ID,
                operation=RouteOperation.INSTALL,
                matcher=_matcher(),
                reason="watch calendar",
            )
        )
        await harness.handle(message)
        routes = [
            value
            for key in await harness.keys()
            for value in [await harness.stored(key)]
            if isinstance(value, dict) and value.get("route_id")
        ]
        assert routes, "the install was refused"
        route = routes[0]
        assert route["state"] == RouteState.INSTALLED.value
        # The route starts at the boundary the commit fixed, never at a value read beforehand.
        assert route["start_sequence"] == 1

    _run(scenario())


def test_a_route_outside_the_grant_is_refused_rather_than_narrowed() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), _scope())
        message = _message(
            RouteRequestPayload(
                scope_id=SCOPE_ID,
                operation=RouteOperation.INSTALL,
                matcher=_matcher(app="gmail", event_type="gmail.message.received"),
                reason="watch mail",
            )
        )
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        # OUT_OF_SCOPE is never merged into a grant: nothing is installed at all.
        assert recorded["error"]["code"] == "scope_denied"
        assert not any(key.startswith("mission_routes") for key in await harness.keys())

    _run(scenario())


def test_a_route_for_an_unknown_scope_is_denied() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task())
        message = _message(
            RouteRequestPayload(
                scope_id="scope-unknown",
                operation=RouteOperation.INSTALL,
                matcher=_matcher(),
                reason="watch calendar",
            )
        )
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "scope_denied"

    _run(scenario())


def test_retiring_a_committed_route_records_why() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), _scope())
        route = MissionRoute(
            route_id="route-1",
            task_id=TASK_ID,
            scope_id=SCOPE_ID,
            owner_epoch=0,
            route_revision=0,
            matcher=_matcher(),
            reason="watch calendar",
            state=RouteState.INSTALLED,
            start_sequence=1,
            installed_at=AT,
            created_at=AT,
        )
        await harness.seed(route)
        message = _message(
            RouteRequestPayload(
                scope_id=SCOPE_ID,
                operation=RouteOperation.RETIRE,
                route_id="route-1",
                reason="no longer needed",
            )
        )
        await harness.handle(message)
        retired = await harness.stored(keys.route_key("route-1"))
        assert retired["state"] == RouteState.RETIRED.value
        assert retired["retired_cause"] == "no longer needed"

    _run(scenario())


def test_an_install_that_names_no_expiry_inherits_the_grants_bound() -> None:
    harness = Harness()

    async def scenario() -> None:
        grant_expiry = AT + timedelta(hours=2)
        await harness.seed(await harness.task(), _scope(expires_at=grant_expiry))
        await harness.ledger.append(SPACE, _event())
        message = _message(
            RouteRequestPayload(
                scope_id=SCOPE_ID,
                operation=RouteOperation.INSTALL,
                route_id="route-1",
                matcher=_matcher(),
                reason="watch calendar",
            )
        )
        await harness.handle(message)
        route = await harness.stored(keys.route_key("route-1"))
        # A route never outlives the grant that authorized it: omitting `requested_expiry` must
        # not make it perpetual, or delivery continues after the authorization lapsed (§10.1).
        assert datetime.fromisoformat(route["expires_at"]) == grant_expiry

    _run(scenario())


def test_retiring_a_route_still_works_after_its_grant_expired() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), _scope(expires_at=AT - timedelta(hours=1)))
        route = MissionRoute(
            route_id="route-1",
            task_id=TASK_ID,
            scope_id=SCOPE_ID,
            owner_epoch=0,
            route_revision=0,
            matcher=_matcher(),
            reason="watch calendar",
            state=RouteState.INSTALLED,
            start_sequence=1,
            expires_at=AT - timedelta(hours=1),
            installed_at=AT - timedelta(hours=2),
            created_at=AT - timedelta(hours=2),
        )
        await harness.seed(route)
        message = _message(
            RouteRequestPayload(
                scope_id=SCOPE_ID,
                operation=RouteOperation.RETIRE,
                route_id="route-1",
                reason="no longer needed",
            )
        )
        await harness.handle(message)
        # Withdrawing a subscription only removes work, so it stays available after the grant that
        # created the route has lapsed; refusing it would leave a route nobody can retire.
        retired = await harness.stored(keys.route_key("route-1"))
        assert retired["state"] == RouteState.RETIRED.value
        assert retired["retired_cause"] == "no longer needed"

    _run(scenario())


def _retirable_route(
    *, owner_epoch: int = 0, state: RouteState = RouteState.INSTALLED
) -> MissionRoute:
    """One committed route of this task, still delivering unless ``state`` says otherwise."""
    return MissionRoute(
        route_id="route-1",
        task_id=TASK_ID,
        scope_id=SCOPE_ID,
        owner_epoch=owner_epoch,
        route_revision=0,
        matcher=_matcher(),
        reason="watch calendar",
        state=state,
        start_sequence=1,
        installed_at=AT,
        retired_at=AT if state is RouteState.RETIRED else None,
        retired_cause="owner revoke" if state is RouteState.RETIRED else None,
        created_at=AT,
    )


def _retire(reason: str = "no longer needed", *, owner_epoch: int = 0) -> MissionToCore:
    """One retire request for this task's only route, stamped with ``owner_epoch``."""
    return _message(
        RouteRequestPayload(
            scope_id=SCOPE_ID,
            operation=RouteOperation.RETIRE,
            route_id="route-1",
            reason=reason,
        ),
        owner_epoch=owner_epoch,
    )


def test_an_old_epoch_cannot_retire_the_route_its_successor_relies_on() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(owner_epoch=1, task_revision=1), _scope(), _retirable_route()
        )
        message = _retire()
        await harness.handle(message)

        # The task is owned by epoch 1, so a retire stamped with the epoch it left would end the
        # subscription the current owner still relies on (§10.1, ADR-0044 §6.1, #1152).
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "stale_owner"
        route = await harness.stored(keys.route_key("route-1"))
        assert route["state"] == RouteState.INSTALLED.value
        assert route["retired_cause"] is None

    _run(scenario())


def test_the_current_owner_may_retire_a_route_committed_in_an_older_epoch() -> None:
    harness = Harness()

    async def scenario() -> None:
        # The route was committed under epoch 0 and the owner has since reattached at epoch 1:
        # inheriting the task's routes is the point of reattaching, so the fence is the sender's
        # epoch rather than the route's own commit epoch (§10.1, #1152).
        await harness.seed(
            await harness.task(owner_epoch=1, task_revision=1), _scope(), _retirable_route()
        )
        await harness.handle(_retire(owner_epoch=1))
        route = await harness.stored(keys.route_key("route-1"))
        assert route["state"] == RouteState.RETIRED.value
        assert route["retired_cause"] == "no longer needed"

    _run(scenario())


def test_a_second_retire_does_not_rewrite_why_a_route_went_away() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(), _scope(), _retirable_route(state=RouteState.RETIRED)
        )
        message = _retire("cleanup")
        await harness.handle(message)

        # The cause records what ended the subscription, so a later retire may not replace
        # "owner revoke" with its own reason and hide why delivery stopped (#1152).
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        route = await harness.stored(keys.route_key("route-1"))
        assert route["state"] == RouteState.RETIRED.value
        assert route["retired_cause"] == "owner revoke"

    _run(scenario())


# ------------------------------------------------------------------ control results


def _control(**overrides: object) -> MissionControl:
    fields: dict[str, object] = {
        "control_id": CONTROL_ID,
        "message_id": CONTROL_MESSAGE_ID,
        "task_id": TASK_ID,
        "operation": ControlOperation.REVOKE,
        "request_revision": 0,
        "current_epoch": 0,
        "target_epoch": 0,
        "commit_ref": "ledger:1",
        "created_at": AT,
        "updated_at": AT,
    }
    fields.update(overrides)
    return MissionControl(**fields)


def test_a_stop_results_are_recorded_for_their_own_attempt() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt(), _control())
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
            ),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
        )
        await harness.handle(message)
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] == ControlState.STOPPED.value

    _run(scenario())


def test_i08_applied_is_not_a_confirmed_stop() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt(), _control())
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.APPLIED,
            ),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
        )
        await harness.handle(message)
        control = await harness.stored(keys.control_key(CONTROL_ID))
        # The control arrived; that is not the same as the stop having taken effect.
        assert control["state"] == ControlState.APPLIED.value
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["stop_confirmed_at"] is None

    _run(scenario())


def test_a_result_for_an_unknown_control_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(
            ControlResultPayload(
                control_message_id=new_ulid(),
                result=ControlResultValue.STOPPED,
            ),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
        )
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "reference_unavailable"

    _run(scenario())


def _disposition(
    attempt_id: str,
    *,
    dispatch_id: str = DISPATCH_ID,
    result: ControlResultValue = ControlResultValue.STOPPED,
) -> AttemptDisposition:
    """One attempt's outcome inside a result, as a sender reports it."""
    return AttemptDisposition(dispatch_id=dispatch_id, attempt_id=attempt_id, disposition=result)


def test_a_control_result_cannot_reach_another_tasks_attempt() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            await harness.task(task_id=OTHER_TASK_ID, work_key="another task"),
            await harness.attempt(attempt_id=OTHER_ATTEMPT_ID, task_id=OTHER_TASK_ID),
            _control(),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(OTHER_ATTEMPT_ID),),
            )
        )
        await harness.handle(message)

        # A receipt is filed under this task's sender namespace, so it may not reach another
        # task's execution: that attempt is not addressable from here (§12.1).
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "reference_unavailable"
        foreign = await harness.stored(keys.attempt_key(OTHER_ATTEMPT_ID))
        assert foreign["stop_confirmed_at"] is None
        assert foreign["condition"] == ExecutionCondition.RUNNING.value
        # Nor may the refusal still record the stop the message claimed.
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] != ControlState.STOPPED.value

    _run(scenario())


def test_a_control_result_for_a_different_dispatch_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt(), _control())
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID, dispatch_id=new_ulid()),),
            )
        )
        await harness.handle(message)

        # The attempt ran under one dispatch; a result carrying another cannot describe it.
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "stale_attempt"
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["stop_confirmed_at"] is None

    _run(scenario())


def test_a_revoke_is_not_confirmed_by_an_attempt_it_did_not_name() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            await harness.attempt(attempt_id=SECOND_ATTEMPT_ID),
            _control(target_attempts=(ATTEMPT_ID,)),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(SECOND_ATTEMPT_ID),),
            )
        )
        await harness.handle(message)

        # The control named ATTEMPT_ID, so a report about a different attempt of the same task
        # answers for nothing: the named attempt is left unresolved (§13.2).
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "stale_attempt"
        task = await harness.stored(keys.task_key(TASK_ID))
        assert task["lifecycle"] == TaskLifecycle.RUNNING.value
        named = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert named["stop_confirmed_at"] is None

    _run(scenario())


def test_a_revoke_naming_its_attempt_is_confirmed_by_that_attempt() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            _control(target_attempts=(ATTEMPT_ID,)),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID),),
            )
        )
        await harness.handle(message)

        # Every attempt the control named is terminal, so the revoke is confirmed.
        named = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert named["stop_confirmed_at"] == AT.isoformat().replace("+00:00", "Z")
        task = await harness.stored(keys.task_key(TASK_ID))
        assert task["lifecycle"] == TaskLifecycle.REVOKED.value
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] == ControlState.STOPPED.value

    _run(scenario())


def test_a_result_stamped_with_the_epoch_the_owner_moved_to_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(owner_epoch=1, task_revision=1),
            await harness.attempt(owner_epoch=0),
            _control(current_epoch=1, target_epoch=0, target_attempts=(ATTEMPT_ID,)),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID),),
            ),
            owner_epoch=1,
            task_revision=1,
        )
        await harness.handle(message)

        # The control fenced epoch 0. A result stamped with epoch 1 describes whatever runs after
        # the revoke, not the attempt the revoke stopped, so it may not confirm that stop: a
        # result echoes the fenced epoch and never the one the owner moved on to (§6.1, #1152).
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "stale_owner"
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["stop_confirmed_at"] is None
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] == ControlState.COMMITTED.value

    _run(scenario())


def test_a_second_result_cannot_rewrite_a_control_that_already_resolved() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            await harness.attempt(attempt_id=SECOND_ATTEMPT_ID),
            _control(),
        )
        await harness.handle(
            _message(
                ControlResultPayload(
                    control_message_id=CONTROL_MESSAGE_ID,
                    result=ControlResultValue.STOPPED,
                    attempts=(_disposition(ATTEMPT_ID),),
                )
            )
        )
        resolved = await harness.stored(keys.control_key(CONTROL_ID))
        assert resolved["state"] == ControlState.STOPPED.value

        # A control answers once. A later result naming an attempt the control never targeted
        # would otherwise resolve it again, regress the state it reached and replace the
        # dispositions it resolved on, leaving the record claiming an answer the task never
        # gave: the stop belongs on that attempt, not on a control that is done (§6.1, #1152).
        second = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(SECOND_ATTEMPT_ID),),
            )
        )
        await harness.handle(second)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), second.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] == ControlState.STOPPED.value
        assert [item["attempt_id"] for item in control["dispositions"]] == [ATTEMPT_ID]
        other = await harness.stored(keys.attempt_key(SECOND_ATTEMPT_ID))
        assert other["stop_confirmed_at"] is None
        assert other["reconcile_result"] is None

    _run(scenario())


def test_a_repeated_unknown_answer_counts_an_inspection() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            _control(
                state=ControlState.UNKNOWN,
                target_attempts=(ATTEMPT_ID,),
                dispositions=(_disposition(ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
                inspects=1,
            ),
        )
        # The control was left open for missing evidence, and this answer proves no more than
        # the record already holds. It is an inspection the transport plan budgets, not a second
        # answer to a resolved control: refusing it recorded no progress, so the send intent
        # stayed pending and the same control was re-delivered forever (#1939).
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.UNKNOWN,
                attempts=(_disposition(ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
            )
        )
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["receipt"]["status"] == SubmitStatus.COMMITTED.value
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] == ControlState.UNKNOWN.value
        assert control["inspects"] == 2
        assert [item["attempt_id"] for item in control["dispositions"]] == [ATTEMPT_ID]

    _run(scenario())


def test_a_repeated_unknown_answer_is_refused_once_the_inspections_are_spent() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            _control(
                state=ControlState.UNKNOWN,
                target_attempts=(ATTEMPT_ID,),
                dispositions=(_disposition(ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
                inspects=inputs.MAX_INSPECTS,
            ),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.UNKNOWN,
                attempts=(_disposition(ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
            )
        )
        await harness.handle(message)

        # The budget is what bounds the retries; past it the control answers once more and the
        # transport plan blocks the send intent instead of counting an observation it never made.
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["inspects"] == inputs.MAX_INSPECTS

    _run(scenario())


def test_a_repeated_partial_stop_counts_an_inspection() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            await harness.attempt(attempt_id=SECOND_ATTEMPT_ID),
            _control(
                state=ControlState.UNKNOWN,
                target_attempts=(ATTEMPT_ID, SECOND_ATTEMPT_ID),
                dispositions=(
                    _disposition(ATTEMPT_ID),
                    _disposition(SECOND_ATTEMPT_ID, result=ControlResultValue.UNKNOWN),
                ),
                inspects=1,
            ),
        )
        # Only the pure all-unknown answer used to be counted, so a revoke whose Host keeps
        # re-sending this mixed result was refused on every retry and re-delivered forever
        # (F1, #1939). It proves no more than the record holds, so it is an inspection all the same.
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(
                    _disposition(ATTEMPT_ID),
                    _disposition(SECOND_ATTEMPT_ID, result=ControlResultValue.UNKNOWN),
                ),
            )
        )
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["receipt"]["status"] == SubmitStatus.COMMITTED.value
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] == ControlState.UNKNOWN.value
        assert control["inspects"] == 2
        assert [item["attempt_id"] for item in control["dispositions"]] == [
            ATTEMPT_ID,
            SECOND_ATTEMPT_ID,
        ]

    _run(scenario())


def test_a_repeated_answer_for_an_attempt_the_control_never_named_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            await harness.attempt(attempt_id=SECOND_ATTEMPT_ID),
            _control(
                state=ControlState.UNKNOWN,
                target_attempts=(ATTEMPT_ID,),
                dispositions=(_disposition(ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
                inspects=1,
            ),
        )
        # Nothing here looks at the control's target, so it is not an inspection of this control:
        # counting it would spend the budget, and block the send intent, on an answer the control
        # never received (F2, #1939).
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(SECOND_ATTEMPT_ID),),
            )
        )
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] == ControlState.UNKNOWN.value
        assert control["inspects"] == 1

    _run(scenario())


def test_a_repeated_answer_for_a_task_wide_control_checks_the_task() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            await harness.attempt(attempt_id=OTHER_ATTEMPT_ID, task_id=OTHER_TASK_ID),
            _control(
                state=ControlState.UNKNOWN,
                target_attempts=(),
                dispositions=(),
                inspects=1,
            ),
        )
        # A task-wide revoke names no attempt, so the task's own attempts are the only fence: an
        # attempt of another task is not a look at this control, while one of its own is.
        elsewhere = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.UNKNOWN,
                attempts=(_disposition(OTHER_ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
            )
        )
        await harness.handle(elsewhere)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), elsewhere.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        assert (await harness.stored(keys.control_key(CONTROL_ID)))["inspects"] == 1

        own = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.UNKNOWN,
                attempts=(_disposition(ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
            )
        )
        await harness.handle(own)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), own.message_id))
        assert recorded["receipt"]["status"] == SubmitStatus.COMMITTED.value
        assert (await harness.stored(keys.control_key(CONTROL_ID)))["inspects"] == 2

    _run(scenario())


def test_a_repeated_answer_for_another_epochs_attempt_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(owner_epoch=1),
            _control(
                state=ControlState.UNKNOWN,
                target_attempts=(),
                dispositions=(),
                inspects=1,
            ),
        )
        # The envelope echoes the epoch the control fenced, so only the attempt's own epoch shows
        # that this result is about the execution that took over afterwards (F3, F4, §6.1).
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.UNKNOWN,
                attempts=(_disposition(ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
            )
        )
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        assert (await harness.stored(keys.control_key(CONTROL_ID)))["inspects"] == 1

    _run(scenario())


def test_a_repeated_answer_naming_the_wrong_dispatch_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            _control(
                state=ControlState.UNKNOWN,
                target_attempts=(ATTEMPT_ID,),
                dispositions=(_disposition(ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
                inspects=1,
            ),
        )
        # Naming a target is not enough: an answer claiming the attempt ran a dispatch it did not
        # observes nothing, and spending the budget on it would block a control nothing has looked
        # at (F5, §13.2).
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.UNKNOWN,
                attempts=(
                    _disposition(
                        ATTEMPT_ID,
                        dispatch_id=new_ulid(),
                        result=ControlResultValue.UNKNOWN,
                    ),
                ),
            )
        )
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        assert (await harness.stored(keys.control_key(CONTROL_ID)))["inspects"] == 1

    _run(scenario())


def test_a_task_scoped_retry_on_a_pause_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            _control(
                operation=ControlOperation.PAUSE,
                state=ControlState.UNKNOWN,
                target_attempts=(ATTEMPT_ID,),
                dispositions=(_disposition(ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
                inspects=1,
            ),
        )
        # A task-scoped result answers revocation only; a pause cannot spend its budget on one,
        # or the invalid shape would be accepted and never surfaced (F6).
        payload = ControlResultPayload(
            control_message_id=CONTROL_MESSAGE_ID,
            result=ControlResultValue.UNKNOWN,
            task_scoped=True,
        )
        message = MissionToCore(
            message_id=new_ulid(),
            space=SPACE,
            task_id=TASK_ID,
            owner_epoch=0,
            task_revision=0,
            dispatch_id=None,
            attempt_id=None,
            occurred_at=AT,
            type=payload.type,
            payload=payload,
        )
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        assert (await harness.stored(keys.control_key(CONTROL_ID)))["inspects"] == 1

    _run(scenario())


def test_a_task_scoped_retry_that_names_no_disposition_is_an_inspection() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            _control(
                state=ControlState.UNKNOWN,
                target_attempts=(ATTEMPT_ID,),
                dispositions=(_disposition(ATTEMPT_ID, result=ControlResultValue.UNKNOWN),),
                inspects=1,
            ),
        )
        # The wire format refuses an empty *stopped* task-scoped result outright, so a task-wide
        # retry that carries no disposition can only report ``unknown``: it proves nothing and is
        # an inspection, leaving the dispositions the control already holds untouched (F3).
        payload = ControlResultPayload(
            control_message_id=CONTROL_MESSAGE_ID,
            result=ControlResultValue.UNKNOWN,
            task_scoped=True,
        )
        message = MissionToCore(
            message_id=new_ulid(),
            space=SPACE,
            task_id=TASK_ID,
            owner_epoch=0,
            task_revision=0,
            dispatch_id=None,
            attempt_id=None,
            occurred_at=AT,
            type=payload.type,
            payload=payload,
        )
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["receipt"]["status"] == SubmitStatus.COMMITTED.value
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] == ControlState.UNKNOWN.value
        assert [item["attempt_id"] for item in control["dispositions"]] == [ATTEMPT_ID]
        assert control["inspects"] == 2

    _run(scenario())


def test_a_control_left_unknown_for_missing_evidence_still_settles_on_a_proven_stop() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            await harness.attempt(attempt_id=SECOND_ATTEMPT_ID),
            _control(target_attempts=(ATTEMPT_ID, SECOND_ATTEMPT_ID)),
        )
        # A revoke that proves one target and leaves the other unknown is not a stop: the control
        # is left open so the missing evidence can still arrive (§6.1, #1152).
        await harness.handle(
            _message(
                ControlResultPayload(
                    control_message_id=CONTROL_MESSAGE_ID,
                    result=ControlResultValue.STOPPED,
                    attempts=(
                        _disposition(ATTEMPT_ID),
                        _disposition(SECOND_ATTEMPT_ID, result=ControlResultValue.UNKNOWN),
                    ),
                )
            )
        )
        left_open = await harness.stored(keys.control_key(CONTROL_ID))
        assert left_open["state"] == ControlState.UNKNOWN.value
        still_running = await harness.stored(keys.task_key(TASK_ID))
        assert still_running["lifecycle"] == TaskLifecycle.RUNNING.value

        # The evidence that was missing arrives, so the open control may settle: refusing it
        # would leave a task unknown forever with its locks held (§6.4).
        await harness.handle(
            _message(
                ControlResultPayload(
                    control_message_id=CONTROL_MESSAGE_ID,
                    result=ControlResultValue.STOPPED,
                    attempts=(_disposition(ATTEMPT_ID), _disposition(SECOND_ATTEMPT_ID)),
                )
            )
        )
        settled = await harness.stored(keys.control_key(CONTROL_ID))
        assert settled["state"] == ControlState.STOPPED.value
        revoked = await harness.stored(keys.task_key(TASK_ID))
        assert revoked["lifecycle"] == TaskLifecycle.REVOKED.value

    _run(scenario())


def test_a_pause_acknowledged_as_applied_is_still_settled_by_the_stop() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(lifecycle=TaskLifecycle.PAUSING),
            await harness.attempt(),
            _control(operation=ControlOperation.PAUSE, attempt_id=ATTEMPT_ID),
            _lock(TASK_ID),
        )
        await harness.handle(
            _message(
                ControlResultPayload(
                    control_message_id=CONTROL_MESSAGE_ID, result=ControlResultValue.APPLIED
                ),
                attempt_id=ATTEMPT_ID,
                dispatch_id=DISPATCH_ID,
            )
        )
        acknowledged = await harness.stored(keys.control_key(CONTROL_ID))
        assert acknowledged["state"] == ControlState.APPLIED.value

        # ``applied`` is an acknowledgement, not an outcome: it leaves the control unresolvable
        # so the real stop can still arrive and settle it (F1).
        await harness.handle(
            _message(
                ControlResultPayload(
                    control_message_id=CONTROL_MESSAGE_ID,
                    result=ControlResultValue.STOPPED,
                    attempts=(_disposition(ATTEMPT_ID),),
                )
            )
        )
        settled = await harness.stored(keys.control_key(CONTROL_ID))
        assert settled["state"] == ControlState.STOPPED.value
        paused = await harness.stored(keys.task_key(TASK_ID))
        assert paused["lifecycle"] == TaskLifecycle.PAUSED.value

    _run(scenario())


def test_a_weaker_result_cannot_drop_what_an_unknown_control_already_proved() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(lifecycle=TaskLifecycle.PAUSING),
            await harness.attempt(),
            await harness.attempt(attempt_id=SECOND_ATTEMPT_ID),
            _control(
                operation=ControlOperation.REVOKE,
                target_attempts=(ATTEMPT_ID, SECOND_ATTEMPT_ID),
                state=ControlState.UNKNOWN,
                dispositions=(_disposition(ATTEMPT_ID), _disposition(SECOND_ATTEMPT_ID)),
            ),
        )
        # The control is open for the evidence it lacks. A retry that reports only one target
        # would drop the other from the record while its attempt still reads stopped (F2).
        await harness.handle(
            _message(
                ControlResultPayload(
                    control_message_id=CONTROL_MESSAGE_ID,
                    result=ControlResultValue.STOPPED,
                    attempts=(_disposition(ATTEMPT_ID),),
                )
            )
        )
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert [item["attempt_id"] for item in control["dispositions"]] == [
            ATTEMPT_ID,
            SECOND_ATTEMPT_ID,
        ]
        other = await harness.stored(keys.attempt_key(SECOND_ATTEMPT_ID))
        assert other["reconcile_result"] is None

    _run(scenario())


def test_a_stale_control_cannot_confirm_the_stop_of_a_newer_execution() -> None:
    harness = Harness()

    async def scenario() -> None:
        # A task-wide sweep names no attempt, so nothing but the epoch can say which execution
        # its dispositions are allowed to end: here the task moved to epoch 1 and the control
        # still fences epoch 0 (F3).
        await harness.seed(
            await harness.task(lifecycle=TaskLifecycle.PAUSING, owner_epoch=1),
            await harness.attempt(owner_epoch=1),
            _control(operation=ControlOperation.PAUSE, target_epoch=0),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID),),
            )
        )
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "stale_owner"
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["stop_confirmed_at"] is None

    _run(scenario())


def _lock(task_id: str, *, key: str = "thesis") -> MissionResourceLock:
    """One Core-owned business mutex, held by ``task_id`` for ``key``."""
    return MissionResourceLock(canonical_key=key, task_id=task_id, owner_epoch=0, acquired_at=AT)


def test_a_confirmed_pause_writes_paused_and_releases_the_tasks_locks() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(lifecycle=TaskLifecycle.PAUSING),
            await harness.attempt(),
            _control(operation=ControlOperation.PAUSE),
            _lock(TASK_ID),
            _lock(OTHER_TASK_ID, key="calendar:other"),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID),),
            )
        )
        await harness.handle(message)

        # A verified stop is what a pause is made of: ``pausing`` becomes ``paused``, the one
        # lifecycle a resume may start from again, over a confirmed-stopped execution (§13.2 L02).
        task = await harness.stored(keys.task_key(TASK_ID))
        assert task["lifecycle"] == TaskLifecycle.PAUSED.value
        assert task["execution"] == ExecutionCondition.STOPPED.value
        # The held mutex goes with the dead execution, and only the held mutex: another task's
        # lock is left exactly where it is.
        assert await harness.absent(keys.lock_key("thesis"))
        assert not await harness.absent(keys.lock_key("calendar:other"))

    _run(scenario())


def test_an_applied_pause_result_leaves_the_task_pausing() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(lifecycle=TaskLifecycle.PAUSING),
            await harness.attempt(),
            _control(operation=ControlOperation.PAUSE),
            _lock(TASK_ID),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID, result=ControlResultValue.APPLIED
            ),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
        )
        await harness.handle(message)

        # ``applied`` says the control arrived, never that execution stopped, so the task keeps
        # the lifecycle that still owes a stop and the locks the live execution may still hold.
        task = await harness.stored(keys.task_key(TASK_ID))
        assert task["lifecycle"] == TaskLifecycle.PAUSING.value
        assert task["execution"] == ExecutionCondition.RUNNING.value
        assert not await harness.absent(keys.lock_key("thesis"))

    _run(scenario())


def test_a_late_pause_confirmation_does_not_fail_a_resumed_task() -> None:
    """A stop about the attempt a resume replaced is evidence, never a step (F14).

    The pause's own result can arrive after the task resumed: ``stop_confirmed`` on a running task
    is an *unexpected* death, so applying it blindly would fail a task that is doing new work. The
    stop still lands on the attempt it names, and the control is still answered.
    """
    harness = Harness()

    async def scenario() -> None:
        second_dispatch, second_attempt = new_ulid(), new_ulid()
        await harness.seed(
            await harness.task(
                binding=fixtures.binding(dispatch_id=second_dispatch, attempt_id=second_attempt),
            ),
            await harness.attempt(condition=ExecutionCondition.STOPPED, stop_confirmed_at=AT),
            await harness.attempt(attempt_id=second_attempt, dispatch_id=second_dispatch),
            _control(
                operation=ControlOperation.PAUSE,
                attempt_id=ATTEMPT_ID,
                target_attempts=(ATTEMPT_ID,),
            ),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID),),
            )
        )
        await harness.handle(message)

        task = await harness.stored(keys.task_key(TASK_ID))
        assert task["lifecycle"] == TaskLifecycle.RUNNING.value, "the resumed work keeps running"
        assert task["execution"] == ExecutionCondition.RUNNING.value
        assert task["binding"]["attempt_id"] == second_attempt
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] == ControlState.STOPPED.value, "the control is still answered"
        old = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert old["condition"] == ExecutionCondition.STOPPED.value

    _run(scenario())


def test_a_confirmed_stop_settles_the_tasks_own_binding() -> None:
    """The binding mirrors the attempt the task runs, so a settled execution settles it (F17).

    Leaving ``binding.status`` reading ``running`` on a paused task made recovery treat a stopped
    execution as possibly live, which is exactly what ``paused`` is supposed to rule out (§17).
    """
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(
                lifecycle=TaskLifecycle.PAUSING,
                binding=fixtures.binding(dispatch_id=DISPATCH_ID, attempt_id=ATTEMPT_ID),
            ),
            await harness.attempt(),
            _control(operation=ControlOperation.PAUSE),
            _lock(TASK_ID),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID),),
            )
        )
        await harness.handle(message)

        task = await harness.stored(keys.task_key(TASK_ID))
        assert task["lifecycle"] == TaskLifecycle.PAUSED.value
        assert task["execution"] == ExecutionCondition.STOPPED.value
        assert task["binding"]["status"] == ExecutionCondition.STOPPED.value

    _run(scenario())


# ------------------------------------------------------------------ snapshots (§5)


def test_a_snapshot_of_a_committed_task_is_ready() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt(), _scope())
        read = await harness.messages.get_snapshot(SPACE, TASK_ID)
        assert read.status is SnapshotReadStatus.READY
        assert read.snapshot is not None
        assert read.snapshot.task_id == TASK_ID
        assert read.snapshot.scopes[0].scope_id == SCOPE_ID
        assert read.snapshot.binding is None

    _run(scenario())


def test_a_snapshot_of_an_unknown_task_is_not_found() -> None:
    harness = Harness()

    async def scenario() -> None:
        read = await harness.messages.get_snapshot(SPACE, new_ulid())
        assert read.status is SnapshotReadStatus.NOT_FOUND
        assert read.snapshot is None

    _run(scenario())


def test_a_snapshot_below_the_floor_is_not_ready_and_carries_no_older_view() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task())
        read = await harness.messages.get_snapshot(SPACE, TASK_ID, min_revision=4)
        assert read.status is SnapshotReadStatus.NOT_READY
        assert read.snapshot is None
        assert read.error is not None

    _run(scenario())


def test_the_snapshot_carries_the_boundary_each_route_started_at() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), _scope())
        await harness.seed(
            MissionRoute(
                route_id="route-2",
                task_id=TASK_ID,
                scope_id=SCOPE_ID,
                owner_epoch=0,
                route_revision=0,
                matcher=_matcher(),
                reason="watch calendar",
                state=RouteState.ACTIVE,
                start_sequence=17,
                created_at=AT,
            )
        )
        read = await harness.messages.get_snapshot(SPACE, TASK_ID)
        assert read.snapshot is not None
        assert read.snapshot.routes[0].start_sequence == 17
        assert read.snapshot.routes[0].state is RouteState.ACTIVE

    _run(scenario())


# ------------------------------------------------------------------ record integrity


def test_the_mission_receipt_records_the_sender_and_the_content_digest() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(_status(), attempt_id=ATTEMPT_ID, dispatch_id=DISPATCH_ID)
        await harness.handle(message)
        raw = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert raw["sender_key"] == f"task:{TASK_ID}"
        assert raw["message_id"] == message.message_id
        assert raw["payload_type"] == "execution.status"
        assert len(raw["body_hash"]) == 64

    _run(scenario())


def test_a_task_from_another_space_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(
            _status(),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
            space="other",
        )
        await harness.handle(message)
        # The answer is recorded in the space the sender addressed, so its own retry loop can
        # read the refusal instead of resending forever; the home space stays untouched.
        recorded = await harness.stored(
            keys.receipt_key(sender_key(TASK_ID), message.message_id), space="other"
        )
        home_key = keys.receipt_key(sender_key(TASK_ID), message.message_id)
        assert await harness.absent(home_key)
        assert recorded["receipt"]["status"] == SubmitStatus.REJECTED.value

    _run(scenario())


def test_a_report_records_a_claim_without_advancing_the_input() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task())
        item = MissionInput(
            task_id=TASK_ID,
            event_id=new_ulid(),
            ledger_seq=1,
            registered_at=AT,
            updated_at=AT,
        )
        await harness.seed(item)
        delivery = keys.input_attempt_key(keys.input_key("input-2", "event"), "binding-1")
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-2", "event"),
                task_id=TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                send_message_id=new_ulid(),
                created_at=AT,
            )
        )
        input_key = keys.input_record_key(TASK_ID, item.event_id, item.input_kind)
        message = _message(
            MissionReportPayload(
                report_ref="report-1",
                claimed_processed_input_keys=(delivery, input_key),
            )
        )
        await harness.handle(message)
        attempt = await harness.stored(delivery)
        # A claim is recorded as a claim; the phase only moves on evidence Core can verify.
        assert attempt["phase"] == InputPhase.RECEIVED.value
        assert attempt["accepted_verdict"] == "claim-unverified"
        # A logical input carries no verdict, and a claim is not evidence, so it is untouched.
        logical = await harness.stored(input_key)
        assert logical["phase"] == InputPhase.RECEIVED.value
        assert "accepted_verdict" not in logical

    _run(scenario())


def test_a_report_naming_only_unknown_inputs_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task())
        message = _message(
            MissionReportPayload(
                report_ref="report-1",
                claimed_processed_input_keys=("mission_delivery/nothing",),
            )
        )
        await harness.handle(message)
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "reference_unavailable"

    _run(scenario())


# ------------------------------------------------------------------ fences a sender cannot cross


def _route(*, task_id: str = TASK_ID, route_id: str = "route-1") -> MissionRoute:
    """One delivering route, installed at the boundary the seeding commit fixed."""
    return MissionRoute(
        route_id=route_id,
        task_id=task_id,
        scope_id=SCOPE_ID,
        owner_epoch=0,
        route_revision=0,
        matcher=_matcher(),
        reason="watch calendar",
        state=RouteState.INSTALLED,
        start_sequence=1,
        installed_at=AT,
        created_at=AT,
    )


async def _seed_foreign_attempt(harness: Harness) -> MissionAttempt:
    """A committed second task with its own attempt, for cross-task fence tests."""
    await harness.seed(
        await harness.task(task_id=OTHER_TASK_ID, work_key="another task"),
        await harness.attempt(attempt_id=OTHER_ATTEMPT_ID, task_id=OTHER_TASK_ID),
    )
    return await harness.attempt(attempt_id=OTHER_ATTEMPT_ID, task_id=OTHER_TASK_ID)


def test_a_status_naming_another_tasks_attempt_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        await _seed_foreign_attempt(harness)
        message = _message(_status(2), attempt_id=OTHER_ATTEMPT_ID, dispatch_id=DISPATCH_ID)
        await harness.handle(message)

        # The attempt ran under the same dispatch but belongs to another task, and a receipt is
        # filed in this task's namespace, so it may not carry the other task's telemetry (§12.1).
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "reference_unavailable"
        foreign = await harness.stored(keys.attempt_key(OTHER_ATTEMPT_ID))
        assert foreign["status_sequence"] == 1
        assert foreign["condition"] == ExecutionCondition.RUNNING.value

    _run(scenario())


def test_a_status_naming_a_dispatch_the_attempt_never_ran_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(_status(2), attempt_id=ATTEMPT_ID, dispatch_id=new_ulid())
        await harness.handle(message)

        # The attempt is a record of one dispatch; telemetry naming another cannot describe it.
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "stale_attempt"
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["status_sequence"] == 1

    _run(scenario())


def test_a_progress_report_for_another_tasks_input_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        delivery = keys.input_attempt_key(keys.input_key("input-9", "event"), "binding-1")
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-9", "event"),
                task_id=OTHER_TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=OTHER_ATTEMPT_ID,
                send_message_id=new_ulid(),
                created_at=AT,
            ),
            await harness.attempt(attempt_id=OTHER_ATTEMPT_ID, task_id=OTHER_TASK_ID),
        )
        message = _message(
            InputProgressPayload(delivery_keys=(delivery,), phase=InputPhase.PROCESSED)
        )
        await harness.handle(message)

        # A delivery key is sender-supplied and resolves to whatever record it names, so one
        # committed for another task never advances under this sender's name (§15).
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "reference_unavailable"
        foreign = await harness.stored(delivery)
        assert foreign["phase"] == InputPhase.RECEIVED.value

    _run(scenario())


def test_a_claim_for_another_tasks_input_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        delivery = keys.input_attempt_key(keys.input_key("input-10", "event"), "binding-1")
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-10", "event"),
                task_id=OTHER_TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=OTHER_ATTEMPT_ID,
                send_message_id=new_ulid(),
                created_at=AT,
            ),
            await harness.attempt(attempt_id=OTHER_ATTEMPT_ID, task_id=OTHER_TASK_ID),
        )
        message = _message(
            MissionReportPayload(
                report_ref="report-2",
                claimed_processed_input_keys=(delivery,),
            )
        )
        await harness.handle(message)

        # A claim gains a verdict the same way progress gains a phase: only for its own task.
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "reference_unavailable"
        foreign = await harness.stored(delivery)
        assert foreign["accepted_verdict"] is None

    _run(scenario())


def test_a_control_result_for_another_tasks_control_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            _control(task_id=OTHER_TASK_ID),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID),),
            )
        )
        await harness.handle(message)

        # Answering another task's control would apply its operation here while marking that
        # control resolved for a task that never saw the effect (§13.2).
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "reference_unavailable"
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] != ControlState.STOPPED.value
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["stop_confirmed_at"] is None

    _run(scenario())


def test_a_route_id_committed_by_another_task_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), _scope())
        await harness.seed(_route(task_id=OTHER_TASK_ID, route_id="route-taken"))
        message = _message(
            RouteRequestPayload(
                scope_id=SCOPE_ID,
                operation=RouteOperation.INSTALL,
                route_id="route-taken",
                matcher=_matcher(),
                reason="watch calendar",
            )
        )
        await harness.handle(message)

        # Installing over a foreign route id would end the other task's subscription and
        # attribute its history to this sender, so the collision is refused (§10.1).
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "reference_unavailable"
        held = await harness.stored(keys.route_key("route-taken"))
        assert held["task_id"] == OTHER_TASK_ID
        assert held["state"] == RouteState.INSTALLED.value

    _run(scenario())


def test_a_route_install_under_an_epoch_the_grant_has_left_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), _scope())
        message = _message(
            RouteRequestPayload(
                scope_id=SCOPE_ID,
                operation=RouteOperation.INSTALL,
                matcher=_matcher(),
                reason="watch calendar",
            ),
            owner_epoch=1,
        )
        await harness.handle(message)

        # An install is new authorization, so an epoch the task has left cannot authorize it,
        # or recovery would re-arm a route the current owner never granted (§17).
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "stale_owner"
        assert not any(key.startswith("mission_route") for key in await harness.keys())

    _run(scenario())


def test_two_results_for_one_attempt_are_refused_rather_than_faulting() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            _control(target_attempts=(ATTEMPT_ID,)),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID), _disposition(ATTEMPT_ID)),
            )
        )
        await harness.handle(message)

        # One attempt's result is one record: two dispositions would write one key twice, which
        # the commit layer refuses after the awaits, so the message is answered instead.
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["stop_confirmed_at"] is None

    _run(scenario())


def test_a_delivery_key_reported_twice_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        delivery = keys.input_attempt_key(keys.input_key("input-11", "event"), "binding-1")
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-11", "event"),
                task_id=TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                send_message_id=new_ulid(),
                created_at=AT,
            )
        )
        message = _message(
            InputProgressPayload(delivery_keys=(delivery, delivery), phase=InputPhase.RECEIVED)
        )
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        input_attempt = await harness.stored(delivery)
        assert input_attempt["phase"] == InputPhase.RECEIVED.value

    _run(scenario())


def test_a_claimed_input_reported_twice_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        delivery = keys.input_attempt_key(keys.input_key("input-12", "event"), "binding-1")
        await harness.seed(
            MissionInputAttempt(
                input_key=keys.input_key("input-12", "event"),
                task_id=TASK_ID,
                binding="binding-1",
                owner_epoch=0,
                dispatch_id=DISPATCH_ID,
                attempt_id=ATTEMPT_ID,
                send_message_id=new_ulid(),
                created_at=AT,
            )
        )
        message = _message(
            MissionReportPayload(
                report_ref="report-3",
                claimed_processed_input_keys=(delivery, delivery),
            )
        )
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "invalid_message"
        input_attempt = await harness.stored(delivery)
        assert input_attempt["accepted_verdict"] is None

    _run(scenario())


# ---------------------------------------- an execution-scoped result is about the attempt it names


def test_an_execution_scoped_stop_marks_the_attempt_it_names() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(lifecycle=TaskLifecycle.PAUSING),
            await harness.attempt(),
            _control(operation=ControlOperation.PAUSE, target_attempts=(ATTEMPT_ID,)),
            _lock(TASK_ID),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
            ),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
        )
        await harness.handle(message)

        # The pair names the attempt the result is about, so the stop lands on that attempt:
        # leaving it ``running`` would contradict the control it just answered (§13.2 L02).
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["condition"] == ExecutionCondition.STOPPED.value
        assert attempt["stop_confirmed_at"] == AT.isoformat().replace("+00:00", "Z")
        assert attempt["reconcile_result"] == ControlResultValue.STOPPED.value
        task = await harness.stored(keys.task_key(TASK_ID))
        assert task["lifecycle"] == TaskLifecycle.PAUSED.value
        assert await harness.absent(keys.lock_key("thesis"))

    _run(scenario())


def test_an_execution_scoped_result_for_an_unknown_attempt_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            _control(operation=ControlOperation.PAUSE, target_attempts=(ATTEMPT_ID,)),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
            ),
            attempt_id=new_ulid(),
            dispatch_id=DISPATCH_ID,
        )
        await harness.handle(message)

        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "execution_unknown"
        task = await harness.stored(keys.task_key(TASK_ID))
        assert task["lifecycle"] == TaskLifecycle.RUNNING.value

    _run(scenario())


def test_an_execution_scoped_result_at_the_wrong_epoch_is_refused() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(owner_epoch=1),
            _control(operation=ControlOperation.PAUSE, target_attempts=(ATTEMPT_ID,)),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
            ),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
            owner_epoch=0,
        )
        await harness.handle(message)

        # The attempt was fenced under another epoch, so this message is not about it.
        recorded = await harness.stored(keys.receipt_key(sender_key(TASK_ID), message.message_id))
        assert recorded["error"]["code"] == "stale_attempt"
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["stop_confirmed_at"] is None

    _run(scenario())


# ------------------------------------------------------------------ revoke is a lifecycle step


def test_a_revoke_releases_the_tasks_locks_and_retires_its_routes() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(),
            await harness.attempt(),
            _control(target_attempts=(ATTEMPT_ID,)),
            _lock(TASK_ID),
            _route(),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID),),
            )
        )
        await harness.handle(message)

        # A revoke ends the task and every effect it owns: the lifecycle module says which, and
        # nothing here may commit a subset of them (§13.2 L12).
        task = await harness.stored(keys.task_key(TASK_ID))
        assert task["lifecycle"] == TaskLifecycle.REVOKED.value
        assert task["execution"] == ExecutionCondition.STOPPED.value
        assert await harness.absent(keys.lock_key("thesis"))
        route = await harness.stored(keys.route_key("route-1"))
        assert route["state"] == RouteState.RETIRED.value
        assert route["retired_cause"] == "revoked"

    _run(scenario())


def test_a_revoke_never_rewrites_a_task_that_already_ended() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.seed(
            await harness.task(
                lifecycle=TaskLifecycle.COMPLETED, execution=ExecutionCondition.STOPPED
            ),
            await harness.attempt(),
            _control(target_attempts=(ATTEMPT_ID,)),
            _lock(TASK_ID),
            _route(),
        )
        message = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
                attempts=(_disposition(ATTEMPT_ID),),
            )
        )
        await harness.handle(message)

        # A late revoke is answered by the control, and the finished task keeps the lifecycle it
        # ended with: committed work is not turned into a revocation after the fact (§13.1).
        task = await harness.stored(keys.task_key(TASK_ID))
        assert task["lifecycle"] == TaskLifecycle.COMPLETED.value
        route = await harness.stored(keys.route_key("route-1"))
        assert route["state"] == RouteState.INSTALLED.value
        control = await harness.stored(keys.control_key(CONTROL_ID))
        assert control["state"] == ControlState.STOPPED.value

    _run(scenario())


# ---------------------------------------------------------------- the commit seam


class _FaultySeam:
    """The real committer behind a switchable failure, so a lost commit can be proven.

    It speaks only the ``MissionCommitter`` contract (``commit_mission``), which is all this
    module is allowed to rely on. A seam that cannot record must answer a retryable transport
    failure; it may never look like an acceptance, and it may never leave half a commit behind.
    """

    def __init__(self, inner: Committer, *, failures: int = 0) -> None:
        self._inner = inner
        self.failures = failures
        self.commits = 0

    async def commit_mission(self, *args: Any, **kwargs: Any) -> MissionCommitted:
        if self.failures:
            self.failures -= 1
            raise MissionTransportError("the commit could not be recorded")
        self.commits += 1
        return await self._inner.commit_mission(*args, **kwargs)


class FaultyHarness(Harness):
    """The same adapter triple and real committer, with the commit seam failing on demand."""

    def __init__(self, *, failures: int = 0) -> None:
        super().__init__()
        self.seam = _FaultySeam(self.committer, failures=failures)
        self.messages = MissionMessages(
            self.seam, self.state, ids=lambda: next(self.ids), clock=_now
        )


class _GateSeam:
    """The real committer behind a gate, so a second delivery is provably held outside it.

    The first commit announces that it is inside ``commit_mission`` and waits, which is the one
    point where a racing delivery could still read the absent receipt. Whatever the second delivery
    does next is therefore observed, not assumed: it either waits outside the gate (serialized) or
    walks in beside it (a real race).
    """

    def __init__(self, inner: Committer) -> None:
        self._inner = inner
        self.inside = asyncio.Event()
        self.release = asyncio.Event()
        self.arrived = 0
        self.commits = 0

    async def commit_mission(self, *args: Any, **kwargs: Any) -> MissionCommitted:
        self.arrived += 1
        self.inside.set()
        await self.release.wait()
        self.commits += 1
        return await self._inner.commit_mission(*args, **kwargs)


class GateHarness(Harness):
    """The same adapter triple, with the first commit held open for the test to observe."""

    def __init__(self) -> None:
        super().__init__()
        self.seam = _GateSeam(self.committer)
        self.messages = MissionMessages(
            self.seam, self.state, ids=lambda: next(self.ids), clock=_now
        )


async def _settle() -> None:
    """Let every ready callback reach its suspension point; nothing here waits on time.

    The first commit is gated, so no amount of yielding can advance it: the only work that becomes
    ready is the second delivery, which either parks outside the gate or walks in beside it.
    """
    for _ in range(10):
        await asyncio.sleep(0)


def test_a_lost_commit_leaves_neither_a_record_nor_a_receipt() -> None:
    """§5/§12.2: a commit that never lands is a transport failure, never a silent acceptance."""
    harness = FaultyHarness(failures=1)

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(
            _status(status=ExecutionCondition.WAITING),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
        )
        before = await harness.state.version(SPACE)

        with pytest.raises(MissionTransportError):
            await harness.handle(message)

        assert await harness.state.version(SPACE) == before, "a lost commit writes nothing"
        receipt = await harness.messages.receipt(
            SPACE, message.message_id, sender_key=sender_key(TASK_ID)
        )
        assert receipt is None, "no receipt may exist for a commit that never happened"
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["condition"] == ExecutionCondition.RUNNING.value, (
            "a status never reaches the record on a failed commit"
        )
        assert attempt["status_sequence"] == 1, "not even the sequence may advance on a lost commit"

    _run(scenario())


def test_the_retry_after_a_lost_commit_commits_exactly_once() -> None:
    """§6: the sender retries the same id and body, and the record moves exactly once."""
    harness = FaultyHarness(failures=1)

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(
            _status(status=ExecutionCondition.WAITING),
            attempt_id=ATTEMPT_ID,
            dispatch_id=DISPATCH_ID,
        )

        with pytest.raises(MissionTransportError):
            await harness.handle(message)
        await harness.handle(message)

        assert harness.seam.commits == 1, "the retry is the first and only commit"
        receipt = await harness.messages.receipt(
            SPACE, message.message_id, sender_key=sender_key(TASK_ID)
        )
        assert receipt is not None, "the committed receipt answers later resends"
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["condition"] == ExecutionCondition.WAITING.value
        assert attempt["status_sequence"] == 2, "one status, applied once"

    _run(scenario())


def test_two_concurrent_copies_of_one_message_commit_once() -> None:
    """§5: a second delivery that arrives mid-commit waits, then is answered from the receipt."""
    harness = GateHarness()

    async def scenario() -> None:
        await harness.seed(await harness.task(), await harness.attempt())
        message = _message(_status(), attempt_id=ATTEMPT_ID, dispatch_id=DISPATCH_ID)

        first = asyncio.create_task(harness.handle(message))
        await harness.seam.inside.wait()
        second = asyncio.create_task(harness.handle(message))
        await _settle()

        # The second delivery has been given every chance to race the open commit. A handler that
        # read the absent receipt here would be inside the commit beside the first one.
        assert harness.seam.arrived == 1, (
            "the second delivery must wait outside the commit, not re-read state and commit too"
        )
        assert second.done() is False

        harness.seam.release.set()
        _, duplicate = await asyncio.gather(first, second)

        assert harness.seam.commits == 1, "one message, one commit, however often it arrives"
        assert "already answered from its committed receipt" in duplicate.decision.rationale, (
            "the duplicate is answered from the durable receipt, not suppressed in process memory"
        )
        receipt = await harness.messages.receipt(
            SPACE, message.message_id, sender_key=sender_key(TASK_ID)
        )
        assert receipt is not None
        assert receipt.message_id == message.message_id
        attempt = await harness.stored(keys.attempt_key(ATTEMPT_ID))
        assert attempt["status_sequence"] == 2, "the duplicate is answered, not re-applied"

    _run(scenario())
