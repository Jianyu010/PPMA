"""Startup composes the mission halves: the survey, the space marker and the outbox sender.

The Runtime is the only place that knows which spaces a restart must recover, so the mission
wiring is decided here: which spaces the survey runs for, whether an outbox sender exists at all,
and when it starts and stops. These tests drive the real ``Runtime`` over in-memory stores and
assert on committed records plus the composed attributes, with a fake Missions peer standing in
for the transport (handoff 2026-10-22 §15, §17, §20 slice 6).
"""

import asyncio
import logging
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.common.mission_protocol import (
    CoreToMission,
    DeliveryReceipt,
    DeliveryStatus,
    ExecutionCondition,
    TaskControlPayload,
    TaskLifecycle,
    TaskSnapshotPayload,
)
from ppma.core import records
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import (
    ControlState,
    MissionControl,
    MissionOutbox,
    MissionTask,
    OutboxKind,
    OutboxState,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.mission_control.survey import MissionResumption
from ppma.runtime import service
from ppma.runtime.mission_delivery import MissionDelivery
from ppma_contracts.ids import new_ulid
from tests.mission_contract import fixtures
from tests.runtime import helpers

AT = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)
SPACE = "me"
TASK_ID = new_ulid()


class _Inbox:
    """A fake Missions peer: it receives what the Host sends and answers as the wire format does."""

    def __init__(self) -> None:
        self.delivered: list[str] = []
        self.messages: list[CoreToMission] = []
        self.received = asyncio.Event()

    async def deliver(self, message: CoreToMission) -> DeliveryReceipt:
        self.delivered.append(message.message_id)
        self.messages.append(message)
        self.received.set()
        return DeliveryReceipt(message_id=message.message_id, status=DeliveryStatus.RECEIVED)


def _run(coroutine: object) -> object:
    return asyncio.run(coroutine)  # type: ignore[arg-type]


def _task() -> MissionTask:
    """A committed task a restart may resume: it never ran, and its checkpoint is recorded."""
    return MissionTask(
        task_id=TASK_ID,
        space=SPACE,
        work_key="thesis",
        worker_key="worker-1",
        partition="p1",
        task_revision=0,
        owner_epoch=0,
        lifecycle=TaskLifecycle.READY,
        execution=ExecutionCondition.STOPPED,
        checkpoint_ref="ckpt-1",
        created_at=AT,
        updated_at=AT,
    )


def test_a_mission_only_space_is_marked_so_a_restart_finds_it(tmp_path: Path) -> None:
    """A space whose only commits are mission commits is still surveyed after a restart.

    ``record_inbound`` marks its space for restart recovery; a mission commit must too, or a task
    committed in a fresh space is never surveyed, resumed or delivered (§17 step 1).
    """
    built = helpers.build_runtime(tmp_path)

    async def scenario() -> None:
        assert built.committer is not None
        await built.committer.commit_mission(
            SPACE, MissionCommit(records=(_task(),)), trigger="test.seed"
        )
        markers = await built.state.list(records.SYSTEM_SPACE, prefix=records.SPACES_PREFIX)
        assert [record.key for record in markers] == [records.space_key(SPACE)]

    _run(scenario())


def test_startup_surveys_and_resumes_the_work_a_crash_left_behind(tmp_path: Path) -> None:
    """``start`` runs the §17 survey for every marked space and commits its one resume plan."""
    built = helpers.build_runtime(tmp_path, missions_inbox=_Inbox())

    async def scenario() -> None:
        assert built.committer is not None
        await built.committer.commit_mission(
            SPACE, MissionCommit(records=(_task(),)), trigger="test.seed"
        )
        await built.runtime.start()
        try:
            assert SPACE in built.runtime._mission_spaces
            controls = await built.state.list(SPACE, prefix=keys.CONTROLS_PREFIX)
            assert len(controls) == 1, "the survey commits exactly one start/resume control"
            control = MissionControl.model_validate(dict(controls[0].value))
            assert control.task_id == TASK_ID
            assert control.state is ControlState.COMMITTED
            # The control is delivered, never assumed: its send intent is durable and owed.
            intents = await built.state.list(SPACE, prefix=keys.OUTBOX_PREFIX)
            assert [intent.key for intent in intents] == [keys.outbox_key(control.message_id)]
            assert MissionOutbox.model_validate(dict(intents[0].value)).state is OutboxState.PENDING
        finally:
            await built.runtime.stop()

    _run(scenario())


