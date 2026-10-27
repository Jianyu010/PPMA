"""PPMA#171: a watch outlives a restart — same lifetime, routing, next analysis, no repeats.

The acceptance for a long-lived mission is a restart in the middle of it. The Commander proposes
the watch exactly as in production, the fake harness runs the one bounded analysis, and the task
is left waiting on its watch when the process is killed. The second server must find the same
committed lifetime and review date, the same installed route and grant, and no command to send
again: a restart resumes the watch where it was rather than starting it over, and the watch still
wakes on a new observation.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness
from tests.scenarios.watch_process import mission_records


@pytest.fixture(autouse=True)
def managed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise opt-in managed Missions; the default path keeps its ingestion progress."""
    monkeypatch.setenv("PPMA_MISSIONS", "on")
    monkeypatch.delenv("PPMA_FAST_EVENTS", raising=False)


async def _ingested(app: Any, event_id: str) -> dict[str, Any] | None:
    record = (await v0.records(app, "ingest/")).get("ingest/" + event_id)
    return record if record and record.get("ingestion", {}).get("status") == "committed" else None


async def _notified(app: Any, task_id: str) -> dict[str, Any] | None:
    row = (await v0.records(app, "mission_tasks/")).get("mission_tasks/" + task_id)
    return row if row and row["watch_notified_sequence"] > 0 else None


@pytest.mark.anyio
async def test_a_kill_in_the_middle_of_a_watch_resumes_it_where_it_was(tmp_path: Path) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "tests.scenarios.watch_process",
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
    finally:
        if process.returncode is None:
            process.kill()
            await asyncio.wait_for(process.wait(), timeout=10)
    killed = json.loads((tmp_path / "ready.json").read_text(encoding="utf-8"))
    task_id = killed["task_id"]

    # The restart: same data directory, a fresh process image, a fresh model and harness.
    second = FakeAgent({"command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow)
    restarted = ControlledHarness()
    async with v0.v0_backend(tmp_path, second) as app:
        app.state.runtime.mission_host.executor._harness = restarted
        await app.state.runtime.settle(10)

        # The same lifetime, routing and next analysis time, from committed records only.
        after = await mission_records(app)
        for prefix, records in killed["records"].items():
            assert after[prefix] == records, f"a restart changed {prefix}"
        task = after["mission_tasks/"]["mission_tasks/" + task_id]
        until = datetime.fromisoformat(killed["until"]).isoformat().replace("+00:00", "Z")
        review_at = datetime.fromisoformat(killed["review_at"]).isoformat().replace("+00:00", "Z")
        assert task["watch"]["until"] == until
        assert task["watch"]["review_at"] == review_at
        assert (task["watch_notified_revision"] or 0) == 0, "the due review is still ahead"
        assert task["lifecycle"] == "waiting"
        assert task["execution"] == "stopped"
        route = next(iter(after["mission_routes/"].values()))
        assert route["state"] in {"installed", "active"}, "the watch's routing is still live"

        # No duplicated command: the watch's analysis is not launched again, no control, no
        # attempt and no send intent is added, and the survey has nothing to resume or block.
        assert restarted.envelopes == []
        assert not restarted.started.is_set()
        launches = [
            request.task for request in second.requests if request.task.startswith("mission.")
        ]
        assert launches == [], "a restart asks no mission question of the model"
        resumption = await app.state.core.resume_missions(v0.SPACE)
        assert (resumption.survey.inspect, resumption.survey.resume) == ((), ())
        assert resumption.survey.held == (), "a waiting watch is not a mission to resume or block"

        # The watch still works after the restart: a matching observation wakes the Commander.
        episode = v0.event("notes.page_saved", payload={"title": "Episode after restart"})
        await v0.post(app, episode)
        assert await v0.wait_for(lambda: _ingested(app, str(episode.id))) is not None
        app.state.runtime.mission_delivery.wake()
        assert await v0.wait_for(lambda: _notified(app, task_id)) is not None
        assert await app.state.runtime.settle(10)
        assert restarted.envelopes == [], "a wake about the watch is not a new analysis by itself"
