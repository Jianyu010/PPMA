"""Unit tests for ``ppma.runtime.ingress.sequencer``: held inbound, recorded in canonical order."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import anyio
import pytest

from ppma.runtime.ingress.sequencer import BatchRecordFailed, InboundSequencer
from ppma.storage.adapters.memory import InMemoryEventLedger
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


def _message(number: int, app: str, minutes: int = 0, *, type_: str | None = None) -> Message:
    return Message(
        id=f"01JX{number:022d}",
        kind=Kind.EVENT,
        type=type_ or f"{app}.done",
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


@pytest.mark.anyio
async def test_a_batch_flush_records_all_held_messages_in_canonical_order() -> None:
    flushes: list[list[int]] = []

    async def record(space: str, message: Message) -> bool:
        raise AssertionError("batch_size > 1 must use record_batch")

    async def record_batch(space: str, messages: Sequence[Message]) -> None:
        flushes.append([int(message.payload["n"]) for message in messages])

    idle = [False]
    sequencer = InboundSequencer(
        InMemoryEventLedger(),
        _Stage(),
        record,
        lambda: idle[0],
        quiet=0.02,
        max_hold=1.0,
        batch_size=3,
        record_batch=record_batch,
    )
    await sequencer.start()
    try:
        for number, app in ((1, "health"), (2, "calendar"), (3, "diet")):
            assert await sequencer.admit("demo", _message(number, app))
            await anyio.sleep(0.005)
        await anyio.sleep(0.1)
        assert flushes == []
        idle[0] = True
        with anyio.fail_after(1):
            while sequencer.busy:
                await anyio.sleep(0.01)
    finally:
        await sequencer.stop()
    assert flushes == [[2, 3, 1]]  # one flush, canonical: calendar < diet < health at one instant


@pytest.mark.anyio
async def test_a_user_message_is_flushed_alone() -> None:
    flushes: list[list[int]] = []

    async def record(space: str, message: Message) -> bool:
        flushes.append([int(message.payload["n"])])
        return True

    async def record_batch(space: str, messages: Sequence[Message]) -> None:
        flushes.append([int(message.payload["n"]) for message in messages])

    sequencer = InboundSequencer(
        InMemoryEventLedger(),
        _Stage(),
        record,
        lambda: True,
        quiet=0.02,
        batch_size=3,
        record_batch=record_batch,
    )
    await sequencer.start()
    try:
        user = _message(1, "megaentrance", minutes=-1, type_="user.request")
        assert await sequencer.admit("demo", user)
        await anyio.sleep(0.005)
        assert await sequencer.admit("demo", _message(2, "calendar"))
        await anyio.sleep(0.005)
        assert await sequencer.admit("demo", _message(3, "diet"))
        await _drain(sequencer)
    finally:
        await sequencer.stop()
    assert flushes == [[1], [2, 3]]  # the user event goes alone, then the app events batch


@pytest.mark.anyio
async def test_a_mid_batch_failure_keeps_the_rest_held_in_order() -> None:
    stage = _Stage()
    calls: list[list[int]] = []
    staged_at_call: list[set[str]] = []

    async def record(space: str, message: Message) -> bool:
        raise AssertionError("batch_size > 1 must use record_batch")

    async def record_batch(space: str, messages: Sequence[Message]) -> None:
        calls.append([int(message.payload["n"]) for message in messages])
        staged_at_call.append(set(stage.held))
        if len(calls) == 1:
            raise BatchRecordFailed((messages[0].id,), RuntimeError("store hiccup"))

    sequencer = InboundSequencer(
        InMemoryEventLedger(),
        stage,
        record,
        lambda: True,
        quiet=0.02,
        max_hold=1.0,
        batch_size=3,
        record_batch=record_batch,
    )
    await sequencer.start()
    try:
        for number, app in ((1, "calendar"), (2, "diet"), (3, "health")):
            assert await sequencer.admit("demo", _message(number, app))
        await _drain(sequencer)
    finally:
        await sequencer.stop()
    assert calls == [[1, 2, 3], [2, 3]]  # the retry holds only the not-yet-recorded rest, in order
    # Message 1 was recorded, so it was released before the retry; 2 and 3 stayed staged.
    assert staged_at_call[1] == {
        "01JX0000000000000000000002",
        "01JX0000000000000000000003",
    }
    assert stage.held == {}


@pytest.mark.anyio
async def test_a_drain_records_held_messages_without_the_quiet_window() -> None:
    recorded: list[int] = []

    async def record(space: str, message: Message) -> bool:
        recorded.append(int(message.payload["n"]))
        return True

    # A 30 s quiet window would hold these for the whole test; a drain must not wait for it.
    sequencer = InboundSequencer(
        InMemoryEventLedger(), _Stage(), record, lambda: True, quiet=30.0, max_hold=60.0
    )
    await sequencer.start()
    try:
        assert await sequencer.admit("demo", _message(2, "health", 1))
        assert await sequencer.admit("demo", _message(1, "calendar", 0))
        assert sequencer.busy
        with sequencer.draining(), anyio.fail_after(1):
            while sequencer.busy:
                await anyio.sleep(0.005)
        assert recorded == [1, 2]
        assert sequencer.busy  # outside the drain scope the quiet window applies again
    finally:
        await sequencer.stop()


@pytest.mark.anyio
async def test_a_backlog_that_keeps_progressing_is_never_forced_out_of_order() -> None:
    recorded: list[int] = []
    overlaps: list[int] = []
    busy = [False]

    async def record(space: str, message: Message) -> bool:
        if busy[0]:
            overlaps.append(int(message.payload["n"]))  # recorded while the previous work ran
        recorded.append(int(message.payload["n"]))
        busy[0] = True  # the message's work runs for a while, longer than max_hold in total
        asyncio.get_running_loop().call_later(0.05, busy.__setitem__, 0, False)
        return True

    sequencer = InboundSequencer(
        InMemoryEventLedger(), _Stage(), record, lambda: not busy[0], quiet=0.0, max_hold=0.12
    )
    await sequencer.start()
    try:
        for number in range(6):
            assert await sequencer.admit("demo", _message(number, "notes"))
        with anyio.fail_after(3):
            while len(recorded) < 6:
                await anyio.sleep(0.01)
        # Each message waited for the previous one's work, though the last was held 0.3 s+.
        assert recorded == [0, 1, 2, 3, 4, 5]
        assert overlaps == []
    finally:
        await sequencer.stop()


@pytest.mark.anyio
async def test_a_message_that_stays_staged_after_repeated_failures_is_reported_stranded() -> None:
    async def record(space: str, message: Message) -> bool:
        raise RuntimeError("storage is down")

    sequencer = InboundSequencer(
        InMemoryEventLedger(), _Stage(), record, lambda: True, quiet=0.0, max_hold=1.0
    )
    await sequencer.start()
    try:
        assert await sequencer.admit("demo", _message(1, "notes"))
        with anyio.fail_after(2):
            while sequencer.stranded == 0:
                await anyio.sleep(0.01)
        assert not sequencer.busy or sequencer.stranded == 1
        assert sequencer.stranded == 1
    finally:
        await sequencer.stop()