def test_a_recovered_start_is_delivered_with_the_pair_the_commit_bound(tmp_path: Path) -> None:
    """§2's order, end to end: the Core commits the binding, then the Host delivers the control.

    A control that only exists as an internal summary renders as nothing and is never delivered at
    all; one delivered without a committed binding names an execution the Core has no record of.
    So the delivered message must be a ``task.control`` whose pair is the pair the same commit
    bound, and the outbox record must move to ``acked`` on the peer's receipt.
    """
    inbox = _Inbox()
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)

    async def scenario() -> None:
        assert built.committer is not None
        await built.committer.commit_mission(
            SPACE, MissionCommit(records=(_task(),)), trigger="test.seed"
        )
        await built.runtime.start()
        try:
            await asyncio.wait_for(inbox.received.wait(), timeout=5)
            controls = await built.state.list(SPACE, prefix=keys.CONTROLS_PREFIX)
            control = MissionControl.model_validate(dict(controls[0].value))

            message = inbox.messages[0]
            assert message.type == "task.control"
            assert message.message_id == control.message_id
            payload = message.payload
            assert isinstance(payload, TaskControlPayload)
            assert payload.control_id == control.control_id
            assert payload.operation is control.operation

            # The pair on the wire is the pair committed before delivery, never a later invention.
            record = await built.state.get(SPACE, keys.task_key(TASK_ID))
            assert record is not None
            task = MissionTask.model_validate(dict(record.value))
            assert task.current_pair is not None
            assert (message.dispatch_id, message.attempt_id) == task.current_pair
            assert task.execution is ExecutionCondition.STARTING

            sent = await built.state.get(SPACE, keys.outbox_key(control.message_id))
            assert sent is not None
            assert MissionOutbox.model_validate(dict(sent.value)).state is OutboxState.ACKED
        finally:
            await built.runtime.stop()

    _run(scenario())


def test_a_surveyed_space_reports_what_it_will_resume(tmp_path: Path) -> None:
    """The facade seam a composition root calls returns the plan, not just a side effect."""
    built = helpers.build_runtime(tmp_path)

    async def scenario() -> None:
        assert built.committer is not None
        await built.committer.commit_mission(
            SPACE, MissionCommit(records=(_task(),)), trigger="test.seed"
        )
        resumption = await built.runtime._core.resume_missions(SPACE)
        assert isinstance(resumption, MissionResumption)
        assert resumption.survey.space == SPACE
        assert resumption.survey.resume == (TASK_ID,)
        assert resumption.survey.held == ()
        assert resumption.version >= 1

    _run(scenario())


def test_the_outbox_sender_exists_only_when_a_transport_is_wired(tmp_path: Path) -> None:
    """No Missions peer means no sender: what the outbox owes stays durable (§15)."""
    without = helpers.build_runtime(tmp_path / "without")
    with_peer = helpers.build_runtime(tmp_path / "with", missions_inbox=_Inbox())

    assert without.runtime.mission_delivery is None
    assert with_peer.runtime.mission_delivery is not None


def test_start_raises_the_sender_and_stop_cancels_it(tmp_path: Path) -> None:
    """The sender is a background task: started after recovery, stopped before the close."""
    built = helpers.build_runtime(tmp_path, missions_inbox=_Inbox())

    async def scenario() -> None:
        assert built.committer is not None
        await built.committer.commit_mission(
            SPACE, MissionCommit(records=(_task(),)), trigger="test.seed"
        )
        await built.runtime.start()
        assert built.runtime.mission_delivery is not None
        drain = built.runtime._mission_drain
        assert drain is not None
        assert not drain.done()
        await built.runtime.stop()
        assert built.runtime._mission_drain is None

    _run(scenario())


