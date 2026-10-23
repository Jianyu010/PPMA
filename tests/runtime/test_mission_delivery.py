"""Tests for ``ppma.runtime.mission_delivery`` — the Host's committed-outbox sender (§14, §15).

Every test drives the real module over real in-memory storage and the real ``Committer`` seam, so
what is asserted is the committed state after the operation, not a mock's call log. There is no
model and no network anywhere: the Missions peer is a ``FakeInbox`` that answers from a script.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.common.mission_protocol import (
    ControlOperation,
    CoreToMission,
    DeliveryReceipt,
    DeliveryStatus,
    EventInputPayload,
    ExecutionCondition,
    MissionErrorCode,
    MissionMatcher,
    RouteRef,
    RouteState,
    TaskControlPayload,
    TaskLifecycle,
    body_digest,
    error_of,
    parse_mission_message,
)
from ppma.core.commit import Committer
from ppma.core.decisions import StaleDecision
from ppma.core.mission_control import inputs, keys
from ppma.core.mission_control.models import (
    ControlState,
    MissionControl,
    MissionOutbox,
    MissionQuota,
    MissionRoute,
    MissionTask,
    OutboxKind,
    OutboxState,
    key_of,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.runtime.mission_delivery import (
    DATA_QUOTA_BURST,
    DATA_QUOTA_PER_HOUR,
    OUTBOX_CAP,
    CommittedEgress,
    EgressRequest,
    MissionDelivery,
    build_mission_delivery,
    charge_quota,
    coalesce,
    new_quota,
    scan_batch,
)
from ppma.storage.adapters.memory import InMemoryStateStore, in_memory_storage
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from tests.mission_contract import fixtures
from tests.runtime import helpers
from tests.runtime.manual_clock import ManualClock

_SPACE = fixtures.SPACE
_TASK = "01JGF7V3B6Q0K3M5N7P9R1T2V4"
_TASK_TWO = "01JGF7V3B6Q0K3M5N7P9R1T2V5"
_AT = datetime(2026, 10, 13, 6, 0, tzinfo=UTC)
"""The ``ManualClock`` start; seeded records are created at or before the current instant."""

_BATCH = 32
"""The sender's default batch: how many owed sends one ``drain`` attempt covers (§15)."""


def _provenance(at: datetime) -> CommitProvenance:
    return CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=at)


async def _seed(state: InMemoryStateStore, records: Sequence[Any], *, at: datetime = _AT) -> None:
    """Write committed mission records directly, as an already-authorized Core commit would."""
    changes = [
        StateChange(key=key_of(record), value=record.model_dump(mode="json")) for record in records
    ]
    await state.commit(_SPACE, changes, _provenance(at))


def _task(
    *,
    task_id: str = _TASK,
    lifecycle: TaskLifecycle = TaskLifecycle.RUNNING,
    epoch: int = 1,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    at: datetime = _AT,
) -> MissionTask:
    binding = None
    if dispatch_id is not None and attempt_id is not None:
        binding = fixtures.binding(dispatch_id=dispatch_id, attempt_id=attempt_id)
    return MissionTask(
        task_id=task_id,
        space=_SPACE,
        work_key="code://repo/A/pull/42",
        worker_key="worker-1",
        partition="code/repo=A/claude",
        task_revision=5,
        owner_epoch=epoch,
        lifecycle=lifecycle,
        execution=ExecutionCondition.RUNNING,
        binding=binding,
        created_at=at,
        updated_at=at,
    )


def _route(
    *,
    route_id: str = "R1",
    task_id: str = _TASK,
    state: RouteState = RouteState.ACTIVE,
    expires_at: datetime | None = None,
    at: datetime = _AT,
) -> MissionRoute:
    return MissionRoute(
        route_id=route_id,
        task_id=task_id,
        scope_id="S1",
        owner_epoch=1,
        route_revision=1,
        matcher=MissionMatcher(clauses=(fixtures.ci_clause(),)),
        reason="watch this pull request's CI",
        state=state,
        start_sequence=80,
        expires_at=expires_at,
        installed_at=at,
        activated_at=at,
        created_at=at,
    )


def _control(
    *,
    message_id: str,
    task_id: str = _TASK,
    control_id: str = "C1",
    target_epoch: int = 1,
    operation: ControlOperation = ControlOperation.REVOKE,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    at: datetime = _AT,
) -> MissionControl:
    return MissionControl(
        control_id=control_id,
        message_id=message_id,
        task_id=task_id,
        operation=operation,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        request_revision=5,
        current_epoch=1,
        target_epoch=target_epoch,
        commit_ref="commit-1",
        state=ControlState.COMMITTED,
        created_at=at,
        updated_at=at,
    )


def _intent(
    message: CoreToMission,
    *,
    kind: OutboxKind,
    task_id: str = _TASK,
    owner_epoch: int = 1,
    state: OutboxState = OutboxState.PENDING,
    attempts: int = 0,
    next_due_at: datetime | None = None,
    route_id: str | None = None,
    control_id: str | None = None,
    required_refs: Sequence[str] = (),
    created_at: datetime = _AT,
) -> MissionOutbox:
    """One durable send intent whose body is the exact committed message it will ship."""
    body = message.model_dump(mode="json")
    return MissionOutbox(
        message_id=body["message_id"],
        task_id=task_id,
        kind=kind,
        body=body,
        body_hash=f"hash-{body['message_id']}",
        owner_epoch=owner_epoch,
        dispatch_id=message.dispatch_id,
        attempt_id=message.attempt_id,
        control_id=control_id,
        route_id=route_id,
        required_refs=tuple(required_refs),
        state=state,
        attempts=attempts,
        next_due_at=next_due_at,
        created_at=created_at,
        updated_at=created_at,
    )


def _input_intent(
    *,
    route_ids: Sequence[str],
    task_id: str = _TASK,
) -> MissionOutbox:
    """An ``event.input`` intent whose body names exactly ``route_ids`` as its provenance."""
    message = fixtures.event_input(task_id=task_id, event_id=new_ulid(), route_id=route_ids[0])
    payload = cast(EventInputPayload, message.payload).model_copy(
        update={"routes": tuple(RouteRef(route_id=one, route_revision=1) for one in route_ids)}
    )
    widened = message.model_copy(update={"payload": payload})
    return _intent(
        widened,
        kind=OutboxKind.EVENT_INPUT,
        task_id=task_id,
        route_id=route_ids[0] if len(route_ids) == 1 else None,
        required_refs=tuple(keys.route_key(one) for one in route_ids),
    )


def _reauthorized(send: MissionOutbox, route_ids: Sequence[str]) -> MissionOutbox:
    """The same intent after a later route authorized it: one id, wider refs and body.

    This is the shape :meth:`MissionInputRegistration._widened` commits, written from the row
    rather than from scratch so every other field stays exactly as the first pass wrote it.
    """
    message = parse_mission_message(dict(send.body))
    assert isinstance(message, CoreToMission), "a widened body is still the delivered message"
    payload = cast(EventInputPayload, message.payload).model_copy(
        update={"routes": tuple(RouteRef(route_id=one, route_revision=1) for one in route_ids)}
    )
    rendered = message.model_copy(update={"payload": payload})
    return send.model_copy(
        update={
            "body": rendered.model_dump(mode="json"),
            "body_hash": body_digest(rendered),
            "route_id": route_ids[0] if len(route_ids) == 1 else None,
            "required_refs": tuple(keys.route_key(one) for one in route_ids),
        }
    )


def _control_message(*, task_id: str = _TASK, control_id: str = "C1") -> CoreToMission:
    """A ``task.control revoke`` whose id is pinned so the committed control can name it."""
    return CoreToMission(
        message_id=new_ulid(),
        space=_SPACE,
        task_id=task_id,
        owner_epoch=1,
        task_revision=5,
        occurred_at=_AT,
        type="task.control",
        payload=TaskControlPayload(
            operation=ControlOperation.REVOKE,
            control_id=control_id,
            commit_ref="commit-1",
            snapshot=fixtures.snapshot(task_id=task_id, revision=5, epoch=1),
        ),
    )


def _app_event(message_id: str) -> Message:
    """An ordinary app event, as the doorbell would hand it to the fan-out."""
    return Message(
        id=message_id,
        kind=Kind.EVENT,
        type="code.ci_finished",
        space=_SPACE,
        source=Source(app="code", app_version="0.0.0"),
        occurred_at=_AT,
    )


