"""Offline ingress and restart recovery while a configured model is unavailable (#679)."""

import asyncio
from pathlib import Path

import pytest

from ppma.hyper_agent.ports.errors import EngineUnavailableError
from ppma_contracts.ingest import MessageBatch
from tests.runtime import helpers


@pytest.mark.anyio
async def test_outage_records_events_and_resumes_without_terminal_failure(tmp_path: Path) -> None:
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent(
            {"ingest.extract": [EngineUnavailableError("offline"), helpers.extract_text]}
        ),
    )
    waiting = asyncio.Event()
    recover = asyncio.Event()

    async def wait(delay: float) -> None:
        assert delay == 30.0
        waiting.set()
        await recover.wait()

    built.runtime._engine_sleep = wait
    await built.runtime.start()
    try:
        first = helpers.event("me", "notes.created", payload={"text": "first observation"})
        result = await built.runtime.doorbell.ingest("me", MessageBatch(messages=[first]))
        assert result.accepted == [first.id]
        await asyncio.wait_for(waiting.wait(), 2)
        # Another event is durably accepted while a worker is parked.
        second = helpers.event("me", "notes.created", payload={"text": "second observation"})
        result = await built.runtime.doorbell.ingest("me", MessageBatch(messages=[second]))
        assert result.accepted == [second.id]
        assert first.id in {entry.message.id for entry in await built.core.unhandled("me")}
        assert not any(
            entry.message.type == "ppma.trigger_failed" for entry in await built.ledger.read("me")
        )
        recover.set()
        assert await built.runtime.settle(3)
        view = await built.views.memory_view("me", "about_me")
        assert view is not None
        assert {statement.text for statement in view.statements} >= {
            "first observation",
            "second observation",
        }
        assert not await built.core.unhandled("me")
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_manual_disconnect_keeps_ledger_work_recoverable_on_restart(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    ready = False
    waiting = asyncio.Event()
    reconnect = asyncio.Event()

    async def wait(delay: float) -> None:
        waiting.set()
        await reconnect.wait()

    built.runtime._engine_ready = lambda: ready
    built.runtime._engine_sleep = wait
    await built.runtime.start()
    message = helpers.event("me", "notes.created", payload={"text": "saved while disconnected"})
    await built.runtime.doorbell.ingest("me", MessageBatch(messages=[message]))
    await asyncio.wait_for(waiting.wait(), 2)
    assert not built.agent.requests
    assert [entry.message.id for entry in await built.core.unhandled("me")] == [message.id]
    await asyncio.wait_for(built.runtime.stop(), 2)
    ready = True
    reconnect.set()
    await built.runtime.start()
    try:
        assert await built.runtime.settle(3)
        view = await built.views.memory_view("me", "about_me")
        assert view is not None
        assert [statement.text for statement in view.statements] == ["saved while disconnected"]
        assert not await built.core.unhandled("me")
    finally:
        await built.runtime.stop()