def test_a_space_created_after_start_is_drained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A space that appears while the runtime serves is delivered without a restart (§15, F4).

    ``start`` can only snapshot the spaces it knows. A mission commit in a fresh space marks it
    (``commit_mission`` → ``mark_space``), and that durable mark is the signal the startup
    snapshot cannot have seen, so the drain reads the marks again on every pass. Raising the
    drain only when the snapshot was non-empty left a runtime that started on an empty store
    unable to deliver anything ever.
    """
    inbox = _Inbox()
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)
    space = "team"

    async def scenario() -> None:
        assert built.committer is not None
        await built.runtime.start()
        try:
            # Nothing is committed yet: the startup snapshot sees no space at all.
            assert built.runtime._mission_spaces == ()
            assert built.runtime._mission_drain is not None, (
                "a wired sender must run even when no space exists yet"
            )
            task = MissionTask(
                task_id=TASK_ID,
                space=space,
                work_key="thesis",
                worker_key="worker-1",
                partition="p1",
                task_revision=0,
                owner_epoch=0,
                lifecycle=TaskLifecycle.RUNNING,
                execution=ExecutionCondition.RUNNING,
                created_at=AT,
                updated_at=AT,
            )
            view = fixtures.snapshot(task_id=TASK_ID, revision=0, epoch=0)
            message = fixtures.task_snapshot_message(
                task_id=TASK_ID, revision=0, epoch=0
            ).model_copy(
                update={
                    "space": space,
                    "payload": TaskSnapshotPayload(
                        snapshot=view.model_copy(update={"space": space})
                    ),
                }
            )
            intent = MissionOutbox(
                message_id=message.message_id,
                task_id=TASK_ID,
                kind=OutboxKind.SNAPSHOT,
                body=message.model_dump(mode="json"),
                body_hash="0" * 64,
                owner_epoch=0,
                created_at=AT,
                updated_at=AT,
            )
            original_mark = built.committer.mark_space
            delivery = built.runtime.mission_delivery
            assert delivery is not None
            original_wait = delivery.wait_for_wake
            drained_marker = asyncio.Event()

            async def waiting_after_mark() -> None:
                if space in built.runtime._mission_spaces:
                    drained_marker.set()
                await original_wait()

            async def yielding_mark(marked_space: str) -> None:
                await original_mark(marked_space)
                delivery.wake()
                # Force the sender to observe the marker before the outbox commit.
                await asyncio.wait_for(drained_marker.wait(), timeout=2)

            monkeypatch.setattr(delivery, "wait_for_wake", waiting_after_mark)
            monkeypatch.setattr(built.committer, "mark_space", yielding_mark)
            await built.committer.commit_mission(
                space, MissionCommit(records=(task,), intents=(intent,)), trigger="test.seed"
            )

            await asyncio.wait_for(inbox.received.wait(), timeout=8)
            assert [sent.message_id for sent in inbox.messages] == [intent.message_id]
            assert space in built.runtime._mission_spaces, "the mark was picked up, not forgotten"
        finally:
            await built.runtime.stop()

    _run(scenario())


def test_a_failing_drain_pass_does_not_kill_the_sender(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One transient storage error must not end mission delivery for the process's life.

    ``_drain_missions`` is a fire-and-forget task: nothing inspects it and nothing restarts it, so
    an exception escaping one pass means the outbox is never drained again. Only the loop body's
    own guard keeps a later doorbell or timer able to deliver what is still owed (§15).
    """
    inbox = _Inbox()
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)
    space = "team"
    failing = {"armed": False}

    async def flaky() -> tuple[str, ...]:
        if failing["armed"]:
            failing["armed"] = False
            raise RuntimeError("database is locked")
        return ("team",)

    monkeypatch.setattr(built.runtime, "_mission_spaces_now", flaky)

    async def scenario() -> None:
        assert built.committer is not None
        await built.runtime.start()
        try:
            failing["armed"] = True
            task = MissionTask(
                task_id=TASK_ID,
                space=space,
                work_key="thesis",
                worker_key="worker-1",
                partition="p1",
                task_revision=0,
                owner_epoch=0,
                lifecycle=TaskLifecycle.RUNNING,
                execution=ExecutionCondition.RUNNING,
                created_at=AT,
                updated_at=AT,
            )
            view = fixtures.snapshot(task_id=TASK_ID, revision=0, epoch=0)
            message = fixtures.task_snapshot_message(
                task_id=TASK_ID, revision=0, epoch=0
            ).model_copy(
                update={
                    "space": space,
                    "payload": TaskSnapshotPayload(
                        snapshot=view.model_copy(update={"space": space})
                    ),
                }
            )
            intent = MissionOutbox(
                message_id=message.message_id,
                task_id=TASK_ID,
                kind=OutboxKind.SNAPSHOT,
                body=message.model_dump(mode="json"),
                body_hash="0" * 64,
                owner_epoch=0,
                created_at=AT,
                updated_at=AT,
            )
            await built.committer.commit_mission(
                space, MissionCommit(records=(task,), intents=(intent,)), trigger="test.seed"
            )
            await asyncio.wait_for(inbox.received.wait(), timeout=10)
            assert [sent.message_id for sent in inbox.messages] == [intent.message_id]
            assert built.runtime._mission_drain is not None
            assert not built.runtime._mission_drain.done(), "the sender outlived the failed pass"
        finally:
            await built.runtime.stop()

    _run(scenario())


