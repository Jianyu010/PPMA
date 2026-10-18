"""The Core's copy of each app's stream state (``streams/<app>``, #609).

``Events.ingest`` writes the record in the same commit as PPMA's ``ppma.app_stream_status``. A
space whose ledger already held such statuses before this record existed has none, and the
Runtime's liveness observer records only transitions, so an app that stayed connected across
the upgrade would be read as never connected. ``backfill`` fills those records from the ledger,
at start and with no model call, and marks the space so it never scans it again. A space
registered with ``streams_version`` 1 (every space registered since) has kept its records from
its first event and is never scanned.
"""

import logging

from ppma.core.decisions import Delta
from ppma.core.liveness import STREAM_STATUS, StreamStatus
from ppma.core.records import STREAMS_PREFIX, SYSTEM_SPACE, space_key, stream_key
from ppma.storage.ports.read import EventLedgerReader, StateReader
from ppma_contracts.envelope import Message

logger = logging.getLogger(__name__)

MIGRATION = "migrations/core-streams-v1"
"""Marker of a space whose stream records were filled from its ledger."""

PAGE = 500


def stream_status(message: Message) -> StreamStatus | None:
    """PPMA's own transport observation carried by ``message``, or ``None``."""
    if message.source.app != "ppma" or message.type != STREAM_STATUS:
        return None
    return StreamStatus.model_validate(message.payload)


def stream_delta(status: StreamStatus) -> Delta:
    """The ``streams/<app>`` record for ``status``."""
    return Delta(
        key=stream_key(status.app),
        value={"state": status.state, "since": status.since.isoformat()},
    )


async def backfill(state: StateReader, ledger: EventLedgerReader, space: str) -> tuple[Delta, ...]:
    """The stream records ``space``'s ledger implies that it lacks, plus the marker (even when it
    lacks none, so the scan runs once); empty when the space is marked or was registered with
    ``streams_version`` 1. A record already held is newer than the history: kept."""
    registration = await state.get(SYSTEM_SPACE, space_key(space))
    if registration is not None and registration.value.get("streams_version") == 1:
        return ()
    if await state.get(space, MIGRATION) is not None:
        return ()
    held = {record.key for record in await state.list(space, prefix=STREAMS_PREFIX)}
    latest: dict[str, StreamStatus] = {}
    after = 0
    while page := await ledger.read(space, after=after, limit=PAGE):
        for entry in page:
            try:
                status = stream_status(entry.message)
            except ValueError:
                logger.warning("Ignoring malformed stream status %s", entry.message.id)
                continue
            if status is not None:
                latest[status.app] = status
        after = page[-1].seq
    missing = tuple(
        stream_delta(status)
        for app, status in sorted(latest.items())
        if stream_key(app) not in held
    )
    return (*missing, Delta(MIGRATION, {"complete": True}))
