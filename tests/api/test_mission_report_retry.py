"""PR #1477 F14/F20: a recorded report whose review failed is reviewed again under one id."""

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness, _agent, _start


@pytest.mark.anyio
async def test_a_recorded_report_whose_review_failed_is_reviewed_under_the_same_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Core records the receipt before review; a retry re-drives it without a new receipt."""
    monkeypatch.setenv("PPMA_MISSIONS", "on")
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, _agent()) as app:
        await _start(app, harness)
        host = app.state.runtime.mission_host
        assert host is not None
        original = host.core._review_mission
        reported: list[str] = []
        allow_retry = False

        async def flaky(trigger: Any, prior: Any, profile: Any) -> Any:
            reported.append(trigger.message.message_id)
            if not allow_retry:
                raise ConnectionError("review failed after the report receipt")
            return await original(trigger, prior, profile)

        monkeypatch.setattr(host.core, "_review_mission", flaky)
        harness.finish.set()

        async def failed() -> bool:
            staged = await v0.records(app, "staged_mission_results/")
            return bool(staged) and bool(reported) and not host._review_tasks

        await v0.wait_for(failed)
        staged = await v0.records(app, "staged_mission_results/")
        assert not any(item["reviewed"] for item in staged.values())
        report_id = reported[0]
        assert set(reported) == {report_id}, "a failed review keeps the recorded id"
        receipts = {
            key
            for key in await v0.records(app, "mission_receipts/")
            if key.endswith("/" + report_id)
        }
        assert len(receipts) == 1

        # F22: retry at the Core-committed due time, not by hammering recover in one instant.
        retry_at = datetime.fromisoformat(next(iter(staged.values()))["review_retry_at"])
        monkeypatch.setattr(host, "clock", lambda: retry_at)
        allow_retry = True

        async def reviewed() -> bool:
            records = await v0.records(app, "staged_mission_results/")
            return bool(records) and all(item["reviewed"] for item in records.values())

        # A normal poll may already be re-driving the report; recover until one review lands.
        for _ in range(20):
            await host.recover(v0.SPACE)
            await v0.wait_for(lambda: not host._review_tasks)
            if await reviewed():
                break
        assert await reviewed()

        assert set(reported) == {report_id}, "a retry re-drives the same id, not a fresh one"
        assert len(reported) >= 2, "the failed review was re-driven"
        assert {
            key
            for key in await v0.records(app, "mission_receipts/")
            if key.endswith("/" + report_id)
        } == receipts, "a retry must not allocate another durable receipt"
        # F16: the per-attempt serialization lock must not outlive the review it guarded.
        assert not host.core._mission_review_locks
