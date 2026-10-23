"""A restart of the default path is cheap and model-free (#113 item 2, ADR-0031 point 4).

Each test runs the real app over SQLite in a temporary data directory, stops it, and starts a
second server over the same directory. Loading state, restoring import sessions, seeding plug-ins
and re-arming timers ask no model; timers that fell due while PPMA was down are marked ``missed``
and wake the Commander once per space; a finished import never runs again; an import interrupted
by a restart resumes from its last committed chunk.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.bootstrap import build
from ppma.core import records
from ppma.core.commander.plan_timers import PLAN_STEP, timer_record
from ppma.core.facade.commits import Commit
from ppma.core.triggers import COMMAND_EXPIRY
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.storage.adapters.sqlite import SqliteStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.standard import (
    PPMA_IMPORT_FINISHED,
    PPMA_IMPORT_PROGRESS,
    PPMA_MEMORY_UPDATED,
)
from tests.api import system_helpers as v0

SPACE = v0.SPACE


class NoModel:
    """An agent that must never be asked: every ask is recorded and fails the test."""

    def __init__(self) -> None:
        self.requests: list[AskRequest] = []

    @property
    def name(self) -> str:
        return "no-model"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.requests.append(request)
        raise AssertionError(f"a restart asked a model: {request.task}")


class StuckOnChunkTwo(FakeAgent):
    """Answers chunk 1, then hangs on chunk 2's jurisdiction until the server stops."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.stuck = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        if (
            request.task == "ingest.batch_jurisdiction"
            and len(v0.requests_for(self, "ingest.batch_jurisdiction")) >= 1
        ):
            self.stuck.set()
            await asyncio.Event().wait()
        return await super().ask(request)


@asynccontextmanager
async def serving(
    data: Path, agent: Any, plugins: Path | None = None, *, legacy_missions: bool = False
) -> AsyncIterator[FastAPI]:
    app = build("default", data_dir=data, agent_instance=agent, plugins=plugins)
    if legacy_missions:
        # Keep upgrade coverage for pre-ADR-0044 dispatches. Managed recovery is tested separately.
        app.state.runtime.mission_host = None
    async with app.router.lifespan_context(app):
        yield app


async def _settled(app: FastAPI) -> None:
    assert await app.state.runtime.settle(10.0)


def _batch_extract_one(request: AskRequest) -> dict[str, Any]:
    chunk = v0.block(request, "CHUNK")
    events = chunk if isinstance(chunk, list) else []
    return {
        "records": [
            {"event_id": e["id"], "category": "fact", "text": f"{e['type']} {e['id'][-4:]}"}
            for e in events
            if isinstance(e, dict)
        ],
        "other_categories": [],
    }


def _history(import_id: str) -> list[Any]:
    """Four events over two UTC days, one big one per day, so each day is its own chunk."""
    found = []
    for day in (1, 2):
        base = datetime(2026, 10, day, 9, tzinfo=UTC)
        found.append(
            v0.event(
                "notes.page_saved",
                payload={"title": f"day {day}", "body": "x" * 40_000},
                occurred_at=base,
                correlation_id=import_id,
            )
        )
        found.append(
            v0.event(
                "notes.page_saved",
                payload={"title": f"day {day} note"},
                occurred_at=base + timedelta(hours=1),
                correlation_id=import_id,
            )
        )
    return found


async def _import(app: FastAPI, import_id: str, *, finish: bool = True) -> None:
    await v0.post(
        app,
        v0.event(
            "import.started",
            payload={"import_id": import_id, "source": "notes history"},
            correlation_id=import_id,
        ),
    )
    await v0.post(app, *_history(import_id))
    if finish:
        await v0.post(
            app,
            v0.event("import.finished", payload={"import_id": import_id}, correlation_id=import_id),
        )


async def _session(app: FastAPI, import_id: str) -> dict[str, Any]:
    return (await v0.records(app, "imports/"))[f"imports/{import_id}"]


def _plugins(tmp_path: Path) -> Path:
    directory = tmp_path / "plugins"
    directory.mkdir()
    (directory / "guide.md").write_text("Be brief.\n", encoding="utf-8")
    return directory


# ---------------------------------------------------------------- nothing owed: no model call


