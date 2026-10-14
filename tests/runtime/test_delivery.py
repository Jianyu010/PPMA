"""Tests for ``ppma.runtime.delivery`` — the per-app filter over PPMA-originated messages."""

from datetime import UTC, datetime, timedelta

import pytest

from ppma.runtime.delivery import Delivery
from ppma.storage.adapters.memory import InMemoryEventLedger
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from tests.runtime import helpers

_SPACE = "space1"
_NOW = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)


def _ppma_event(space: str, type_: str, *, target: str | None = None) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space=space,
        source=Source(app="ppma", app_version="0.0.0"),
        target=target,
        occurred_at=_NOW,
    )


def _command(space: str, type_: str, *, target: str) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space=space,
        source=Source(app="ppma", app_version="0.0.0"),
        target=target,
        occurred_at=_NOW,
        expires_at=_NOW + timedelta(hours=1),
        confidence=0.8,
        rationale="why",
        decision_id=new_ulid(),
    )


@pytest.mark.anyio
async def test_stream_yields_commands_and_projection_events_for_the_app() -> None:
    ledger = InMemoryEventLedger(clock=lambda: _NOW)
    await ledger.append(_SPACE, helpers.event(_SPACE, "notes.page_saved"))
    to_notes = _command(_SPACE, "notes.touch", target="notes")
    to_calendar = _command(_SPACE, "notes.touch", target="calendar")
    broadcast = _ppma_event(_SPACE, "ppma.memory_updated")
    await ledger.append(_SPACE, to_notes)
    await ledger.append(_SPACE, to_calendar)
    await ledger.append(_SPACE, broadcast)
    sentinel = _command(_SPACE, "notes.touch", target="notes")
    await ledger.append(_SPACE, sentinel)

    delivery = Delivery(ledger)
    collected = await helpers.collect_until(
        delivery.stream(_SPACE, "notes"),
        lambda entry: entry.message.id == sentinel.id,
    )

    assert [entry.message.id for entry in collected] == [
        to_notes.id,
        broadcast.id,
        sentinel.id,
    ]
    assert all(entry.message.source.app == "ppma" for entry in collected)


@pytest.mark.anyio
async def test_stream_never_yields_internal_or_unknown_event_types() -> None:
    ledger = InMemoryEventLedger(clock=lambda: _NOW)
    turn = _ppma_event(_SPACE, "converse.turn")
    unknown = _ppma_event(_SPACE, "ppma.internal_thing")
    await ledger.append(_SPACE, turn)
    await ledger.append(_SPACE, unknown)
    sentinel = _command(_SPACE, "notes.touch", target="notes")
    await ledger.append(_SPACE, sentinel)

    delivery = Delivery(ledger)
    collected = await helpers.collect_until(
        delivery.stream(_SPACE, "notes"),
        lambda entry: entry.message.id == sentinel.id,
    )

    assert [entry.message.id for entry in collected] == [sentinel.id]


@pytest.mark.anyio
async def test_closing_delivery_ends_idle_stream() -> None:
    import asyncio

    from ppma.runtime.delivery import Delivery
    from ppma.storage.adapters.memory import InMemoryEventLedger

    delivery = Delivery(InMemoryEventLedger())
    iterator = delivery.stream("demo", "notes")
    pending = asyncio.ensure_future(anext(iterator))
    await asyncio.sleep(0)
    delivery.close()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(pending, timeout=1)


@pytest.mark.anyio
async def test_listening_reports_apps_with_an_open_stream() -> None:
    ledger = InMemoryEventLedger(clock=lambda: _NOW)
    delivery = Delivery(ledger)
    assert delivery.listening == frozenset()
    stream = delivery.stream(_SPACE, "notes")
    await ledger.append(_SPACE, _command(_SPACE, "notes.touch", target="notes"))
    entry = await anext(stream)
    assert entry.message.target == "notes"
    assert delivery.listening == frozenset({(_SPACE, "notes")})
    await stream.aclose()  # type: ignore[attr-defined]
    assert delivery.listening == frozenset()
