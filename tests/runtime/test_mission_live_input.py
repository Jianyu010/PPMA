"""Host live input: a Core-authorized event reaches a running mission (#279).

ADR-0029 point 5: the harness edge gains a mailbox per running mission, and ADR-0044 §6.2
keeps the input pending for the next turn when the execution cannot take it. The Host resolves
the committed input's content; the harness never reads PPMA state.
"""

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.common import mission_protocol as wire
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import MissionInput, MissionInputAttempt
from ppma.hyper_agent.ports.harness import (
    Budget,
    DispatchEnvelope,
    DispatchResult,
    LiveInput,
)
from ppma.missions.task_manager import ExecutionBinding, TaskInput
from ppma.runtime.mission_host import MissionHost
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.ids import new_ulid

NOW = datetime(2026, 10, 28, tzinfo=UTC)
SPACE = "s1"
DISPATCH = "01JGF7V3B6Q0K3M5N7P9R1T2V4"
ATTEMPT = "01JGF7V3B6Q0K3M5N7P9R1T2V5"
TASK = "01JGF7V3B6Q0K3M5N7P9R1T2V7"
EVENT = "01JGF7V3B6Q0K3M5N7P9R1T2V6"


class _WaitingLiveHarness:
    """A live-input harness whose run waits until the executor cancels it."""

    supports_live_input = True
    name = "live-fake"

    def __init__(self, *, raises: bool = False) -> None:
        self.started = asyncio.Event()
        self.delivered: list[tuple[str, LiveInput]] = []
        self.raises = raises

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise
        raise AssertionError("the waiting run never returns")

    async def deliver(self, dispatch_id: str, message: LiveInput) -> bool:
        if self.raises:
            raise ConnectionError("the engine went away while taking the message")
        self.delivered.append((dispatch_id, message))
        return True


class _PlainHarness:
    """A one-shot harness that takes no live input (ADR-0044 §6.2)."""

    name = "plain-fake"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        raise AssertionError("no dispatch runs in this test")


def _binding() -> ExecutionBinding:
    return ExecutionBinding(
        DispatchEnvelope(
            dispatch_id=DISPATCH,
            space=SPACE,
            goal="goal",
            completion_criteria=(),
            context=(),
            tool_scope=(),
            budget=Budget(max_wall_seconds=60),
            deadline=None,
            stop_conditions=(),
            workspace=Path("."),
        ),
        DISPATCH,
        ATTEMPT,
    )


def _host(state: InMemoryStateStore, harness: Any) -> MissionHost:
    return MissionHost(
        cast(Any, None),
        state,
        cast(Any, None),
        harness,
        cast(Any, None),
        cast(Any, None),
        clock=lambda: NOW,
    )


def _message(assignment_key: str, *, task_id: str = TASK, event_id: str = EVENT) -> TaskInput:
    return TaskInput(
        task_id=task_id,
        owner_epoch=1,
        event_id=event_id,
        ledger_sequence=1,
        input_kind="event",
        content_ref=assignment_key,
        dispatch_id=DISPATCH,
        attempt_id=ATTEMPT,
    )


def _start(*, task_id: str = TASK) -> wire.CoreToMission:
    """The committed start this attempt registered, as the Host stores it."""
    return wire.CoreToMission(
        message_id=new_ulid(),
        space=SPACE,
        task_id=task_id,
        owner_epoch=1,
        task_revision=1,
        occurred_at=NOW,
        type="event.input",
        payload=wire.EventInputPayload(
            delivery_key="started",
            routes=(wire.RouteRef(route_id="r1", route_revision=1),),
            event_id=EVENT,
            ledger_seq=1,
        ),
    )


async def _state(
    *,
    with_content: bool = True,
    record_task: str = TASK,
    record_event: str = EVENT,
) -> tuple[InMemoryStateStore, str]:
    state = InMemoryStateStore(clock=lambda: NOW)
    input_key_value = keys.input_key(EVENT, "event")
    binding = keys.binding_key(1, DISPATCH, ATTEMPT)
    assignment_key = keys.input_attempt_key(input_key_value, binding)
    assignment = MissionInputAttempt(
        input_key=input_key_value,
        task_id=record_task,
        binding=binding,
        owner_epoch=1,
        dispatch_id=DISPATCH,
        attempt_id=ATTEMPT,
        send_message_id=ATTEMPT,
        created_at=NOW,
    )
    changes = [StateChange(assignment_key, assignment.model_dump(mode="json"))]
    if with_content:
        item = MissionInput(
            task_id=TASK,
            event_id=record_event,
            input_kind="event",
            ledger_seq=1,
            content=wire.ContentRef(kind=wire.ContentKind.TEXT, text="the build is green again"),
            registered_at=NOW,
            updated_at=NOW,
        )
        changes.append(
            StateChange(keys.input_record_key(TASK, EVENT, "event"), item.model_dump(mode="json"))
        )
    await state.commit(
        SPACE,
        tuple(changes),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )
    return state, assignment_key


async def _running(
    state: InMemoryStateStore,
    harness: _WaitingLiveHarness,
    monkeypatch: pytest.MonkeyPatch,
    *,
    task_id: str = TASK,
) -> MissionHost:
    host = _host(state, harness)
    # Exactly what the Host records when it starts an attempt from a committed start message.
    host.bindings[(DISPATCH, ATTEMPT)] = (SPACE, _start(task_id=task_id), _binding().envelope)

    async def keep_result(binding: ExecutionBinding, result: DispatchResult) -> None:
        return None

    # Delivery to Core is another test's subject; this one is about the input path.
    monkeypatch.setattr(host, "_deliver", keep_result)
    await host.executor.start(_binding())
    await asyncio.wait_for(harness.started.wait(), timeout=2)
    return host


