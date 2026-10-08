"""Tests for ``ppma.runtime.delivery`` — the per-app filter over PPMA-originated messages."""

from datetime import UTC, datetime

import pytest

from ppma.adapters.storage.memory import InMemoryEventLedger
from ppma.runtime.delivery import Delivery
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


@pytest.mark.anyio
async def test_stream_yields_only_ppma_messages_for_the_requesting_app() -> None:
    ledger = InMemoryEventLedger(clock=lambda: _NOW)
    await ledger.append(_SPACE, helpers.event(_SPACE, "notes.page_saved"))
    to_notes = _ppma_event(_SPACE, "ui.notify", target="notes")
    to_calendar = _ppma_event(_SPACE, "ui.notify", target="calendar")
    broadcast = _ppma_event(_SPACE, "ppma.memory_updated")
    await ledger.append(_SPACE, to_notes)
    await ledger.append(_SPACE, to_calendar)
    await ledger.append(_SPACE, broadcast)
    sentinel = _ppma_event(_SPACE, "ppma.sentinel")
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
