"""Mission Workers end to end: a dispatch on a goal runs on its Worker's transcript (#915)."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

from ppma.core.history import ENTRIES
from ppma.core.surface.entry import Entries, EventSource
from ppma.core.workers import (
    MessageKind,
    WorkerStatus,
    entry_key,
    parse_worker,
    worker_record_key,
)
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.harness import DispatchEnvelope, DispatchOutcome, DispatchResult
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.ingest import MessageBatch
from tests.api import system_helpers as v0
from tests.core.surface.helpers import add, core_actor
from tests.runtime import helpers

SPACE = "space1"


class _Capturing:
    """Records each envelope and completes the mission."""

    def __init__(self) -> None:
        self.envelopes: list[DispatchEnvelope] = []

    @property
    def name(self) -> str:
        return "capture"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.envelopes.append(envelope)
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="done",
            evidence=(),
            artifacts=(),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter="capture", model=None, at=helpers.utcnow()),
        )


def _dispatch_on_goal(request: AskRequest) -> dict[str, Any]:
    return v0.decide(
        dispatch={
            "goal": "Plan the next step of the thesis",
            "context": "",
            "tools": [],
            "about": ["g1"],
            "deadline": None,
        },
        review="A mission plans it.",
    )


async def _seed_goal(built: helpers.Built) -> None:
    entries: Entries = {}
    add(
        entries,
        core_actor(when=helpers.utcnow() - timedelta(days=1)),
        entry_id="g1",
        category="goal",
        text="Submit the thesis by 1 December",
        confidence=0.95,
    )
    goal = entries["g1"].model_copy(
        update={"shaped_by": (EventSource(app="notes", type="notes.page_saved"),)}
    )
    await built.state.commit(
        SPACE,
        (StateChange(f"{ENTRIES}g1", goal.model_dump(mode="json")),),
        CommitProvenance(
            actor="test", trigger="seed", decision_id=None, basis=(), at=helpers.utcnow()
        ),
    )


@pytest.mark.anyio
async def test_a_dispatch_on_a_goal_runs_on_its_workers_transcript(tmp_path: Path) -> None:
    harness = _Capturing()
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent({"command.decide": [_dispatch_on_goal, v0.SILENT_DECIDE]}),
        harness=harness,
        workers=True,
    )
    await _seed_goal(built)
    await built.runtime.start()
    try:
        await built.runtime.doorbell.ingest(
            SPACE,
            MessageBatch(
                messages=[helpers.event(SPACE, "user.request", payload={"text": "thesis next?"})]
            ),
        )
        with anyio.fail_after(10.0):
            while not harness.envelopes:
                await anyio.sleep(0.01)
        (envelope,) = harness.envelopes
        assert envelope.transcript, "the mission replays its Worker's checkpoint"
        assert "Submit the thesis by 1 December" in envelope.transcript[0].text
        # The Core's review (#916) appends the input, the report and the verdict, and frees it.
        with anyio.fail_after(10.0):
            while True:
                record = await built.state.get(SPACE, worker_record_key(entry_key("g1")))
                assert record is not None
                worker = parse_worker(record.value)
                if worker.status is WorkerStatus.IDLE:
                    break
                assert worker.running == envelope.dispatch_id
                await anyio.sleep(0.01)
        kinds = [message.kind for message in worker.transcript]
        assert kinds == [
            MessageKind.BASE,
            MessageKind.INPUT,
            MessageKind.REPORT,
            MessageKind.VERDICT,
        ]
        assert worker.transcript[2].text == "done"
        assert worker.running is None
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_with_workers_off_the_same_dispatch_runs_fresh(tmp_path: Path) -> None:
    harness = _Capturing()
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent({"command.decide": [_dispatch_on_goal, v0.SILENT_DECIDE]}),
        harness=harness,
    )
    await _seed_goal(built)
    await built.runtime.start()
    try:
        await built.runtime.doorbell.ingest(
            SPACE,
            MessageBatch(
                messages=[helpers.event(SPACE, "user.request", payload={"text": "thesis next?"})]
            ),
        )
        with anyio.fail_after(10.0):
            while not harness.envelopes:
                await anyio.sleep(0.01)
        assert harness.envelopes[0].transcript == ()
        assert await built.state.list(SPACE, prefix="workers/") == []
    finally:
        await built.runtime.stop()


class _Held(_Capturing):
    """Holds the first mission until the test lets it go."""

    def __init__(self) -> None:
        super().__init__()
        self.release = anyio.Event()

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        done = await super().run(envelope)
        if len(self.envelopes) == 1:
            await self.release.wait()
        return done


@pytest.mark.anyio
async def test_a_dispatch_that_waited_runs_after_the_review_on_the_reviewed_transcript(
    tmp_path: Path,
) -> None:
    harness = _Held()
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent(
            {"command.decide": [_dispatch_on_goal, _dispatch_on_goal, v0.SILENT_DECIDE]}
        ),
        harness=harness,
        workers=True,
    )
    await _seed_goal(built)
    await built.runtime.start()
    key = worker_record_key(entry_key("g1"))
    try:
        for text in ("thesis next?", "and after that?"):
            await built.runtime.doorbell.ingest(
                SPACE,
                MessageBatch(
                    messages=[helpers.event(SPACE, "user.request", payload={"text": text})]
                ),
            )
            with anyio.fail_after(10.0):
                while (record := await built.state.get(SPACE, key)) is None or (
                    text != "thesis next?" and not parse_worker(record.value).pending
                ):
                    await anyio.sleep(0.01)
        (first,) = harness.envelopes
        harness.release.set()
        with anyio.fail_after(10.0):
            while len(harness.envelopes) < 2:
                await anyio.sleep(0.01)
        second = harness.envelopes[-1]
        assert second.dispatch_id != first.dispatch_id
        texts = [message.text for message in second.transcript]
        assert texts[1].startswith("Mission: Plan the next step"), "the first mission's input"
        assert texts[2] == "done", "then its report"
        assert texts[3].startswith("Review of that mission: accepted"), "then the verdict"
    finally:
        await built.runtime.stop()
