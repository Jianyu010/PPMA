"""Offline smoke of the weekly entrypoint orchestration, without a provider call."""

from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.live import test_missions_cadence as weekly


@pytest.mark.anyio
async def test_weekly_entrypoint_reviews_a_real_harness_result_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        weekly,
        "live_agent",
        lambda: FakeAgent(
            {"mission.run": {"outcome": "completed", "report": "Synthetic brief: set a deadline."}}
        ),
    )
    await weekly.test_managed_dispatch_with_real_engine_and_core_review(tmp_path, monkeypatch)