def test_a_failed_pass_waits_a_bounded_moment_not_for_a_doorbell(tmp_path: Path) -> None:
    """A pass that failed while work is still due must not park until some unrelated wake.

    ``next_due_at`` skips a record whose due time has already passed, so a failed pass leaves the
    drain with owed work and no timer at all. Without a bounded retry the outbox would wait for a
    doorbell that a quiet space never rings (§15).
    """
    inbox = _Inbox()
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)

    async def scenario() -> None:
        delivery = built.runtime.mission_delivery
        assert delivery is not None
        started = asyncio.get_running_loop().time()
        await built.runtime._wait_for_mission_work(delivery, cap=service.MISSION_DRAIN_RETRY_S)
        waited = asyncio.get_running_loop().time() - started
        assert waited < 5, f"a failed pass waited {waited:.1f}s for a wake that never comes"

    _run(scenario())


def test_a_repeated_drain_failure_backs_off_to_a_ceiling() -> None:
    """A failure that survives every pass must not be retried at a fixed one-hertz rate (§15).

    The first retry stays short because most failures are transient (a locked database, a
    restarting peer), but a persistent one would otherwise log a traceback and rebuild the whole
    due set once a second for the rest of the process's life.
    """
    delays = [service._mission_drain_delay(failures) for failures in range(1, 8)]
    assert delays == [1.0, 2.0, 4.0, 8.0, 16.0, service.MISSION_DRAIN_BACKOFF_MAX_S, 30.0]
    assert service.MISSION_DRAIN_BACKOFF_MAX_S == 30.0


def test_a_long_streak_of_failures_stays_at_the_ceiling_instead_of_overflowing() -> None:
    """``2.0 ** 1024`` raises, and this helper runs in the handler that keeps the drain alive (§15).

    An outage that lasts long enough reaches the exponent's limit, so capping only the product
    would let the ladder raise :exc:`OverflowError` from the very code that is backing off. The
    drain is fire-and-forget and ``stop`` gathers it with ``return_exceptions=True``, so that raise
    would stop mission delivery for the rest of the process's life with no log line at all.
    """
    assert service._mission_drain_delay(1025) == service.MISSION_DRAIN_BACKOFF_MAX_S
    assert service._mission_drain_delay(10**6) == service.MISSION_DRAIN_BACKOFF_MAX_S
    assert service._mission_drain_delay(10**9) == service.MISSION_DRAIN_BACKOFF_MAX_S


