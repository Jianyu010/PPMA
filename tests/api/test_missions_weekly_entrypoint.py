"""Offline smoke of the weekly entrypoint orchestration, without a provider call."""

from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.api import system_helpers as v0
from tests.live import test_missions_cadence as weekly


@pytest.mark.anyio
@pytest.mark.parametrize("finish_before_observer", [False, True])
async def test_weekly_entrypoint_reviews_a_real_harness_result_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, finish_before_observer: bool
) -> None:
    monkeypatch.setattr(
        weekly,
        "live_agent",
        lambda: FakeAgent(
            {"mission.run": {"outcome": "completed", "report": "Synthetic brief: set a deadline."}}
        ),
    )
    if finish_before_observer:
        post = v0.post

        async def post_then_finish(app: Any, *messages: Any, **kwargs: Any) -> None:
            await post(app, *messages, **kwargs)

            # Reproduce a fast engine finishing before the startup observer samples state.
            async def reviewed() -> bool:
                staged = await v0.records(app, "staged_mission_results/")
                return any(result["reviewed"] for result in staged.values())

            assert await v0.wait_for(reviewed)

        monkeypatch.setattr(v0, "post", post_then_finish)
    await weekly.test_managed_dispatch_with_real_engine_and_core_review(tmp_path, monkeypatch)
