"""F22: failed review pacing and its cap survive Host recovery, without minting receipts."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.runtime.mission_host import MissionHost
from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness, _agent, _start


@pytest.mark.anyio
async def test_failed_reviews_back_off_then_block_durably(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_MISSIONS", "on")
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, _agent()) as app:
        task = await _start(app, harness)
        host = app.state.runtime.mission_host
        now = datetime.now(UTC)
        monkeypatch.setattr(host, "clock", lambda: now)
        monkeypatch.setattr(host.core._mission_operations, "clock", lambda: now)
        reports: list[str] = []

        async def broken(trigger: Any, prior: Any, profile: Any) -> Any:
            reports.append(trigger.message.message_id)
            raise ConnectionError("persistent synthetic review failure")

        monkeypatch.setattr(host.core, "_review_mission", broken)
        harness.finish.set()

        async def failed() -> bool:
            return bool(reports) and not host._review_tasks

        await v0.wait_for(failed)
        staged = next(iter((await v0.records(app, "staged_mission_results/")).values()))
        assert staged.get("review_retry_count", 0) == 1
        attempt_id = staged["attempt_id"]

        async def drain() -> None:
            await host.recover(v0.SPACE)
            await asyncio.gather(*tuple(host._review_tasks.values()), return_exceptions=True)
            await asyncio.sleep(0)

        for _ in range(10):
            await drain()
        assert len(reports) == 1, "polling before the due time cannot call the model again"
        now += timedelta(seconds=1)
        await drain()
        assert len(reports) == 2
        await drain()
        assert len(reports) == 2, "the second failure has a two-second backoff"
        now += timedelta(seconds=2)
        await drain()
        assert len(reports) == 3
        final = (await v0.records(app, "staged_mission_results/"))[
            "staged_mission_results/" + attempt_id
        ]
        assert final["review_retry_count"] == 3
        assert final["review_retry_blocked"]
        assert not final["reviewed"]
        record = (await v0.records(app, "mission_tasks/"))["mission_tasks/" + task["task_id"]]
        assert "review" in record["blocked_reason"]
        now += timedelta(days=1)
        for _ in range(5):
            await drain()
        assert len(reports) == 3
        assert len(set(reports)) == 1, "F20: paced retries still reuse the same report receipt"

        fresh = MissionHost(
            host.core,
            host.state,
            host.gateway,
            ControlledHarness(),
            host.sandbox,
            host.submit,
            clock=lambda: now,
        )
        try:
            await fresh.recover(v0.SPACE)
            await asyncio.gather(*tuple(fresh._review_tasks.values()), return_exceptions=True)
            assert len(reports) == 3, "restarting the Host cannot reset the durable failure cap"
        finally:
            await fresh.close()