@pytest.mark.anyio
async def test_a_restart_loads_everything_without_a_model_call(tmp_path: Path) -> None:
    data, plugins = tmp_path / "data", _plugins(tmp_path)
    agent = FakeAgent(
        {
            "ingest.batch_extract": _batch_extract_one,
            "command.decide": v0.decide([v0.notify("Your notes are in.")]),
        },
        clock=v0.utcnow,
    )
    async with serving(data, agent, plugins) as app:
        await v0.register(app, v0.manifest())
        await _import(app, "done-1")
        await v0.wait_for(lambda: bool(v0.requests_for(agent, "command.decide")))
        await _settled(app)
        await _import(app, "open-1", finish=False)  # stays open across the restart
        await _settled(app)
        before = await v0.state_of(app).version(SPACE)
        commands = await v0.records(app, "commands/")
        assert commands, "the Commander issued a command: its expiry timer is pending"

    quiet = NoModel()
    async with serving(data, quiet, plugins) as app:
        await _settled(app)
        await asyncio.sleep(0.2)
        await _settled(app)
        assert quiet.requests == []
        assert await v0.state_of(app).version(SPACE) == before, "a restart commits nothing"
        assert (await _session(app, "done-1"))["status"] == "closed"
        assert (await _session(app, "open-1"))["status"] == "open"
        assert app.state.core.import_open(SPACE)
        finished = await v0.ledger_of_type(app, PPMA_IMPORT_FINISHED)
        assert [m.payload["import_id"] for m in finished] == ["done-1"], "never runs again"
        timers = await v0.records(app, "scheduler/timers/")
        assert any(
            t["status"] == "pending" and t["payload"]["kind"] == COMMAND_EXPIRY
            for t in timers.values()
        ), "the pending expiry is re-armed, not fired"


# ---------------------------------------------------------------- timers due while down


def _provenance(at: datetime) -> CommitProvenance:
    return CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=at)


async def _seed_overdue(data: Path, now: datetime) -> None:
    """Write overdue timers straight into the store, as if they fell due while PPMA was down."""
    state = SqliteStateStore(data / "ppma.sqlite")
    past = now - timedelta(hours=5)
    changes = []
    for index in range(3):
        delta = timer_record(
            f"plan_step:p{index}:s:{index}",
            past + timedelta(minutes=index),
            "pending",
            {"kind": PLAN_STEP, "plan_id": f"p{index}", "step_id": "s", "at": past.isoformat()},
        )
        changes.append(StateChange(key=delta.key, value=delta.value))
    for index in range(2):
        delta = timer_record(
            f"until:e{index}", past, "pending", {"kind": "until", "entry_id": f"e{index}"}
        )
        changes.append(StateChange(key=delta.key, value=delta.value))
    expiry = timer_record(
        "expiry:c1", past, "pending", {"kind": COMMAND_EXPIRY, "command_id": "c1"}
    )
    changes.append(StateChange(key=expiry.key, value=expiry.value))
    future = timer_record(
        "plan_step:later:s:0",
        now + timedelta(days=1),
        "pending",
        {"kind": PLAN_STEP, "plan_id": "later", "step_id": "s", "at": now.isoformat()},
    )
    changes.append(StateChange(key=future.key, value=future.value))
    await state.commit(SPACE, changes, _provenance(now))
    await state.commit(
        records.SYSTEM_SPACE,
        [StateChange(key=records.space_key(SPACE), value={"space": SPACE})],
        _provenance(now),
    )
    await state.close()


