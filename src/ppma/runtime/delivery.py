"""Delivery: the app-facing read of PPMA-originated messages (docs/architecture.md §2, 01).

Backs ``GET /stream`` as a pure ledger read: it follows the event ledger and yields only
PPMA-originated messages (``source.app == "ppma"``) whose ``target`` is the requesting app or
``None`` (untargeted broadcasts). There is no separate outbox — every issued command and
projection event is already a ledger entry.
"""

from collections.abc import AsyncIterator

from ppma.persistence.read import EventLedgerReader, LedgerEntry


class Delivery:
    """Follows the ledger, filtering to a single app's view of PPMA-originated messages."""

    def __init__(self, ledger: EventLedgerReader) -> None:
        self._ledger = ledger

    def stream(self, space: str, app: str, *, after: int = 0) -> AsyncIterator[LedgerEntry]:
        iterator = self._ledger.follow(space, after=after)

        async def filtered() -> AsyncIterator[LedgerEntry]:
            async for entry in iterator:
                message = entry.message
                if message.source.app == "ppma" and (
                    message.target is None or message.target == app
                ):
                    yield entry

        return filtered()
