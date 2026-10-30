"""The deadline planner behind the façade (#1946): one notice, one read, one confirmed proposal.

A ``gmail.assignment_notice`` with a settled deadline becomes one bounded availability read of
``gcal`` and, from its answer, one ``gcal.add_block`` proposal whose confidence sits below the
calendar's own threshold — so the write is asked, never automatic. An unresolved deadline
becomes one "waiting on the date" state, a declined proposal writes nothing, and a restated
notice or a restart converges on the plan already stored. The default path with the fake agent.
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.bootstrap import build
from ppma.core.facade.deadline import state_key
from ppma.core.planner import deadline as planner
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ResourceDecl, ToolDecl
from tests.api import system_helpers as v0

pytestmark = pytest.mark.anyio

NOTICE = "gmail.assignment_notice"
CREATE = "gcal.add_block"
MOVE = "gcal.move_block"


def _calendar() -> AppManifest:
    return AppManifest(
        app="gcal",
        version="1.0.0",
        display_name="Calendar",
        emits=(
            EventTypeDecl(
                type="gcal.event_changed",
                description="A calendar event changed.",
                payload_schema={"type": "object"},
            ),
        ),
        tools=(
            ToolDecl(
                name=CREATE,
                description="Create a calendar block.",
                input_schema={"type": "object"},
                effect="create",
                reversible=True,
                default_threshold=0.5,
            ),
            ToolDecl(
                name=MOVE,
                description="Move a calendar block PPMA created.",
                input_schema={"type": "object"},
                effect="update",
                reversible=True,
                default_threshold=0.5,
            ),
        ),
        resources=(
            ResourceDecl(
                uri_template="gcal://freebusy/{start}/{end}",
                name="Free/busy",
                description="Busy windows inside a bounded range.",
            ),
        ),
    )


def _agent() -> FakeAgent:
    return FakeAgent({"command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow)


@asynccontextmanager
async def serving(data: Path, agent: FakeAgent) -> AsyncIterator[FastAPI]:
    app = build("default", data_dir=data, agent_instance=agent)
    async with app.router.lifespan_context(app):
        yield app


def _notice(
    *,
    due: datetime | None,
    previous_due: datetime | None = None,
    reason: str | None = None,
    task: str = "essay",
    thread: str = "t1",
) -> Any:
    payload: dict[str, Any] = {
        "upstream_id": f"gmail-{thread}",
        "thread_id": thread,
        "work": f"gmail://thread/{thread}",
        "received_at": v0.utcnow().isoformat(),
        "sender": "prof@example.edu",
        "course": "CS 101",
        "task": task,
        "task_evidence": "the syllabus says so",
        "due": {
            "text": "Nov 5" if due is None else due.date().isoformat(),
            "evidence": "due Nov 5",
            "at": due.isoformat() if due is not None else None,
            "precision": "day",
            "timezone": "UTC",
            "reason": reason,
        },
        "due_candidates": [],
        "ambiguous": {"reason": reason} if reason is not None else None,
        "change": "changed" if previous_due is not None else "new",
        "previous_due": previous_due.isoformat() if previous_due is not None else None,
    }
    return v0.event(NOTICE, app="gmail", payload=payload)


def _answered(command_id: str, fact: dict[str, Any] | None) -> Any:
    result = {"text": json.dumps(fact)} if fact is not None else None
    return v0.event(
        "command.outcome",
        app="gcal",
        payload={"status": "executed", "path": "auto", "result": result},
        causation_id=command_id,
    )


def _declined(command_id: str, status: str = "rejected") -> Any:
    return v0.event(
        "command.outcome",
        app="gcal",
        payload={"status": status, "path": "asked", "detail": "not now"},
        causation_id=command_id,
    )


def _failed(command_id: str) -> Any:
    return v0.event(
        "command.outcome",
        app="gcal",
        payload={"status": "failed", "path": "auto", "detail": "rate limited"},
        causation_id=command_id,
    )


def _created(command_id: str, upstream: str) -> Any:
    return v0.event(
        "command.outcome",
        app="gcal",
        payload={
            "status": "executed",
            "path": "asked",
            "result": {"upstream_id": upstream, "revision": "1"},
        },
        causation_id=command_id,
    )


def _wrote(command_id: str) -> Any:
    """An executed write whose answer reports no event id: the calendar says it wrote."""
    return v0.event(
        "command.outcome",
        app="gcal",
        payload={"status": "executed", "path": "asked", "result": {"revision": "1"}},
        causation_id=command_id,
    )


def _free(available: tuple[datetime, datetime], busy: bool = True) -> dict[str, Any]:
    start, end = available
    return {
        "calendar_id": "primary",
        "free_is_inferred": True,
        "busy": (
            [{"start": (start - timedelta(hours=1)).isoformat(), "end": start.isoformat()}]
            if busy
            else []
        ),
        "free": [{"start": start.isoformat(), "end": end.isoformat()}],
        "source": "google.freebusy",
        "updated_at": v0.utcnow().isoformat(),
    }


async def _of_type(app: FastAPI, type_: str) -> dict[str, dict[str, Any]] | None:
    """Every command of ``type_`` so far, or ``None`` while there is none (``wait_for``)."""
    commands = await v0.records(app, "commands/")
    found = {key: value for key, value in commands.items() if value["type"] == type_}
    return found or None


async def _count(app: FastAPI, type_: str) -> int:
    """How many commands of ``type_`` the space issued."""
    return len(await _of_type(app, type_) or {})


def _id_of(key: str) -> str:
    return key.removeprefix("commands/")


async def _plan(app: FastAPI, notice: Any) -> dict[str, Any]:
    record = await v0.state_of(app).get(v0.SPACE, state_key(planner.key_of(dict(notice.payload))))
    assert record is not None, "the notice left no plan"
    return dict(record.value)


async def test_a_settled_deadline_reads_one_window_and_proposes_one_confirmed_block(
    tmp_path: Path,
) -> None:
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    free = (now + timedelta(hours=2), now + timedelta(hours=5))
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=due)
        await v0.post(app, notice)
        assert await app.state.runtime.settle(10.0)

        reads = await v0.wait_for(lambda: _of_type(app, "resources.read"))
        ((read_key, read),) = reads.items()
        assert read["target"] == "gcal"
        assert read["args"]["uri"].startswith("gcal://freebusy/")
        assert read["confidence"] == 1.0
        plan = await _plan(app, notice)
        assert plan["state"] == "reading"
        assert plan["read_id"] == _id_of(read_key)
        assert not v0.requests_for(agent, "ingest.gate"), "no model reads a settled deadline"

        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        assert await app.state.runtime.settle(10.0)

        proposals = await v0.wait_for(lambda: _of_type(app, CREATE))
        ((proposal_key, proposal),) = proposals.items()
        assert proposal["confidence"] == planner.PROPOSAL_CONFIDENCE
        assert proposal["calibrated"] is True
        assert proposal["args"]["title"] == f"Study CS 101: essay (due {due.date().isoformat()})"
        assert proposal["args"]["start"] == free[0].isoformat()
        assert proposal["args"]["end"] == (free[0] + planner.BLOCK).isoformat()
        assert "1 busy window avoided" in proposal["rationale"]
        plan = await _plan(app, notice)
        assert plan["state"] == "proposed"
        assert plan["proposal_id"] == _id_of(proposal_key)
        assert plan["conflicts_avoided"] == 1
        timer = await v0.state_of(app).get(v0.SPACE, f"scheduler/timers/expiry:{_id_of(read_key)}")
        assert timer is not None
        assert timer.value["status"] == "discarded"

        await v0.post(app, _created(_id_of(proposal_key), "ppma-block"))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "written", "a landed write is its own state (#1946 F11)"
        assert plan["block"]["upstream_id"] == "ppma-block"


async def test_an_unresolved_deadline_waits_on_the_date_and_reads_nothing(tmp_path: Path) -> None:
    agent = _agent()
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=None, reason="conflicting")
        await v0.post(app, notice)
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "waiting"
        assert plan["reason"] == "conflicting"
        assert await _of_type(app, "resources.read") is None

        # The same unresolved report again is not a second state and not a second question.
        await v0.post(app, _notice(due=None, reason="conflicting"))
        assert await app.state.runtime.settle(10.0)
        assert (await _plan(app, notice))["updated_at"] == plan["updated_at"]
        assert await _of_type(app, "resources.read") is None


async def test_a_notice_without_a_calendar_proposes_into_nothing(tmp_path: Path) -> None:
    agent = _agent()
    async with serving(tmp_path / "data", agent) as app:
        notice = _notice(due=v0.utcnow() + timedelta(days=3))
        await v0.post(app, notice)
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "no_proposal"
        assert plan["detail"] == "no calendar is connected"
        assert await _of_type(app, "resources.read") is None
        assert await _of_type(app, CREATE) is None


async def test_a_declined_proposal_writes_nothing_and_is_not_asked_again(tmp_path: Path) -> None:
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=due)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        window = (now + timedelta(hours=2), now + timedelta(hours=4))
        await v0.post(app, _answered(_id_of(read_key), _free(window)))
        ((proposal_key, _),) = (await v0.wait_for(lambda: _of_type(app, CREATE))).items()

        await v0.post(app, _declined(_id_of(proposal_key)))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "no_proposal"
        assert plan["detail"] == "the proposal was rejected"

        await v0.post(app, _notice(due=due))
        assert await app.state.runtime.settle(10.0)
        assert await _count(app, "resources.read") == 1
        assert await _count(app, CREATE) == 1


async def test_a_failed_read_is_explained_and_retried_only_after_its_cooldown(
    tmp_path: Path,
) -> None:
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=due)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        await v0.post(app, _failed(_id_of(read_key)))
        assert await app.state.runtime.settle(10.0)

        plan = await _plan(app, notice)
        assert plan["state"] == "no_proposal"
        assert plan["detail"] == "availability could not be read (failed)"
        assert plan["retry_after"] is not None
        assert await _of_type(app, CREATE) is None

        await v0.post(app, _notice(due=due))
        assert await app.state.runtime.settle(10.0)
        assert await _count(app, "resources.read") == 1, "still inside the cooldown"


async def test_a_changed_deadline_moves_the_block_it_created(tmp_path: Path) -> None:
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    earlier = now + timedelta(days=3)
    later = now + timedelta(days=6)
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=earlier)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        free = (now + timedelta(hours=2), now + timedelta(hours=4))
        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        ((proposal_key, _),) = (await v0.wait_for(lambda: _of_type(app, CREATE))).items()
        await v0.post(app, _created(_id_of(proposal_key), "ppma-block"))
        assert await app.state.runtime.settle(10.0)
        assert (await _plan(app, notice))["block"]["upstream_id"] == "ppma-block"

        # The deadline moves later: one fresh read, then a move of the same block.
        await v0.post(app, _notice(due=later, previous_due=earlier))
        assert await app.state.runtime.settle(10.0)
        reads = await v0.wait_for(lambda: _of_type(app, "resources.read"))
        assert len(reads) == 2
        moved_free = (now + timedelta(days=1), now + timedelta(days=1, hours=4))
        ((second_key, _),) = [(key, value) for key, value in reads.items() if key != read_key]
        await v0.post(app, _answered(_id_of(second_key), _free(moved_free)))
        assert await app.state.runtime.settle(10.0)

        moves = await v0.wait_for(lambda: _of_type(app, MOVE))
        ((move_key, move),) = moves.items()
        assert move["args"]["upstream_id"] == "ppma-block"
        assert move["args"]["start"] == moved_free[0].isoformat()
        assert move["confidence"] == planner.PROPOSAL_CONFIDENCE
        assert "title" not in move["args"], "a move writes no title (#1001)"
        assert await _count(app, CREATE) == 1, "no second block"
        # The stored block keeps naming what the calendar's event names (#1946 F6).
        plan = await _plan(app, notice)
        assert plan["block"]["title"] == (f"Study CS 101: essay (due {earlier.date().isoformat()})")

        # The proposed slot is not the block's yet: a decline leaves it where it really is and
        # drops the proposal from the plan (#1946 F9).
        await v0.post(app, _declined(_id_of(move_key)))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "no_proposal"
        assert plan["block"]["start"] == free[0].isoformat()
        assert plan["block"]["end"] == (free[0] + planner.BLOCK).isoformat()
        assert "proposal" not in plan
        assert "conflicts_avoided" not in plan


async def test_a_restated_notice_and_a_restart_converge_on_one_plan(tmp_path: Path) -> None:
    data = tmp_path / "data"
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    free = (now + timedelta(hours=2), now + timedelta(hours=4))
    first = _agent()
    async with serving(data, first) as app:
        await v0.register(app, _calendar())
        await v0.post(app, _notice(due=due))
        await v0.post(app, _notice(due=due))
        assert await app.state.runtime.settle(10.0)
        reads = await v0.wait_for(lambda: _of_type(app, "resources.read"))
        assert len(reads) == 1, "a restatement is not a second read"
        ((read_key, _),) = reads.items()
        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        assert await app.state.runtime.settle(10.0)
        assert await _count(app, CREATE) == 1

    second = _agent()
    async with serving(data, second) as app:
        await v0.post(app, _notice(due=due))
        assert await app.state.runtime.settle(10.0)
        assert await _count(app, "resources.read") == 1
        assert await _count(app, CREATE) == 1, "a restart is not a second block"


async def test_an_unanswered_proposal_blocks_a_second_block_and_defers_the_change(
    tmp_path: Path,
) -> None:
    """A changed deadline waits for the open proposal, then is planned once it is answered."""
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    earlier = now + timedelta(days=3)
    later = now + timedelta(days=6)
    free = (now + timedelta(hours=2), now + timedelta(hours=4))
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=earlier)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        ((proposal_key, _),) = (await v0.wait_for(lambda: _of_type(app, CREATE))).items()
        assert await app.state.runtime.settle(10.0)

        # The deadline moves before the owner answers the create: one block at a time, and the
        # report is kept on the plan rather than consumed without effect (#1946 F1, F7).
        changed = _notice(due=later, previous_due=earlier)
        await v0.post(app, changed)
        assert await app.state.runtime.settle(10.0)
        assert await _count(app, "resources.read") == 1, "no read while the create is open"
        assert await _count(app, CREATE) == 1, "no second block"
        plan = await _plan(app, notice)
        assert plan["state"] == "proposed"
        assert plan["proposal_id"] == _id_of(proposal_key)
        assert plan["due"] == earlier.isoformat(), "the plan still names the deadline it planned"
        assert plan["pending"]["due"] == later.isoformat()

        # Once the calendar answers, the plan owns that block and plans the deferred deadline.
        await v0.post(app, _created(_id_of(proposal_key), "ppma-block"))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["block"]["upstream_id"] == "ppma-block"
        assert plan["due"] == later.isoformat()
        assert plan["state"] == "reading"
        assert plan["notice_id"] == changed.id, "the step names the deferred notice (#1946 F12)"
        assert "pending" not in plan
        reads = await v0.wait_for(lambda: _of_type(app, "resources.read"))
        assert len(reads) == 2, "the deferred deadline is planned once the answer lands"

        # That read's answer moves the block the plan owns, never a second block.
        second = next(key for key in reads if key != read_key)
        moved = (now + timedelta(days=5), now + timedelta(days=5, hours=3))
        await v0.post(app, _answered(_id_of(second), _free(moved)))
        assert await app.state.runtime.settle(10.0)
        moves = await v0.wait_for(lambda: _of_type(app, MOVE))
        ((_, move),) = moves.items()
        assert move["args"]["upstream_id"] == "ppma-block"
        assert move["args"]["start"] == moved[0].isoformat()
        assert await _count(app, CREATE) == 1, "still one block"


async def test_a_planner_answer_labels_its_command_like_any_other(tmp_path: Path) -> None:
    """The planner's own read and proposal answer exactly like any other command (#1946 F2)."""
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    free = (now + timedelta(hours=2), now + timedelta(hours=4))
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        await v0.post(app, _notice(due=due))
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        read_id = _id_of(read_key)
        await v0.post(app, _answered(read_id, _free(free)))
        assert await app.state.runtime.settle(10.0)

        labels = await v0.records(app, "calibration/labels/")
        assert labels[f"calibration/labels/{read_id}"]["status"] == "executed"

        ((proposal_key, _),) = (await v0.wait_for(lambda: _of_type(app, CREATE))).items()
        proposal_id = _id_of(proposal_key)
        await v0.post(app, _created(proposal_id, "ppma-block"))
        assert await app.state.runtime.settle(10.0)

        labels = await v0.records(app, "calibration/labels/")
        assert labels[f"calibration/labels/{proposal_id}"]["status"] == "executed"