def test_only_the_first_failure_of_a_streak_logs_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One traceback names the bug; a million copies of it bury it (§15)."""
    inbox = _Inbox()
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)
    delivery = built.runtime.mission_delivery
    assert delivery is not None

    async def broken_due(space: str) -> tuple[MissionOutbox, ...]:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(delivery, "due", broken_due)

    async def scenario() -> None:
        with caplog.at_level(logging.WARNING, logger="ppma.runtime.service"):
            first = await built.runtime._drain_space(delivery, "team", failures=0)
            second = await built.runtime._drain_space(delivery, "team", failures=1)
            assert first is service._DrainPass.FAILED
            assert second is service._DrainPass.FAILED
        logged = [record for record in caplog.records if record.name == "ppma.runtime.service"]
        assert [record.exc_info is not None for record in logged] == [True, False]
        assert "2 in a row" in logged[1].getMessage()

    _run(scenario())


def test_a_pass_that_leaves_owed_work_comes_back_on_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A pass that wrote nothing must not park owed records behind a doorbell (§15).

    `_drain_space` stops after one pass when the due set did not shrink, which happens when the
    clock stepped backwards between `due()` and the attempt: the attempt finds its record not due
    yet and commits nothing. Nothing raised, but the records are still owed and a due moment in the
    past contributes no deadline at all, so reading this as a clean pass parked them until
    unrelated traffic happened to wake the space — the same parking the failed-pass path avoids.
    """
    inbox = _Inbox()
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)
    delivery = built.runtime.mission_delivery
    assert delivery is not None
    owed = MissionOutbox(
        message_id=new_ulid(),
        task_id=TASK_ID,
        kind=OutboxKind.SNAPSHOT,
        body={},
        body_hash="0" * 64,
        owner_epoch=0,
        created_at=AT,
        updated_at=AT,
    )
    caps: list[float | None] = []

    async def always_this_space() -> tuple[str, ...]:
        return ("team",)

    async def stuck_due(space: str) -> tuple[MissionOutbox, ...]:
        return (owed,)

    async def commit_nothing(space: str) -> None:
        """The clock is behind: the attempt finds the record not due and writes nothing."""

    async def record_cap(awaitable: MissionDelivery, *, cap: float | None = None) -> None:
        caps.append(cap)
        if len(caps) == 3:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    monkeypatch.setattr(built.runtime, "_mission_spaces_now", always_this_space)
    monkeypatch.setattr(built.runtime, "_wait_for_mission_work", record_cap)
    monkeypatch.setattr(delivery, "due", stuck_due)
    monkeypatch.setattr(delivery, "drain", commit_nothing)

    async def scenario() -> None:
        with (
            caplog.at_level(logging.WARNING, logger="ppma.runtime.service"),
            suppress(asyncio.CancelledError),
        ):
            await built.runtime._drain_missions()
        assert caps == [1.0, 2.0, 4.0]
        logged = [record for record in caplog.records if record.name == "ppma.runtime.service"]
        assert logged == [], "owed work is not an error, so it does not log like one"

    _run(scenario())


