"""Weekly real mission.run smoke from the owner's request box.

The Commander and Core review stay deterministic as in the other weekly Mission smoke; only the
delegated Mission calls the selected real engine. No model is called by PR checks.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.ports.harness import DispatchOutcome
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_missions_delegation import REQUEST, _agent
from tests.live.test_live import MISSION_CALL_POLICY, Counting, mission_agent
from tests.live.test_live import _agent as live_agent
from tests.live.test_missions_cadence import LiveMissionHarness
from tests.scenarios.missions_observation import observe

pytestmark = [pytest.mark.live, pytest.mark.anyio]

OWNER_SPACE = "me"


async def test_real_engine_delegates_request_and_core_review_is_visible(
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
        accepted = await helpers.request(
            app,
            "POST",
            "/_local/requests",
            headers={**v0.AUTH, **v0.JSON},
            body=helpers.json_body({"text": REQUEST}),
        )
        assert accepted.status == 202, accepted.body
        await asyncio.wait_for(harness.started.wait(), timeout=60)

        async def reviewed() -> dict[str, Any] | None:
            staged = await v0.records(app, "staged_mission_results/", space=OWNER_SPACE)
            return next((r for r in staged.values() if r["reviewed"]), None)

        staged = await v0.wait_for(reviewed, timeout=300)
        assert len(counter.requests) == 1, (
            "one answered mission ask; only the call policy retries it"
        )
        assert 1 <= counter.started <= MISSION_CALL_POLICY.max_attempts
        assert counter.requests[0].task == "mission.run"
        assert harness.results[0].outcome is DispatchOutcome.COMPLETED
        assert harness.results[0].report.strip()
        tasks = await v0.records(app, "mission_tasks/", space=OWNER_SPACE)
        final = next(
            task
            for task in tasks.values()
            if task["source_dispatch_id"] == harness.envelopes[0].dispatch_id
        )
        assert final["lifecycle"] == "completed"
        assert staged["reviewed"]
        dispatches = await v0.records(app, "dispatches/", space=OWNER_SPACE)
        assert len(dispatches) == 1
        observe(
            commander_dispatched=True,
            core_reviewed=staged["reviewed"] is True,
            lifecycle=final["lifecycle"],
            real_mission_calls=len(counter.requests),
            real_mission_attempts=counter.started,
            engine=counter.name,
        )
