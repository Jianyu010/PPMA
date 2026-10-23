"""The doorbell's registration half: a wake-only hint, and where the Runtime composes it.

The pass itself is covered where it lives (``tests/core/facade/test_mission_inputs.py``) and end to
end from the doorbell (``tests/runtime/test_mission_story_ci.py``). What is left is the seam: the
signal carries no content and never blocks, and a Runtime that does not speak the mission protocol
composes no registrar at all (handoff 2026-10-22 §14.1, §14.2).
"""

import asyncio
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.common.mission_protocol import (
    CoreToMission,
    DeliveryReceipt,
    DeliveryStatus,
    EventInputPayload,
    ExecutionBinding,
    ExecutionCondition,
    MatchClause,
    MissionMatcher,
    RouteState,
    TaskLifecycle,
)
from ppma.core.mission_control.models import (
    MissionAttempt,
    MissionRecord,
    MissionRoute,
    MissionTask,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.mission_control.registration import RegistrationResult
from ppma.runtime.mission_registration import MissionRegistration
from ppma_contracts.envelope import Message
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from tests.runtime import helpers

SPACE = "me"
TASK = new_ulid()
SCOPE = new_ulid()
ROUTE = new_ulid()
DISPATCH = new_ulid()
ATTEMPT = new_ulid()


def _event() -> Message:
    """One recorded app event, as the doorbell hands it to a mission consumer."""
    return helpers.event(SPACE, "code.ci_finished", app="code", payload={"repo": "A"})


@pytest.mark.anyio
async def test_the_hint_only_wakes_the_scan_and_is_consumed_once() -> None:
    """``ingest_recorded`` is synchronous and content-free; the wait is edge-triggered."""
    registrar = MissionRegistration()
    assert not asyncio.iscoroutinefunction(registrar.ingest_recorded), "never awaits the doorbell"

    waiting = asyncio.get_running_loop().create_task(registrar.wait_for_wake())
    for _ in range(10):
        await asyncio.sleep(0)
    assert not waiting.done(), "nothing has been recorded yet"

    registrar.ingest_recorded(SPACE, _event(), 7)
    await asyncio.wait_for(waiting, timeout=1.0)
    assert registrar.woken == 1

    again = asyncio.get_running_loop().create_task(registrar.wait_for_wake())
    for _ in range(10):
        await asyncio.sleep(0)
    assert not again.done(), "the consumed wake does not fire the next wait"
    again.cancel()


@pytest.mark.anyio
async def test_a_wake_before_the_first_wait_is_remembered() -> None:
    """The event exists from construction, so a recording made before any wait is not lost.

    The drain attempts what a restart owed and only then waits, so a message recorded inside that
    window has to wake it: with an event created on the first wait, that recording would be dropped
    and the pass would sleep through the events it announced.
    """
    registrar = MissionRegistration()

    registrar.ingest_recorded(SPACE, _event(), 3)

    await asyncio.wait_for(registrar.wait_for_wake(), timeout=1.0)
    assert registrar.woken == 1


def test_a_runtime_without_a_mission_committer_composes_no_registrar(tmp_path: Path) -> None:
    """The pass is composed where missions are; other Runtimes pay nothing for it.

    The bootstrap always passes the committer, so the pass runs in production. A Runtime built
    without one speaks no mission protocol: there is no route for it to scan, and starting a drain
    that read every space on every recorded message would be work with nothing behind it.
    """
    plain = helpers.build_runtime(tmp_path, missions=False)
    assert plain.runtime.mission_registration is None

    composed = helpers.build_runtime(tmp_path / "missions")
    assert composed.runtime.mission_registration is not None


# ---------------------------------------------------- the wake no doorbell will ring (§14.2, §15)


def _committed(at: datetime) -> tuple[MissionRecord, ...]:
    """The state a registration pass decides from: a live task, its attempt and one route."""
    task = MissionTask(
        task_id=TASK,
        space=SPACE,
        work_key="thesis",
        worker_key="worker-1",
        partition="p1",
        task_revision=0,
        owner_epoch=0,
        lifecycle=TaskLifecycle.RUNNING,
        execution=ExecutionCondition.RUNNING,
        binding=ExecutionBinding(
            dispatch_id=DISPATCH,
            attempt_id=ATTEMPT,
            status=ExecutionCondition.RUNNING,
            status_sequence=1,
            start_revision=0,
        ),
        created_at=at,
        updated_at=at,
    )
    attempt = MissionAttempt(
        attempt_id=ATTEMPT,
        task_id=TASK,
        dispatch_id=DISPATCH,
        owner_epoch=0,
        condition=ExecutionCondition.RUNNING,
        status_sequence=1,
        start_revision=0,
        created_at=at,
    )
    route = MissionRoute(
        route_id=ROUTE,
        task_id=TASK,
        scope_id=SCOPE,
        owner_epoch=0,
        route_revision=0,
        matcher=MissionMatcher(
            clauses=(MatchClause(app="code", event_type="code.ci_finished", group="repo=A"),)
        ),
        reason="the user asked to be told when CI fails on this pull",
        state=RouteState.ACTIVE,
        start_sequence=0,
        installed_at=at,
        created_at=at,
    )
    return (task, attempt, route)


class _Inbox:
    """A fake Missions peer: it records what it was handed and signals the first delivery."""

    def __init__(self) -> None:
        self.messages: list[CoreToMission] = []
        self.received = asyncio.Event()

    async def deliver(self, message: CoreToMission) -> DeliveryReceipt:
        self.messages.append(message)
        self.received.set()
        return DeliveryReceipt(message_id=message.message_id, status=DeliveryStatus.RECEIVED)


@pytest.mark.anyio
async def test_the_pass_wakes_the_sender_for_the_intent_it_just_committed(tmp_path: Path) -> None:
    """One recorded event is enough: the drain that commits a send intent also wakes the sender.

    Both drains hang off the same doorbell, and the sender reaches its wait before registration
    has committed anything, so the wake it consumed carried no work. No second bell rings for an
    event recorded *before* the intent existed, so unless the pass that does the work asks for the
    next one, the committed intent waits in the outbox for an unrelated message (§14.2, §15). The
    assertion on ``woken`` is what rules that out: exactly the doorbell rang, and the send still
    happened.
    """
    inbox = _Inbox()
    built = helpers.build_runtime(tmp_path, missions_inbox=inbox)
    assert built.committer is not None
    delivery = built.runtime.mission_delivery
    assert delivery is not None
    at = datetime.now(UTC)
    await built.committer.commit_mission(
        SPACE, MissionCommit(records=_committed(at)), trigger="test.seed"
    )
    await built.runtime.start()
    try:
        # Let both drains reach their wait, so the recording below is genuinely new work for the
        # sender: without this the test could pass on a scan that simply ran late.
        for _ in range(50):
            await asyncio.sleep(0)
        assert not inbox.received.is_set()
        assert delivery.woken == 0

        event = _event()
        await built.runtime.doorbell.ingest(SPACE, MessageBatch(messages=(event,)))

        await asyncio.wait_for(inbox.received.wait(), timeout=10.0)

        assert delivery.woken == 1, "the doorbell rang once; the pass woke the drain on its own"
        (sent,) = inbox.messages
        # What arrived is the intent this pass committed, for the event that was recorded.
        assert isinstance(sent.payload, EventInputPayload)
        assert sent.payload.event_id == event.id
        assert sent.task_id == TASK
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_pass_that_fails_does_not_swallow_the_wake_for_an_intent_already_committed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wake for a committed intent must not ride on the rest of the pass succeeding.

    ``_register_space`` runs up to ``_REGISTRATION_ROUNDS`` passes in one space, and the sender is
    woken by the round that committed the intent rather than once the space is finished. A later
    pass can raise — and so can a later space — and the retry then reports nothing new: the input
    is committed, so it writes neither an input nor a delivery, and the row would wait in the
    outbox until an unrelated recording rang for it (§14.2, §15).
    """
    built = helpers.build_runtime(tmp_path, missions_inbox=_Inbox())
    runtime = built.runtime
    delivery = runtime.mission_delivery
    assert delivery is not None
    woken: list[str] = []
    rounds: list[str] = []

    async def spaces() -> tuple[str, ...]:
        return (SPACE,)

    async def register(space: str) -> RegistrationResult:
        rounds.append(space)
        if len(rounds) == 1:
            return RegistrationResult(inputs=("input-1",), deliveries=("send-1",))
        raise RuntimeError("database is locked")

    monkeypatch.setattr(runtime, "_mission_spaces_now", spaces)
    monkeypatch.setattr(runtime._core, "register_mission_inputs", register)
    monkeypatch.setattr(delivery, "notify", woken.append)

    async def scenario() -> None:
        drain = asyncio.create_task(runtime._drain_registrations())
        try:
            await asyncio.sleep(0.05)
        finally:
            drain.cancel()
            with suppress(asyncio.CancelledError):
                await drain

    await scenario()

    assert len(rounds) >= 2, "a second pass ran, so the failure came after the intent"
    assert woken == ["a registration pass committed a send intent"], (
        "the intent committed before the failure still woke the sender"
    )