def test_a_wait_failure_still_climbs_the_ladder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The streak a failed wait grows is not the one the clean pass just cleared (§15).

    Every space can drain cleanly and the wait itself still fail: a record `due()` filters out that
    `next_due_at()` cannot parse, or a state read only that path takes. The wait runs after the pass
    cleared the streak, so reading the cleared value restarted the ladder at one second and printed
    a full traceback on every pass — the hammering the ladder exists to stop.
    """
    inbox = _Inbox()
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)
    delivery = built.runtime.mission_delivery
    assert delivery is not None
    delays: list[float] = []
    ladder = service._mission_drain_delay

    async def always_this_space() -> tuple[str, ...]:
        return ("team",)

    async def nothing_due(space: str) -> tuple[MissionOutbox, ...]:
        return ()

    async def broken_wait(awaitable: MissionDelivery, *, cap: float | None = None) -> None:
        raise RuntimeError("the timer could not be read")

    def record_delay(failures: int) -> float:
        delay = ladder(failures)
        delays.append(delay)
        if len(delays) == 3:
            raise asyncio.CancelledError
        return delay

    monkeypatch.setattr(built.runtime, "_mission_spaces_now", always_this_space)
    monkeypatch.setattr(built.runtime, "_wait_for_mission_work", broken_wait)
    monkeypatch.setattr(delivery, "due", nothing_due)
    monkeypatch.setattr(service, "_mission_drain_delay", record_delay)

    async def scenario() -> None:
        with (
            caplog.at_level(logging.WARNING, logger="ppma.runtime.service"),
            suppress(asyncio.CancelledError),
        ):
            await built.runtime._drain_missions()
        assert delays == [1.0, 2.0, 4.0]
        logged = [record for record in caplog.records if record.name == "ppma.runtime.service"]
        # The recorder stops the loop as it asks for the third delay, so two passes reported.
        assert [record.exc_info is not None for record in logged] == [True, False]
        assert "2 in a row" in logged[1].getMessage()

    _run(scenario())


def test_a_recovered_drain_drops_the_backoff_it_had_climbed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass that succeeded must clear the streak, or one bad minute would slow delivery for hours.

    The cap the drain waits under is the run's own record of that streak, so this drives the loop
    itself: two failing passes, then a clean one, then another clean one.
    """
    inbox = _Inbox()
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)
    delivery = built.runtime.mission_delivery
    assert delivery is not None
    failing = {"armed": True}
    caps: list[float | None] = []

    async def always_this_space() -> tuple[str, ...]:
        return ("team",)

    async def flaky_due(space: str) -> tuple[MissionOutbox, ...]:
        if failing["armed"]:
            raise RuntimeError("database is locked")
        return ()

    async def record_cap(awaitable: MissionDelivery, *, cap: float | None = None) -> None:
        caps.append(cap)
        if len(caps) == 2:
            failing["armed"] = False
        if len(caps) == 4:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    monkeypatch.setattr(built.runtime, "_mission_spaces_now", always_this_space)
    monkeypatch.setattr(built.runtime, "_wait_for_mission_work", record_cap)
    monkeypatch.setattr(delivery, "due", flaky_due)

    async def scenario() -> None:
        with suppress(asyncio.CancelledError):
            await built.runtime._drain_missions()
        assert caps == [1.0, 2.0, None, None]

    _run(scenario())


def test_recovery_leaves_an_owed_send_owed_and_unacknowledged(tmp_path: Path) -> None:
    """Recovery re-arms what a crash left owed; it never reports a send as received or processed."""
    built = helpers.build_runtime(tmp_path)

    async def scenario() -> None:
        assert built.committer is not None
        intent = MissionOutbox(
            message_id=new_ulid(),
            task_id=TASK_ID,
            kind=OutboxKind.CONTROL,
            body={"type": "task.control"},
            body_hash="0" * 64,
            owner_epoch=0,
            created_at=AT,
            updated_at=AT,
        )
        await built.committer.commit_mission(
            SPACE, MissionCommit(records=(_task(),), intents=(intent,)), trigger="test.seed"
        )
        resumption = await built.runtime._core.resume_missions(SPACE)
        owed = await built.state.list(SPACE, prefix=keys.OUTBOX_PREFIX)
        rearmed = MissionOutbox.model_validate(dict(owed[0].value))
        assert rearmed.message_id == intent.message_id
        assert rearmed.state is OutboxState.PENDING
        assert rearmed.acked_at is None
        assert rearmed.sent_at is None
        assert resumption.survey.owed == (intent.message_id,)
        # A send is not a receipt: the peer has answered nothing about this message yet.
        receipt = await built.runtime._core.mission_receipt(
            SPACE, intent.message_id, sender_key=f"task:{TASK_ID}"
        )
        assert receipt is None

    _run(scenario())


@pytest.mark.anyio
async def test_injected_peer_wait_has_a_poll_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = helpers.build_runtime(tmp_path, missions_inbox=_Inbox())
    delivery = built.runtime.mission_delivery
    assert delivery is not None
    assert built.runtime.mission_host is None
    seen = []

    async def wait(awaitable: object, timeout: float | None) -> None:
        seen.append(timeout)
        awaitable.close()  # type: ignore[attr-defined]  # wait_for receives a coroutine.
        raise TimeoutError

    monkeypatch.setattr(service.asyncio, "wait_for", wait)
    await built.runtime._wait_for_mission_work(delivery)
    assert seen == [5.0]