@pytest.mark.anyio
async def test_timers_due_while_down_are_missed_and_wake_the_commander_once(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    async with serving(data, FakeAgent(clock=v0.utcnow)) as app:
        await v0.register(app, v0.manifest())
    await _seed_overdue(data, datetime.now(UTC))

    agent = FakeAgent({"command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow)
    async with serving(data, agent) as app:
        await v0.wait_for(lambda: bool(v0.requests_for(agent, "command.decide")))
        await _settled(app)
        await asyncio.sleep(0.2)
        await _settled(app)
        decides = v0.requests_for(agent, "command.decide")
        assert len(decides) == 1, "one batched wake for the space, not one per timer"
        woke = v0.block(decides[0], "WOKE_BY")
        assert "missed" in woke["kinds"]
        assert {t.task for t in agent.requests} == {"command.decide"}, "no exit check, no step"

        timers = await v0.records(app, "scheduler/timers/")
        status = {key.removeprefix("scheduler/timers/"): t["status"] for key, t in timers.items()}
        for index in range(3):
            assert status[f"plan_step:p{index}:s:{index}"] == "missed"
        for entry in ("e0", "e1"):
            until = timers[f"scheduler/timers/until:{entry}"]
            assert until["missed_at"], "an until check records the deadline it missed"
            assert until["status"] == "pending", "and is re-armed so the entry is re-examined"
            assert datetime.fromisoformat(until["due_at"]) > datetime.now(UTC) + timedelta(hours=23)
        assert set(woke["refs"]) >= {"p0", "p1", "p2", "e0", "e1", "c1"}
        assert status["expiry:c1"] == "completed", "an expiry still records the app's silence"
        assert status["plan_step:later:s:0"] == "pending", "a timer due later is untouched"
        labels = await v0.records(app, "calibration/labels/")
        assert labels["calibration/labels/c1"]["status"] == "no_outcome"


# ---------------------------------------------------------------- an interrupted import


@pytest.mark.anyio
async def test_an_import_interrupted_by_a_restart_resumes_without_redoing_chunks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from ppma.core.facade.imports import Imports

    scan = AsyncMock(side_effect=AssertionError("new imports must not scan historical evidence"))
    monkeypatch.setattr(Imports, "_touched", scan)
    data = tmp_path / "data"
    first = StuckOnChunkTwo({"ingest.batch_extract": _batch_extract_one}, clock=v0.utcnow)
    stuck = first.stuck
    async with serving(data, first) as app:
        await v0.register(app, v0.manifest())
        await _import(app, "imp-r")
        await asyncio.wait_for(stuck.wait(), 10.0)
        session = await _session(app, "imp-r")
        assert session["status"] == "open"
        assert session["chunks_done"] == 1
        assert session["touched_entries"]
        assert len(session["chunks"]) == 2

    second = FakeAgent(
        {"ingest.batch_extract": _batch_extract_one, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with serving(data, second) as app:

        async def closed() -> bool:
            return bool((await _session(app, "imp-r"))["status"] == "closed")

        await v0.wait_for(closed, timeout=10.0)
        await _settled(app)
        assert len(v0.requests_for(second, "ingest.batch_extract")) == 1, "chunk 2 only"
        assert len(v0.requests_for(second, "ingest.batch_jurisdiction")) == 1
        progress = await v0.ledger_of_type(app, PPMA_IMPORT_PROGRESS)
        assert [m.payload["chunks_done"] for m in progress] == [1, 2]
        finished = await v0.ledger_of_type(app, PPMA_IMPORT_FINISHED)
        assert len(finished) == 1
        entries = await v0.records(app, "surface/entries/")
        assert len(entries) == len(_history("imp-r")), "no event ingested twice"
        closed_session = await _session(app, "imp-r")
        assert closed_session["entries_created"] == len(entries)
        assert len(closed_session["touched_entries"]) == len(entries)
        scan.assert_not_awaited()


# ---------------------------------------------------------------- a cut-off dispatch


class MissionHangs(FakeAgent):
    """Answers everything but hangs in ``mission.run`` until the server stops."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.running = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        if request.task == "mission.run":
            self.requests.append(request)
            self.running.set()
            await asyncio.Event().wait()
        return await super().ask(request)


def _dispatch_once(request: AskRequest) -> dict[str, Any]:
    return v0.decide(
        dispatch={
            "goal": "Check the plan for gaps",
            "context": "The user keeps a plan page.",
            "tools": ["notes.add_block"],
            "about": v0.external_ids(request)[:1],
            "deadline": None,
        },
        review="A mission can review the plan.",
    )


MISSION = {
    "outcome": "completed",
    "report": "The plan has no deadline.",
    "evidence": ["the page has no date"],
    "proposed": {"commands": [], "plan": None},
}


async def _cut_off_dispatch(data: Path) -> str:
    """Start a dispatch and stop PPMA while its mission runs; return the dispatch id."""
    first = MissionHangs(
        {"ingest.extract": v0.extract_title, "command.decide": [_dispatch_once]},
        clock=v0.utcnow,
    )
    async with serving(data, first, legacy_missions=True) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await asyncio.wait_for(first.running.wait(), 10.0)
        dispatches = await v0.records(app, "dispatches/")
        assert len(dispatches) == 1
        key, record = next(iter(dispatches.items()))
        assert record["status"] == "running"
        assert record["attempt"] == 1
        assert record["goal"] == "Check the plan for gaps", "the record keeps the envelope"
    return key.removeprefix("dispatches/")


@pytest.mark.anyio
async def test_a_dispatch_cut_off_by_a_restart_runs_again_and_reports_once(
    tmp_path: Path,
) -> None:
    """#171: the record keeps the envelope; a restart reruns it in the same sandbox."""
    data = tmp_path / "data"
    dispatch_id = await _cut_off_dispatch(data)
    workspace = data / "sandbox" / dispatch_id
    assert workspace.is_dir()
    (workspace / "notes.txt").write_text("half done", encoding="utf-8")

    second = FakeAgent(
        {"mission.run": MISSION, "command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow
    )
    async with serving(data, second, legacy_missions=True) as app:

        async def reported() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))

        await v0.wait_for(reported, timeout=10.0)
        await _settled(app)
        runs = v0.requests_for(second, "mission.run")
        assert len(runs) == 1
        assert v0.block(runs[0], "GOAL") == "Check the plan for gaps"
        assert runs[0].tools == ()  # app commands are effects to propose (#693)
        assert v0.block(runs[0], "EFFECTS") == ["notes.add_block"]
        record = (await v0.records(app, "dispatches/"))[f"dispatches/{dispatch_id}"]
        assert record["status"] == "completed"
        assert record["attempt"] == 2
        assert not workspace.exists(), "the finished dispatch's workspace is removed (#455)"
        updates = await v0.ledger_of_type(app, "ppma.dispatch_updated")
        statuses = [u.payload["status"] for u in updates]
        assert statuses[-4:] == ["queued", "running", "reviewing", "completed"]
        assert len(await v0.ledger_of_type(app, "ppma.mission_reported")) == 1

    quiet = NoModel()
    async with serving(data, quiet, legacy_missions=True) as app:
        await _settled(app)
        assert quiet.requests == [], "a finished dispatch never runs again"


@pytest.mark.anyio
async def test_a_dispatch_cut_off_on_every_attempt_fails(tmp_path: Path) -> None:
    data = tmp_path / "data"
    dispatch_id = await _cut_off_dispatch(data)
    for attempt in (2, 3):
        hangs = MissionHangs(clock=v0.utcnow)
        async with serving(data, hangs, legacy_missions=True) as app:
            await asyncio.wait_for(hangs.running.wait(), 10.0)
            record = (await v0.records(app, "dispatches/"))[f"dispatches/{dispatch_id}"]
            assert record["attempt"] == attempt
    quiet = NoModel()
    async with serving(data, quiet, legacy_missions=True) as app:
        await _settled(app)
        record = (await v0.records(app, "dispatches/"))[f"dispatches/{dispatch_id}"]
        assert record["status"] == "failed"
        assert "not resumed" in record["summary"]
        assert quiet.requests == []


@pytest.mark.anyio
async def test_a_start_that_never_runs_the_dispatch_uses_no_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex on #375: an attempt counts only when its run starts."""
    from ppma.runtime.dispatches import DispatchRunner

    data = tmp_path / "data"
    dispatch_id = await _cut_off_dispatch(data)

    async def never(self: DispatchRunner, resumed: Any) -> None:
        return None

    with monkeypatch.context() as patch:
        patch.setattr(DispatchRunner, "resume_dispatch", never)
        for _ in range(3):
            async with serving(data, NoModel()) as app:
                record = (await v0.records(app, "dispatches/"))[f"dispatches/{dispatch_id}"]
                assert record["status"] == "queued"
                assert record["attempt"] == 1
    hangs = MissionHangs(clock=v0.utcnow)
    async with serving(data, hangs, legacy_missions=True) as app:
        await asyncio.wait_for(hangs.running.wait(), 10.0)
        record = (await v0.records(app, "dispatches/"))[f"dispatches/{dispatch_id}"]
        assert record["attempt"] == 2


@pytest.mark.anyio
async def test_a_restart_between_a_chunk_and_its_hooks_runs_the_hooks_on_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#373: the chunk's commit owes its notice and size check; the resumed close pays them."""
    data = tmp_path / "data"
    original_announce = Commit.announce
    original_size = Commit.size
    cut = asyncio.Event()

    async def stop_here(self: Commit, space: str, version: int, *, trigger: str) -> None:
        cut.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(Commit, "announce", stop_here)
    first = FakeAgent({"ingest.batch_extract": _batch_extract_one}, clock=v0.utcnow)
    async with serving(data, first) as app:
        await v0.register(app, v0.manifest())
        await _import(app, "imp-h")
        await asyncio.wait_for(cut.wait(), 10.0)
        session = await _session(app, "imp-h")
        assert session["chunks_done"] == 1
        owed = session["hooks_owed"]
        assert owed is not None, "the chunk's commit records the hooks it owes"

    monkeypatch.setattr(Commit, "announce", original_announce)
    sized: list[str] = []

    async def size(self: Commit, space: str) -> int:
        sized.append(space)
        return await original_size(self, space)

    monkeypatch.setattr(Commit, "size", size)
    second = FakeAgent(
        {"ingest.batch_extract": _batch_extract_one, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with serving(data, second) as app:

        async def closed() -> bool:
            return bool((await _session(app, "imp-h"))["status"] == "closed")

        await v0.wait_for(closed, timeout=10.0)
        await _settled(app)
        notices = [
            m
            for m in await v0.ledger_of_type(app, PPMA_MEMORY_UPDATED)
            if m.payload["version"] == owed["version"]
        ]
        assert len(notices) == 1, "the interrupted chunk's notice is sent once on resume"
        assert len(sized) >= 2, "the owed size check and chunk 2's both ran"
        assert (await _session(app, "imp-h"))["hooks_owed"] is None

    # A second restart owes nothing and sends no notice again.
    async with serving(data, NoModel()) as app:
        await _settled(app)
        again = [
            m
            for m in await v0.ledger_of_type(app, PPMA_MEMORY_UPDATED)
            if m.payload["version"] == owed["version"]
        ]
        assert len(again) == 1


def test_a_missed_recurring_step_keeps_its_phase_after_now() -> None:
    from ppma.core.commander.plans import Step
    from ppma.core.facade.catch_up import _after

    start = datetime(2026, 10, 1, 9, tzinfo=UTC)
    step = Step.model_validate({"step_id": "s", "kind": "review", "every": "PT1H", "question": "?"})
    assert _after(step, start, start + timedelta(hours=5, minutes=30)) == start + timedelta(hours=6)
    one_shot = Step.model_validate({"step_id": "o", "kind": "review", "at": start.isoformat()})
    assert _after(one_shot, start, start + timedelta(hours=1)) is None
    fine = Step.model_validate({"step_id": "f", "kind": "review", "every": "PT1S", "question": "?"})
    two_days = start + timedelta(days=2, milliseconds=500)
    assert _after(fine, start, two_days) == start + timedelta(days=2, seconds=1), "no skip cap"


@pytest.mark.anyio
async def test_only_answered_expiries_overdue_leave_no_wake(tmp_path: Path) -> None:
    """An overdue expiry whose outcome is already recorded is just discarded: no wake record."""
    data = tmp_path / "data"
    async with serving(data, FakeAgent(clock=v0.utcnow)) as app:
        await v0.register(app, v0.manifest())
    now = datetime.now(UTC)
    state = SqliteStateStore(data / "ppma.sqlite")
    expiry = timer_record(
        "expiry:c9",
        now - timedelta(hours=1),
        "pending",
        {"kind": COMMAND_EXPIRY, "command_id": "c9"},
    )
    label = StateChange(key="calibration/labels/c9", value={"status": "executed"})
    await state.commit(
        SPACE, [StateChange(key=expiry.key, value=expiry.value), label], _provenance(now)
    )
    await state.commit(
        records.SYSTEM_SPACE,
        [StateChange(key=records.space_key(SPACE), value={"space": SPACE})],
        _provenance(now),
    )
    await state.close()
    quiet = NoModel()
    async with serving(data, quiet) as app:
        assert await app.state.runtime.settle(5.0)
        await asyncio.sleep(0.1)
        assert quiet.requests == []
        assert await v0.records(app, "surface/wake/") == {}
        timer = (await v0.records(app, "scheduler/timers/"))["scheduler/timers/expiry:c9"]
        assert timer["status"] == "discarded"
