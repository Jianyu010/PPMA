"""Physical owner controls remain live while a completed result awaits model review (#1477 F9)."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import _wire
from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness, _agent, _control, _start


@pytest.mark.anyio
@pytest.mark.parametrize("failed", [False, True])
async def test_unfinished_review_does_not_hot_loop_the_mechanical_drain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed: bool,
) -> None:
    monkeypatch.setenv("PPMA_MISSIONS", "on")
    host = _wire(tmp_path).runtime.mission_host
    assert host is not None
    wakes: list[bool] = []
    host.on_change = lambda: wakes.append(True)

    async def unfinished(space: str, attempt_id: str) -> None:
        if failed:
            raise ConnectionError("review is still owed")

    monkeypatch.setattr(host, "_send_staged", unfinished)
    host._queue_review("me", "attempt")
    await asyncio.gather(*tuple(host._review_tasks.values()), return_exceptions=True)
    assert not host._review_tasks
    assert wakes == [], "a failed or merely recorded report must await normal retry scheduling"
    await host.close()


@pytest.mark.anyio
async def test_parked_review_does_not_hold_the_mission_drain_or_pause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PPMA_MISSIONS", "on")
    parked, release = asyncio.Event(), asyncio.Event()
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, _agent()) as app:
        initial = await _start(app, harness)
        host = app.state.runtime.mission_host
        original = host._send_staged

        async def review(space: str, attempt_id: str) -> None:
            parked.set()
            await release.wait()
            await original(space, attempt_id)

        monkeypatch.setattr(host, "_send_staged", review)
        harness.finish.set()
        try:
            await asyncio.wait_for(parked.wait(), 2)
            task = (await v0.records(app, "mission_tasks/"))["mission_tasks/" + initial["task_id"]]
            await asyncio.wait_for(_control(app, task, "pause"), 1)

            async def paused() -> dict[str, Any] | None:
                current = (await v0.records(app, "mission_tasks/"))[
                    "mission_tasks/" + initial["task_id"]
                ]
                return current if current["lifecycle"] == "paused" else None

            current = await asyncio.wait_for(v0.wait_for(paused), 1)
            assert current["execution"] == "stopped"
            assert not release.is_set()
        finally:
            release.set()
            assert await app.state.runtime.settle(10)
