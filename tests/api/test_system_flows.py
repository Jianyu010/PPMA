"""The remaining ``--core v0`` system flows of plan §11, through the real API on a ``FakeAgent``.

Plans (install, effect step on the scheduler, outcome, amend, stop); missions (a dispatch runs
through ``AskHarness`` and its report wakes the Commander); an import session (batch intake per
chunk, progress to the importing app, one wake, resume after a transient failure); surface size
(oversize → trim); ``until`` (the exit check's three verdicts); restart recovery at the Runtime
level; converse. The agent answers by task, never from a scenario script.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.facade.imports import IMPORT_IDLE
from ppma.core.triggers import BACKGROUND, SurfaceChangedTrigger, TimerTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent, default_answer
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma.missions.sandbox import Sandbox
from ppma.runtime.lanes import LaneItem
from ppma.runtime.service import Runtime
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_conformance.sse import SseEvent
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.dispatches import DispatchList
from ppma_contracts.standard import PPMA_IMPORT_FINISHED, PPMA_IMPORT_PROGRESS, PPMA_MEMORY_UPDATED
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.system_helpers import AUTH, JSON, SPACE

ADD_BLOCK = "notes.add_block"


def _plan_timers(timers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The plan timers by step id."""
    return {
        key.split(":")[2]: value
        for key, value in timers.items()
        if key.startswith("scheduler/timers/plan:")
    }


def _iso(delta: timedelta) -> str:
    return (datetime.now(UTC) + delta).isoformat()


# ---------------------------------------------------------------- plans


@pytest.mark.anyio
async def test_a_plan_installs_fires_its_effect_and_is_amended_then_stopped(
    tmp_path: Path,
) -> None:
    def install(request: AskRequest) -> dict[str, Any]:
        ids = v0.external_ids(request)
        return v0.decide(
            plans=[
                {
                    "op": "install",
                    "plan_id": "p1",
                    "about": ids[:1],
                    "ends": None,
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "effect",
                            "at": _iso(timedelta(milliseconds=500)),
                            "command": {"target": "notes", "type": ADD_BLOCK, "args": {"n": 1}},
                        },
                        {
                            "step_id": "s2",
                            "kind": "review",
                            "at": _iso(timedelta(hours=1)),
                            "question": "Did the block land?",
                        },
                    ],
                }
            ],
            review="A plan: add the block now, review in an hour.",
        )

    def amend(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            plans=[
                {
                    "op": "amend",
                    "plan_id": "p1",
                    "steps": [
                        {
                            "step_id": "s3",
                            "kind": "review",
                            "at": _iso(timedelta(hours=2)),
                            "question": "Still fine?",
                        }
                    ],
                }
            ],
            review="The block landed; review later instead.",
        )

    stop = v0.decide(plans=[{"op": "stop", "plan_id": "p1"}], review="Done with the plan.")
    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": [install, amend, stop]},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))

        # the effect step fires on the scheduler with no second decide ask
        seen = await v0.stream_until(app, lambda m: m.type == ADD_BLOCK)
        command = seen[-1]
        assert command.payload == {"n": 1}
        assert command.decision_id is not None
        assert len(v0.requests_for(agent, "command.decide")) == 1
        plans = await v0.records(app, "surface/plans/")
        assert plans["surface/plans/p1"]["version"] == 1
        assert plans["surface/plans/p1"]["status"] == "active"
        timers = await v0.records(app, "scheduler/timers/")
        by_step = _plan_timers(timers)
        assert by_step["s1"]["status"] == "completed"
        assert by_step["s2"]["status"] == "pending"
        explanation = await v0.explain(app, command.decision_id)
        assert "pre-approved" in explanation.rationale
        work = await v0.records(app, "surface/work/")
        assert work[f"surface/work/{command.id}"]["status"] == "open"

        # the outcome answers the work record and wakes the Commander, which amends the plan
        await v0.post(app, v0.outcome(command))
        await v0.wait_for(lambda: len(v0.requests_for(agent, "command.decide")) >= 2)

        async def version_is(expected: int) -> bool:
            plans = await v0.records(app, "surface/plans/")
            return int(plans["surface/plans/p1"]["version"]) == expected

        await v0.wait_for(lambda: version_is(2))
        await v0.work_settled(app, command.id)
        timers = await v0.records(app, "scheduler/timers/")
        by_step = _plan_timers(timers)
        assert by_step["s2"]["status"] == "discarded"
        assert by_step["s3"]["status"] == "pending"
        assert by_step["s3"]["payload"]["plan_version"] == 2

        # a third wake stops the plan: its pending timers are discarded
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Another"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, "command.decide")) >= 3)

        async def stopped() -> bool:
            plans = await v0.records(app, "surface/plans/")
            return str(plans["surface/plans/p1"]["status"]) == "stopped"

        await v0.wait_for(stopped)
        timers = await v0.records(app, "scheduler/timers/")
        by_step = _plan_timers(timers)
        assert by_step["s3"]["status"] == "discarded"
        assert len(v0.requests_for(agent, "command.decide")) == 3