async def test_a_late_read_answer_is_kept_after_the_date_turns_unresolved(
    tmp_path: Path,
) -> None:
    """A read still out when the date turns unresolved is recorded, not dropped (#1946 F3)."""
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=due)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()

        await v0.post(app, _notice(due=None, reason="conflicting"))
        assert await app.state.runtime.settle(10.0)
        assert (await _plan(app, notice))["state"] == "waiting"

        free = (now + timedelta(hours=2), now + timedelta(hours=4))
        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "no_proposal"
        assert plan["detail"] == "the deadline is no longer settled"
        labels = await v0.records(app, "calibration/labels/")
        assert labels[f"calibration/labels/{_id_of(read_key)}"]["status"] == "executed"
        assert await _of_type(app, CREATE) is None


async def test_a_failed_proposal_is_explained_and_waits_out_its_cooldown(tmp_path: Path) -> None:
    """A write that failed says nothing about the owner's answer, so it may be proposed again."""
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    free = (now + timedelta(hours=2), now + timedelta(hours=4))
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=due)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        ((proposal_key, _),) = (await v0.wait_for(lambda: _of_type(app, CREATE))).items()

        await v0.post(app, _failed(_id_of(proposal_key)))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "no_proposal"
        assert plan["detail"] == "the proposal was failed"
        assert plan["retry_after"] is not None

        await v0.post(app, _notice(due=due))
        assert await app.state.runtime.settle(10.0)
        assert await _count(app, "resources.read") == 1, "still inside the cooldown"
        assert await _count(app, CREATE) == 1