class FakeInbox:
    """A Missions inbox that answers from a script, recording every message it was handed."""

    def __init__(self, script: Sequence[DeliveryReceipt | MissionErrorCode] = ()) -> None:
        self.sent: list[CoreToMission] = []
        self.script = list(script)

    def refuse(self, code: MissionErrorCode) -> None:
        """Queue one refusal for the next delivery attempt."""
        self.script.append(code)

    async def deliver(self, message: CoreToMission) -> DeliveryReceipt:
        """Record the delivery, then answer with the scripted outcome or a plain receipt."""
        self.sent.append(message)
        if self.script:
            answer = self.script.pop(0)
            if isinstance(answer, MissionErrorCode):
                return DeliveryReceipt(
                    message_id=message.message_id,
                    status=DeliveryStatus.REJECTED,
                    error=error_of(answer, f"fake inbox refused with {answer.value}"),
                )
            return answer
        return DeliveryReceipt(message_id=message.message_id, status=DeliveryStatus.RECEIVED)


class _WatchedInbox(FakeInbox):
    """A fake peer that sets ``reached`` once every watched message id has arrived (§14.2)."""

    def __init__(self, wanted: Sequence[str]) -> None:
        super().__init__()
        self._wanted = set(wanted)
        self.reached = asyncio.Event()

    async def deliver(self, message: CoreToMission) -> DeliveryReceipt:
        """Record the delivery as the peer does, then signal when nothing watched is missing."""
        receipt = await super().deliver(message)
        if self._wanted <= {sent.message_id for sent in self.sent}:
            self.reached.set()
        return receipt


class _FlakyOnceInbox(FakeInbox):
    """A peer that refuses ``wanted`` once with a retryable code, then receives it (§15)."""

    def __init__(self, wanted: str) -> None:
        super().__init__()
        self._wanted = wanted
        self.reached = asyncio.Event()

    async def deliver(self, message: CoreToMission) -> DeliveryReceipt:
        """Refuse the watched message's first attempt, signal when a receipt answers it."""
        first = message.message_id == self._wanted and all(
            sent.message_id != self._wanted for sent in self.sent
        )
        if first:
            self.refuse(MissionErrorCode.TEMPORARILY_UNAVAILABLE)
        receipt = await super().deliver(message)
        if receipt.status is DeliveryStatus.RECEIVED and message.message_id == self._wanted:
            self.reached.set()
        return receipt


class _WideningInbox(FakeInbox):
    """A peer whose delivery call lets another writer commit before the sender settles (§12.2).

    Registration and delivery are not serialized by a shared lock: a route installed while a send
    is in flight rewrites that send's own row. This inbox is the seam that reproduces that
    interleaving deterministically — the widening commits after the message left and before its
    transport outcome does.
    """

    def __init__(self, commit: Callable[[], Awaitable[None]]) -> None:
        super().__init__()
        self._commit = commit
        self.committed = False

    async def deliver(self, message: CoreToMission) -> DeliveryReceipt:
        """Hand the message over, then let the queued writer run once."""
        receipt = await super().deliver(message)
        if not self.committed:
            self.committed = True
            await self._commit()
        return receipt


class Harness:
    """A ``MissionDelivery`` over real in-memory storage, the real Committer and a fake inbox."""

    def __init__(self, *, clock: ManualClock, inbox: FakeInbox | None = None) -> None:
        self.clock = clock
        self.ledger, self.state, self.boundary = in_memory_storage(clock=clock.now)
        self.committer = Committer(self.ledger, self.state, clock=clock.now, boundary=self.boundary)
        self.inbox = inbox if inbox is not None else FakeInbox()
        self.delivery = build_mission_delivery(
            self.state, self.committer, self.inbox, clock=clock.now
        )

    async def seed(self, *records: Any, at: datetime | None = None) -> None:
        await _seed(self.state, records, at=at if at is not None else self.clock.now())

    async def outbox(self, message_id: str) -> MissionOutbox:
        stored = await self.state.get(_SPACE, keys.outbox_key(message_id))
        assert stored is not None, f"outbox {message_id} was not committed"
        return MissionOutbox.model_validate(stored.value)

    async def written_keys(self) -> set[str]:
        return {record.key for record in await self.state.list(_SPACE)}


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(start=_AT)


# ---------------------------------------------------------------- the pending bound (§18)


@pytest.mark.anyio
async def test_more_than_a_thousand_pending_advances_without_deadlock(clock: ManualClock) -> None:
    """>1,000 owed sends stay bounded per task AND still drain: no wait on room, no lost message.

    The materialization bound holds at exactly :data:`OUTBOX_CAP` while the task's remaining
    intents wait durably; as soon as the ones in front are acknowledged the next ones surface. If
    the bound were applied to every record ever written (or the loop waited for room before
    sending), the task would starve behind its own acknowledged records.
    """
    harness = Harness(clock=clock)
    await harness.seed(_task())
    total = OUTBOX_CAP + 5
    for index in range(total):
        await harness.seed(
            _intent(
                fixtures.task_snapshot_message(task_id=_TASK),
                kind=OutboxKind.SNAPSHOT,
                created_at=_AT + timedelta(milliseconds=index),
            )
        )

    bounded = await harness.delivery.pending(_SPACE, task_id=_TASK)
    assert len(bounded) == OUTBOX_CAP
    assert OUTBOX_CAP == 1000, "the per-task bound is exactly 1,000"

    facts = await harness.delivery.drain(_SPACE, task_id=_TASK, limit=OUTBOX_CAP)
    assert len(facts) == OUTBOX_CAP
    assert all(fact.state is OutboxState.ACKED for fact in facts)
    assert len(harness.inbox.sent) == OUTBOX_CAP, "no send was refused or repeated"

    rest = await harness.delivery.pending(_SPACE, task_id=_TASK)
    assert len(rest) == 5, "the remaining owed intents surfaced; none was lost or stuck"
    assert all(record.state is OutboxState.PENDING for record in rest)

    left = await harness.delivery.drain(_SPACE, task_id=_TASK)
    assert len(left) == 5
    assert await harness.delivery.pending(_SPACE, task_id=_TASK) == ()


@pytest.mark.anyio
async def test_the_bound_is_per_task_not_global(clock: ManualClock) -> None:
    """Two tasks at the bound keep their own 1,000: one busy task cannot hide another's sends."""
    harness = Harness(clock=clock)
    await harness.seed(_task(), _task(task_id=_TASK_TWO))
    for index in range(OUTBOX_CAP + 1):
        at = _AT + timedelta(milliseconds=index)
        await harness.seed(
            _intent(
                fixtures.task_snapshot_message(task_id=_TASK),
                kind=OutboxKind.SNAPSHOT,
                created_at=at,
            ),
            _intent(
                fixtures.task_snapshot_message(task_id=_TASK_TWO),
                kind=OutboxKind.SNAPSHOT,
                task_id=_TASK_TWO,
                created_at=at,
            ),
        )
    assert len(await harness.delivery.pending(_SPACE, task_id=_TASK)) == OUTBOX_CAP
    assert len(await harness.delivery.pending(_SPACE, task_id=_TASK_TWO)) == OUTBOX_CAP
    assert len(await harness.delivery.pending(_SPACE)) == 2 * OUTBOX_CAP


def test_scan_batch_stops_at_the_cap_instead_of_waiting_for_active() -> None:
    """The install-side bound: a full backlog is reported so the caller drains it, not blocks."""
    roomy = scan_batch(
        boundary=1200,
        cursor=0,
        registered=0,
        lifecycle=TaskLifecycle.RUNNING,
        execution=ExecutionCondition.RUNNING,
    )
    assert roomy.window.limit == inputs.PENDING_CAP
    assert roomy.live is True
    assert roomy.backlog is True, "1,200 unregistered events are still owed"

    full = scan_batch(
        boundary=1200,
        cursor=0,
        registered=inputs.PENDING_CAP,
        lifecycle=TaskLifecycle.RUNNING,
        execution=ExecutionCondition.RUNNING,
    )
    assert full.window.empty is True, "no room: the caller drains the 1,000 it already holds"
    assert full.window.limit == 0

    caught_up = scan_batch(
        boundary=80,
        cursor=80,
        registered=10,
        lifecycle=TaskLifecycle.RUNNING,
        execution=ExecutionCondition.RUNNING,
    )
    assert caught_up.window.empty is True, "a caught-up scan waits for live input, not the ledger"
    assert caught_up.backlog is False


