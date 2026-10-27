"""The dispatch runner carries the Core's difficulty into the envelope (#855)."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.core.decisions import DispatchRequest
from ppma.hyper_agent.ports.harness import (
    Budget,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.missions.sandbox import Sandbox
from ppma.runtime.dispatches import DispatchRunner
from ppma.runtime.lanes import LaneItem, Lanes


class RecordingCore:
    """The Core seam the runner talks to: records the status moves."""

    def __init__(self) -> None:
        self.statuses: list[tuple[str, Any, int | None]] = []

    async def dispatch_status(
        self, space: str, dispatch_id: str, status: Any, *, attempt: int | None = None
    ) -> None:
        self.statuses.append((dispatch_id, status, attempt))


class CapturingHarness:
    """Records the envelope the runner built and answers a completed result."""

    def __init__(self) -> None:
        self.envelopes: list[DispatchEnvelope] = []

    @property
    def name(self) -> str:
        return "capture"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.envelopes.append(envelope)
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="done",
            evidence=(),
            artifacts=(),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter="capture", model=None, at=datetime.now(UTC)),
        )


class DispatchesLane:
    """The one lane the runner submits a result to; the review settles at once."""

    def __init__(self) -> None:
        self.items: list[LaneItem] = []

    def submit(self, item: LaneItem) -> asyncio.Future[None]:
        self.items.append(item)
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        future.set_result(None)
        return future


@pytest.mark.anyio
async def test_the_difficulty_reaches_the_dispatch_envelope(tmp_path: Path) -> None:
    request = DispatchRequest(
        title="T",
        goal="G",
        completion_criteria=("a verdict",),
        context=(),
        budget=Budget(max_wall_seconds=60),
        stop_conditions=("the sensor is unreachable",),
        difficulty="hard",
    )
    harness = CapturingHarness()
    core = RecordingCore()
    lane = DispatchesLane()
    runner = DispatchRunner(
        cast(Any, core), harness, sandbox=Sandbox(tmp_path), lanes=cast(Lanes, {"dispatches": lane})
    )
    await runner._run("me", "dispatch-1", "decision-1", request, workspace=tmp_path, attempt=1)
    (envelope,) = harness.envelopes
    assert envelope.difficulty == "hard"
    # #763: the Core's criteria are not dropped on the way to the harness.
    assert envelope.completion_criteria == ("a verdict",)
    assert envelope.stop_conditions == ("the sensor is unreachable",)
    assert envelope.goal == "G"
    assert [status for _, status, _ in core.statuses] == ["running", "reviewing"]
    assert lane.items, "the result was submitted for review"