# ---------------------------------------------------------------- missions


@pytest.mark.anyio
async def test_a_dispatch_runs_through_the_ask_harness_and_its_report_wakes_the_commander(
    tmp_path: Path,
) -> None:
    report = "The plan has no deadline; one should be set."

    def dispatch(request: AskRequest) -> dict[str, Any]:
        ids = v0.external_ids(request)
        return v0.decide(
            dispatch={
                "goal": "Check the plan for gaps",
                "context": "The user keeps a plan page.",
                "tools": [ADD_BLOCK],
                "about": ids[:1],
                "deadline": None,
            },
            review="A mission can review the plan.",
        )

    mission = {
        "outcome": "completed",
        "report": report,
        "evidence": ["the page has no date"],
        "proposed": {
            "commands": [
                {
                    "target": "notes",
                    "type": ADD_BLOCK,
                    "args": {"text": "deadline?"},
                    "reason": "gap",
                }
            ],
            "plan": None,
        },
    }
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": [dispatch, v0.SILENT_DECIDE],
            "mission.run": mission,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))

        async def reported() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))

        await v0.wait_for(reported)
        await v0.wait_for(lambda: len(v0.requests_for(agent, "command.decide")) >= 2)

        # the dispatch completed
        response = await helpers.request(app, "GET", f"/v0/spaces/{SPACE}/dispatches", headers=AUTH)
        assert response.status == 200, response.body
        dispatches = DispatchList.model_validate_json(response.body).dispatches
        assert len(dispatches) == 1
        assert dispatches[0].status.value == "completed"
        dispatch_id = dispatches[0].dispatch_id

        # the mission ran as one ask with the envelope's tools
        runs = v0.requests_for(agent, "mission.run")
        assert len(runs) == 1
        assert runs[0].tools == ()  # app commands are effects to propose (#693)
        assert v0.block(runs[0], "EFFECTS") == [ADD_BLOCK]
        assert v0.block(runs[0], "GOAL") == "Check the plan for gaps"

        # the report is a ledger event, the Commander woke on the answered record and closed it
        reports = await v0.ledger_of_type(app, "ppma.mission_reported")
        assert len(reports) == 1
        assert reports[0].payload["report"] == report
        assert reports[0].payload["proposed"]["commands"][0]["type"] == ADD_BLOCK
        record = await v0.work_settled(app, dispatch_id)
        assert record["kind"] == "dispatch"
        assert record["answer"]["report"] == report
        second = v0.requests_for(agent, "command.decide")[1]
        woke_by = v0.block(second, "WOKE_BY")
        assert "mission_report" in woke_by["kinds"]
        assert [(item["id"], item["status"]) for item in woke_by["work"]] == [
            (dispatch_id, "answered")
        ]
        assert report in second.context[2].content or report in second.context[3].content


# ---------------------------------------------------------------- import session


def _batch_extract_one(request: AskRequest) -> dict[str, Any]:
    """One ``fact`` record per event of the chunk, naming its event."""
    chunk = v0.block(request, "CHUNK")
    events = chunk if isinstance(chunk, list) else []
    return {
        "records": [
            {
                "event_id": e["id"],
                "category": "fact",
                "text": f"{e['type']} on {e['occurred_at'][:10]}",
            }
            for e in events
            if isinstance(e, dict)
        ],
        "other_categories": [],
    }


