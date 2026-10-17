"""A real command commit cannot launder copied health content through a general binding (#448)."""

from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from tests.api import system_helpers as system
from tests.api.test_flow_policy import BOOK, MEAL, _commands, _owner, _setup


def extract(request: AskRequest) -> dict[str, Any]:
    event = system.block(request, "EVENT")
    assert isinstance(event, dict)
    text = "Blood pressure is 120/80 mmHg" if event.get("type") == MEAL else "A calendar block"
    return system.extract(system.record(text))


def decide(request: AskRequest) -> dict[str, Any]:
    entries = system.surface_entries(request)
    public = [e["id"] for e in entries if e["text"] == "A calendar block"]
    if not public:
        return system.SILENT_DECIDE
    return system.decide(
        [
            {
                "target": "calendar",
                "type": BOOK,
                "args": {"title": "Follow up: 120/80 mmHg"},
                "about": public,
                "reason": "review",
                "confidence": 0.9,
            }
        ]
    )


@pytest.mark.anyio
async def test_misbound_health_content_is_held_and_owner_clearance_reconsiders_it(
    tmp_path: Path,
) -> None:
    agent = FakeAgent(
        {
            "ingest.extract": extract,
            "ingest.jurisdiction": system.jurisdiction(system.observe(0, confidence=0.9)),
            "command.decide": decide,
        },
        clock=system.utcnow,
    )
    async with system.v0_backend(tmp_path, agent) as app:
        await _setup(app)
        await system.post(app, system.event(MEAL, app="diet", payload={"reading": "120/80 mmHg"}))
        assert await app.state.runtime.settle(10)
        await system.post(app, system.event("calendar.block_added", app="calendar", payload={}))
        assert await app.state.runtime.settle(10)
        assert not await _commands(app)
        policy = await _owner(app, "GET", "")
        assert [(p["label"], p["target"]) for p in policy["pending"]] == [("health", "calendar")]
        entries = await system.records(app, "surface/entries/")
        private = next(e["entry_id"] for e in entries.values() if "120/80" in e["claim"]["text"])
        decisions = await system.records(app, "decisions/")
        explanations = [
            await system.explain(app, key.removeprefix("decisions/")) for key in decisions
        ]
        assert any(
            ref.kind == "flow_content" and ref.ref == private
            for explanation in explanations
            for ref in explanation.basis
        )
        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "full"})
        assert await app.state.runtime.settle(10)
        commands = await _commands(app)
        assert len(commands) == 1
        assert commands[0].payload["title"] == "Follow up: 120/80 mmHg"
        assert (await _owner(app, "GET", ""))["pending"] == []
