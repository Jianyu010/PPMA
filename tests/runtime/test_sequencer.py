"""Unit tests for ``ppma.runtime.sequencer`` — held inbound, recorded in a canonical order."""

import asyncio
from datetime import UTC, datetime, timedelta

import anyio
import pytest

from ppma.adapters.storage.memory import InMemoryEventLedger
from ppma.runtime.sequencer import InboundSequencer
from ppma_contracts.envelope import Kind, Message, Source

_T = datetime(2026, 10, 13, 12, 40, tzinfo=UTC)


class _Stage:
    """A durable inbound stage stand-in: outlives any one sequencer, like the take's store."""

    def __init__(self) -> None:
        self.held: dict[str, tuple[int, Message]] = {}

    async def hold_inbound(self, message: Message, arrival: int) -> bool:
        if message.id in self.held:
            return False
        self.held[message.id] = (arrival, message)
        return True

    async def release_inbound(self, space: str, message_id: str) -> None:
        self.held.pop(message_id, None)

    async def held_inbound(self) -> list[tuple[int, Message]]:
        return sorted(self.held.values(), key=lambda pair: pair[0])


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
        InMemoryEventLedger(), _Stage(), record, lambda: idle[0], quiet=0.02, max_hold=1.0
    )
    await sequencer.start()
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

    sequencer = InboundSequencer(ledger, _Stage(), record, lambda: True, quiet=0.02)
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
    sequencer = InboundSequencer(
        InMemoryEventLedger(), _Stage(), record, lambda: not working[0], quiet=0.01
    )
    await sequencer.start()
    try:
        for number in (1, 2, 3):
            assert await sequencer.admit("demo", _message(number, "calendar"))
        with anyio.fail_after(1):
            while sequencer.busy or working[0]:
                await anyio.sleep(0.01)
    finally:
        await sequencer.stop()
    assert log == ["record 1", "done 1", "record 2", "done 2", "record 3", "done 3"]


async def _drain(sequencer: InboundSequencer) -> None:
    with anyio.fail_after(2):
        while sequencer.busy:
            await anyio.sleep(0.01)


@pytest.mark.anyio
async def test_an_accepted_message_is_staged_durably_before_admit_returns() -> None:
    stage = _Stage()
    ledger = InMemoryEventLedger()

    async def record(space: str, message: Message) -> bool:
        return not (await ledger.append(space, message)).duplicate

    sequencer = InboundSequencer(ledger, stage, record, lambda: True, quiet=0.02)
    await sequencer.start()
    try:
        message = _message(1, "notes")
        assert await sequencer.admit("demo", message)
        assert message.id in stage.held  # accepted => durably staged, not just in memory
        await _drain(sequencer)
    finally:
        await sequencer.stop()
    assert await ledger.get("demo", message.id) is not None
    assert stage.held == {}  # released once recorded


@pytest.mark.anyio
async def test_a_failed_record_keeps_the_message_and_retries_it() -> None:
    stage = _Stage()
    attempts: list[int] = []

    async def record(space: str, message: Message) -> bool:
        attempts.append(int(message.payload["n"]))
        if len(attempts) == 1:
            raise RuntimeError("store hiccup")
        return True

    sequencer = InboundSequencer(InMemoryEventLedger(), stage, record, lambda: True, quiet=0.02)
    await sequencer.start()
    try:
        assert await sequencer.admit("demo", _message(1, "notes"))
        await _drain(sequencer)
    finally:
        await sequencer.stop()
    assert attempts == [1, 1]
    assert stage.held == {}


@pytest.mark.anyio
async def test_messages_staged_before_a_stop_are_recovered_by_the_next_sequencer() -> None:
    stage = _Stage()
    ledger = InMemoryEventLedger()
    recorded: list[int] = []

    async def record(space: str, message: Message) -> bool:
        recorded.append(int(message.payload["n"]))
        return not (await ledger.append(space, message)).duplicate

    busy = InboundSequencer(ledger, stage, record, lambda: False, quiet=0.02, max_hold=60)
    await busy.start()
    for number, app in ((1, "health"), (2, "calendar")):
        assert await busy.admit("demo", _message(number, app))
    await busy.stop()  # crash or stop before the flush
    assert recorded == []

    recovered = InboundSequencer(ledger, stage, record, lambda: True, quiet=0.02)
    await recovered.start()
    try:
        with anyio.fail_after(2):
            while len(recorded) < 2:
                await anyio.sleep(0.01)
        assert not await recovered.admit("demo", _message(1, "health"))
        await _drain(recovered)
    finally:
        await recovered.stop()
    assert recorded == [2, 1]  # canonical order: calendar < health at the same instant
    assert stage.held == {}


@pytest.mark.anyio
async def test_max_hold_is_enforced_under_continuous_inbound_traffic() -> None:
    recorded: list[int] = []

    async def record(space: str, message: Message) -> bool:
        recorded.append(int(message.payload["n"]))
        return True

    sequencer = InboundSequencer(
        InMemoryEventLedger(), _Stage(), record, lambda: True, quiet=0.05, max_hold=0.15
    )
    await sequencer.start()
    try:
        # A new message every 10 ms never leaves a 50 ms quiet window.
        for number in range(40):
            assert await sequencer.admit("demo", _message(number, "notes"))
            await anyio.sleep(0.01)
            if recorded:
                break
        assert recorded, "max_hold must force a message out while traffic never pauses"
    finally:
        await sequencer.stop()
