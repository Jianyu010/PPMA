"""Weekly real mission.run smoke: managed transport, real engine, deterministic Core review.

This is not the north-star issue-to-PR acceptance. No model is called by PR checks.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.ports.ask import Agent
from ppma.hyper_agent.ports.harness import DispatchEnvelope, DispatchResult
from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness, _agent
from tests.live.test_live import MISSION_CALL_POLICY, Counting, mission_agent
from tests.live.test_live import _agent as live_agent
from tests.scenarios.missions_observation import (
    assert_one_completed_real_ask,
    observe,
)

pytestmark = [pytest.mark.live, pytest.mark.anyio]


class LiveMissionHarness(ControlledHarness):
    """The mission alone calls the selected real engine, with no fake result replacement."""

    def __init__(self, agent: Agent) -> None:
        super().__init__()
        self.inner = AskHarness(agent, clock=v0.utcnow)
        self.results: list[DispatchResult] = []
        # A raised ask (a refused gateway, a timeout) leaves no DispatchResult behind, so the
        # worker still handles the failure while its own text is kept for the evidence.
        self.errors: list[str] = []

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.envelopes.append(envelope)
        self.started.set()
        try:
            result = await asyncio.wait_for(self.inner.run(envelope), timeout=240)
        except BaseException as exc:
            self.errors.append(f"{type(exc).__name__}: {exc}")
            raise
        self.results.append(result)
        return result


async def test_managed_dispatch_with_real_engine_and_core_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_MISSIONS", "on")
    counter = Counting(live_agent())
    harness = LiveMissionHarness(mission_agent(counter))
    async with v0.v0_backend(tmp_path, _agent()) as app:
        host = app.state.runtime.mission_host
        assert host is not None
        host.executor._harness = harness
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))

        async def reviewed() -> dict[str, Any] | None:
            return next(
                (
                    r
                    for r in (await v0.records(app, "staged_mission_results/")).values()
                    if r["reviewed"]
                ),
                None,
            )

        result = await v0.wait_for(reviewed, timeout=300)
        assert_one_completed_real_ask(
            counter,
            harness.results,
            harness.errors,
            max_attempts=MISSION_CALL_POLICY.max_attempts,
        )
        tasks = await v0.records(app, "mission_tasks/")
        # A fast engine can complete before a startup observer samples RUNNING. Correlate the
        # durable final task with the envelope instead of requiring that transient state.
        final = next(
            task
            for task in tasks.values()
            if task["source_dispatch_id"] == harness.envelopes[0].dispatch_id
        )
        assert final["lifecycle"] == "completed"
        assert result["reviewed"]
        observe(
            lifecycle=final["lifecycle"],
            reviewed=result["reviewed"],
            real_mission_calls=len(counter.requests),
            real_mission_attempts=counter.started,
            engine=counter.name,
        )