# ---------------------------------------------------------------- the three facts (§15)


@pytest.mark.anyio
async def test_an_acknowledgement_is_not_processing(clock: ManualClock) -> None:
    """Inbox receipt moves the outbox to ``acked`` and leaves the Host's obligation standing."""
    harness = Harness(clock=clock)
    await harness.seed(_task())
    intent = _intent(fixtures.task_snapshot_message(task_id=_TASK), kind=OutboxKind.SNAPSHOT)
    await harness.seed(intent)

    fact = await harness.delivery.deliver_once(_SPACE, intent)
    assert fact.acked is True, "the inbox took the message in"
    assert fact.state is OutboxState.ACKED
    assert fact.obligation_kept is True, "a receipt never discharges the assignment"
    assert fact.retry_at is None
    stored = await harness.outbox(intent.message_id)
    assert stored.state is OutboxState.ACKED
    assert stored.acked_at is not None
    assert stored.attempts == 1


@pytest.mark.anyio
async def test_a_refused_input_request_keeps_the_request_and_what_is_owed(
    clock: ManualClock,
) -> None:
    """A retryable refusal keeps the input request durable and owed; it is never dropped.

    The Host is a transport, not a decider: it must not answer a refused input delivery with a
    made-up local decision, so the only records this operation writes are the outbox and the data
    budget. The owed request stays visible for the next attempt.
    """
    harness = Harness(clock=clock, inbox=FakeInbox([MissionErrorCode.TEMPORARILY_UNAVAILABLE]))
    await harness.seed(_task())
    intent = _intent(
        fixtures.event_input(task_id=_TASK, event_id=new_ulid()), kind=OutboxKind.EVENT_INPUT
    )
    await harness.seed(intent)

    fact = await harness.delivery.deliver_once(_SPACE, intent)
    assert fact.acked is False, "a refusal is not a receipt"
    assert fact.state is OutboxState.PENDING, "the request stays owed, not silently dropped"
    assert fact.obligation_kept is True
    assert fact.retry_at == clock.now() + timedelta(seconds=1.0), "the retry ladder starts at 1 s"
    assert fact.reason is not None
    assert "temporarily_unavailable" in fact.reason

    written = await harness.written_keys()
    assert keys.outbox_key(intent.message_id) in written
    assert not {key for key in written if key.startswith(keys.DECISION_REQUESTS_PREFIX)}
    assert not {key for key in written if key.startswith(keys.RECEIPTS_PREFIX)}
    others = {key for key in written if key != keys.task_key(_TASK)}
    assert all(
        key.startswith(keys.OUTBOX_PREFIX) or key.startswith(keys.QUOTA_PREFIX) for key in others
    ), "no second storage path and no fabricated decision"

    # The next due attempt carries the SAME message id and body — the request is not re-created.
    await clock.advance_seconds(1.0)
    due = await harness.delivery.due(_SPACE, task_id=_TASK)
    assert [record.message_id for record in due] == [intent.message_id]
    assert due[0].body == intent.body


@pytest.mark.anyio
async def test_a_retryable_refusal_then_the_ladder_then_a_terminal_refusal(
    clock: ManualClock,
) -> None:
    """The retry ladder is 1/2/4/8/16/30 and then every 30 s; a terminal code stops at blocked."""
    harness = Harness(
        clock=clock,
        inbox=FakeInbox([MissionErrorCode.TEMPORARILY_UNAVAILABLE] * 7),
    )
    await harness.seed(_task())
    intent = _intent(fixtures.task_snapshot_message(task_id=_TASK), kind=OutboxKind.SNAPSHOT)
    await harness.seed(intent)

    delays: list[float] = []
    for _ in range(7):
        due = await harness.delivery.due(_SPACE, task_id=_TASK)
        assert due, "the record must still be due at every rung of the ladder"
        fact = await harness.delivery.deliver_once(_SPACE, due[0])
        assert fact.state is OutboxState.PENDING
        assert fact.retry_at is not None
        delay = (fact.retry_at - clock.now()).total_seconds()
        delays.append(delay)
        await clock.advance_seconds(delay + 0.001)

    assert delays == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0]
    assert delays[-1] == inputs.RETRY_INTERVAL
    assert inputs.RETRY_INTERVAL == 30.0, "30 s is the steady state"

    harness.inbox.refuse(MissionErrorCode.REVISION_CONFLICT)
    due = await harness.delivery.due(_SPACE, task_id=_TASK)
    fact = await harness.delivery.deliver_once(_SPACE, due[0])
    assert fact.state is OutboxState.BLOCKED, "a non-retryable code is not retried"
    assert fact.retry_at is None
    assert fact.acked is False
    assert fact.reason is not None
    assert "revision_conflict" in fact.reason
    stored = await harness.outbox(intent.message_id)
    assert stored.blocked_cause is not None, "the terminal cause is kept, never discarded"
    assert await harness.delivery.due(_SPACE, task_id=_TASK) == (), "blocked is not due again"


@pytest.mark.anyio
async def test_a_retryable_egress_refusal_climbs_the_ladder(clock: ManualClock) -> None:
    """A refusal the egress recheck makes backs off like a failed send, not once a second.

    An event input whose route is not committed yet is refused retryably (§14). Keeping
    ``attempts`` still on that path pinned every retry to the ladder's first rung, so a task
    parked behind a not-yet-visible route was re-committed every second instead of reaching the
    documented 30 s interval.
    """
    harness = Harness(clock=clock)
    await harness.seed(_task())
    intent = _intent(
        fixtures.event_input(task_id=_TASK, event_id=new_ulid()),
        kind=OutboxKind.EVENT_INPUT,
        route_id="R9",
    )
    await harness.seed(intent)

    delays: list[float] = []
    for _ in range(4):
        due = await harness.delivery.due(_SPACE, task_id=_TASK)
        assert due, "the refused record must still be due at every rung of the ladder"
        fact = await harness.delivery.deliver_once(_SPACE, due[0])
        assert fact.state is OutboxState.PENDING
        assert fact.retry_at is not None
        delay = (fact.retry_at - clock.now()).total_seconds()
        delays.append(delay)
        await clock.advance_seconds(delay + 0.001)

    assert delays == [1.0, 2.0, 4.0, 8.0]
    assert harness.inbox.sent == [], "a refusal is decided before anything reaches the peer"
    stored = await harness.outbox(intent.message_id)
    assert stored.attempts == 4


@pytest.mark.anyio
async def test_an_unsettled_inbox_call_is_retried_not_lost(clock: ManualClock) -> None:
    """A transport exception is retried with the same id; it is never read as a receipt."""

    class Broken(FakeInbox):
        async def deliver(self, message: CoreToMission) -> DeliveryReceipt:
            raise TimeoutError("the Missions peer did not answer")

    harness = Harness(clock=clock, inbox=Broken())
    await harness.seed(_task())
    intent = _intent(fixtures.task_snapshot_message(task_id=_TASK), kind=OutboxKind.SNAPSHOT)
    await harness.seed(intent)

    fact = await harness.delivery.deliver_once(_SPACE, intent)
    assert fact.acked is False
    assert fact.state is OutboxState.PENDING
    assert fact.retry_at == clock.now() + timedelta(seconds=1.0)
    assert fact.obligation_kept is True


# ---------------------------------------------------------------- the data budget (§15, §18)


