"""The owner's proactivity dial (#820): set from the PPMA app, and what each level changes.

Off decides only on the user's requests; Quiet also on follow-through, never on a new matter;
Balanced is today's behavior; Active and Eager add a line to the decide framing. A wake the dial
holds makes no model call and is counted, so the app can show what the dial did.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api.local import LOCAL_SPACE
from ppma.core.commander.plan_timers import PLAN_STEP
from ppma.core.commander.prompts import DECIDE_FRAMING
from ppma.core.triggers import BACKGROUND, TimerTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from tests.api import helpers
from tests.api import system_helpers as v0

DECIDE = "command.decide"
ADD_BLOCK = "notes.add_block"


async def _call(app: FastAPI, method: str, path: str, body: Any = None) -> helpers.Response:
    return await helpers.request(
        app,
        method,
        path,
        headers={**helpers.AUTH, **helpers.JSON_HEADERS},
        body=json.dumps(body).encode() if body is not None else b"",
        client=("127.0.0.1", 50000),
    )


def _agent() -> FakeAgent:
    return FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.intake": v0.intake_title,
            DECIDE: v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )


async def _set(app: FastAPI, value: float) -> dict[str, Any]:
    response = await _call(app, "PUT", "/_local/proactivity", {"value": value})
    assert response.status == 200, response.body
    return dict(response.json())


async def _page(app: FastAPI, title: str) -> None:
    await v0.post(
        app,
        v0.event("notes.page_saved", payload={"title": title}, space=LOCAL_SPACE),
        space=LOCAL_SPACE,
    )


@pytest.mark.anyio
async def test_the_dial_snaps_to_its_stops_and_is_on_record(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        first = (await _call(app, "GET", "/_local/proactivity")).json()
        assert (first["level"], first["value"], first["pinned"]) == ("balanced", 0.5, False)
        assert [stop["level"] for stop in first["levels"]] == [
            "off",
            "quiet",
            "balanced",
            "active",
            "eager",
        ]
        assert first["counts"] == {
            "asks": 0,
            "notifications": 0,
            "actions": 0,
            "missions": 0,
            "held": 0,
        }

        set_ = await _set(app, 0.3)
        assert (set_["level"], set_["value"], set_["pinned"]) == ("quiet", 0.25, True)
        records = await v0.records(app, "decisions/", space=LOCAL_SPACE)
        assert any("set proactivity to quiet" in str(r) for r in records.values())

        for bad in (-0.1, 1.5, "high", None):
            response = await _call(app, "PUT", "/_local/proactivity", {"value": bad})
            assert response.status == 422, response.body
        assert (await _call(app, "GET", "/_local/proactivity")).json()["level"] == "quiet"


@pytest.mark.anyio
async def test_off_holds_a_new_matter_without_a_model_call(tmp_path: Path) -> None:
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await _set(app, 0.0)
        await _page(app, "Tennis with Sam")
        assert await app.state.runtime.settle(10.0)

        assert v0.requests_for(agent, "ingest.extract"), "memory still takes the event in"
        assert v0.requests_for(agent, DECIDE) == [], "but PPMA does not decide on it"
        assert await v0.records(app, "surface/wake/", space=LOCAL_SPACE) == {}
        counts = (await _call(app, "GET", "/_local/proactivity")).json()["counts"]
        assert counts["held"] == 1


@pytest.mark.anyio
async def test_off_still_answers_the_users_request(tmp_path: Path) -> None:
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await _set(app, 0.0)
        request = v0.event(
            "user.request", payload={"text": "remind me to water the plants"}, space=LOCAL_SPACE
        )
        await v0.post(app, request, space=LOCAL_SPACE)
        assert await app.state.runtime.settle(10.0)

        decided = v0.requests_for(agent, DECIDE)
        assert decided, "a request is answered at every level"
        assert "Proactivity is off" in decided[0].instructions
        assert v0.block(decided[0], "WOKE_BY")["kinds"] == ["user_request"]


@pytest.mark.anyio
async def test_quiet_holds_a_new_matter_and_balanced_decides_on_it(tmp_path: Path) -> None:
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await _set(app, 0.25)
        await _page(app, "Tennis with Sam")
        assert await app.state.runtime.settle(10.0)
        assert v0.requests_for(agent, DECIDE) == []

        await _set(app, 0.5)
        await _page(app, "Dinner with Ana")
        assert await app.state.runtime.settle(10.0)
        decided = v0.requests_for(agent, DECIDE)
        assert len(decided) == 1
        assert DECIDE_FRAMING.strip() in decided[0].instructions
        assert "Proactivity is" not in decided[0].instructions, "Balanced is today's prompt"


@pytest.mark.anyio
async def test_eager_adds_its_line_to_the_framing(tmp_path: Path) -> None:
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await _set(app, 1.0)
        await _page(app, "Tennis with Sam")
        assert await app.state.runtime.settle(10.0)
        decided = v0.requests_for(agent, DECIDE)
        assert decided
        assert DECIDE_FRAMING.strip() in decided[0].instructions
        assert "Proactivity is eager" in decided[0].instructions


@pytest.mark.anyio
async def test_quiet_decides_on_an_answer_without_the_change_beside_it(tmp_path: Path) -> None:
    """A wake that carries both a kind the level decides on and one it does not reaches the
    model with the first only (the partial branch of ``Wake.run``)."""
    asked: list[bool] = []

    def decide(request: AskRequest) -> dict[str, Any]:
        if asked:
            return v0.SILENT_DECIDE
        asked.append(True)
        ask = {
            "target": "notes",
            "type": "ui.ask",
            "args": {"question": "Which Saturday?", "options": ["Sat 24 Oct", "Sat 31 Oct"]},
            "about": v0.external_ids(request)[:1],
            "confidence": 0.9,
            "reason": "the choice is the user's",
            "expires_at": None,
        }
        return v0.decide([ask], review="Ask which Saturday.")

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Tennis with Sam"}))
        command = await v0.wait_for(lambda: _first_ask(app))
        assert await app.state.runtime.settle(10.0)
        await app.state.core.set_proactivity(v0.SPACE, 0.25)
        await v0.post(app, v0.outcome(command, result={"answer": "Sat 24 Oct"}))
        assert await app.state.runtime.settle(10.0)

        decided = v0.requests_for(agent, DECIDE)
        assert len(decided) == 2, "the answer is decided on at Quiet"
        kinds = v0.block(decided[1], "WOKE_BY")["kinds"]
        assert kinds == ["answer"], kinds


async def _first_ask(app: FastAPI) -> Any:
    issued = [m for m in await v0.ledger_messages(app) if m.type == "ui.ask"]
    return issued[0] if issued else None


@pytest.mark.anyio
async def test_off_holds_a_plans_effect_and_keeps_the_plan(tmp_path: Path) -> None:
    due = datetime.now(UTC) + timedelta(minutes=10)

    def install(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            plans=[
                {
                    "op": "install",
                    "plan_id": "p1",
                    "about": v0.external_ids(request)[:1],
                    "ends": None,
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "effect",
                            "at": due.isoformat(),
                            "command": {"target": "notes", "type": ADD_BLOCK, "args": {}},
                        }
                    ],
                }
            ],
            review="A plan adds the block later.",
        )

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: install}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await _page(app, "Plan")

        async def installed() -> bool:
            plans = await v0.records(app, "surface/plans/", space=LOCAL_SPACE)
            return "surface/plans/p1" in plans

        await v0.wait_for(installed)
        assert await app.state.runtime.settle(10.0)
        await _set(app, 0.0)
        plan = (await v0.records(app, "surface/plans/", space=LOCAL_SPACE))["surface/plans/p1"]
        timers = await v0.records(app, "scheduler/timers/", space=LOCAL_SPACE)
        key = next(k for k in timers if k.startswith("scheduler/timers/plan:p1:s1:"))
        timer = await v0.state_of(app).get(LOCAL_SPACE, key)
        assert timer is not None
        fired = TimerTrigger(
            space=LOCAL_SPACE,
            timer_id=key.removeprefix("scheduler/timers/"),
            fired_at=datetime.now(UTC),
            payload={
                "kind": PLAN_STEP,
                "plan_id": "p1",
                "plan_version": plan["version"],
                "step_id": "s1",
                "at": due.isoformat(),
                "timer_key": key,
                "timer_version": timer.version,
            },
        )
        handled = await app.state.core.handle(fired, BACKGROUND)
        assert not handled.decision.commands
        assert "proactivity is off" in handled.decision.rationale
        assert not await v0.ledger_of_type(app, ADD_BLOCK, space=LOCAL_SPACE)
        after = await v0.records(app, "surface/plans/", space=LOCAL_SPACE)
        assert after["surface/plans/p1"]["status"] == plan["status"], "the plan is kept"