async def test_a_re_settled_deadline_is_planned_again_after_an_unresolved_report(
    tmp_path: Path,
) -> None:
    """An unresolved report does not bury the deadline a later mail confirms again (#1946 F5)."""
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=due)
        await v0.post(app, notice)
        assert await v0.wait_for(lambda: _of_type(app, "resources.read")) is not None

        await v0.post(app, _notice(due=None, reason="conflicting"))
        assert await app.state.runtime.settle(10.0)
        assert (await _plan(app, notice))["state"] == "waiting"

        await v0.post(app, _notice(due=due))
        assert await app.state.runtime.settle(10.0)
        assert await _count(app, "resources.read") == 2, "the re-confirmed deadline is planned"


async def test_an_unresolved_report_waits_for_the_open_proposal_then_stands(
    tmp_path: Path,
) -> None:
    """An unresolved report during the confirmation window is kept, not silently outvoted."""
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    free = (now + timedelta(hours=2), now + timedelta(hours=4))
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=due)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        ((proposal_key, _),) = (await v0.wait_for(lambda: _of_type(app, CREATE))).items()
        assert await app.state.runtime.settle(10.0)

        await v0.post(app, _notice(due=None, reason="conflicting"))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "proposed"
        assert plan["pending"]["reason"] == "conflicting"
        assert await _count(app, "resources.read") == 1

        await v0.post(app, _declined(_id_of(proposal_key)))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "waiting"
        assert plan["reason"] == "conflicting"
        assert plan["detail"] == "waiting on the date (conflicting)"
        assert "pending" not in plan
        assert await _count(app, "resources.read") == 1, "an unresolved date is not read"


