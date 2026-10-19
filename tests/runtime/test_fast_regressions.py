"""Early-response regression cases over the actual workers and durable Core state."""

import asyncio
from pathlib import Path

import pytest

from ppma.core.calibration import FAST, FixedCalibrator
from ppma.core.triggers import BACKGROUND, EventTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma_contracts.envelope import Kind
from ppma_contracts.ingest import MessageBatch
from tests.api import system_helpers as v0
from tests.core.facade import test_fast_wake as f
from tests.runtime import helpers

pytestmark = pytest.mark.anyio


class SlowExtract(FakeAgent):
    def __init__(self) -> None:
        super().__init__(
            {
                "ingest.gate": f.GATE,
                "command.decide": v0.decide([v0.notify([], target="notes")]),
            }
        )
        self.extract_started = asyncio.Event()
        self.release = asyncio.Event()
        self.decided = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        if request.task == "ingest.extract":
            self.extract_started.set()
            await self.release.wait()
        result = await super().ask(request)
        if request.task == "command.decide":
            self.decided.set()
        return result


async def test_real_workers_respond_while_extraction_is_blocked(tmp_path: Path) -> None:
    agent = SlowExtract()
    built = helpers.build_runtime(tmp_path, agent=agent, fast_events=True)
    await built.core.register_manifest(v0.manifest())
    await built.runtime.start()
    try:
        message = helpers.event("space1", "notes.logged", payload={"text": "Lunch"})
        await built.runtime.doorbell.ingest("space1", MessageBatch(messages=[message]))
        await asyncio.wait_for(agent.extract_started.wait(), 3)
        await asyncio.wait_for(agent.decided.wait(), 3)
        for _ in range(100):
            commands = [
                e for e in await built.ledger.read("space1") if e.message.kind == Kind.COMMAND
            ]
            if commands:
                break
            await asyncio.sleep(0.01)
        assert len(commands) == 1
        assert not agent.release.is_set()
        assert commands[0].message.confidence == 0.25
        request = next(r for r in agent.requests if r.task == "command.decide")
        assert v0.block(request, "EVENT")["id"] == message.id
        assert set(request.sensitivity or ()) == {"health", "financial", "personal"}
    finally:
        agent.release.set()
        await built.runtime.stop()


async def test_duplicate_event_trigger_reuses_checkpoint() -> None:
    built = await f._build(f.FAST_SCRIPT)
    message = f._meal()
    first = await f._handle(built, message)
    entry = await built.ledger.get(f.SPACE, message.id)
    assert entry is not None
    again = await built.core.handle(EventTrigger(f.SPACE, entry.seq, message), BACKGROUND)
    assert [r.task for r in built.agent.requests] == ["ingest.gate"]
    assert again.owed == first.owed
    assert len(await built.state.list(f.SPACE, prefix="surface/wake/")) == 1


async def test_restart_pays_hooks_without_repeating_ingestion() -> None:
    built = await f._build(f.FAST_SCRIPT)
    message = f._meal()
    first = await f._handle(built, message)
    await f._wake(built, first, message)
    complete = await f._continue(built, first)
    progress = await f._progress(built, message.id)
    assert progress.hooks_version == complete.applied.version
    restarted = f._restart(built)
    owed = await restarted.owed_continuations(f.SPACE)
    assert len(owed) == 1
    tasks = len(built.agent.requests)
    await restarted.handle(owed[0], BACKGROUND)
    assert len(built.agent.requests) == tasks
    assert await restarted.owed_continuations(f.SPACE) == []
    progress = await f._progress(built, message.id)
    assert progress.hooks_version is None


def test_fast_prior_never_passes_through_a_claimed_calibrated_score() -> None:
    from dataclasses import replace

    from ppma.core.decisions import CommandDraft

    draft = CommandDraft("notes", "ui.notify", {}, 0.99, True, "test")
    calibrator = FixedCalibrator(fast=0.1)
    assert calibrator.calibrate(draft, phase=FAST) == 0.1
    assert calibrator.calibrate(replace(draft, calibrated=False)) == 0.5


async def test_sqlite_restart_finishes_checkpoint_with_feature_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ppma.bootstrap import build
    from ppma.core.ingestor.progress import parse, progress_key

    data = tmp_path / "data"
    monkeypatch.setenv("PPMA_FAST_EVENTS", "on")
    agent = SlowExtract()
    app = build("default", data_dir=data, agent_instance=agent)
    message = v0.event("notes.logged", payload={"text": "Lunch"})
    async with app.router.lifespan_context(app):
        await v0.register(app, v0.manifest())
        await v0.post(app, message)
        await asyncio.wait_for(agent.extract_started.wait(), 3)
        await asyncio.wait_for(agent.decided.wait(), 3)
        record = await v0.state_of(app).get(v0.SPACE, progress_key(message.id))
        assert record is not None
        progress = parse(record.value)
        assert progress is not None
        assert progress.owed()

    monkeypatch.delenv("PPMA_FAST_EVENTS")
    resumed_agent = FakeAgent({"command.decide": v0.SILENT_DECIDE})
    restarted = build("default", data_dir=data, agent_instance=resumed_agent)
    async with restarted.router.lifespan_context(restarted):
        assert await restarted.state.runtime.settle(5)
        record = await v0.state_of(restarted).get(v0.SPACE, progress_key(message.id))
        assert record is not None
        progress = parse(record.value)
        assert progress is not None
        assert not progress.owed()
        assert progress.hooks_version is None
        assert "ingest.gate" not in [request.task for request in resumed_agent.requests]
        assert "ingest.extract" in [request.task for request in resumed_agent.requests]


async def test_fast_query_followup_cannot_unlock_mutations_before_jurisdiction() -> None:
    from ppma_contracts.standard import RESOURCES_READ

    query = f._command(RESOURCES_READ, {"uri": "diet://item/1"})
    mutation = f._command("diet.log_meal", {"kcal": 1200})
    built = await f._build(
        {**f.FAST_SCRIPT, "command.decide": [f._decide(query), f._decide(mutation)]}
    )
    message = f._meal()
    first = await f._handle(built, message)
    await f._wake(built, first, message)
    command = next(
        e.message for e in await built.ledger.read(f.SPACE) if e.message.kind == Kind.COMMAND
    )
    outcome = v0.outcome(command, result={"text": "details"})
    ingested = await built.core.ingest(outcome)
    answered = await built.core.handle(
        EventTrigger(f.SPACE, ingested.entry.seq, outcome), BACKGROUND
    )
    await f._wake(built, answered, outcome)
    commands = await built.state.list(f.SPACE, prefix="commands/")
    assert len(commands) == 1
    assert commands[0].value["type"] == RESOURCES_READ


async def test_settled_fast_work_does_not_remove_duplicate_protection() -> None:
    built = await f._build(f.FAST_SCRIPT)
    message = f._meal()
    first = await f._handle(built, message)
    await f._wake(built, first, message)
    work = (await built.state.list(f.SPACE, prefix="surface/work/"))[0]
    await f._seed(built, work.key, {**work.value, "status": "settled"})
    after = await f._continue(built, first)
    await f._wake(built, after, message)
    assert len(await built.state.list(f.SPACE, prefix="commands/")) == 1
