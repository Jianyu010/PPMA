"""PPMA#226: the action phase scores its commands in parallel, preserving candidate order."""

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.adapters.storage.memory import InMemoryStateStore
from ppma.epistemic._pipeline_plans import ActionPlan, ToolCandidate
from ppma.epistemic._pipeline_sources import live_statement_ids
from ppma.epistemic.decisions import ActivationDecision, BasisRef, CommandDraft
from ppma.epistemic.pipeline import (
    MAX_PARALLEL_SCORES,
    Pipeline,
    _bind_hub,
    _declared_tools,
    _normalise_target,
)
from ppma.epistemic.triggers import BACKGROUND, SurfaceChangedTrigger
from ppma.gateway import (
    Decider,
    DecideRequest,
    Decision,
    ModelProvenance,
    TransientInferenceError,
)
from ppma.persistence.read import CommitProvenance
from ppma.persistence.write import StateChange
from tests.epistemic.test_pipeline_action_hub import (
    StubExtractor,
    StubGenerator,
    state_with_hubs,
)

NOW = datetime(2026, 10, 13, 6, tzinfo=UTC)
COMMIT = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)


def command(index: int) -> ToolCandidate:
    """One command candidate, distinct in args and rationale so its order is observable."""
    return ToolCandidate(
        target="calendar",
        type="calendar.add_block",
        args={"index": index, "pad": "x" * (10 * index)},
        rationale=f"serve candidate {index}",
    )


def _issue(
    request: DecideRequest, *, probability: float = 0.9, request_id: str | None = None
) -> Decision:
    """An ``issue`` decision with a calibrated probability and an optional provenance id."""
    return Decision(
        value="issue",
        probabilities={
            option: (probability if option == "issue" else 1.0 - probability)
            for option in request.options
        },
        calibrated=True,
        provenance=ModelProvenance(adapter="stub", model="stub", at=NOW, request_id=request_id),
    )


class RecordingDecider:
    """Issue every command and record the exact ``state`` text each question carried."""

    def __init__(self) -> None:
        self.states: list[str] = []

    async def decide(self, request: DecideRequest) -> Decision:
        self.states.append(request.state)
        return _issue(request)


class OutOfOrderDecider:
    """Answer each candidate after a sleep, so a later candidate completes its call first."""

    def __init__(self) -> None:
        self.states: list[str] = []

    async def decide(self, request: DecideRequest) -> Decision:
        self.states.append(request.state)
        index = int(json.loads(request.state)["candidate"]["args"]["index"])
        await asyncio.sleep((3 - index) * 0.01)
        return _issue(request, probability=0.1 * (index + 1), request_id=f"req-{index}")


class BarrierDecider:
    """Issue every command, but only once ``expected`` calls are in flight at the same time."""

    def __init__(self, expected: int) -> None:
        self._expected = expected
        self.in_flight = 0
        self.peak = 0
        self._all_in = asyncio.Event()

    async def decide(self, request: DecideRequest) -> Decision:
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        if self.in_flight >= self._expected:
            self._all_in.set()
        try:
            await asyncio.wait_for(self._all_in.wait(), timeout=1.0)
        finally:
            self.in_flight -= 1
        return _issue(request)


class FailingDecider:
    """Candidate 0 fails, candidate 1 is slow, candidate 2 fails with a later error.

    The first failure in candidate order must win, and it must be raised only after the slow
    sibling has finished — otherwise a lane retry could race a still-in-flight call.
    """

    def __init__(self) -> None:
        self.first = TransientInferenceError("first candidate failed")
        self.slow_done = False
        self.in_flight = 0

    async def decide(self, request: DecideRequest) -> Decision:
        index = int(json.loads(request.state)["candidate"]["args"]["index"])
        self.in_flight += 1
        try:
            if index == 0:
                raise self.first
            if index == 1:
                await asyncio.sleep(0.05)
                self.slow_done = True
                return _issue(request)
            raise ValueError("a later candidate failed")
        finally:
            self.in_flight -= 1


