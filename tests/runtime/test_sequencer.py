"""Unit tests for ``ppma.runtime.sequencer`` — held inbound, recorded in a canonical order."""

import asyncio
from datetime import UTC, datetime, timedelta

import anyio
import pytest

from ppma.adapters.storage.memory import InMemoryEventLedger
from ppma.runtime.sequencer import InboundSequencer
from ppma_contracts.envelope import Kind, Message, Source

_T = datetime(2026, 10, 13, 12, 40, tzinfo=UTC)


def _message(number: int, app: str, minutes: int = 0) -> Message:
    return Message(
        id=f"01JX{number:022d}",
        kind=Kind.EVENT,
        type=f"{app}.done",
        space="demo",
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=_T + timedelta(minutes=minutes),
        payload={"n": number},
    )


async def _play(arrivals: list[Message], idle: list[bool]) -> list[int]:
    recorded: list[int] = []

    async def record(space: str, message: Message) -> bool:
        recorded.append(int(message.payload["n"]))
        return True

    sequencer = InboundSequencer(
        InMemoryEventLedger(), record, lambda: idle[0], quiet=0.02, max_hold=1.0
    )
    sequencer.start()
    try:
        for message in arrivals:
            assert await sequencer.admit("demo", message)
            await anyio.sleep(0.005)
        await anyio.sleep(0.1)
        assert recorded == []  # held while the take is still working
        idle[0] = True
        with anyio.fail_after(1):
            while sequencer.busy:
                await anyio.sleep(0.01)
    finally:
        await sequencer.stop()
    return recorded


@pytest.mark.anyio
async def test_any_arrival_order_records_one_canonical_order() -> None:
    # health and diet answer at the same instant; calendar's two messages keep their own order.
    messages = [
        _message(1, "health"),
        _message(2, "calendar"),
        _message(3, "diet"),
        _message(4, "calendar"),
        _message(5, "workout", minutes=-1),
    ]
    first = await _play(messages, [False])
    reordered = [messages[i] for i in (3, 0, 4, 2, 1)]
    reordered[0], reordered[4] = messages[1], messages[3]  # calendar still posts 2 before 4
    second = await _play(reordered, [False])
    assert first == second == [5, 2, 4, 3, 1]


@pytest.mark.anyio
async def test_a_duplicate_of_a_held_or_recorded_message_is_reported() -> None:
    ledger = InMemoryEventLedger()
    recorded = _message(1, "notes")
    await ledger.append("demo", recorded)

    async def record(space: str, message: Message) -> bool:
        return True

    sequencer = InboundSequencer(ledger, record, lambda: True, quiet=0.02)
    assert not await sequencer.admit("demo", recorded)
    held = _message(2, "notes")
    assert await sequencer.admit("demo", held)
    assert not await sequencer.admit("demo", held)


@pytest.mark.anyio
async def test_each_message_is_recorded_only_after_the_previous_ones_work_settled() -> None:
    log: list[str] = []
    working = [False]

    async def work(number: int) -> None:
        await anyio.sleep(0.03)
        log.append(f"done {number}")
        working[0] = False

    async def record(space: str, message: Message) -> bool:
        number = int(message.payload["n"])
        log.append(f"record {number}")
        working[0] = True
        tasks.append(asyncio.create_task(work(number)))
        return True

    tasks: list[asyncio.Task[None]] = []
    sequencer = InboundSequencer(InMemoryEventLedger(), record, lambda: not working[0], quiet=0.01)
    sequencer.start()
    try:
        for number in (1, 2, 3):
            assert await sequencer.admit("demo", _message(number, "calendar"))
        with anyio.fail_after(1):
            while sequencer.busy or working[0]:
                await anyio.sleep(0.01)
    finally:
        await sequencer.stop()
    assert log == ["record 1", "done 1", "record 2", "done 2", "record 3", "done 3"]
