"""Open work as the Commander sees it (#377): silence stays visible, finished work closes.

A command that gets no outcome by its deadline is ``silent``: the wake its silence causes shows
the command's record in ``WOKE_BY`` and ``OPEN_WORK``, not a bare id. A finished record
(``answered`` or ``silent``) is closed (``settled``) by the Commander decision that saw it, so it
does not ride along in every later call. A plain shown notice does not itself wake the Commander
(#721), but its answered work is visible to the next substantive wake. An outcome whose intake
fails for good still records
its label and answer and wakes the Commander (#385).
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.core.triggers import BACKGROUND, COMMAND_EXPIRY, SurfaceChangedTrigger, TimerTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma_contracts.envelope import Message
from ppma_contracts.standard import UI_NOTIFY
from tests.api import system_helpers as v0
from tests.api.system_helpers import SPACE

DECIDE = "command.decide"


def _nudge_once() -> Any:
    """The first decision notifies about the page in view; every later one does nothing."""
    calls = 0

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return v0.decide([v0.notify_in_view(request)], review="A page worth a nudge.")
        return v0.SILENT_DECIDE

    return answer


def _work_ids(request: AskRequest) -> dict[str, str]:
    """The ``OPEN_WORK`` commands and dispatches of one request: id → status."""
    return {
        item["id"]: item["status"]
        for item in v0.block(request, "OPEN_WORK")
        if item.get("kind") in ("command", "dispatch")
    }


async def _status(app: Any, command_id: str) -> str:
    work = await v0.records(app, "surface/work/")
    return str(work[f"surface/work/{command_id}"]["status"])


async def _expire(app: Any, command: Message) -> None:
    """Fire the command's committed expiry timer, then run the wake it records, as the
    scheduler and the Runtime would."""
    key = f"scheduler/timers/expiry:{command.id}"
    record = await v0.state_of(app).get(SPACE, key)
    assert record is not None
    trigger = TimerTrigger(
        space=SPACE,
        timer_id=f"expiry:{command.id}",
        fired_at=datetime.now(UTC),
        payload={
            "kind": COMMAND_EXPIRY,
            "command_id": command.id,
            "timer_key": key,
            "timer_version": record.version,
        },
    )
    handled = await app.state.core.handle(trigger, BACKGROUND)
    wake = SurfaceChangedTrigger(
        space=SPACE,
        diff=(),
        at=datetime.now(UTC),
        version=handled.decision.expected_version or 0,
        causes=(f"timer:expiry:{command.id}",),
    )
    await app.state.core.handle(wake, BACKGROUND)


@pytest.mark.anyio
async def test_a_silent_command_is_shown_to_the_wake_it_causes_then_closed(
    tmp_path: Path,
) -> None:
    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: _nudge_once()}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]

        await _expire(app, command)
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)
        woken = v0.requests_for(agent, DECIDE)[1]
        woke_by = v0.block(woken, "WOKE_BY")
        assert "outcome" in woke_by["kinds"]
        assert [(item["id"], item["status"]) for item in woke_by["work"]] == [
            (command.id, "silent")
        ]
        assert command.id not in woke_by["refs"]
        assert woke_by["work"][0]["answered_at"] is None, "nothing answered a silent command"
        assert _work_ids(woken)[command.id] == "silent"
        labels = await v0.records(app, "calibration/labels/")
        assert labels[f"calibration/labels/{command.id}"]["status"] == "no_outcome"

        # the decision that saw the silence closes the record: later calls no longer carry it
        await v0.wait_for(lambda: _status_is(app, command.id, "settled"))
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Later"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 3)
        assert command.id not in _work_ids(v0.requests_for(agent, DECIDE)[2])


@pytest.mark.anyio
async def test_an_answered_command_is_closed_by_the_decision_that_saw_the_answer(
    tmp_path: Path,
) -> None:
    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: _nudge_once()}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]

        await v0.post(app, v0.outcome(command))
        await v0.wait_for(lambda: _status_is(app, command.id, "answered"))
        assert len(v0.requests_for(agent, DECIDE)) == 1
        assert await v0.records(app, "surface/wake/") == {}

        # The next genuine change sees the record in OPEN_WORK and settles it (#721).
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Later"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)
        woken = v0.requests_for(agent, DECIDE)[1]
        assert v0.block(woken, "WOKE_BY")["work"] == []
        assert _work_ids(woken)[command.id] == "answered"
        await v0.wait_for(lambda: _status_is(app, command.id, "settled"))


async def _status_is(app: Any, command_id: str, status: str) -> bool:
    return await _status(app, command_id) == status


@pytest.mark.anyio
async def test_a_failed_ask_leaves_the_silence_for_the_next_decision(tmp_path: Path) -> None:
    """The silence wake's ask fails for good: no decision saw the record, so it stays ``silent``
    and the next decision is shown it and closes it."""
    calls = 0

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return v0.decide([v0.notify_in_view(request)], review="A page worth a nudge.")
        if calls == 2:
            raise PermanentInferenceError("the model returned garbage")
        return v0.SILENT_DECIDE

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: answer}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]

        await _expire(app, command)
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)
        await v0.wait_for(lambda: v0.ledger_of_type(app, "ppma.trigger_failed"))
        assert await _status(app, command.id) == "silent"

        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Later"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 3)
        assert _work_ids(v0.requests_for(agent, DECIDE)[2])[command.id] == "silent"
        await v0.wait_for(lambda: _status_is(app, command.id, "settled"))


def _extract_but_not_outcomes(request: AskRequest) -> dict[str, Any]:
    """Extract answers for app events; the model fails for good on a ``command.outcome``."""
    event = v0.block(request, "EVENT")
    if isinstance(event, dict) and event.get("type") == "command.outcome":
        raise PermanentInferenceError("the model returned garbage")
    return v0.extract_title(request)


@pytest.mark.anyio
async def test_an_outcome_whose_intake_fails_keeps_its_label_answer_and_wake(
    tmp_path: Path,
) -> None:
    agent = FakeAgent(
        {"ingest.extract": _extract_but_not_outcomes, DECIDE: _nudge_once()}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]

        await v0.post(app, v0.outcome(command, status="rejected"))
        # the failure stays on record ...
        await v0.wait_for(lambda: v0.ledger_of_type(app, "ppma.trigger_failed"))
        # ... and what the facade knows without a model is kept: the label, the timer, the wake
        labels = await v0.records(app, "calibration/labels/")
        assert labels[f"calibration/labels/{command.id}"]["status"] == "rejected"
        timer = await v0.state_of(app).get(SPACE, f"scheduler/timers/expiry:{command.id}")
        assert timer is not None
        assert timer.value["status"] == "discarded"
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)
        woke_by = v0.block(v0.requests_for(agent, DECIDE)[1], "WOKE_BY")
        assert "answer" in woke_by["kinds"]
        assert [(item["id"], item["status"]) for item in woke_by["work"]] == [
            (command.id, "answered")
        ]
        assert woke_by["work"][0]["answer"]["status"] == "rejected"
        assert woke_by["came_in"] == ["notes"], "the outcome's app, for a ui.* reply (#434)"


def _extract_but_not_reports(request: AskRequest) -> dict[str, Any]:
    """Extract answers for app events; the model fails for good on a mission's report."""
    event = v0.block(request, "EVENT")
    if isinstance(event, dict) and event.get("type") == "ppma.mission_reported":
        raise PermanentInferenceError("the model returned garbage")
    return v0.extract_title(request)


