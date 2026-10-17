"""An event accepted before a restart is still handled after it, once (ADR-0031, review of #355).

``202 accepted`` means the event is in the ledger; a resend is a duplicate. So an event whose lane
had not committed when the server stopped must be routed again on start, and an event already
decided must not be.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.bootstrap import build
from ppma.core import records
from ppma.core.commit import Committer
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore
from ppma_contracts.dispatches import DispatchStatus
from tests.api import system_helpers as v0

SPACE = v0.SPACE


class NoModel:
    """Fails any ask: nothing is owed after a clean run."""

    def __init__(self) -> None:
        self.requests: list[AskRequest] = []

    @property
    def name(self) -> str:
        return "no-model"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.requests.append(request)
        raise AssertionError(f"a restart asked a model: {request.task}")


class Hangs(FakeAgent):
    """Hangs on the first gate question until the server stops."""

    def __init__(self) -> None:
        super().__init__(clock=v0.utcnow)
        self.asked = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.asked.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


@asynccontextmanager
async def serving(data: Path, agent: Any) -> AsyncIterator[FastAPI]:
    app = build("default", data_dir=data, agent_instance=agent)
    async with app.router.lifespan_context(app):
        yield app


async def _decided(app: FastAPI, message_id: str) -> bool:
    decisions = await v0.records(app, "decisions/")
    return any(d.get("trigger") == message_id for d in decisions.values())


@pytest.mark.anyio
async def test_an_event_accepted_but_not_handled_is_handled_after_a_restart(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    hangs = Hangs()
    event = v0.event("notes.page_saved", payload={"title": "accepted, then the power went"})
    async with serving(data, hangs) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, event)
        await asyncio.wait_for(hangs.asked.wait(), 5.0)
        assert not await _decided(app, event.id)

    agent = FakeAgent({"command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow)
    async with serving(data, agent) as app:

        async def decided() -> bool:
            return await _decided(app, event.id)

        await v0.wait_for(decided, timeout=5.0)
        assert v0.requests_for(agent, "ingest.gate"), "the event went through intake"
        assert await app.state.runtime.settle(5.0)

    quiet = NoModel()
    async with serving(data, quiet) as app:
        assert await app.state.runtime.settle(5.0)
        await asyncio.sleep(0.1)
        assert quiet.requests == [], "a handled event is never handled again"
        marker = await v0.state_of(app).get(records.SYSTEM_SPACE, records.space_key(SPACE))
        assert marker is not None
        assert marker.value["handled_through"] == await v0.ledger_of(app).head(SPACE)


@pytest.mark.anyio
async def test_a_dispatch_in_flight_with_no_kept_envelope_is_marked_failed(tmp_path: Path) -> None:
    data = tmp_path / "data"
    async with serving(data, FakeAgent(clock=v0.utcnow)) as app:
        await v0.register(app, v0.manifest())
    ledger = SqliteEventLedger(data / "ppma.sqlite")
    state = SqliteStateStore(data / "ppma.sqlite")
    committer = Committer(ledger, state)
    await committer.mark_space(SPACE)
    from ppma.storage.ports.read import CommitProvenance
    from ppma.storage.ports.write import StateChange

    await state.commit(
        SPACE,
        [
            StateChange(
                key="dispatches/d1",
                value={
                    "dispatch_id": "d1",
                    "decision_id": "01K7Q0GRYV4F8E6PXZB6H0X9M0",
                    "status": "running",
                    "title": "look something up",
                    "requested_by": "notes",
                    "created_at": v0.utcnow().isoformat(),
                },
            )
        ],
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=v0.utcnow()),
    )
    await ledger.close()
    await state.close()

    async with serving(data, NoModel()) as app:
        record = await v0.state_of(app).get(SPACE, "dispatches/d1")
        assert record is not None
        assert record.value["status"] == DispatchStatus.FAILED.value
        assert "not resumed" in record.value["summary"]