@pytest.mark.anyio
async def test_host_hands_a_resolved_live_input_to_the_running_harness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The executor's sink resolves the committed event and the harness receives its text."""
    state, assignment_key = await _state()
    harness = _WaitingLiveHarness()
    host = await _running(state, harness, monkeypatch)

    try:
        assert await host.executor.inject(DISPATCH, ATTEMPT, _message(assignment_key))
        assert harness.delivered == [
            (
                DISPATCH,
                LiveInput((TASK, EVENT, "event"), "the build is green again", frozenset()),
            )
        ]
    finally:
        await host.executor.close()


@pytest.mark.anyio
async def test_host_refuses_a_live_input_whose_content_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing committed input is not invented: delivery fails and the event waits (§6.2)."""
    state, assignment_key = await _state(with_content=False)
    harness = _WaitingLiveHarness()
    host = await _running(state, harness, monkeypatch)

    try:
        assert not await host.executor.inject(DISPATCH, ATTEMPT, _message(assignment_key))
        assert harness.delivered == []
    finally:
        await host.executor.close()


@pytest.mark.anyio
async def test_host_refuses_an_assignment_that_belongs_to_another_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Host resolves input for its own task only, as it does for the context envelope."""
    state, assignment_key = await _state(record_task="another-task")
    harness = _WaitingLiveHarness()
    host = await _running(state, harness, monkeypatch)

    try:
        assert not await host.executor.inject(DISPATCH, ATTEMPT, _message(assignment_key))
        assert harness.delivered == []
    finally:
        await host.executor.close()


@pytest.mark.anyio
async def test_host_refuses_an_input_for_a_task_this_attempt_is_not_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The anchor is the attempt that is running, not the ids the message carries.

    A misrouted input whose own assignment and record agree with *its* task would otherwise be
    resolved and handed to an engine working on a different task — and the labels travel with the
    content, so this is the check that keeps one mission's evidence out of another's engine.
    """
    other = "01JGF7V3B6Q0K3M5N7P9R1T2V9"
    state, assignment_key = await _state()
    harness = _WaitingLiveHarness()
    host = await _running(state, harness, monkeypatch, task_id=other)

    try:
        assert not await host.executor.inject(DISPATCH, ATTEMPT, _message(assignment_key))
        assert harness.delivered == []
    finally:
        await host.executor.close()


@pytest.mark.anyio
async def test_host_refuses_a_record_that_is_not_the_input_the_message_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The delivery key must describe the content that is actually delivered.

    Missions deduplicates a redelivery by ``(task, event, kind)``; if the resolved record is a
    different input, that key would name content it never covered, so the input waits (§6.2).
    """
    state, assignment_key = await _state(record_event="01JGF7V3B6Q0K3M5N7P9R1T2V8")
    harness = _WaitingLiveHarness()
    host = await _running(state, harness, monkeypatch)

    try:
        assert not await host.executor.inject(DISPATCH, ATTEMPT, _message(assignment_key))
        assert harness.delivered == []
    finally:
        await host.executor.close()


@pytest.mark.anyio
async def test_a_harness_that_fails_to_take_the_input_defers_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An engine that raises instead of answering False must not fail the mission's input path.

    ``deliver`` promises a boolean, but the Core's guarantee is that an input it cannot hand over
    stays pending for the next turn (§6.2), not that an adapter never throws.
    """
    state, assignment_key = await _state()
    harness = _WaitingLiveHarness(raises=True)
    host = await _running(state, harness, monkeypatch)

    try:
        assert not await host.executor.inject(DISPATCH, ATTEMPT, _message(assignment_key))
    finally:
        await host.executor.close()


@pytest.mark.anyio
async def test_a_record_that_fails_validation_is_refused_without_logging_its_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A legacy or corrupt record defers the input, and the log names the error, not the text.

    Pydantic's ``ValidationError`` prints the record it refused as ``input_value`` — content and
    labels included — and a mission's content is cleared for the engine that runs it, not for
    PPMA's operational log.
    """
    state, assignment_key = await _state(with_content=False)
    secret = "the launch code is 1234"
    await state.commit(
        SPACE,
        (
            StateChange(
                keys.input_record_key(TASK, EVENT, "event"),
                {
                    "task_id": TASK,
                    "event_id": EVENT,
                    "input_kind": "event",
                    "ledger_seq": 1,
                    # A reference that this build refuses, carrying text beside it: the refusal
                    # is what the log may name, the text is not.
                    "content": {"kind": "uri", "text": secret},
                    "registered_at": NOW.isoformat(),
                    "updated_at": NOW.isoformat(),
                },
            ),
        ),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )
    harness = _WaitingLiveHarness()
    host = await _running(state, harness, monkeypatch)
    caplog.set_level(logging.WARNING)

    try:
        assert not await host.executor.inject(DISPATCH, ATTEMPT, _message(assignment_key))
        assert harness.delivered == []
    finally:
        await host.executor.close()

    assert "could not be resolved" in caplog.text
    assert secret not in caplog.text


@pytest.mark.anyio
async def test_peer_offers_the_executor_as_injector_only_for_a_live_harness() -> None:
    """Missions defers input when no injector is wired, so the live case must name one."""
    live = _host(InMemoryStateStore(clock=lambda: NOW), _WaitingLiveHarness())
    assert live.peer(SPACE).manager._input_injector is live.executor

    plain = _host(InMemoryStateStore(clock=lambda: NOW), _PlainHarness())
    assert plain.peer(SPACE).manager._input_injector is None