async def review(
    pipeline: Pipeline,
    state: InMemoryStateStore,
    diff: tuple[str, ...],
    causes: tuple[str, ...] = (),
) -> ActivationDecision:
    """Drive the pipeline's action phase for ``diff``/``causes`` and return its decision."""
    trigger = SurfaceChangedTrigger(
        space="demo", diff=diff, at=NOW, version=await state.version("demo"), causes=causes
    )
    decision = await pipeline.run(trigger, BACKGROUND)
    assert decision is not None
    return decision


async def prepared_context(
    pipeline: Pipeline,
    state: InMemoryStateStore,
    plan: ActionPlan,
    diff: tuple[str, ...],
) -> tuple[dict[str, Any], list[ToolCandidate]]:
    """Rebuild the action context and the pre-scored candidates exactly as ``_action`` does.

    ``_action`` only adds ``diff`` to the context it compiles when no pending entry is selected;
    these tests commit no pending surface change, so this reproduces the sequential pre-scoring.
    """
    context = await pipeline._context("demo", {"kind": "surface"})
    context["diff"] = list(diff)
    declared = _declared_tools(context["manifests"])
    hubs = tuple(key.removeprefix("surface/hubs/") for key in diff)
    prepared: list[ToolCandidate] = []
    for candidate in plan.commands:
        candidate, _ = _normalise_target(candidate, declared)
        candidate, _ = _bind_hub(candidate, hubs)
        prepared.append(candidate)
    return context, prepared


def expected_notes(
    pipeline: Pipeline, context: dict[str, Any], candidates: Sequence[ToolCandidate]
) -> list[str]:
    """The size note ``_score`` records per candidate, computed in candidate order.

    A command is scored against the action review's selected context plus the candidate
    (PPMA#234), so the note derives from the action question, not a fresh command selection.
    """
    action_question = pipeline._question(context, "surface.action")
    notes: list[str] = []
    for candidate in candidates:
        value = candidate.model_dump(mode="json")
        state = json.dumps({**action_question.context, "candidate": value}, default=str)
        notes.append(action_question.sized(len(state)).note())
    return notes


def _is_score(ref: BasisRef) -> bool:
    """Whether a basis ref is a scored-command ref (as opposed to the generation's own)."""
    return ref.note is not None and ref.note.startswith("surface.command:")


def _pipeline(state: InMemoryStateStore, plan: ActionPlan, decider: Decider) -> Pipeline:
    return Pipeline(state, StubExtractor(), StubGenerator(plan), decider, clock=lambda: NOW)


@pytest.mark.anyio
async def test_all_prepared_commands_are_scored_concurrently() -> None:
    state = await state_with_hubs("h1")
    plan = ActionPlan(commands=[command(0), command(1), command(2)], rationale="serve")
    decider = BarrierDecider(3)

    decision = await review(_pipeline(state, plan, decider), state, ("surface/hubs/h1",))

    assert decider.peak == 3
    assert len(decision.commands) == 3


@pytest.mark.anyio
async def test_out_of_order_answers_keep_candidate_order() -> None:
    state = await state_with_hubs("h1")
    plan = ActionPlan(commands=[command(0), command(1), command(2)], rationale="serve")
    pipeline = _pipeline(state, plan, OutOfOrderDecider())

    decision = await review(pipeline, state, ("surface/hubs/h1",))

    assert decision.commands == tuple(
        CommandDraft(
            "calendar",
            "calendar.add_block",
            {"index": index, "pad": "x" * (10 * index)},
            0.1 * (index + 1),
            True,
            f"serve candidate {index}",
            None,
            "h1",
            None,
            "stub",
            (),
        )
        for index in range(3)
    )
    assert [ref for ref in decision.basis if ref.kind == "model" and _is_score(ref)] == [
        BasisRef("model", "stub", f"surface.command: req-{index}") for index in range(3)
    ]

    context, prepared = await prepared_context(pipeline, state, plan, ("surface/hubs/h1",))
    assert [candidate.hub_id for candidate in prepared] == ["h1", "h1", "h1"]
    context_refs = [ref.ref for ref in decision.basis if ref.kind == "context"]
    assert context_refs[0].startswith("surface.action:")
    assert context_refs[1:] == expected_notes(pipeline, context, prepared)


