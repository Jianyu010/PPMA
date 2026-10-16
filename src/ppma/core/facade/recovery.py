"""Accepted events a restart must still handle (ADR-0031): no model call, a bounded scan.

``202 accepted`` means the event is in the ledger, but its lane may not have committed a decision
when the server stopped. A resend is a duplicate, so nothing else would ever handle it. On start
the Runtime asks for every recorded app event after the space's recovery cursor that has no
decision naming it as its trigger and is not an import member (batch intake reads those from the
ledger); it routes them again. The cursor (``handled_through`` on the space's marker in the system
space) then moves to just before the first event still owed, so the next start scans only what
came after.
"""

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ppma.core import records
from ppma.core.commit import CONVERSE_TURN, Committer
from ppma.core.decisions import Delta
from ppma.core.facade.imports import IMPORTS_PREFIX
from ppma.storage.ports.read import EventLedgerReader, LedgerEntry, StateReader
from ppma_contracts.dispatches import DispatchStatus

logger = logging.getLogger(__name__)

PAGE = 500
CURSOR = "handled_through"

IN_FLIGHT = frozenset(
    {DispatchStatus.QUEUED.value, DispatchStatus.RUNNING.value, DispatchStatus.REVIEWING.value}
)
INTERRUPTED = "interrupted by a restart; the mission did not resume (#171)"


class Recovery:
    """Finds a space's accepted, unhandled events and keeps its recovery cursor."""

    def __init__(self, committer: Committer, state: StateReader, ledger: EventLedgerReader) -> None:
        self._committer = committer
        self._state = state
        self._ledger = ledger

    async def unhandled(self, space: str) -> list[LedgerEntry]:
        """Recorded app events after the cursor with no decision and outside every import."""
        marker = await self._state.get(records.SYSTEM_SPACE, records.space_key(space))
        after = int(marker.value.get(CURSOR, 0)) if marker is not None else 0
        decided = {
            str(record.value.get("trigger"))
            for record in await self._state.list(space, prefix="decisions/")
        }
        members = _members(
            record.value for record in await self._state.list(space, prefix=IMPORTS_PREFIX)
        )
        owed: list[LedgerEntry] = []
        while True:
            page = await self._ledger.read(space, after=after, limit=PAGE)
            if not page:
                return owed
            for entry in page:
                message = entry.message
                if (
                    message.source.app == "ppma"
                    or message.type == CONVERSE_TURN
                    or message.id in decided
                    or message.id in members
                ):
                    continue
                owed.append(entry)
            after = page[-1].seq

    async def interrupt_dispatches(self, space: str) -> None:
        """A dispatch still in flight when PPMA stopped has no task any more: it failed."""
        for record in await self._state.list(space, prefix="dispatches/"):
            if record.value.get("status") not in IN_FLIGHT:
                continue
            try:
                await self._committer.update_dispatch(
                    space,
                    record.key.removeprefix("dispatches/"),
                    status=DispatchStatus.FAILED,
                    summary=INTERRUPTED,
                )
            except Exception:
                logger.exception("recovery: could not mark dispatch %s interrupted", record.key)

    async def mark(self, space: str, owed: Sequence[LedgerEntry]) -> None:
        """Move the cursor to just before the first event still owed (or to the head)."""
        marker = await self._state.get(records.SYSTEM_SPACE, records.space_key(space))
        if marker is None:
            return
        through = owed[0].seq - 1 if owed else await self._ledger.head(space)
        if int(marker.value.get(CURSOR, 0)) == through:
            return
        await self._committer.commit_system(
            (Delta(key=marker.key, value={**marker.value, CURSOR: through}),),
            trigger=f"recovery:{space}",
        )


def _members(sessions: Iterable[Mapping[str, Any]]) -> set[str]:
    """Every event id an import session chunked (closed, or closing when a restart came)."""
    found: set[str] = set()
    for session in sessions:
        chunks = session.get("chunks")
        if isinstance(chunks, list):
            for chunk in chunks:
                if isinstance(chunk, list):
                    found.update(str(message_id) for message_id in chunk)
    return found