def test_the_data_budget_is_120_an_hour_with_a_burst_of_ten(clock: ManualClock) -> None:
    """Refill is rate-based and restores a spent budget instead of resetting it."""
    assert DATA_QUOTA_PER_HOUR == 120
    assert DATA_QUOTA_BURST == 10
    quota = new_quota(_TASK, clock.now())
    assert quota.burst_tokens == float(DATA_QUOTA_BURST)
    assert quota.rate_per_hour == DATA_QUOTA_PER_HOUR

    granted = 0
    for _ in range(11):
        charge = charge_quota(quota, now=clock.now(), data=True)
        assert charge.allowed is (granted < DATA_QUOTA_BURST)
        if charge.allowed:
            granted += 1
            quota = quota.model_copy(
                update={"burst_tokens": charge.tokens, "refilled_at": clock.now()}
            )
        else:
            assert charge.retry_at == clock.now() + timedelta(seconds=30.0), (
                "one token accrues every 30 s at 120/hour"
            )
    assert granted == DATA_QUOTA_BURST

    # Sixty seconds of refill buys exactly two tokens; an hour cannot exceed the burst capacity.
    minute = charge_quota(
        quota.model_copy(update={"refilled_at": clock.now() - timedelta(seconds=60)}),
        now=clock.now(),
        data=True,
    )
    assert minute.tokens == 1.0, "2 tokens accrued, 1 was spent by this very send"
    hour = charge_quota(
        quota.model_copy(update={"refilled_at": clock.now() - timedelta(hours=1)}),
        now=clock.now(),
        data=True,
    )
    assert hour.tokens == float(DATA_QUOTA_BURST - 1), "the burst is the ceiling, not 120"


def test_control_and_acknowledgement_traffic_is_never_queued_behind_data(
    clock: ManualClock,
) -> None:
    """A spent data budget cannot hold a control or an acknowledgement behind it."""
    spent = new_quota(_TASK, clock.now()).model_copy(update={"burst_tokens": 0.0})
    charge = charge_quota(spent, now=clock.now(), data=False)
    assert charge.allowed is True
    assert charge.tokens == 0.0
    assert charge.retry_at is None


@pytest.mark.anyio
async def test_the_eleventh_data_send_waits_and_then_goes(clock: ManualClock) -> None:
    """The budget is enforced at egress: the 11th input is held, then delivered 30 s later."""
    harness = Harness(clock=clock)
    await harness.seed(_task())
    for index in range(11):
        await harness.seed(
            _intent(
                fixtures.event_input(task_id=_TASK, event_id=new_ulid()),
                kind=OutboxKind.EVENT_INPUT,
                created_at=_AT + timedelta(milliseconds=index),
            )
        )
    facts = await harness.delivery.drain(_SPACE, task_id=_TASK)
    assert len(facts) == 11
    assert sum(1 for fact in facts if fact.state is OutboxState.ACKED) == DATA_QUOTA_BURST
    held = [fact for fact in facts if fact.state is OutboxState.PENDING]
    assert len(held) == 1, "the 11th send is held, not dropped and not sent"
    assert len(harness.inbox.sent) == DATA_QUOTA_BURST, "the peer never saw the held send"
    assert held[0].retry_at == clock.now() + timedelta(seconds=30.0)
    stored = await harness.outbox(held[0].message_id)
    assert stored.state is OutboxState.PENDING
    assert stored.attempts == 0, "a budget hold is not a failed attempt"

    await clock.advance_seconds(30.0)
    assert await harness.delivery.due(_SPACE, task_id=_TASK) != ()
    later = await harness.delivery.drain(_SPACE, task_id=_TASK)
    assert [fact.state for fact in later] == [OutboxState.ACKED]
    assert len(harness.inbox.sent) == DATA_QUOTA_BURST + 1


@pytest.mark.anyio
async def test_the_budget_survives_a_restart(clock: ManualClock) -> None:
    """A rebuilt sender restores the committed balance: a restart never hands back a full burst."""
    harness = Harness(clock=clock)
    await harness.seed(_task())
    await harness.seed(
        new_quota(_TASK, clock.now()).model_copy(update={"burst_tokens": 0.0, "delivered": 10})
    )
    intent = _intent(
        fixtures.event_input(task_id=_TASK, event_id=new_ulid()), kind=OutboxKind.EVENT_INPUT
    )
    await harness.seed(intent)

    rebuilt = MissionDelivery(harness.state, harness.committer, harness.inbox, clock=clock.now)
    fact = await rebuilt.deliver_once(_SPACE, intent)
    assert fact.state is OutboxState.PENDING, "the committed zero balance still binds"
    stored = await harness.state.get(_SPACE, keys.quota_key(_TASK))
    assert stored is not None
    assert MissionQuota.model_validate(stored.value).burst_tokens < 1.0


# ---------------------------------------------------------------- coalescing (§15)


def test_the_coalescing_window_is_five_seconds_on_the_exact_resource_and_version() -> None:
    """Only the same resource and version inside five seconds collapses into the kept event."""
    assert inputs.COALESCE_WINDOW_SECONDS == 5.0
    first = inputs.InputObservation(
        event_id="E1",
        kind="code.ci_finished",
        resource_id="repo/A/pull/42",
        version="sha-a",
        at=_AT,
    )
    within = inputs.InputObservation(
        event_id="E2",
        kind="code.ci_finished",
        resource_id="repo/A/pull/42",
        version="sha-a",
        at=_AT + timedelta(seconds=5.0),
    )
    outside = inputs.InputObservation(
        event_id="E3",
        kind="code.ci_finished",
        resource_id="repo/A/pull/42",
        version="sha-a",
        at=_AT + timedelta(seconds=5.001),
    )
    other_version = inputs.InputObservation(
        event_id="E4",
        kind="code.ci_finished",
        resource_id="repo/A/pull/42",
        version="sha-b",
        at=_AT + timedelta(seconds=1.0),
    )
    other_resource = inputs.InputObservation(
        event_id="E5",
        kind="code.ci_finished",
        resource_id="repo/A/pull/43",
        version="sha-a",
        at=_AT + timedelta(seconds=1.0),
    )

    assert coalesce([first, within]) == ("E2",)
    assert coalesce([first, outside]) == (), "outside the window is a new observation"
    assert coalesce([first, other_version]) == (), "a new version is never swallowed"
    assert coalesce([first, other_resource]) == ()
    assert coalesce([first, within, outside, other_version]) == ("E2",)


# ---------------------------------------------------------------- per-operation recheck (§14)


def _request(
    *,
    kind: OutboxKind = OutboxKind.SNAPSHOT,
    owner_epoch: int = 1,
    route_id: str | None = None,
    control_id: str | None = None,
    message_id: str = "M1",
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
    required_refs: tuple[str, ...] = (),
) -> EgressRequest:
    return EgressRequest(
        space=_SPACE,
        task_id=_TASK,
        message_id=message_id,
        kind=kind,
        owner_epoch=owner_epoch,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        route_id=route_id,
        control_id=control_id,
        required_refs=required_refs,
        body={},
    )


@pytest.mark.anyio
async def test_egress_is_rechecked_per_operation_against_committed_state(
    clock: ManualClock,
) -> None:
    """A withdrawal committed between two sends is seen by the second send, with no cache."""
    harness = Harness(clock=clock)
    await harness.seed(_task())
    egress = CommittedEgress(harness.state)

    first = await egress(_request())
    assert first.allowed is True

    await harness.seed(_task(lifecycle=TaskLifecycle.REVOKED, epoch=2, at=clock.now()))
    second = await egress(_request())
    assert second.allowed is False, "the same check now sees the committed revoke"
    assert second.retryable is False, "an advanced epoch is not a transient failure"
    assert "owner_epoch" in (second.reason or "")

    current = await egress(_request(owner_epoch=2))
    assert current.allowed is False, "a revoked task sends no new work even at the new epoch"
    assert current.reason is not None
    assert "revoked" in current.reason


@pytest.mark.anyio
async def test_a_route_scoped_send_needs_a_still_delivering_route(clock: ManualClock) -> None:
    """A retired route's own revision cannot send; the recheck reads the route, not a memory."""
    harness = Harness(clock=clock)
    await harness.seed(_task(), _route(state=RouteState.ACTIVE))
    egress = CommittedEgress(harness.state)
    active = await egress(_request(kind=OutboxKind.EVENT_INPUT, route_id="R1"))
    assert active.allowed is True

    await harness.seed(_route(state=RouteState.RETIRED))
    retired = await egress(_request(kind=OutboxKind.EVENT_INPUT, route_id="R1"))
    assert retired.allowed is False
    assert retired.retryable is False, "a retired route is terminal, not a transient failure"
    assert "retired" in (retired.reason or "")

    missing = await egress(_request(kind=OutboxKind.EVENT_INPUT, route_id="R9"))
    assert missing.allowed is False
    assert missing.retryable is True