async def test_a_new_step_does_not_carry_the_last_steps_explanation(tmp_path: Path) -> None:
    """Each state explains itself: a declined proposal's reason is not the next read's."""
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    later = now + timedelta(days=6)
    free = (now + timedelta(hours=2), now + timedelta(hours=4))
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=due)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        ((proposal_key, _),) = (await v0.wait_for(lambda: _of_type(app, CREATE))).items()
        assert (await _plan(app, notice))["conflicts_avoided"] == 1

        await v0.post(app, _declined(_id_of(proposal_key)))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["detail"] == "the proposal was rejected"
        assert "conflicts_avoided" not in plan

        await v0.post(app, _notice(due=later, previous_due=due))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "reading"
        assert plan["detail"] == "reading availability before the deadline"


async def test_a_restatement_does_not_displace_a_deferred_change(tmp_path: Path) -> None:
    """A replay of the planned deadline leaves the change deferred beside it (#1946 F10)."""
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    earlier = now + timedelta(days=3)
    later = now + timedelta(days=6)
    free = (now + timedelta(hours=2), now + timedelta(hours=4))
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=earlier)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        ((proposal_key, _),) = (await v0.wait_for(lambda: _of_type(app, CREATE))).items()
        await v0.post(app, _notice(due=later, previous_due=earlier))
        assert await app.state.runtime.settle(10.0)
        assert (await _plan(app, notice))["pending"]["due"] == later.isoformat()

        # The deadline the open proposal already plans is reported again: that report says
        # nothing new, and the deferred change keeps its place.
        await v0.post(app, _notice(due=earlier))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["due"] == earlier.isoformat()
        assert plan["pending"]["due"] == later.isoformat()
        assert await _count(app, "resources.read") == 1

        # A deadline that moves back names its own previous due, so it is a real report.
        await v0.post(app, _notice(due=earlier, previous_due=later))
        assert await app.state.runtime.settle(10.0)
        assert (await _plan(app, notice))["pending"]["due"] == earlier.isoformat()

        await v0.post(app, _created(_id_of(proposal_key), "ppma-block"))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["due"] == earlier.isoformat()
        assert plan["block"]["upstream_id"] == "ppma-block"
        assert await _count(app, CREATE) == 1, "the block it owns is moved, not duplicated"