@pytest.mark.anyio
async def test_decide_requests_are_byte_identical_to_sequential_scoring() -> None:
    state = await state_with_hubs("h1")
    plan = ActionPlan(commands=[command(0), command(1), command(2)], rationale="serve")
    parallel = RecordingDecider()
    pipeline = _pipeline(state, plan, parallel)

    await review(pipeline, state, ("surface/hubs/h1",))

    context, prepared = await prepared_context(pipeline, state, plan, ("surface/hubs/h1",))
    sequential = RecordingDecider()
    reference = _pipeline(state, plan, sequential)
    live = await live_statement_ids(state, "demo")
    action_question = reference._question(context, "surface.action")
    for candidate in prepared:
        await reference._score(candidate, action_question, live)

    assert parallel.states == sequential.states


class WithholdingDecider:
    """Withhold one candidate; issue the rest with distinct per-candidate provenance."""

    def __init__(self, index: int, probability: float) -> None:
        self._index = index
        self._probability = probability

    async def decide(self, request: DecideRequest) -> Decision:
        index = int(json.loads(request.state)["candidate"]["args"]["index"])
        if index == self._index:
            return Decision(
                value="withhold",
                probabilities={
                    "issue": self._probability,
                    "withhold": 1.0 - self._probability,
                },
                calibrated=True,
                provenance=ModelProvenance(
                    adapter="stub", model="stub", at=NOW, request_id=f"req-{index}"
                ),
            )
        return _issue(request, request_id=f"req-{index}")


@pytest.mark.anyio
async def test_a_withheld_candidate_is_recorded_in_the_rationale() -> None:
    """PPMA#234: a withhold names the command, keeps its scored basis, drops any probability."""
    state = await state_with_hubs("h1")
    plan = ActionPlan(commands=[command(0), command(1), command(2)], rationale="serve")

    decision = await review(
        _pipeline(state, plan, WithholdingDecider(1, 0.3)), state, ("surface/hubs/h1",)
    )

    assert [candidate.args["index"] for candidate in decision.commands] == [0, 2]
    assert "withheld by scoring: calendar.add_block" in decision.rationale
    assert "0.3" not in decision.rationale
    assert "P(issue)" not in decision.rationale
    assert BasisRef("model", "stub", "surface.command: req-1") in decision.basis


@pytest.mark.anyio
async def test_acknowledgements_are_scored_concurrently_in_request_order() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    pending = {
        "entries": [
            {
                "cause_id": "req-1",
                "cause": {
                    "type": "user.request",
                    "source_app": "megaentrance",
                    "event_id": "req-1",
                },
                "diff": ["surface/hubs/h1"],
            },
            {
                "cause_id": "req-2",
                "cause": {"type": "user.request", "source_app": "calendar", "event_id": "req-2"},
                "diff": ["surface/hubs/h1"],
            },
        ]
    }
    await state.commit("demo", (StateChange(key="surface/pending", value=pending),), COMMIT)
    plan = ActionPlan(rationale="serve")
    decider = BarrierDecider(2)

    decision = await review(
        _pipeline(state, plan, decider), state, ("surface/hubs/h1",), ("req-1", "req-2")
    )

    assert decider.peak == 2
    assert [(event_id, app) for event_id, app, _ in decision.fallbacks] == [
        ("req-1", "megaentrance"),
        ("req-2", "calendar"),
    ]


@pytest.mark.anyio
async def test_failure_waits_for_siblings_and_raises_the_first_candidate_error() -> None:
    state = await state_with_hubs("h1")
    plan = ActionPlan(commands=[command(0), command(1), command(2)], rationale="serve")
    decider = FailingDecider()

    with pytest.raises(TransientInferenceError) as excinfo:
        await review(_pipeline(state, plan, decider), state, ("surface/hubs/h1",))

    assert excinfo.value is decider.first
    assert decider.slow_done
    assert decider.in_flight == 0


@pytest.mark.anyio
async def test_fan_out_is_bounded_to_max_parallel_scores() -> None:
    state = await state_with_hubs("h1")
    plan = ActionPlan(commands=[command(index) for index in range(6)], rationale="serve")
    decider = BarrierDecider(MAX_PARALLEL_SCORES)

    decision = await review(_pipeline(state, plan, decider), state, ("surface/hubs/h1",))

    assert decider.peak == MAX_PARALLEL_SCORES
    assert len(decision.commands) == 6
