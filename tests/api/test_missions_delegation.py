"""A user's request is delegated to a Mission, executed, reviewed and made visible."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.converse import ConverseRequest
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness
from tests.scenarios.missions_observation import observe

OWNER_SPACE = "me"
REQUEST = "Write a short brief about the plan"


@pytest.fixture(autouse=True)
def managed_missions(monkeypatch: pytest.MonkeyPatch) -> None:
    """This suite exercises the explicitly enabled managed execution path."""
    monkeypatch.setenv("PPMA_MISSIONS", "on")


def _agent() -> FakeAgent:
    dispatched = False

    def command(request: AskRequest) -> dict[str, Any]:
        nonlocal dispatched
        wake = v0.block(request, "WOKE_BY")
        if (
            dispatched
            or not isinstance(wake, dict)
            or "user_request" not in wake.get("kinds", [])
            or "inbox" not in wake.get("requesting_apps", [])
        ):
            return v0.SILENT_DECIDE
        episodes = [
            entry["id"]
            for entry in v0.surface_entries(request)
            if entry.get("category") == "episode"
        ]
        about = episodes or v0.external_ids(request)
        assert about, "the owner's request must be on the surface it wakes"
        dispatched = True
        return v0.decide(
            dispatch={
                "goal": "Write a short brief",
                "context": "The owner asked from the request box.",
                "tools": [],
                "about": about[:1],
                "deadline": None,
            },
            review="Delegate the requested brief",
        )

    def reply(request: AskRequest) -> str:
        raw = v0.block(request, "COMMITTED_TASK_ARTIFACTS")
        rows = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(rows, list) or not rows:
            return "I am working on it."
        assert rows[0]["available"] is True
        assert rows[0]["name"] == "brief.md"
        return f"Saved in PPMA: [brief.md]({rows[0]['download_url']})"

    return FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": command,
            "converse.reply": reply,
        },
        clock=v0.utcnow,
    )


@pytest.mark.anyio
async def test_user_request_is_delegated_reviewed_and_visible(tmp_path: Path) -> None:
    agent = _agent()
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, agent) as app:
        app.state.runtime.mission_host.executor._harness = harness
        await v0.register(app, v0.manifest())
        accepted = await helpers.request(
            app,
            "POST",
            "/_local/requests",
            headers={**v0.AUTH, **v0.JSON},
            body=helpers.json_body({"text": REQUEST}),
        )
        assert accepted.status == 202, accepted.body
        await asyncio.wait_for(harness.started.wait(), timeout=10)

        async def running() -> dict[str, Any] | None:
            tasks = await v0.records(app, "mission_tasks/", space=OWNER_SPACE)
            return next((t for t in tasks.values() if t["execution"] == "running"), None)

        task = await v0.wait_for(running)
        dispatches = await v0.records(app, "dispatches/", space=OWNER_SPACE)
        assert len(dispatches) == 1
        key, record = next(iter(dispatches.items()))
        assert record["goal"] == "Write a short brief"
        assert task["source_dispatch_id"] == key.removeprefix("dispatches/")
        assert len(harness.envelopes) == 1
        harness.finish.set()

        async def reviewed() -> dict[str, Any] | None:
            staged = await v0.records(app, "staged_mission_results/", space=OWNER_SPACE)
            return next((r for r in staged.values() if r["reviewed"]), None)

        staged = await v0.wait_for(reviewed)
        tasks = await v0.records(app, "mission_tasks/", space=OWNER_SPACE)
        task = tasks[f"mission_tasks/{task['task_id']}"]
        assert task["lifecycle"] == "completed"
        assert staged["artifacts"][0]["name"] == "brief.md"
        artifacts = await app.state.views.artifacts.recent(OWNER_SPACE, "brief.md")
        url = artifacts[0]["download_url"]
        download = await helpers.request(app, "GET", url, headers=v0.AUTH)
        assert download.status == 200
        assert b"deadline" in download.body

        status, _, frames = await helpers.read_sse(
            app,
            "POST",
            f"/v0/spaces/{OWNER_SPACE}/converse",
            headers={**v0.AUTH, **v0.JSON},
            body=helpers.json_body(ConverseRequest(app="inbox", text="Where is the brief?")),
        )
        assert status == 200
        visible = url in "".join(frame.data for frame in frames)
        assert visible
        observe(
            commander_dispatched=True,
            core_reviewed=staged["reviewed"] is True,
            result_visible=visible,
            lifecycle=task["lifecycle"],
        )