def _import_events(import_id: str) -> list[Any]:
    """Six app events over two UTC days; one big event per day so each day is a chunk."""
    big = "x" * 40_000
    found = []
    for day in (1, 2):
        base = datetime(2026, 10, day, 9, tzinfo=UTC)
        found.append(
            v0.event(
                "notes.page_saved",
                payload={"title": f"day {day} notes", "body": big},
                occurred_at=base,
                correlation_id=import_id,
            )
        )
        for hour in (1, 2):
            found.append(
                v0.event(
                    "notes.page_saved",
                    payload={"title": f"day {day} note {hour}"},
                    occurred_at=base + timedelta(hours=hour),
                )
            )
    return found


async def _run_import(app: Any, agent: FakeAgent, import_id: str) -> None:
    await v0.post(
        app,
        v0.event(
            "import.started",
            payload={"import_id": import_id, "source": "notes history"},
            correlation_id=import_id,
        ),
    )
    events = _import_events(import_id)
    await v0.post(app, *events)
    await v0.post(
        app,
        v0.event("import.finished", payload={"import_id": import_id}, correlation_id=import_id),
    )
    seen = await v0.stream_until(app, lambda m: m.type == PPMA_IMPORT_FINISHED, timeout=15.0)
    progress = [m for m in seen if m.type == PPMA_IMPORT_PROGRESS]
    assert [m.payload["chunks_done"] for m in progress] == [1, 2]
    assert all(m.payload["chunks_total"] == 2 for m in progress)
    finished = seen[-1]
    assert finished.payload["import_id"] == import_id
    assert finished.payload["events"] == len(events)
    assert finished.payload["failures"] == []
    assert finished.payload["entries_created"] == len(events)

    # no event was gated or ingested one by one; batch intake ran per chunk
    assert not v0.requests_for(agent, "ingest.gate")
    assert not v0.requests_for(agent, "ingest.extract")
    assert not v0.requests_for(agent, "ingest.jurisdiction")
    assert len(v0.requests_for(agent, "ingest.batch_extract")) >= 2
    assert len(v0.requests_for(agent, "ingest.batch_jurisdiction")) >= 2

    # one evidence replica per source event, no entry twice
    entries = await v0.records(app, "surface/entries/")
    assert len(entries) == len(events)
    sources = sorted(
        replica["event_id"] for entry in entries.values() for replica in entry["evidence"]
    )
    assert sources == sorted(e.id for e in events)

    # exactly one Commander wake followed, of kind batch_finished
    await v0.wait_for(lambda: len(v0.requests_for(agent, "command.decide")) >= 1)
    await asyncio.sleep(0.2)
    decides = v0.requests_for(agent, "command.decide")
    assert len(decides) == 1
    assert v0.block(decides[0], "WOKE_BY")["kinds"] == ["batch_finished"]
    session = (await v0.records(app, "imports/"))[f"imports/{import_id}"]
    assert session["status"] == "closed"
    assert session["chunks_done"] == 2
    assert len(await v0.ledger_of_type(app, PPMA_IMPORT_PROGRESS)) == 2
    assert len(await v0.ledger_of_type(app, PPMA_IMPORT_FINISHED)) == 1
    # each chunk ran the post-entry hooks: the apps were told about_me changed (rule 7)
    assert await v0.ledger_of_type(app, PPMA_MEMORY_UPDATED)