@pytest.mark.anyio
async def test_a_report_whose_intake_fails_closes_its_dispatch_and_says_so(
    tmp_path: Path,
) -> None:
    def dispatch(request: AskRequest) -> dict[str, Any]:
        mission = {
            "goal": "Check the plan for gaps",
            "context": "The user keeps a plan page.",
            "tools": [],
            "about": v0.external_ids(request)[:1],
            "deadline": None,
        }
        return v0.decide(dispatch=mission, review="A mission can review the plan.")

    report = {
        "outcome": "completed",
        "report": "No gaps.",
        "evidence": ["the page is complete"],
        "proposed": {"commands": [], "plan": None},
    }
    agent = FakeAgent(
        {
            "ingest.extract": _extract_but_not_reports,
            DECIDE: [dispatch, v0.SILENT_DECIDE],
            "mission.run": report,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await v0.wait_for(lambda: v0.ledger_of_type(app, "ppma.trigger_failed"))

        async def finished() -> str | None:
            found = await v0.records(app, "dispatches/")
            done = [key for key, record in found.items() if record["status"] == "completed"]
            return done[0].removeprefix("dispatches/") if done else None

        dispatch_id = await v0.wait_for(finished)
        # apps hear that the dispatch finished, as on the success path
        updates = await v0.ledger_of_type(app, "ppma.dispatch_updated")
        assert [u.payload["status"] for u in updates if u.payload["dispatch_id"] == dispatch_id][
            -1
        ] == "completed"
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)
        woke_by = v0.block(v0.requests_for(agent, DECIDE)[1], "WOKE_BY")
        assert "mission_report" in woke_by["kinds"]
        assert [(item["id"], item["status"]) for item in woke_by["work"]] == [
            (dispatch_id, "answered")
        ]