@pytest.mark.anyio
async def test_a_send_backed_by_two_routes_needs_one_of_them_still_delivering(
    clock: ManualClock,
) -> None:
    """A multi-route send carries no single route id, so the recheck runs over the keys it names.

    An input two routes matched is still one send, and the outbox row can name only the set. If
    egress checked nothing in that case, input would go out after every route that authorized it was
    withdrawn — the one direction the module says cannot be undone (§14.1).
    """
    harness = Harness(clock=clock)
    await harness.seed(_task(), _route(route_id="R1"), _route(route_id="R2"))
    egress = CommittedEgress(harness.state)
    named = (keys.route_key("R1"), keys.route_key("R2"))
    request = _request(kind=OutboxKind.EVENT_INPUT, required_refs=named)

    both = await egress(request)
    assert both.allowed is True, "two live routes authorize the send"

    await harness.seed(_route(route_id="R1", state=RouteState.RETIRED))
    one = await egress(request)
    assert one.allowed is True, "one route still delivering is enough"

    await harness.seed(_route(route_id="R2", state=RouteState.REJECTED))
    none = await egress(request)
    assert none.allowed is False, "no live route means the send may not leave"
    assert none.retryable is False, "a withdrawn subscription is terminal, not transient"
    assert "still delivering" in (none.reason or "")

    uncommitted = await egress(
        _request(kind=OutboxKind.EVENT_INPUT, required_refs=(keys.route_key("R9"),))
    )
    assert uncommitted.allowed is False, "a ref that names no committed route authorizes nothing"
    assert uncommitted.retryable is True, "a route not committed yet may still be committed later"


@pytest.mark.anyio
async def test_an_expired_route_cannot_send_and_its_expiry_is_terminal(clock: ManualClock) -> None:
    """A subscription may not outlive the grant that authorized it (§10.1).

    ``delivering`` is INSTALLED/ACTIVE and deliberately ignores time — a committed record cannot
    know when "now" is — so the one component that owns a clock checks it. Expired and retired are
    the same answer to the sender: what authorized the send is gone, and no retry brings it back.
    """
    harness = Harness(clock=clock)
    await harness.seed(_task(), _route(route_id="R1", expires_at=_AT + timedelta(hours=1)))
    egress = CommittedEgress(harness.state, clock=clock.now)

    assert (await egress(_request(kind=OutboxKind.EVENT_INPUT, route_id="R1"))).allowed is True

    await clock.advance_seconds(2 * 3600)
    expired = await egress(_request(kind=OutboxKind.EVENT_INPUT, route_id="R1"))
    assert expired.allowed is False, "the grant ran out; the route no longer authorizes a send"
    assert expired.retryable is False, "time never un-expires a route"
    assert "expired" in (expired.reason or "")

    await harness.seed(_route(route_id="R1", state=RouteState.RETIRED))
    retired = await egress(_request(kind=OutboxKind.EVENT_INPUT, route_id="R1"))
    assert retired.allowed is False
    assert "retired" in (retired.reason or ""), "a withdrawal is reported as itself"


@pytest.mark.anyio
async def test_a_send_naming_several_routes_is_refused_once_all_of_them_have_expired(
    clock: ManualClock,
) -> None:
    """The multi-route check applies the same two facts the single-route one does (§14.1)."""
    harness = Harness(clock=clock)
    await harness.seed(
        _task(),
        _route(route_id="R1", expires_at=_AT + timedelta(hours=1)),
        _route(route_id="R2", expires_at=_AT + timedelta(hours=3)),
    )
    egress = CommittedEgress(harness.state, clock=clock.now)
    request = _request(
        kind=OutboxKind.EVENT_INPUT,
        required_refs=(keys.route_key("R1"), keys.route_key("R2")),
    )

    assert (await egress(request)).allowed is True

    await clock.advance_seconds(2 * 3600)
    one = await egress(request)
    assert one.allowed is True, "one unexpired route still authorizes the send"

    await clock.advance_seconds(2 * 3600)
    none = await egress(request)
    assert none.allowed is False
    assert none.retryable is False, "every route that could have authorized it ran out"
    assert "every route this send names has expired" in (none.reason or "")


@pytest.mark.anyio
async def test_the_sender_gate_reads_the_expiry_with_the_sender_s_own_clock(
    clock: ManualClock,
) -> None:
    """``build_mission_delivery`` wires one clock into due-ness AND expiry (§10.1).

    A default gate with its own idea of "now" would deliver input whose grant already ran out; the
    test pins the wiring, not just the check, by never constructing the gate itself.
    """
    harness = Harness(clock=clock)
    await clock.advance_seconds(2 * 3600)
    await harness.seed(_task(), _route(expires_at=_AT + timedelta(hours=1)))
    intent = _input_intent(route_ids=("R1",))
    await harness.seed(intent)

    (fact,) = await harness.delivery.drain(_SPACE, task_id=_TASK)

    assert fact.state is OutboxState.BLOCKED
    assert harness.inbox.sent == [], "nothing left for a route whose grant ran out"
    row = await harness.outbox(intent.message_id)
    assert row.state is OutboxState.BLOCKED
    assert "expired" in (row.blocked_cause or "")


@pytest.mark.anyio
async def test_a_committed_stop_still_reaches_its_own_old_attempt(clock: ManualClock) -> None:
    """Withdrawing data must never suppress the control that withdraws it (§14.3)."""
    harness = Harness(clock=clock)
    await harness.seed(_task())
    message = _control_message()
    await harness.seed(_control(message_id=message.message_id, target_epoch=1))
    egress = CommittedEgress(harness.state)

    await harness.seed(_task(lifecycle=TaskLifecycle.REVOKED, epoch=2, at=clock.now()))
    allowed = await egress(
        _request(
            kind=OutboxKind.CONTROL,
            control_id="C1",
            owner_epoch=1,
            message_id=message.message_id,
        )
    )
    assert allowed.allowed is True, "the control is checked against its own target epoch"

    forged = await egress(
        _request(kind=OutboxKind.CONTROL, control_id="C1", message_id="not-the-control")
    )
    assert forged.allowed is False
    assert "not the control's" in (forged.reason or "")

    unknown = await egress(_request(kind=OutboxKind.CONTROL, control_id="C9"))
    assert unknown.allowed is False
    assert unknown.retryable is True


@pytest.mark.anyio
async def test_a_start_control_is_refused_once_the_task_is_withdrawn(clock: ManualClock) -> None:
    """A control that adds work cannot outlive the pause or the revoke that withdrew it (F13).

    A pause or a revoke committed after a start supersedes it. Delivering the start anyway would
    run work the Core has withdrawn, so the egress recheck answers for the task's live lifecycle
    here — the one direction where the control's own target is not enough.
    """
    harness = Harness(clock=clock)
    message = _control_message()
    await harness.seed(
        _task(),
        _control(message_id=message.message_id, operation=ControlOperation.START, target_epoch=1),
    )
    egress = CommittedEgress(harness.state)

    def start() -> EgressRequest:
        return _request(
            kind=OutboxKind.CONTROL,
            control_id="C1",
            owner_epoch=1,
            message_id=message.message_id,
        )

    assert (await egress(start())).allowed is True, "a running task may still be started"

    await harness.seed(_task(lifecycle=TaskLifecycle.PAUSING, epoch=1, at=clock.now()))
    pausing = await egress(start())
    assert pausing.allowed is False
    assert pausing.retryable is False, "a withdrawal is terminal for this control"
    assert "pausing" in (pausing.reason or "")

    await harness.seed(_task(lifecycle=TaskLifecycle.REVOKED, epoch=1, at=clock.now()))
    revoked = await egress(start())
    assert revoked.allowed is False
    assert "revoked" in (revoked.reason or "")