@pytest.mark.anyio
async def test_an_import_session_runs_batch_intake_per_chunk(tmp_path: Path) -> None:
    agent = FakeAgent(
        {"ingest.batch_extract": _batch_extract_one, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await _run_import(app, agent, "imp-1")


@pytest.mark.anyio
async def test_an_import_session_resumes_after_a_transient_failure(tmp_path: Path) -> None:
    agent = FakeAgent(
        {
            "ingest.batch_extract": _batch_extract_one,
            "ingest.batch_jurisdiction": [
                default_answer,
                TransientInferenceError("flaky model on chunk 2"),
                default_answer,
            ],
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await _run_import(app, agent, "imp-2")
        # chunk 1 once, chunk 2 twice (the lane retried the whole handle)
        assert len(v0.requests_for(agent, "ingest.batch_jurisdiction")) == 3
        failures = await v0.failures(app)
        assert failures == []


# ---------------------------------------------------------------- surface size


@pytest.mark.anyio
async def test_an_oversize_surface_is_trimmed_once(tmp_path: Path) -> None:
    def trim(request: AskRequest) -> dict[str, Any]:
        ids = v0.external_ids(request) + v0.internal_ids(request)
        return {
            "apply": [
                {
                    "verb": "deactivate",
                    "args": {"entry": ids[0], "reason": "too big"},
                    "reason": "trim",
                }
            ],
            "deviations": [],
        }

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.trim": trim,
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend_tuned(tmp_path, agent, trim_threshold=40) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "A long page title"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, "ingest.trim")) >= 1)

        async def oversize() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.surface_oversize"))

        await v0.wait_for(oversize)

        async def trimmed() -> bool:
            entries = await v0.records(app, "surface/entries/")
            return any(e["lifecycle"]["state"] == "retired" for e in entries.values())

        await v0.wait_for(trimmed)
        oversize_events = await v0.ledger_of_type(app, "ppma.surface_oversize")
        assert oversize_events[0].payload["threshold"] == 40
        assert oversize_events[0].payload["tokens"] > 40
        assert len(v0.requests_for(agent, "ingest.trim")) == 1
        assert await v0.about_me_texts(app) == []
        entries = await v0.records(app, "surface/entries/")
        retired = [e for e in entries.values() if e["lifecycle"]["state"] == "retired"]
        assert retired[0]["lifecycle"]["reason"] == "too big"


# ---------------------------------------------------------------- until


@pytest.mark.anyio
async def test_the_until_timer_runs_the_exit_check_with_its_three_verdicts(
    tmp_path: Path,
) -> None:
    def jurisdiction(request: AskRequest) -> dict[str, Any]:
        return v0.jurisdiction(
            v0.observe(0, tier="situation", until=_iso(timedelta(milliseconds=600)))
        )

    def burst_jurisdiction(request: AskRequest) -> dict[str, Any]:
        """The same situation for every record of a burst of app events (#859)."""
        offered = v0.block(request, "RECORDS")
        count = len(offered) if isinstance(offered, list) else 0
        return v0.jurisdiction(
            *(
                v0.observe(index, tier="situation", until=_iso(timedelta(milliseconds=600)))
                for index in range(count)
            )
        )

    def exit_check(request: AskRequest) -> dict[str, Any]:
        entry = v0.block(request, "ENTRY")
        text = str(entry["text"])
        if text == "let go":
            return {"verdict": "let_go", "until": None, "reason": "over"}
        if text == "keep":
            return {"verdict": "keep", "until": _iso(timedelta(hours=1)), "reason": "still on"}
        return {"verdict": "act", "until": None, "reason": "needs a nudge"}

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.jurisdiction": jurisdiction,
            "ingest.burst_jurisdiction": burst_jurisdiction,
            "command.exit_check": exit_check,
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        for title in ("let go", "keep", "act"):
            await v0.post(app, v0.event("notes.page_saved", payload={"title": title}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, "command.exit_check")) >= 3)

        async def all_handled() -> bool:
            entries = await v0.records(app, "surface/entries/")
            by_text = {e["claim"]["text"]: e for e in entries.values()}
            let_go = by_text["let go"]["lifecycle"]["state"] == "retired"
            keep = datetime.fromisoformat(by_text["keep"]["until"]) > datetime.now(UTC) + timedelta(
                minutes=30
            )
            act = datetime.fromisoformat(by_text["act"]["until"]) > datetime.now(UTC) + timedelta(
                hours=23
            )
            return let_go and keep and act

        await v0.wait_for(all_handled)
        entries = await v0.records(app, "surface/entries/")
        by_text = {e["claim"]["text"]: e for e in entries.values()}
        assert by_text["let go"]["lifecycle"]["reason"] == "over"
        assert "let go" not in await v0.about_me_texts(app)
        assert {"keep", "act"} <= set(await v0.about_me_texts(app))

        # keep: the timer record moved to the new until and is pending again
        timers = await v0.records(app, "scheduler/timers/")
        keep_timer = timers[f"scheduler/timers/until:{by_text['keep']['entry_id']}"]
        assert keep_timer["status"] == "pending"
        assert datetime.fromisoformat(keep_timer["due_at"]) == datetime.fromisoformat(
            by_text["keep"]["until"]
        )
        let_go_timer = timers[f"scheduler/timers/until:{by_text['let go']['entry_id']}"]
        assert let_go_timer["status"] in ("completed", "discarded")

        # act: a wake record led to a decide ask that names the until kind and the entry
        async def woke_on_until() -> bool:
            return any(
                "until" in v0.block(r, "WOKE_BY")["kinds"]
                for r in v0.requests_for(agent, "command.decide")
            )

        await v0.wait_for(woke_on_until)
        woke = next(
            v0.block(r, "WOKE_BY")
            for r in v0.requests_for(agent, "command.decide")
            if "until" in v0.block(r, "WOKE_BY")["kinds"]
        )
        assert any(e["id"] == by_text["act"]["entry_id"] for e in woke["entries"])

        # the wake records go in the decision's commit, after the decide answer was recorded
        async def wake_consumed() -> bool:
            return not await v0.records(app, "surface/wake/")

        await v0.wait_for(wake_consumed)


