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
from collections.abc import Sequence
from datetime import datetime

from ppma.core.decisions import Delta
from ppma.core.liveness import StreamStatus, stream_status
from ppma.core.records import STREAMS_PREFIX, SYSTEM_SPACE, space_key, stream_key
from ppma.storage.ports.read import EventLedgerReader, StateReader

logger = logging.getLogger(__name__)

MIGRATION = "migrations/core-streams-v1"
"""Marker of a space whose stream records were filled from its ledger."""

PAGE = 500


def stream_delta(status: StreamStatus) -> Delta:
    """The ``streams/<app>`` record for ``status``."""
    return Delta(
        key=stream_key(status.app),
        value={"state": status.state, "since": status.since.isoformat()},
    )


async def newer_stream_deltas(
    state: StateReader, space: str, statuses: Sequence[StreamStatus]
) -> tuple[Delta, ...]:
    """The ``streams/<app>`` records ``statuses`` imply, for each app only its latest status and
    only when that is later than the record already held: a status ingested out of order (a
    disconnect re-read after its reconnect, a late ``ok``) never writes an older state over a
    newer one (#603 review F7). A held record whose ``since`` cannot be read is replaced."""
    latest: dict[str, StreamStatus] = {}
    for status in statuses:
        if status.app not in latest or status.since > latest[status.app].since:
            latest[status.app] = status
    deltas: list[Delta] = []
    for app, status in sorted(latest.items()):
        held = await state.get(space, stream_key(app))
        if held is not None and not _older(held.value.get("since"), status.since):
            continue
        deltas.append(stream_delta(status))
    return tuple(deltas)


def _older(since: object, than: datetime) -> bool:
    """True when a stored ``since`` is before ``than``, or cannot be read (so it is replaced)."""
    if not isinstance(since, str):
        return True
    try:
        return datetime.fromisoformat(since) < than
    except (TypeError, ValueError):
        return True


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
