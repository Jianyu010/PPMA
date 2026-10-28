"""A mission's outcome is held when the app's record contradicts its effect (#774, #1810).

The review of a report runs before the Commander issues the commands that report asked for, so at
that moment there is nothing for the app to have answered. The app's event arrives later, and it
is then that the Core continues the review: the transcript says what the app reported, and a
contradiction holds the outcome and wakes the Commander instead of leaving the mission accepted.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.core.effects import CONFIRMED, CONTRADICTED
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from tests.api import system_helpers as v0

ADD_BLOCK = "notes.add_block"


def _goal(request: AskRequest) -> dict[str, Any]:
    return v0.extract(v0.record("Submit the thesis by 1 December", category="goal"))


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


def _effect(request: AskRequest) -> dict[str, Any]:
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


def _quiet() -> dict[str, Any]:
    return v0.decide(review="The app's record is what tells us the effect held.")


async def _reported(app: Any) -> bool:
    return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))


async def _issued_command(app: Any) -> Any:
    seen = await v0.stream_until(app, lambda m: m.type == ADD_BLOCK)
    return seen[-1]


async def _effect_record(app: Any, command_id: str) -> dict[str, Any] | None:
    return (await v0.records(app, "surface/effects/")).get(f"surface/effects/{command_id}")


async def _confirmed(app: Any, command_id: str) -> dict[str, Any] | None:
    record = await _effect_record(app, command_id)
    return record if record is not None and record["verdict"] == CONFIRMED else None


async def _contradicted(app: Any, command_id: str) -> dict[str, Any] | None:
    record = await _effect_record(app, command_id)
    return record if record is not None and record["verdict"] == CONTRADICTED else None


async def _wake_keys(app: Any) -> set[str]:
    """The keys of the Commander's wakes on record for a contradicted effect.

    Keys, not a count: the Commander takes a wake up and deletes it, so what is on record at any
    moment is only what it has not read yet (#1849 F7).
    """
    found = await v0.records(app, "surface/wake/")
    return {key for key, wake in found.items() if "effect_contradicted" in wake.get("kinds", [])}


def _verdicts(workers: dict[str, Any]) -> list[str]:
    return [
        message["text"]
        for record in workers.values()
        for message in record.get("transcript", [])
        if message["kind"] == "verdict"
    ]


async def _held(app: Any) -> list[str] | None:
    texts = _verdicts(await v0.records(app, "workers/live/"))
    return texts if any("held" in text and "blk-1" in text for text in texts) else None


async def _continued(app: Any) -> list[str] | None:
    """The transcript's continuations, once one says what the app reported of ``blk-1``."""
    texts = [
        text for text in _verdicts(await v0.records(app, "workers/live/")) if "continued" in text
    ]
    return texts if any("blk-1" in text for text in texts) else None


def _agent() -> FakeAgent:
    return FakeAgent(
        {
            "ingest.extract": _goal,
            "command.decide": [_dispatch, _effect, _quiet()],
            "mission.run": _mission("The plan has no deadline."),
        },
        clock=v0.utcnow,
    )


@pytest.mark.anyio
async def test_the_apps_removal_holds_the_mission_and_wakes_the_commander(tmp_path: Path) -> None:
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Thesis"}))
        await v0.wait_for(lambda: _reported(app))
        command = await _issued_command(app)
        await v0.post(app, v0.outcome(command, result={"id": "blk-1"}))

        async def named() -> dict[str, Any] | None:
            record = await _effect_record(app, command.id)
            return record if record is not None and "blk-1" in record["item_ids"] else None

        await v0.wait_for(named)
        await v0.post(app, v0.event("notes.block_created", payload={"id": "blk-1"}))
        await v0.wait_for(lambda: _confirmed(app, command.id))
        await v0.post(app, v0.event("notes.block_removed", payload={"id": "blk-1"}))
        await v0.wait_for(lambda: _contradicted(app, command.id))

        # The review continues on the Worker the mission ran on: the earlier verdict stays, and
        # the app's contradiction is appended as held, naming its own record.
        verdicts = await v0.wait_for(lambda: _held(app))
        assert "accepted" in verdicts[0]
        assert "held" in verdicts[-1]
        assert ADD_BLOCK in verdicts[-1]
        assert "blk-1" in verdicts[-1]

        # And the Commander was woken for it, with the command it issued in view.
        def woke(request: AskRequest) -> bool:
            kinds = (v0.block(request, "WOKE_BY") or {}).get("kinds", [])
            return "effect_contradicted" in kinds

        requests = await v0.wait_for(
            lambda: next(
                (r for r in v0.requests_for(agent, "command.decide") if woke(r)),
                None,
            )
        )
        worked = v0.block(requests, "WOKE_BY")
        assert "effect_contradicted" in worked["kinds"]
        # The wake says what the app reported, and names the command the mission's report asked
        # for by its ref, since an answered command is no longer open work.
        assert "blk-1" in worked["text"]
        assert command.id in worked["refs"]


@pytest.mark.anyio
async def test_a_further_report_of_the_same_contradiction_wakes_the_commander_once(
    tmp_path: Path,
) -> None:
    """The removal is answered once: later evidence under the same verdict wakes nobody (#1849 F4).

    An app that reports the item gone again (a second removal, a repeated sync) adds evidence the
    effect already carries; a second wake for it would be the same news twice.
    """
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Thesis"}))
        await v0.wait_for(lambda: _reported(app))
        command = await _issued_command(app)
        await v0.post(app, v0.outcome(command, result={"id": "blk-1"}))

        async def named() -> dict[str, Any] | None:
            record = await _effect_record(app, command.id)
            return record if record is not None and "blk-1" in record["item_ids"] else None

        await v0.wait_for(named)
        await v0.post(app, v0.event("notes.block_created", payload={"id": "blk-1"}))
        await v0.wait_for(lambda: _confirmed(app, command.id))
        await v0.post(app, v0.event("notes.block_removed", payload={"id": "blk-1"}))
        await v0.wait_for(lambda: _contradicted(app, command.id))
        await v0.wait_for(lambda: _held(app))
        # The confirmation and the contradiction each continued the review once.
        before = await v0.wait_for(lambda: _continued(app))
        assert [text.split(": ", 1)[1][:8] for text in before] == ["the app ", "held — t"]
        wakes = await _wake_keys(app)

        async def evidenced() -> dict[str, Any] | None:
            record = await _effect_record(app, command.id)
            return record if record is not None and len(record["evidence"]) == 3 else None

        await v0.post(app, v0.event("notes.block_removed", payload={"id": "blk-1"}))
        # The second report is recorded — it is evidence — and says nothing new: the review is not
        # continued again, and the Commander is not woken again (#1849 F4).
        assert (await v0.wait_for(evidenced))["verdict"] == CONTRADICTED
        assert await _continued(app) == before
        assert await _wake_keys(app) - wakes == set()  # the second report left no new wake