# ---------------------------------------------------------------- restart

NOW = datetime(2026, 10, 16, 8, tzinfo=UTC)


@pytest.mark.anyio
async def test_restart_marks_an_overdue_plan_step_missed_and_requeues_the_wakes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Runtime.start()`` over state that already holds a marked space with an overdue plan-step
    timer and a wake record does not fire the step: the catch-up marks it ``missed`` with a wake
    record of its own (ADR-0031 point 4), and one trigger queues both wakes."""
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW)
    wired = wire_core(
        committer,
        state,
        ledger,
        FakeAgent(clock=lambda: NOW),
        calibrator=FixedCalibrator(),
        clock=lambda: NOW,
        ids=v0._ulid,
    )
    runtime = Runtime(
        wired.core,
        wired.router,
        ledger,
        wired.harness,
        Sandbox(tmp_path),
        clock=lambda: NOW,
        state=state,
    )
    await committer.mark_space(SPACE)
    provenance = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)
    due = NOW - timedelta(minutes=5)
    await state.commit(
        SPACE,
        (
            StateChange(
                key="scheduler/timers/plan:p1:s1:20261016T075500Z",
                value={
                    "timer_id": "plan:p1:s1:20261016T075500Z",
                    "due_at": due.isoformat(),
                    "status": "pending",
                    "payload": {
                        "kind": "plan_step",
                        "plan_id": "p1",
                        "plan_version": 1,
                        "step_id": "s1",
                        "at": due.isoformat(),
                    },
                },
            ),
            StateChange(
                key="surface/wake/w1",
                value={"kinds": ["answer"], "refs": [], "at": NOW.isoformat()},
            ),
        ),
        provenance,
    )
    queued: list[LaneItem] = []
    monkeypatch.setattr(runtime._lanes[BACKGROUND.name], "submit_detached", queued.append)
    await runtime.start()
    try:
        await v0.wait_for(lambda: len(queued) >= 1, timeout=2.0)
        await asyncio.sleep(0.05)
    finally:
        await runtime.stop()
    wakes = [item.trigger for item in queued if isinstance(item.trigger, SurfaceChangedTrigger)]
    timers = [item.trigger for item in queued if isinstance(item.trigger, TimerTrigger)]
    assert len(wakes) == 1
    assert "surface/wake/w1" in wakes[0].diff
    assert len(wakes[0].diff) == 2, "the catch-up's own wake record joins the same trigger"
    assert timers == [], "an overdue step is not fired after a restart"
    record = await state.get(SPACE, "scheduler/timers/plan:p1:s1:20261016T075500Z")
    assert record is not None
    assert record.value["status"] == "missed"


# ---------------------------------------------------------------- converse


@pytest.mark.anyio
async def test_converse_answers_with_the_scripted_reply(tmp_path: Path) -> None:
    reply = "You have one page on record: Plan."
    agent = FakeAgent(
        {"converse.reply": reply, "ingest.extract": v0.extract_title}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        status, _, frames = await helpers.read_sse(
            app,
            "POST",
            f"/v0/spaces/{SPACE}/converse",
            headers={**AUTH, **JSON},
            body=helpers.json_body(ConverseRequest(app="notes", text="what do you know?")),
        )
        assert status == 200
        assert frames[-1].event == "converse.done"
        deltas = [f for f in frames if f.event == "converse.delta"]
        assert "".join(_delta_text(f) for f in deltas) == reply
        asks = v0.requests_for(agent, "converse.reply")
        assert len(asks) == 1
        assert v0.block(asks[0], "TURN") == "what do you know?"
        turns = await v0.ledger_of_type(app, "converse.turn")
        assert [t.payload["role"] for t in turns] == ["user", "assistant"]
        assert turns[-1].payload["text"] == reply


def _delta_text(frame: SseEvent) -> str:
    return str(json.loads(frame.data)["text"])


@pytest.mark.anyio
async def test_an_idle_check_looks_at_the_newest_member_not_the_last_entry(
    tmp_path: Path,
) -> None:
    """A member arrived recently but a ``user.request`` (not a member) was recorded after it: the
    idle timer re-arms instead of closing the session."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.intake": v0.intake_title,
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        import_id = "imp-idle"
        await v0.post(
            app,
            v0.event(
                "import.started",
                payload={"import_id": import_id, "source": "history"},
                correlation_id=import_id,
            ),
        )

        async def opened() -> bool:
            return f"imports/{import_id}" in await v0.records(app, "imports/")

        await v0.wait_for(opened)
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "History page"}))
        await v0.post(app, v0.event("user.request", payload={"text": "hello"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, "command.decide")) >= 1)
        messages = await v0.ledger_messages(app)
        assert messages[-1].type != "notes.page_saved", "the last ledger entry is not a member"

        key = f"scheduler/timers/{IMPORT_IDLE}:{import_id}"
        timer = await v0.state_of(app).get(SPACE, key)
        assert timer is not None
        fired = TimerTrigger(
            space=SPACE,
            timer_id=f"{IMPORT_IDLE}:{import_id}",
            fired_at=datetime.now(UTC),
            payload={
                "kind": IMPORT_IDLE,
                "import_id": import_id,
                "timer_key": key,
                "timer_version": timer.version,
            },
        )
        handled = await app.state.core.handle(fired, BACKGROUND)
        assert "still receiving" in handled.decision.rationale
        session = (await v0.records(app, "imports/"))[f"imports/{import_id}"]
        assert session["status"] == "open"
        assert app.state.core.import_open(SPACE)


