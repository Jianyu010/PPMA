"""Cadence regressions over real bootstrap, SQLite, ingress and crash recovery."""

import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness, _agent, _control, _start
from tests.scenarios.missions_observation import observe


@pytest.fixture(autouse=True)
def enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every cadence case explicitly exercises the managed stack."""
    monkeypatch.setenv("PPMA_MISSIONS", "on")


@pytest.mark.anyio
async def test_kill_restart_retains_unknown_attempt(tmp_path: Path) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "tests.scenarios.missions_process",
        str(tmp_path),
        env={**os.environ, "PPMA_MISSIONS": "on", "PPMA_AGENT_SANDBOX": "off"},
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:

        async def ready() -> bool:
            if process.returncode is not None:
                assert process.stderr is not None
                raise AssertionError((await process.stderr.read()).decode())
            return (tmp_path / "ready.json").exists()

        await v0.wait_for(ready, timeout=30)
        task = json.loads((tmp_path / "ready.json").read_text(encoding="utf-8"))
        process.kill()
        await asyncio.wait_for(process.wait(), timeout=10)
        assert process.returncode != 0
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()

    async with v0.v0_backend(tmp_path, _agent()) as app:
        harness = ControlledHarness()
        app.state.runtime.mission_host.executor._harness = harness

        async def unknown() -> dict[str, Any] | None:
            await app.state.runtime.mission_host.recover(v0.SPACE)
            attempts = await v0.records(app, "mission_attempts/")
            attempt = attempts["mission_attempts/" + task["binding"]["attempt_id"]]
            return attempt if attempt["condition"] == "unknown" else None

        attempt = await v0.wait_for(unknown)
        locks = await v0.records(app, "mission_resource_locks/")
        assert locks
        assert attempt["stop_confirmed_at"] is None
        await app.state.runtime.mission_host.start_dispatch(v0.SPACE, task["source_dispatch_id"])
        assert not harness.envelopes
        observe(
            execution=attempt["condition"],
            locks_retained=bool(locks),
            launch_count=len(harness.envelopes),
        )


@pytest.mark.anyio
async def test_granted_route_copies_without_diverting_intake(tmp_path: Path) -> None:
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, _agent()) as app:
        task = await _start(app, harness)
        matcher = {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]}
        task = await _control(
            app,
            task,
            "grant",
            matcher=matcher,
            expires_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        )
        response = await helpers.request(
            app,
            "POST",
            f"/_local/missions/{task['task_id']}/route-request?space={v0.SPACE}",
            headers={**v0.AUTH, **v0.JSON},
            body=json.dumps(
                {
                    "scope_id": task["scopes"][0]["scope_id"],
                    "operation": "install",
                    "matcher": matcher,
                    "reason": "Copy plan updates",
                }
            ).encode(),
        )
        assert response.status == 200
        assert response.json()["status"] == "committed"
        # Buffering on a confirmed pause makes the durable copy observable before next-turn use.
        await _control(app, task, "pause")

        async def paused() -> bool:
            return any(
                t["lifecycle"] == "paused"
                for t in (await v0.records(app, "mission_tasks/")).values()
            )

        await v0.wait_for(paused)
        event = v0.event("notes.page_saved", payload={"title": "Cadence route copy marker"})
        await v0.post(app, event)

        async def copied_and_ingested() -> bool:
            copied = any(
                i["event_id"] == str(event.id)
                for i in (await v0.records(app, "mission_inputs/")).values()
            )
            # The normal Ingestor must have received the same event, not just the fast scanner.
            entries = await v0.records(app, "surface/entries/")
            ingested = "Cadence route copy marker" in json.dumps(entries)
            return copied and ingested

        await v0.wait_for(copied_and_ingested)
        # A surface commit can precede its coalesced Commander/background review. Keep the
        # service alive until all accepted work settles rather than cancelling a SQLite write.
        assert await app.state.runtime.settle(10)
        assert await v0.ledger_of(app).get(v0.SPACE, event.id) is not None
        observe(input_registered=True, normal_intake_seen=True)
        harness.finish.set()
