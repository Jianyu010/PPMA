"""An effect's work record names the mission that proposed it (#774, #1808).

The Commander commits the effect a mission reported as needed; the mission is what proposed it,
and that join key is what the closed loop's later steps read. The facade derives it from the
wake records — the ``mission_report`` wake names the dispatch it answered — never from the
model's words.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from tests.api import system_helpers as v0

ADD_BLOCK = "notes.add_block"


def _iso(delta: timedelta) -> str:
    return (datetime.now(UTC) + delta).isoformat()


def _mission(report: str) -> dict[str, Any]:
    return {
        "outcome": "completed",
        "report": report,
        "evidence": ["the page has no date"],
        "proposed": {"commands": [], "plan": None},
    }


def _dispatch(request: AskRequest) -> dict[str, Any]:
    return v0.decide(
        dispatch={
            "goal": "Check the plan for gaps",
            "context": "The user keeps a plan page.",
            "tools": [ADD_BLOCK],
            "about": v0.external_ids(request)[:1],
            "deadline": None,
        },
        review="A mission can review the plan.",
    )


async def _reported(app: Any) -> bool:
    return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))


async def _dispatch_id(app: Any) -> str:
    found = await v0.records(app, "dispatches/")
    return next(key.removeprefix("dispatches/") for key in found)


def _commands(found: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [record for record in found.values() if record["kind"] == "command"]


@pytest.mark.anyio
async def test_a_command_issued_on_a_mission_report_names_its_dispatch(tmp_path: Path) -> None:
    def effect(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            commands=[
                {
                    "target": "notes",
                    "type": ADD_BLOCK,
                    "args": {"text": "deadline?"},
                    "about": v0.external_ids(request)[:1],
                    "reason": "the mission reported a gap",
                }
            ],
            review="The mission found a gap; add a placeholder.",
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": [_dispatch, effect],
            "mission.run": _mission("The plan has no deadline."),
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await v0.wait_for(lambda: _reported(app))
        dispatch_id = await _dispatch_id(app)

        async def issued() -> list[dict[str, Any]]:
            return [
                record
                for record in _commands(await v0.records(app, "surface/work/"))
                if record.get("type") == ADD_BLOCK
            ]

        (command,) = await v0.wait_for(issued)
        assert command["proposed_by"] == [dispatch_id]


@pytest.mark.anyio
async def test_a_plan_installed_on_a_report_and_the_step_it_fires_carry_the_mission(
    tmp_path: Path,
) -> None:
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
                            "at": _iso(timedelta(milliseconds=500)),
                            "command": {
                                "target": "notes",
                                "type": ADD_BLOCK,
                                "args": {"n": 1},
                            },
                        }
                    ],
                }
            ],
            review="Keep the gap visible.",
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": [_dispatch, install],
            "mission.run": _mission("The plan has no deadline."),
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await v0.wait_for(lambda: _reported(app))
        dispatch_id = await _dispatch_id(app)

        async def installed() -> dict[str, Any] | None:
            plans = await v0.records(app, "surface/plans/")
            return plans.get("surface/plans/p1")

        plan = await v0.wait_for(installed)
        assert plan["proposed_by"] == [dispatch_id]

        seen = await v0.stream_until(app, lambda m: m.type == ADD_BLOCK)
        command = seen[-1]
        work = await v0.records(app, "surface/work/")
        assert work[f"surface/work/{command.id}"]["proposed_by"] == [dispatch_id]


@pytest.mark.anyio
async def test_a_command_issued_on_a_wake_no_mission_woke_names_no_proposer(tmp_path: Path) -> None:
    def answer(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            commands=[
                {
                    "target": "notes",
                    "type": ADD_BLOCK,
                    "args": {"text": "noted"},
                    "about": v0.external_ids(request)[:1],
                    "reason": "the request asks for it",
                }
            ],
            review="Acknowledge the request.",
        )

    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": answer},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("user.request", payload={"text": "add a block please"}))

        async def issued() -> list[dict[str, Any]]:
            return [
                record
                for record in _commands(await v0.records(app, "surface/work/"))
                if record.get("type") == ADD_BLOCK
            ]

        (command,) = await v0.wait_for(issued)
        assert command["proposed_by"] == []


@pytest.mark.anyio
async def test_a_dispatch_issued_on_a_mission_report_names_that_mission(tmp_path: Path) -> None:
    # #1813 review F4: the dispatch the Commander starts while answering a report is attributed
    # to the report's mission too, like the commands of the same decision.
    def follow_up(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            dispatch={
                "goal": "Close the gap the first mission found",
                "context": "The plan has no deadline.",
                "tools": [ADD_BLOCK],
                "about": v0.external_ids(request)[:1],
                "deadline": None,
            },
            review="The first mission found a gap; another can close it.",
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": [_dispatch, follow_up],
            "mission.run": _mission("The plan has no deadline."),
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await v0.wait_for(lambda: _reported(app))
        first = await _dispatch_id(app)

        async def follow_up_dispatches() -> list[dict[str, Any]]:
            found = await v0.records(app, "surface/work/")
            return [
                record
                for key, record in found.items()
                if record["kind"] == "dispatch" and key != f"surface/work/{first}"
            ]

        (second,) = await v0.wait_for(follow_up_dispatches)
        assert second["proposed_by"] == [first]


@pytest.mark.anyio
async def test_installing_an_active_plan_on_a_report_joins_the_missions_it_names(
    tmp_path: Path,
) -> None:
    # #1813 review F3: an install over an active plan amends it, and still names the mission
    # whose report this decision answered.
    def first(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            dispatch={
                "goal": "Check the plan for gaps",
                "context": "The user keeps a plan page.",
                "tools": [ADD_BLOCK],
                "about": v0.external_ids(request)[:1],
                "deadline": None,
            },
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
                            "at": _iso(timedelta(hours=1)),
                            "command": {"target": "notes", "type": ADD_BLOCK, "args": {"n": 1}},
                        }
                    ],
                }
            ],
            review="A mission can review the plan; keep one reminder.",
        )

    def again(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            plans=[
                {
                    "op": "install",
                    "plan_id": "p1",
                    "about": v0.external_ids(request)[:1],
                    "ends": None,
                    "steps": [
                        {
                            "step_id": "s2",
                            "kind": "effect",
                            "at": _iso(timedelta(hours=2)),
                            "command": {"target": "notes", "type": ADD_BLOCK, "args": {"n": 2}},
                        }
                    ],
                }
            ],
            review="The mission found more; update the plan.",
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": [first, again],
            "mission.run": _mission("The plan has no deadline."),
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))

        async def installed() -> dict[str, Any] | None:
            return (await v0.records(app, "surface/plans/")).get("surface/plans/p1")

        await v0.wait_for(installed)
        await v0.wait_for(lambda: _reported(app))
        dispatch_id = await _dispatch_id(app)

        async def amended() -> dict[str, Any] | None:
            plan = await installed()
            return plan if plan is not None and plan["version"] == 2 else None

        plan = await v0.wait_for(amended)
        assert plan["proposed_by"] == [dispatch_id]
        assert [step["step_id"] for step in plan["steps"]] == ["s2"]