@pytest.mark.anyio
async def test_start_restores_an_open_import_before_anything_is_routed(tmp_path: Path) -> None:
    """A restart over state with an open session: ``Runtime.start()`` (``Core.start``) rebuilds
    the flag the router reads, so the first member after the restart is held, not ingested."""
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    committer = Committer(ledger, state, clock=lambda: NOW)
    wired = wire_core(
        committer,
        state,
        ledger,
        FakeAgent(clock=lambda: NOW),
        calibrator=FixedCalibrator(),
        clock=lambda: NOW,
        ids=v0._ulid,
    )
    runtime = Runtime(
        wired.core,
        wired.router,
        ledger,
        wired.harness,
        Sandbox(tmp_path),
        clock=lambda: NOW,
        state=state,
    )
    await committer.mark_space(SPACE)
    provenance = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)
    await state.commit(
        SPACE,
        (
            StateChange(
                key="imports/imp-restart",
                value={
                    "status": "open",
                    "source": "history",
                    "started_seq": 0,
                    "started_app": "notes",
                    "chunks": [],
                    "chunks_done": 0,
                    "failures": [],
                },
            ),
        ),
        provenance,
    )
    member = v0.event("notes.page_saved", payload={"title": "After the restart"})
    assert not wired.core.import_open(SPACE)
    assert await wired.router.route(member) is not None, "nothing restored yet"
    await runtime.start()
    try:
        assert wired.core.import_open(SPACE)
        assert await wired.router.route(member) is None, "held by the restored session"
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_a_finish_for_another_import_keeps_the_open_session_holding(tmp_path: Path) -> None:
    agent = FakeAgent(
        {"ingest.batch_extract": _batch_extract_one, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(
            app,
            v0.event(
                "import.started",
                payload={"import_id": "imp-a", "source": "history"},
                correlation_id="imp-a",
            ),
        )

        async def opened() -> bool:
            return bool(app.state.core.import_open(SPACE))

        await v0.wait_for(opened)
        await v0.post(
            app,
            v0.event("import.finished", payload={"import_id": "imp-zzz"}, correlation_id="imp-zzz"),
        )

        async def answered() -> bool:
            decisions = await v0.records(app, "decisions/")
            return any("no import session imp-zzz" in d["rationale"] for d in decisions.values())

        await v0.wait_for(answered)
        assert app.state.core.import_open(SPACE), "the stale finish did not close imp-a"
        session = (await v0.records(app, "imports/"))["imports/imp-a"]
        assert session["status"] == "open"
        # a member posted now is still held, not ingested one by one
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Held"}))
        await asyncio.sleep(0.3)
        assert not v0.requests_for(agent, "ingest.gate")
        assert not v0.requests_for(agent, "ingest.extract")