@pytest.mark.anyio
async def test_a_start_control_is_refused_once_the_task_runs_another_pair(
    clock: ManualClock,
) -> None:
    """A resume whose pair the task no longer runs must not start the pair it names (F13)."""
    harness = Harness(clock=clock)
    first_dispatch, first_attempt = new_ulid(), new_ulid()
    second_dispatch, second_attempt = new_ulid(), new_ulid()
    message = _control_message()
    await harness.seed(
        _task(dispatch_id=second_dispatch, attempt_id=second_attempt),
        _control(
            message_id=message.message_id,
            operation=ControlOperation.RESUME,
            dispatch_id=first_dispatch,
            attempt_id=first_attempt,
            target_epoch=1,
        ),
    )
    egress = CommittedEgress(harness.state)

    def resume() -> EgressRequest:
        return _request(
            kind=OutboxKind.CONTROL,
            control_id="C1",
            owner_epoch=1,
            message_id=message.message_id,
            dispatch_id=first_dispatch,
            attempt_id=first_attempt,
        )

    superseded = await egress(resume())
    assert superseded.allowed is False, "an older resume is superseded by the newer binding"
    assert "no longer runs" in (superseded.reason or "")

    await harness.seed(
        _control(
            message_id=message.message_id,
            operation=ControlOperation.RESUME,
            dispatch_id=second_dispatch,
            attempt_id=second_attempt,
            target_epoch=1,
            at=clock.now(),
        )
    )
    current = await egress(
        _request(
            kind=OutboxKind.CONTROL,
            control_id="C1",
            owner_epoch=1,
            message_id=message.message_id,
            dispatch_id=second_dispatch,
            attempt_id=second_attempt,
        )
    )
    assert current.allowed is True


@pytest.mark.anyio
async def test_an_uncommitted_task_or_unreadable_record_is_never_sent(
    clock: ManualClock,
) -> None:
    """Nothing leaves for a task that is not committed, and a corrupt row is skipped safely."""
    harness = Harness(clock=clock)
    egress = CommittedEgress(harness.state)
    absent = await egress(_request())
    assert absent.allowed is False
    assert absent.retryable is False

    await harness.state.commit(
        _SPACE,
        [StateChange(key=keys.task_key(_TASK), value={"nonsense": True})],
        _provenance(clock.now()),
    )
    unreadable = await egress(_request())
    assert unreadable.allowed is False
    assert "not committed" in (unreadable.reason or "")

    records = await harness.state.list(_SPACE)
    assert len(records) == 1, "the failed check wrote nothing"


@pytest.mark.anyio
async def test_a_send_whose_binding_moved_is_refused(clock: ManualClock) -> None:
    """A live-injection pair that is no longer the committed binding cannot be sent."""
    harness = Harness(clock=clock)
    dispatch, attempt = new_ulid(), new_ulid()
    await harness.seed(_task(dispatch_id=dispatch, attempt_id=attempt))
    egress = CommittedEgress(harness.state)
    current = await egress(
        _request(kind=OutboxKind.EVENT_INPUT, dispatch_id=dispatch, attempt_id=attempt)
    )
    assert current.allowed is True

    await harness.seed(_task(dispatch_id=new_ulid(), attempt_id=new_ulid(), at=clock.now()))
    moved = await egress(
        _request(kind=OutboxKind.EVENT_INPUT, dispatch_id=dispatch, attempt_id=attempt)
    )
    assert moved.allowed is False
    assert "binding" in (moved.reason or "")


@pytest.mark.anyio
async def test_an_unrenderable_body_is_blocked_not_looped(clock: ManualClock) -> None:
    """A body that is not a committed Core -> Missions message is kept blocked, not retried."""
    harness = Harness(clock=clock)
    await harness.seed(_task())
    intent = MissionOutbox(
        message_id="M1",
        task_id=_TASK,
        kind=OutboxKind.SNAPSHOT,
        body={"type": "not.a.mission.type"},
        body_hash="hash-M1",
        owner_epoch=1,
        created_at=_AT,
        updated_at=_AT,
    )
    await harness.seed(intent)
    fact = await harness.delivery.deliver_once(_SPACE, intent)
    assert fact.state is OutboxState.BLOCKED
    assert fact.retry_at is None
    assert "not a committed" in (fact.reason or "")
    assert harness.inbox.sent == []


@pytest.mark.anyio
async def test_next_due_at_reports_the_soonest_parked_retry(clock: ManualClock) -> None:
    """The drain needs to know when the ladder brings a send back, not only which are due (F15).

    ``due`` answers for now; a send parked on ``next_due_at`` is invisible to it and nothing else
    wakes the drain, so the moment it returns is the only thing a timer can be set from.
    """
    harness = Harness(clock=clock)
    assert await harness.delivery.next_due_at(_SPACE) is None, "nothing owed, no deadline"

    sooner = clock.now() + timedelta(seconds=1)
    later = clock.now() + timedelta(seconds=5)
    await harness.seed(
        _intent(
            fixtures.task_snapshot_message(task_id=_TASK),
            kind=OutboxKind.SNAPSHOT,
            next_due_at=later,
        ),
        _intent(
            fixtures.task_snapshot_message(task_id=_TASK),
            kind=OutboxKind.SNAPSHOT,
            next_due_at=sooner,
        ),
        at=clock.now(),
    )
    assert await harness.delivery.next_due_at(_SPACE) == sooner

    # A record that is due now needs no deadline: the drain sends it, it does not park it.
    await harness.seed(
        _intent(fixtures.task_snapshot_message(task_id=_TASK), kind=OutboxKind.SNAPSHOT),
        at=clock.now(),
    )
    assert await harness.delivery.next_due_at(_SPACE) == sooner

    await harness.delivery.drain(_SPACE)
    parked = await harness.delivery.next_due_at(_SPACE)
    assert parked is not None, "the parked sends are still owed"
    assert parked > clock.now()


@pytest.mark.anyio
async def test_a_finished_send_is_never_re_sent(clock: ManualClock) -> None:
    """A terminal transport state is inert: a second call reports it and sends nothing."""
    harness = Harness(clock=clock)
    await harness.seed(_task())
    intent = _intent(fixtures.task_snapshot_message(task_id=_TASK), kind=OutboxKind.SNAPSHOT)
    await harness.seed(intent)
    first = await harness.delivery.deliver_once(_SPACE, intent)
    assert first.state is OutboxState.ACKED

    done = intent.model_copy(update={"state": OutboxState.DONE})
    await harness.seed(done)
    fact = await harness.delivery.deliver_once(_SPACE, done)
    assert fact.state is OutboxState.DONE
    assert fact.obligation_kept is False, "only a Core-set done discharges the obligation"
    assert len(harness.inbox.sent) == 1


# ---------------------------------------------------------------- the doorbell signal (§14.2)


@pytest.mark.anyio
async def test_the_doorbell_signal_only_wakes_the_durable_scan(clock: ManualClock) -> None:
    """The fan-out never blocks and nothing depends on it: the durable cursor is the source."""
    harness = Harness(clock=clock)
    waiter = asyncio.get_running_loop().create_task(harness.delivery.wait_for_wake())
    for _ in range(10):
        await asyncio.sleep(0)
    assert not waiter.done(), "nothing has been recorded yet"

    harness.delivery.ingest_recorded(_SPACE, _app_event(new_ulid()), 7)
    await asyncio.wait_for(waiter, timeout=1.0)
    assert harness.delivery.woken == 1

    check = asyncio.get_running_loop().create_task(harness.delivery.wait_for_wake())
    for _ in range(10):
        await asyncio.sleep(0)
    assert not check.done(), "the signal is consumed once, never sticky"
    check.cancel()


@pytest.mark.anyio
async def test_a_wake_before_the_first_wait_is_remembered(clock: ManualClock) -> None:
    """The wake event exists from construction, so a signal raised before any wait is not lost.

    The Runtime first attempts what a restart owed and only then waits, so a message recorded in
    that window has to be kept: with an event created on the first wait, that recording would be
    dropped and the outbox would sleep through the work it announced.
    """
    harness = Harness(clock=clock)

    harness.delivery.ingest_recorded(_SPACE, _app_event(new_ulid()), 7)

    await asyncio.wait_for(harness.delivery.wait_for_wake(), timeout=1.0)
    assert harness.delivery.woken == 1


# ---------------------------------------------------------------- the runtime's wake loop (§15)


