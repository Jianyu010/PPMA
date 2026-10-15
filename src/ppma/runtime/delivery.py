"""Delivery: the app-facing read of PPMA-originated messages (ARCHITECTURE.md §2, 01).

Backs ``GET /stream`` as a pure ledger read: it follows the event ledger and yields only what apps
may see — commands, and events whose type is a registered standard type with direction
PPMA_TO_APP — then filters to the requesting app by ``target``. Internal records such as
``converse.turn`` are never streamed. There is no separate outbox: every issued command and
projection event is already a ledger entry.
"""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator

from ppma.storage.ports.read import EventLedgerReader, LedgerEntry
from ppma_contracts.envelope import Kind
from ppma_contracts.standard import STANDARD_TYPES, Direction


class Delivery:
    """Follows the ledger, filtering to a single app's view of PPMA-originated messages."""

    def __init__(self, ledger: EventLedgerReader) -> None:
        self._ledger = ledger
        self._closed = asyncio.Event()
        self._streams: Counter[tuple[str, str]] = Counter()

    @property
    def listening(self) -> frozenset[tuple[str, str]]:
        """The ``(space, app)`` pairs that hold an open stream (a listener answers commands)."""
        return frozenset(self._streams)

    def close(self) -> None:
        """End followers when their Runtime stops."""
        self._closed.set()

    def open(self) -> None:
        """Prepare delivery for a Runtime start."""
        self._closed = asyncio.Event()

    def stream(self, space: str, app: str, *, after: int = 0) -> AsyncIterator[LedgerEntry]:
        iterator = self._ledger.follow(space, after=after)

        async def live() -> AsyncIterator[LedgerEntry]:
            closed = asyncio.create_task(self._closed.wait())
            pending: asyncio.Future[LedgerEntry] | None = None
            try:
                while not closed.done():
                    pending = asyncio.ensure_future(anext(iterator))
                    done, _ = await asyncio.wait(
                        (pending, closed), return_when=asyncio.FIRST_COMPLETED
                    )
                    if closed in done:
                        break
                    try:
                        yield pending.result()
                    except StopAsyncIteration:
                        break
            finally:
                tasks = [closed] + ([pending] if pending is not None else [])
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        async def filtered() -> AsyncIterator[LedgerEntry]:
            key = (space, app)
            self._streams[key] += 1
            try:
                async for entry in live():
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
            finally:
                self._streams[key] -= 1
                if not self._streams[key]:
                    del self._streams[key]

        return filtered()
