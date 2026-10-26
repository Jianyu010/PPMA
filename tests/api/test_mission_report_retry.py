"""PR #1477 F14: a report recorded before its review failed is reviewed again on re-drive."""

from pathlib import Path
from typing import Any

import pytest

from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness, _agent, _start


@pytest.mark.anyio
async def test_a_recorded_report_whose_review_failed_is_reviewed_under_a_new_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Core records the receipt before review; a retry must not dedupe the review away."""
    monkeypatch.setenv("PPMA_MISSIONS", "on")
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, _agent()) as app:
        await _start(app, harness)
        host = app.state.runtime.mission_host
        assert host is not None
        original = host.core._review_mission
        reported: list[str] = []

        async def flaky(trigger: Any, prior: Any, profile: Any) -> Any:
            reported.append(trigger.message.message_id)
            if len(set(reported)) == 1:
                raise ConnectionError("review failed after the report receipt")
            return await original(trigger, prior, profile)

        monkeypatch.setattr(host.core, "_review_mission", flaky)
        harness.finish.set()

        async def failed() -> bool:
            staged = await v0.records(app, "staged_mission_results/")
            return bool(staged) and bool(reported) and not host._review_tasks

        await v0.wait_for(failed)
        recorded = await v0.records(app, "staged_mission_results/")
        assert not any(item["reviewed"] for item in recorded.values())

        await host.recover(v0.SPACE)
        await v0.wait_for(lambda: not host._review_tasks)

        assert len(set(reported)) >= 2, "the re-drive must use a new report message id"
        staged = await v0.records(app, "staged_mission_results/")
        assert staged
        assert all(item["reviewed"] for item in staged.values())
        # F16: the per-attempt serialization lock must not outlive the review it guarded.
        assert not host.core._mission_review_locks