class _SilentSender:
    """A sender in a quiet space: its wake signal never fires, only a deadline can return (§15)."""

    def __init__(self) -> None:
        self.scans = 0
        self.twice = asyncio.Event()

    async def drain(
        self, space: str, *, task_id: str | None = None, limit: int | None = None
    ) -> tuple[Any, ...]:
        """Send nothing: the only send this stub owes is parked past the moment of the scan."""
        return ()

    async def due(
        self,
        space: str,
        *,
        task_id: str | None = None,
        now: datetime | None = None,
        limit: int | None = None,
    ) -> tuple[Any, ...]:
        """Count one scan and signal the second, which only a deadline can reach."""
        self.scans += 1
        if self.scans >= 2:
            self.twice.set()
        return ()

    async def next_due_at(self, space: str) -> datetime | None:
        """The ladder's next rung, always a moment from now, as a live park would be."""
        return datetime.now(UTC) + timedelta(milliseconds=50)

    def now(self) -> datetime:
        """The instant a due decision would be made against."""
        return datetime.now(UTC)

    async def wait_for_wake(self) -> None:
        """Never answer: whether the loop moves again is exactly what this test asks."""
        await asyncio.Event().wait()


@pytest.mark.anyio
async def test_the_drain_wakes_itself_at_the_next_scheduled_retry(tmp_path: Path) -> None:
    """A quiet space's drain comes back at the retry's own deadline, with no doorbell (F15).

    ``wait_for_wake`` alone waits for a recording that never comes: a send parked on
    ``next_due_at`` has no new message behind it, so the ladder stops at its first rung and the
    message stays owed until something unrelated wakes the scan. The sender here reports no
    recording ever, so its second scan can only come from the deadline the drain computes.
    """
    built = helpers.build_runtime(tmp_path)
    sender = _SilentSender()
    built.runtime.mission_delivery = cast("MissionDelivery", sender)
    built.runtime._mission_spaces = (_SPACE,)

    loop = asyncio.get_running_loop().create_task(built.runtime._drain_missions())
    try:
        await asyncio.wait_for(sender.twice.wait(), timeout=2.0)
    finally:
        loop.cancel()
        with suppress(asyncio.CancelledError):
            await loop

    assert sender.scans == 2, "one scan per deadline, not a spin"


@pytest.mark.anyio
async def test_a_retry_parked_on_the_ladder_is_attempted_without_a_doorbell(tmp_path: Path) -> None:
    """A retry in a quiet space runs when it becomes due, not when a doorbell happens to ring (F15).

    The doorbell only reports newly recorded messages, and the retry ladder records no new message:
    a send parked on ``next_due_at`` therefore has nothing coming, so without a deadline in the
    drain's wait its ladder stops at the first rung and the send stays owed until something
    unrelated wakes the scan.

    The park must be made by a live attempt. A record seeded with a future ``next_due_at`` proves
    nothing here, because recovery re-arms every owed intent to ``now`` when the Runtime starts
    (§17 step 5): the drain then finds it due at once and the timer is never consulted, so such a
    test passes with or without the deadline.
    """
    intent = _intent(fixtures.task_snapshot_message(task_id=_TASK), kind=OutboxKind.SNAPSHOT)
    inbox = _FlakyOnceInbox(intent.message_id)
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)

    async def scenario() -> None:
        assert built.committer is not None
        await built.committer.commit_mission(
            _SPACE, MissionCommit(records=(_task(),), intents=(intent,)), trigger="test.seed"
        )
        await built.runtime.start()
        try:
            # The first attempt is refused retryably, so only the deadline brings the second one.
            await asyncio.wait_for(inbox.reached.wait(), timeout=5.0)
        finally:
            await built.runtime.stop()

    await scenario()

    attempts = [sent for sent in inbox.sent if sent.message_id == intent.message_id]
    assert len(attempts) == 2, "one refusal, then the rung the ladder scheduled"


@pytest.mark.anyio
async def test_the_runtime_drains_a_backlog_larger_than_one_batch(tmp_path: Path) -> None:
    """A start delivers a backlog past ``batch``: the loop keeps draining while work is due.

    A restart can owe one control plus one intent per resumed task, while ``drain`` stops at its
    batch (32). Sending one batch per wake would leave the 8 intents past it owed with no signal
    coming, so the runtime's loop drains until ``due`` is empty.
    """
    backlog = 40
    intents = tuple(
        _intent(
            fixtures.task_snapshot_message(task_id=_TASK),
            kind=OutboxKind.SNAPSHOT,
            created_at=_AT + timedelta(milliseconds=index),
        )
        for index in range(backlog)
    )
    inbox = _WatchedInbox([intent.message_id for intent in intents])
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)

    async def scenario() -> None:
        assert built.committer is not None
        await built.committer.commit_mission(
            _SPACE, MissionCommit(records=(_task(),), intents=intents), trigger="test.seed"
        )
        await built.runtime.start()
        try:
            await asyncio.wait_for(inbox.reached.wait(), timeout=5.0)
        finally:
            await built.runtime.stop()

    await scenario()

    delivered = {message.message_id for message in inbox.sent}
    watched = {intent.message_id for intent in intents}
    assert len(watched & delivered) > _BATCH, "one batch per wake would have drained only 32"
    assert watched <= delivered, "every intent committed before the start was delivered"


@pytest.mark.anyio
async def test_a_runtime_with_a_transport_registers_the_sender_as_a_mission_consumer(
    tmp_path: Path,
) -> None:
    """The doorbell fan-out reaches the sender, so a recorded message wakes the outbox drain.

    Registering only the bridge leaves ``ingest_recorded`` uncalled, which is exactly the wake the
    drain waits for; a recorded message must therefore reach the sender too (§14.2).
    """
    built = helpers.build_runtime(tmp_path, missions_inbox=FakeInbox())
    delivery = built.runtime.mission_delivery
    assert delivery is not None
    assert delivery in built.runtime.doorbell.missions

    await built.runtime.doorbell.ingest(
        _SPACE, MessageBatch(messages=[helpers.event(_SPACE, "notes.page_saved")])
    )

    assert delivery.woken == 1


# ------------------------------------------------- crossed with registration (§12.2, §15)


@pytest.mark.anyio
async def test_a_send_is_rendered_from_its_row_as_it_exists_under_the_lock(
    clock: ManualClock,
) -> None:
    """A widening that lands between the drain's listing and the send is what the Mission gets.

    The drain lists the outbox and then sends; registering a later route rewrites that same row in
    between. Rendering the listed snapshot would deliver a message naming only the route that
    matched first while the committed row names both — the self-contradiction a Mission would read
    as provenance (§12.1). The attempt therefore re-reads its row, under the task's send lock,
    before it decides anything.
    """
    harness = Harness(clock=clock)
    await harness.seed(_task(), _route(route_id="R1"), _route(route_id="R2"))
    intent = _input_intent(route_ids=("R1",))
    await harness.seed(intent)
    stale = await harness.outbox(intent.message_id)

    # The registration pass widens the row the sender listed a moment ago.
    widened = _reauthorized(stale, ("R1", "R2"))
    await harness.seed(widened)

    await harness.delivery.deliver_once(_SPACE, stale)

    (sent,) = harness.inbox.sent
    payload = cast(EventInputPayload, sent.payload)
    assert [ref.route_id for ref in payload.routes] == ["R1", "R2"], (
        "the delivered body names what the row authorizes now, not what it said when listed"
    )
    row = await harness.outbox(intent.message_id)
    assert row.state is OutboxState.ACKED
    assert row.required_refs == (keys.route_key("R1"), keys.route_key("R2"))
    assert row.body_hash == widened.body_hash, "the settlement keeps the widened row as it is"


@pytest.mark.anyio
async def test_a_widening_that_lands_while_the_outcome_settles_is_not_reverted(
    clock: ManualClock,
) -> None:
    """The transport outcome must not overwrite a row someone else widened (§12.2).

    The bytes that already left are the ones the row authorized at send time and cannot be changed
    under that id (§12.1), but the row itself must keep the wider authorization the registration
    pass committed: settling the stale copy would drop the refs a live route earned, and egress
    would then refuse the very row that says the Mission was told.
    """
    holder: dict[str, Any] = {}
    inbox = _WideningInbox(lambda: holder["widen"]())
    harness = Harness(clock=clock, inbox=inbox)
    await harness.seed(_task(), _route(route_id="R1"), _route(route_id="R2"))
    intent = _input_intent(route_ids=("R1",))
    await harness.seed(intent)
    widened = _reauthorized(intent, ("R1", "R2"))

    async def widen() -> None:
        await harness.seed(widened)

    holder["widen"] = widen

    await harness.delivery.deliver_once(_SPACE, await harness.outbox(intent.message_id))

    assert inbox.committed, "the interleaving happened, so this is the case it claims to be"
    (sent,) = harness.inbox.sent
    assert [ref.route_id for ref in cast(EventInputPayload, sent.payload).routes] == ["R1"], (
        "the message that left is the one the row authorized when it left"
    )
    row = await harness.outbox(intent.message_id)
    assert row.state is OutboxState.ACKED
    assert row.required_refs == (keys.route_key("R1"), keys.route_key("R2")), (
        "the widening committed mid-settlement is not reverted"
    )
    assert row.body_hash == widened.body_hash
    assert len(harness.inbox.sent) == 1, "one id is never delivered twice with two bodies"


