"""Engine trust levels (#159, ADR-0033 decision 6) through the real API on the default path.

The engine is a ``FakeAgent`` configured as a ``cloud`` engine cleared for ``general`` only:
health context never reaches it, and the refusal is a recorded failure the Core can see. A
``general`` event goes through; a mission's engine call carries
runs with its dispatch's labels.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.converse import ConverseDone, ConverseRequest
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from tests.api import helpers
from tests.api import system_helpers as v0

MEAL = "diet.meal_logged"
WEATHER = "diet.weather_seen"


@asynccontextmanager
async def _backend(
    tmp_path: Path, agent: FakeAgent, clear: Sequence[str] | None = None
) -> AsyncIterator[FastAPI]:
    app = build(
        "default",
        data_dir=tmp_path / "data",
        agent_instance=agent,
        agent_trust="cloud",
        agent_clear=clear,
    )
    async with app.router.lifespan_context(app):
        yield app


def _manifest() -> AppManifest:
    return AppManifest(
        app="diet",
        version="1.0.0",
        display_name="Diet",
        emits=(
            EventTypeDecl(
                type=MEAL, description="A meal.", payload_schema={}, sensitivity="health"
            ),
            EventTypeDecl(
                type=WEATHER, description="Weather.", payload_schema={}, sensitivity="general"
            ),
        ),
    )


def _about(request: AskRequest, event_id: str) -> bool:
    event = v0.block(request, "EVENT")
    return isinstance(event, dict) and event.get("id") == event_id


@pytest.mark.anyio
async def test_health_context_never_reaches_an_engine_not_cleared_for_it(tmp_path: Path) -> None:
    agent = FakeAgent(clock=v0.utcnow)
    async with _backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        meal = v0.event(MEAL, app="diet", payload={"kcal": 1400})
        await v0.post(app, meal)

        (failure,) = await v0.wait_for(lambda: v0.failures(app))
        assert "not cleared for health" in failure["rationale"]
        assert not [r for r in agent.requests if _about(r, meal.id)], "nothing was sent"


@pytest.mark.anyio
async def test_general_context_goes_through_and_is_stamped(tmp_path: Path) -> None:
    agent = FakeAgent(clock=v0.utcnow)
    async with _backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        weather = v0.event(WEATHER, app="diet", payload={"sky": "clear"})
        await v0.post(app, weather)

        async def gated() -> list[AskRequest]:
            return [r for r in agent.requests if _about(r, weather.id)]

        gate = (await v0.wait_for(gated))[0]
        assert gate.sensitivity == frozenset({"general"})
        assert await v0.failures(app) == []


@pytest.mark.anyio
async def test_a_missions_ask_carries_its_dispatchs_labels(tmp_path: Path) -> None:
    """Cleared for health, the mission runs, and its engine call is stamped with the dispatch's
    labels (refusing it is ``AskHarness``'s unit test)."""

    def dispatch(request: AskRequest) -> dict[str, Any]:
        meals = [e["id"] for e in v0.surface_entries(request) if "kcal" in str(e["text"])]
        if not meals:
            return v0.SILENT_DECIDE
        mission = {"goal": "Look into it", "context": "", "tools": [], "about": meals}
        return v0.decide(dispatch={**mission, "deadline": None})

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Dinner 1400 kcal")),
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": [dispatch, v0.SILENT_DECIDE],
        },
        clock=v0.utcnow,
    )
    async with _backend(tmp_path, agent, clear=["health"]) as app:
        await v0.register(app, _manifest())
        await v0.post(app, v0.event(MEAL, app="diet", payload={"kcal": 1400}))
        reports = await v0.wait_for(lambda: v0.ledger_of_type(app, "ppma.mission_reported"))
        assert reports[0].payload["outcome"] == "completed"
        (mission,) = [r for r in agent.requests if r.task == "mission.run"]
        assert mission.sensitivity == frozenset({"health"})


@pytest.mark.anyio
async def test_a_converse_turn_the_engine_may_not_see_is_answered_and_explained(
    tmp_path: Path,
) -> None:
    """Review of #398: the user's turn carries every sensitive label; a cloud engine cleared for
    none refuses it, and the turn still ends with a reply and an explainable decision."""
    agent = FakeAgent(clock=v0.utcnow)
    async with _backend(tmp_path, agent) as app:
        status, _, events = await helpers.read_sse(
            app,
            "POST",
            f"/v0/spaces/{v0.SPACE}/converse",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(ConverseRequest(app="diet", text="how is my blood pressure?")),
        )
        assert status == 200
        assert events[-1].event == "converse.done"
        done = ConverseDone.model_validate_json(events[-1].data)
        assert "not cleared for" in "".join(e.data for e in events)
        explanation = await v0.explain(app, done.decision_id)
        # The refusal asked nothing, and every decision still records its cost (#2310).
        assert [b.kind for b in explanation.basis] == ["converse", "failure", "cost"]
        assert not [r for r in agent.requests if r.task == "converse.reply"], "nothing was sent"
