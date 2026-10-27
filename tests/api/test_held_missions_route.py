"""#839: missions held for their decision's answers read as work in line.

A decision that dispatches a mission together with a query or ``ui.ask`` dispatches nothing yet
(#252): the mission is recorded at ``surface/held/<decision_id>`` and
``GET /v0/spaces/{space}/held-missions`` shows it, with the question it waits on, until the wake
that settles that work dispatches it.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.held_missions import HeldMissionsResponse
from ppma_contracts.standard import UI_ASK
from tests.api import helpers
from tests.api import system_helpers as v0

DECIDE = "command.decide"
GOAL = "Plan recovery runs from the last weigh-ins"
QUESTION = "Which Saturday?"


def _mission(request: AskRequest) -> dict[str, Any]:
    return {
        "goal": GOAL,
        "completion_criteria": ["Recovery runs are planned"],
        "stop_conditions": [f"{GOAL} turns out to be out of scope"],
        "about": v0.external_ids(request)[:1],
    }


def _ask() -> dict[str, Any]:
    return {
        "target": "notes",
        "type": UI_ASK,
        "args": {"question": QUESTION, "options": ["Sat 24 Oct", "Sat 31 Oct"]},
        "about": [],
        "confidence": 0.9,
        "reason": "the choice is the user's",
        "expires_at": None,
    }


def _answer(request: AskRequest) -> dict[str, Any]:
    """Ask and hold the mission first; dispatch it once the ask's answer is in."""
    if "early wake" in v0.block(request, "TOOLS")["note"]:
        return v0.SILENT_DECIDE
    work = v0.block(request, "OPEN_WORK")
    if any(item.get("kind") == "dispatch" for item in work):
        return v0.SILENT_DECIDE
    asks = [item for item in work if item.get("type") == UI_ASK]
    if any(item.get("status") in ("answered", "silent") for item in asks):
        return v0.decide(dispatch=_mission(request), review="The answer is in; plan.")
    if asks:
        return v0.SILENT_DECIDE
    return v0.decide([_ask()], dispatch=_mission(request), review="Ask first, then plan.")


async def _held_record(app: Any) -> dict[str, Any] | None:
    records = await v0.records(app, "surface/held/")
    return next(iter(records.values()), None)


async def _dispatched(app: Any) -> bool:
    work = await v0.records(app, "surface/work/")
    return any(record.get("kind") == "dispatch" for record in work.values())


async def _ask_issued(app: Any) -> Message | None:
    asks = [message for message in await v0.ledger_messages(app) if message.type == UI_ASK]
    return asks[0] if asks else None


async def _held(app: Any) -> HeldMissionsResponse:
    response = await helpers.request(
        app, "GET", f"/v0/spaces/{v0.SPACE}/held-missions", headers=helpers.AUTH
    )
    assert response.status == 200, response.body
    return HeldMissionsResponse.model_validate_json(response.body)


@pytest.mark.anyio
async def test_a_mission_held_for_its_ask_reads_in_line_until_the_answer_dispatches_it(
    tmp_path: Path,
) -> None:
    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: _answer}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "See the cardiologist"}))
        await v0.wait_for(lambda: _held_record(app))
        ask = await _ask_issued(app)
        assert ask is not None

        held = await _held(app)
        assert held.space == v0.SPACE
        (mission,) = held.items
        assert mission.decision_id
        assert mission.title == GOAL
        assert mission.about == ["See the cardiologist"]
        assert [(item.id, item.what) for item in mission.waiting_on] == [(ask.id, QUESTION)]
        assert mission.created_at is not None

        await v0.post(app, v0.outcome(ask, result={"answer": "Sat 24 Oct"}))
        await v0.wait_for(lambda: _dispatched(app))

        assert (await _held(app)).items == []
        assert await v0.records(app, "surface/held/") == {}


@pytest.mark.anyio
async def test_an_empty_space_holds_no_mission(tmp_path: Path) -> None:
    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: v0.SILENT_DECIDE})
    async with v0.v0_backend(tmp_path, agent) as app:
        assert await _held(app) == HeldMissionsResponse(space=v0.SPACE, items=[])