async def test_a_settled_report_supersedes_a_deferred_unresolved_one(tmp_path: Path) -> None:
    """A mail that settles the date again is not dropped behind an unresolved report (#1946 F14)."""
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    free = (now + timedelta(hours=2), now + timedelta(hours=4))
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=due)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        ((proposal_key, _),) = (await v0.wait_for(lambda: _of_type(app, CREATE))).items()

        await v0.post(app, _notice(due=None, reason="conflicting"))
        assert await app.state.runtime.settle(10.0)
        assert (await _plan(app, notice))["pending"]["due"] is None

        # The newest mail settles the deadline the open proposal already plans: it supersedes
        # the unresolved report instead of being taken for a restatement of it.
        await v0.post(app, _notice(due=due))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert "pending" not in plan
        assert plan["due"] == due.isoformat()

        await v0.post(app, _created(_id_of(proposal_key), "ppma-block"))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "written"
        assert plan["due"] == due.isoformat()
        assert await _count(app, "resources.read") == 1, "the date was never lost"


async def test_a_write_without_an_id_is_never_duplicated(tmp_path: Path) -> None:
    """A block the calendar wrote but cannot be named is kept, and never added again (#1946 F13)."""
    agent = _agent()
    now = v0.utcnow().replace(microsecond=0)
    due = now + timedelta(days=3)
    later = now + timedelta(days=6)
    free = (now + timedelta(hours=2), now + timedelta(hours=4))
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _calendar())
        notice = _notice(due=due)
        await v0.post(app, notice)
        ((read_key, _),) = (await v0.wait_for(lambda: _of_type(app, "resources.read"))).items()
        await v0.post(app, _answered(_id_of(read_key), _free(free)))
        ((proposal_key, _),) = (await v0.wait_for(lambda: _of_type(app, CREATE))).items()

        await v0.post(app, _wrote(_id_of(proposal_key)))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "written"
        assert plan["block"]["unconfirmed"] is True
        assert "upstream_id" not in plan["block"]

        # A changed deadline is read, but the block it cannot name is not written a second time.
        await v0.post(app, _notice(due=later, previous_due=due))
        assert await app.state.runtime.settle(10.0)
        reads = await v0.wait_for(lambda: _of_type(app, "resources.read"))
        assert len(reads) == 2
        second = next(key for key in reads if key != read_key)
        moved = (now + timedelta(days=4), now + timedelta(days=4, hours=3))
        await v0.post(app, _answered(_id_of(second), _free(moved)))
        assert await app.state.runtime.settle(10.0)
        plan = await _plan(app, notice)
        assert plan["state"] == "no_proposal"
        assert plan["detail"] == (
            "the block the calendar wrote was never identified, so it cannot be moved"
        )
        assert await _count(app, CREATE) == 1
        assert await _of_type(app, MOVE) is None
