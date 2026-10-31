"""The ``Harness`` port: a structural Protocol any mission runner satisfies."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from ppma.hyper_agent.ports import (
    Budget,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    Harness,
    LiveInput,
    ModelProvenance,
    Usage,
)
from ppma.hyper_agent.ports.harness import live_input_of
from ppma.hyper_agent.ports.types import ExecutionProgress


class _StubHarness:
    @property
    def name(self) -> str:
        return "stub"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="done",
            evidence=(),
            artifacts=(),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter="stub", model=None, at=datetime.now(UTC)),
        )


async def use_harness(harness: Harness, envelope: DispatchEnvelope) -> DispatchResult:
    return await harness.run(envelope)


def test_harness_protocol_runs(tmp_path: Path) -> None:
    envelope = DispatchEnvelope(
        dispatch_id="j1",
        goal="goal",
        completion_criteria=("c",),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=60),
        deadline=None,
        stop_conditions=(),
        workspace=tmp_path,
    )
    result = asyncio.run(use_harness(_StubHarness(), envelope))
    assert result.dispatch_id == "j1"
    assert result.outcome is DispatchOutcome.COMPLETED


def test_progress_is_diagnostics_not_envelope_identity(tmp_path: Path) -> None:
    envelope = DispatchEnvelope(
        dispatch_id="j1",
        goal="goal",
        completion_criteria=("c",),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=60),
        deadline=None,
        stop_conditions=(),
        workspace=tmp_path,
    )
    running = replace(envelope, progress=ExecutionProgress())
    assert running == envelope
    assert hash(running) == hash(envelope)


def test_the_cores_framing_and_answer_shape_ride_on_the_envelope(tmp_path: Path) -> None:
    """ADR-0028 decision 4 (#763): both are Core data the harness renders, not adapter text.

    The fields are optional so an envelope built before them still constructs; the Core's own
    envelope builder always sets them.
    """
    schema = {"type": "object", "properties": {"outcome": {"type": "string"}}}
    envelope = DispatchEnvelope(
        dispatch_id="j1",
        goal="goal",
        completion_criteria=("c",),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=60),
        deadline=None,
        stop_conditions=(),
        workspace=tmp_path,
        instructions="Core framing",
        answer_schema=schema,
    )
    assert envelope.instructions == "Core framing"
    assert envelope.answer_schema is schema

    bare = DispatchEnvelope(
        dispatch_id="j2",
        goal="goal",
        completion_criteria=(),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=60),
        deadline=None,
        stop_conditions=(),
        workspace=tmp_path,
    )
    assert bare.instructions == ""
    assert bare.answer_schema is None


def test_live_input_is_declared_never_inferred() -> None:
    """ADR-0044 §6.5 (#279): a harness must say it takes live input; having ``run()`` is not it."""

    class _Plain(_StubHarness):
        pass

    class _Live(_StubHarness):
        supports_live_input = True

        async def deliver(self, dispatch_id: str, message: LiveInput) -> bool:
            return dispatch_id == "j1" and message.content == "hello"

    assert live_input_of(_Plain()) is None
    live = live_input_of(_Live())
    assert live is not None
    assert asyncio.run(live.deliver("j1", LiveInput(("task", "event", "event"), "hello")))


def test_only_a_true_declaration_takes_live_input() -> None:
    """A declaration that is merely truthy is not a declaration (ADR-0044 §6.5, #279).

    The protocol declares ``supports_live_input`` as a value; an adapter that wrote it as a
    method — a natural reading of the name — yields a bound method, which is truthy whatever it
    would return. Reading that as consent would hand live input to an engine that never took it,
    so only ``True`` itself opts in.
    """

    class _Method(_StubHarness):
        def supports_live_input(self) -> bool:  # the shape the declaration must not accept
            return False

        async def deliver(self, dispatch_id: str, message: LiveInput) -> bool:
            return True

    class _Truthy(_StubHarness):
        supports_live_input: object = "yes"

        async def deliver(self, dispatch_id: str, message: LiveInput) -> bool:
            return True

    assert live_input_of(_Method()) is None
    assert live_input_of(_Truthy()) is None


def test_a_result_without_the_worker_fields_has_none() -> None:
    """ADR-0041 point 2 (#914): the handoff fields are optional, so older results still build."""
    result = DispatchResult(
        dispatch_id="j1",
        outcome=DispatchOutcome.COMPLETED,
        report="done",
        evidence=(),
        artifacts=(),
        log="",
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter="stub", model=None, at=datetime.now(UTC)),
    )
    assert result.report_for_worker is None
    assert result.handoff_note is None
    assert result.handoff_applied is None
