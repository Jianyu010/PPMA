"""Delivery: the app-facing read of PPMA-originated messages (docs/architecture.md §2, 01).

Backs ``GET /stream`` as a pure ledger read: it follows the event ledger and yields only what apps
may see — commands, and events whose type is a registered standard type with direction
PPMA_TO_APP — then filters to the requesting app by ``target``. Internal records such as
``converse.turn`` are never streamed. There is no separate outbox: every issued command and
projection event is already a ledger entry.
"""

from collections.abc import AsyncIterator

from ppma.persistence.read import EventLedgerReader, LedgerEntry
from ppma_contracts.envelope import Kind
from ppma_contracts.standard import STANDARD_TYPES, Direction


class Delivery:
    """Follows the ledger, filtering to a single app's view of PPMA-originated messages."""

    def __init__(self, ledger: EventLedgerReader) -> None:
        self._ledger = ledger

    def stream(self, space: str, app: str, *, after: int = 0) -> AsyncIterator[LedgerEntry]:
        iterator = self._ledger.follow(space, after=after)

        async def filtered() -> AsyncIterator[LedgerEntry]:
            async for entry in iterator:
                message = entry.message
                if message.source.app != "ppma":
                    continue
                if message.target is not None and message.target != app:
                    continue
                if message.kind is Kind.COMMAND:
                    yield entry
                    continue
                standard = STANDARD_TYPES.get(message.type)
                if standard is not None and standard.direction is Direction.PPMA_TO_APP:
                    yield entry

        return filtered()
