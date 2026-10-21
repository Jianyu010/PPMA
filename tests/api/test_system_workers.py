"""A mission on a goal runs on its Worker, end to end, with Workers on by default (#918).

The default path (SQLite) and the fake agent: a saved page becomes a goal, the Commander
dispatches a mission about it, the mission runs on the goal's Worker, its review leaves the
Worker idle with the report and the verdict, and ``/_local/status`` shows it in ``workers``.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.core.workers import MessageKind, parse_worker
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.system_helpers import SPACE

DECIDE = "command.decide"


def _goal(request: AskRequest) -> dict[str, Any]:
    return v0.extract(v0.record("Submit the thesis by 1 December", category="goal"))


def _dispatch(request: AskRequest) -> dict[str, Any]:
    mission = {
        "goal": "Plan the next step of the thesis",
        "context": "",
        "tools": [],
        "about": v0.external_ids(request)[:1],
        "deadline": None,
    }
    return v0.decide(dispatch=mission, review="A mission plans it.")


@pytest.mark.anyio
async def test_a_mission_on_a_goal_runs_on_its_worker_and_status_shows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PPMA_WORKERS", raising=False)  # the default: on
    # The input a Worker keeps is now the whole body the harness sent, JSON schema included
    # (#1009): far bigger than this test's one-entry base, so the measured 2x threshold would
    # compact the Worker at the very review this test inspects.
    monkeypatch.setenv("PPMA_WORKERS_COMPACT_AT", "1000")
    report = {
        "outcome": "completed",
        "report": "Outlined chapter 3.",
        "evidence": [],
        "proposed": {"commands": [], "plan": None},
        "report_for_worker": "Outlined chapter 3; the methods section is next.",
        "handoff_note": "Start from the methods section.",
        "handoff_applied": True,
    }
    agent = FakeAgent(
        {"ingest.extract": _goal, DECIDE: [_dispatch, v0.SILENT_DECIDE], "mission.run": report},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Thesis"}))

        async def reviewed() -> Any:
            found = await v0.records(app, "workers/live/")
            workers = [parse_worker(value) for value in found.values()]
            done = [w for w in workers if w.running is None and w.missions == 1]
            return done[0] if done else None

        worker = await v0.wait_for(reviewed, timeout=20.0)
        assert worker.key.startswith("entry:")
        kinds = [message.kind for message in worker.transcript]
        assert kinds[-3:] == [MessageKind.INPUT, MessageKind.REPORT, MessageKind.VERDICT]
        assert worker.transcript[-2].text.startswith("Outlined chapter 3")
        assert worker.handoff_note is not None

        status = await helpers.request(app, "GET", f"/_local/status?space={SPACE}", headers=v0.AUTH)
        assert status.status == 200, status.body
        block = status.json()["workers"]
        assert block["enabled"] is True
        assert block["live"] == {"idle": 1, "running": 0, "pending": 0}
        assert block["routing"]["app_id"] == 1
