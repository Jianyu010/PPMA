"""Queued conversation gets the next slot without interrupting a physical call (#1672)."""

import asyncio

import pytest

from ppma.hyper_agent.adapters.local.slot import LocalInferenceSlot


@pytest.mark.anyio
async def test_conversation_precedes_waiting_background_and_background_remains_fifo() -> None:
    slot = LocalInferenceSlot()
    order: list[str] = []

    async def send(name: str, task: str) -> None:
        async with slot.use(task):
            order.append(name)

    async with slot.use("ingest.extract"):
        first = asyncio.create_task(send("first", "ingest.gate"))
        await asyncio.sleep(0)
        second = asyncio.create_task(send("second", "command.decide"))
        await asyncio.sleep(0)
        reply = asyncio.create_task(send("reply", "converse.reply"))
        await asyncio.sleep(0)
        assert order == []
    await asyncio.gather(first, second, reply)
    assert order == ["reply", "first", "second"]


@pytest.mark.anyio
async def test_a_cancelled_waiter_cannot_block_or_steal_the_next_position() -> None:
    slot = LocalInferenceSlot()

    async def waiting() -> None:
        async with slot.use("converse.reply"):
            raise AssertionError("cancelled waiter entered")

    async with slot.use("ingest.extract"):
        pending = asyncio.create_task(waiting())
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    async with asyncio.timeout(1), slot.use("ingest.gate"):
        pass
