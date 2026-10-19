"""A clearance-refused app event can be read again without doorbell redelivery (#560)."""

import asyncio
from pathlib import Path
from typing import Any

import anyio
import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent, default_answer
from ppma.hyper_agent.ports.errors import NotClearedError, PermanentInferenceError
from ppma.missions.sandbox import Sandbox
from ppma.runtime.service import Runtime
from ppma_contracts.ingest import MessageBatch
from tests.runtime import helpers


async def _refused(built: helpers.Built, event_id: str) -> dict[str, Any]:
    with anyio.fail_after(5):
        while True:
            marker = await built.state.get("s1", f"refusals/{event_id}")
            if marker is not None:
                return dict(marker.value)
            await anyio.sleep(0.01)


async def _done(built: helpers.Built, event_id: str) -> dict[str, Any]:
    with anyio.fail_after(5):
        while True:
            marker = await built.state.get("s1", f"refusals/{event_id}")
            if marker is not None and marker.value.get("status") == "done":
                return dict(marker.value)
            await anyio.sleep(0.01)


def _agent() -> FakeAgent:
    return helpers.fake_agent(
        {
            "ingest.gate": [
                NotClearedError(
                    "not cleared for health",
                    engine="fake",
                    level="cloud",
                    missing=frozenset({"health"}),
                ),
                default_answer,
            ]
        }
    )


@pytest.mark.anyio
async def test_reread_kept_event_once_with_provenance(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path, agent=_agent())
    await built.runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        refused = await _refused(built, message.id)
        assert refused["status"] == "refused"
        assert refused["engine"] == "fake"
        assert refused["missing"] == ["health"]
        assert await built.runtime.reread_available("s1") == 1

        assert await built.runtime.reread_refused("s1") == 1
        assert await built.runtime.reread_refused("s1") == 0
        done = await _done(built, message.id)
        assert await built.runtime.reread_available("s1") == 0
        assert done["original_failure_id"] == refused["original_failure_id"]

        decisions = await built.state.list("s1", prefix="decisions/")
        reread = [r for r in decisions if r.value.get("trigger") == f"reread:{message.id}"]
        assert len(reread) == 1
        assert {"kind": "reread", "ref": refused["original_failure_id"], "note": None} in (
            reread[0].value["basis"]
        )
        assert (
            sum(
                1
                for entry in await built.ledger.read("s1", limit=100)
                if entry.message.id == message.id
            )
            == 1
        )
        progress = await built.state.get("s1", f"ingest/{message.id}")
        assert progress is not None
        assert progress.value["ingestion"]["status"] == "committed"
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_queued_reread_survives_restart_before_handoff(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path, agent=_agent())
    await built.runtime.start()
    message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
    try:
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        await _refused(built, message.id)
        assert await built.core.claim_refusals("s1") == [message.id]
        assert await built.core.claim_refusals("s1") == []
        assert await built.core.queued_refusals("s1") == [message.id]
    finally:
        await built.runtime.stop()

    # The server stopped after the durable claim but before submitting the lane item.
    resumed = Runtime(
        built.core,
        built.router,
        built.ledger,
        built.runtime._harness,
        Sandbox(tmp_path),
        state=built.state,
    )
    await resumed.start()
    try:
        assert (await _done(built, message.id))["status"] == "done"
        assert await built.core.queued_refusals("s1") == []
    finally:
        await resumed.stop()


@pytest.mark.anyio
async def test_other_permanent_failures_never_offer_reread(tmp_path: Path) -> None:
    agent = helpers.fake_agent({"ingest.gate": PermanentInferenceError("bad output")})
    built = helpers.build_runtime(tmp_path, agent=agent)
    await built.runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        with anyio.fail_after(5):
            while await built.state.get("s1", f"ingest/{message.id}") is None:
                await asyncio.sleep(0.01)
        assert await built.runtime.reread_available("s1") == 0
        assert await built.runtime.reread_refused("s1") == 0
    finally:
        await built.runtime.stop()