@pytest.mark.anyio
async def test_a_settle_that_loses_the_version_race_re_reads_instead_of_overwriting(
    clock: ManualClock,
) -> None:
    """A commit that lands between the read and the write makes the write fail, not win (§12.2).

    The settle is CAS-tokened by the space version, so a concurrent commit is detected instead of
    silently overwritten. The retry re-reads the row it was about to settle and commits against the
    state that actually won.
    """
    harness = Harness(clock=clock)
    await harness.seed(_task(), _route(route_id="R1"))
    intent = _input_intent(route_ids=("R1",))
    await harness.seed(intent)
    other = _input_intent(route_ids=("R1",))
    real = harness.committer
    calls: list[Any] = []

    class _RacingCommitter:
        """The real committer, preceded once by an unrelated commit that moves the version."""

        async def commit_mission(self, space: str, plan: MissionCommit, **kwargs: Any) -> Any:
            calls.append(plan)
            if len(calls) == 1:
                await real.commit_mission(
                    _SPACE, MissionCommit(records=(other,)), trigger="test.concurrent-writer"
                )
            return await real.commit_mission(space, plan, **kwargs)

    harness.delivery._committer = _RacingCommitter()

    await harness.delivery.deliver_once(_SPACE, await harness.outbox(intent.message_id))

    row = await harness.outbox(intent.message_id)
    assert row.state is OutboxState.ACKED, "the settle retried and landed on the newer version"
    assert len(calls) == 2, "the first attempt was rejected by the CAS, so the settle retried"
    assert (await harness.outbox(other.message_id)).state is OutboxState.PENDING, (
        "the concurrent write survived: nothing was overwritten by the retry"
    )
    assert len(harness.inbox.sent) == 1, "the message itself was delivered exactly once"


@pytest.mark.anyio
async def test_a_send_another_attempt_already_acknowledged_is_not_delivered_again(
    clock: ManualClock,
) -> None:
    """A row the inbox already answered must not go out a second time under its own id (§15).

    The guard after the re-read covers ``DONE`` and ``BLOCKED``; ``ACKED`` is the state that says
    "the Mission returned a receipt for this message id", which is the one a second attempt would
    duplicate. Reporting it as unacknowledged would also deny a receipt the row records.
    """
    harness = Harness(clock=clock)
    await harness.seed(_task(), _route(route_id="R1"))
    intent = _input_intent(route_ids=("R1",))
    await harness.seed(intent)
    stale = await harness.outbox(intent.message_id)

    first = await harness.delivery.deliver_once(_SPACE, stale)
    second = await harness.delivery.deliver_once(_SPACE, stale)

    assert first.state is OutboxState.ACKED
    assert len(harness.inbox.sent) == 1, "one message id is handed over once, whatever lists it"
    assert second.state is OutboxState.ACKED
    assert second.acked is True, "the row holds a receipt; the answer must not contradict it"
    assert second.attempts == first.attempts, "no second send means no second spend of the ladder"


@pytest.mark.anyio
async def test_a_settle_that_loses_every_race_still_stamps_that_the_bytes_may_have_left(
    clock: ManualClock,
) -> None:
    """Losing the outcome must not lose the one fact that keeps the row from being re-rendered.

    The full settle is versioned, so three concurrent commits can make every attempt fail. That is
    survivable for the state transition (the next drain decides again), but not for ``sent_at``:
    an unstamped row that already left is exactly what a later registration pass would re-render,
    which is how one message id comes to carry two bodies (§12.1).
    """
    harness = Harness(clock=clock)
    await harness.seed(_task(), _route(route_id="R1"))
    intent = _input_intent(route_ids=("R1",))
    await harness.seed(intent)
    real = harness.committer
    losses = {"left": 3}

    class _LosingCommitter:
        """Every full settle loses the version race; the stamp that follows still lands."""

        async def commit_mission(self, space: str, plan: MissionCommit, **kwargs: Any) -> Any:
            if losses["left"]:
                losses["left"] -= 1
                raise StaleDecision
            return await real.commit_mission(space, plan, **kwargs)

    harness.delivery._committer = _LosingCommitter()

    (fact,) = await harness.delivery.drain(_SPACE, task_id=_TASK)

    assert losses["left"] == 0, "the full outcome really did lose every attempt it makes"
    assert len(harness.inbox.sent) == 1, "the message did go out; it is the receipt that was lost"
    row = await harness.outbox(intent.message_id)
    assert row.sent_at is not None, "a row that may have left must never stay re-widenable"
    assert row.state is OutboxState.PENDING, "the lost transition is not faked into the row"
    assert fact.acked is False, "nothing acknowledged this send durably"
    assert fact.retry_at is not None, "the send is still owed, so it is reported due now"


@pytest.mark.anyio
async def test_a_lost_race_that_stamps_the_send_still_charges_the_bytes_it_spent(
    clock: ManualClock,
) -> None:
    """The budget must follow the bytes, even when the outcome that would have recorded it lost.

    A send that reached the inbox spent data quota before it was handed over, and the outcome
    carrying that charge is exactly what the versioned settle may fail to commit. Stamping only
    ``sent_at`` would leave the committed balance untouched while the bytes did go out, so the task
    would send past its own ceiling until an unrelated commit caught the charge up (§15).
    """
    harness = Harness(clock=clock)
    await harness.seed(_task(), _route(route_id="R1"))
    intent = _input_intent(route_ids=("R1",))
    await harness.seed(intent)
    real = harness.committer
    losses = {"left": 3}

    class _LosingCommitter:
        """Every full settle loses the version race; the stamp that follows still lands."""

        async def commit_mission(self, space: str, plan: MissionCommit, **kwargs: Any) -> Any:
            if losses["left"]:
                losses["left"] -= 1
                raise StaleDecision
            return await real.commit_mission(space, plan, **kwargs)

    harness.delivery._committer = _LosingCommitter()

    await harness.delivery.drain(_SPACE, task_id=_TASK)

    assert losses["left"] == 0, "the full outcome really did lose every attempt it makes"
    assert len(harness.inbox.sent) == 1, "the message did go out, so its data quota is spent"
    stored = await harness.state.get(_SPACE, keys.quota_key(_TASK))
    assert stored is not None, "the stamp committed the charge, not just the row"
    quota = MissionQuota.model_validate(stored.value)
    assert quota.delivered == 1, "the delivery the bytes represent is counted, not lost"
    assert quota.burst_tokens < float(DATA_QUOTA_BURST), "the balance reflects the charge"


@pytest.mark.anyio
async def test_a_settle_that_cannot_record_anything_leaves_the_row_as_it_was(
    clock: ManualClock,
) -> None:
    """The tail case is reported, not papered over: nothing written, the row still owed (§12.2).

    With every commit refused there is no honest write left. The sender says so, keeps the row
    untouched rather than inventing progress, and leaves the next pass to decide again.
    """
    harness = Harness(clock=clock)
    await harness.seed(_task(), _route(route_id="R1"))
    intent = _input_intent(route_ids=("R1",))
    await harness.seed(intent)

    class _RefusingCommitter:
        """A committer that never accepts anything: every versioned write is stale."""

        async def commit_mission(self, space: str, plan: MissionCommit, **kwargs: Any) -> Any:
            raise StaleDecision

    harness.delivery._committer = _RefusingCommitter()

    (fact,) = await harness.delivery.drain(_SPACE, task_id=_TASK)

    row = await harness.outbox(intent.message_id)
    assert row.sent_at is None, "nothing was written, so nothing is claimed"
    assert row.state is OutboxState.PENDING
    assert row.attempts == 0, "no outcome landed, so the ladder did not advance"
    assert fact.acked is False
    assert fact.retry_at is not None, "the send stays owed and is reported for a retry"
