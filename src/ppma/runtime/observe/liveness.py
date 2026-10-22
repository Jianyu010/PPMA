"""Observe streams and project recorded availability without writing storage directly."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from ppma.core.liveness import STREAM_STATUS, StreamStatus
from ppma.runtime.delivery import Delivery
from ppma.runtime.ingress.doorbell import Doorbell
from ppma.storage.ports.read import EventLedgerReader
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.standard import APP_STATUS, AppStatusPayload

logger = logging.getLogger(__name__)


class Liveness:
    """One observer per Runtime, rebuilding its projection from the ledger on restart.

    The in-memory cursor avoids repeat scans within a run only. Startup reads the
    full history of each known space, so its cost grows with the ledger size.
    ``last_seen_at`` is freshness, which only a running observer knows: a restarted
    observer reports the recorded instant until a poll sees the stream itself.

    Beside availability, the projection carries each app's newest traffic stamps
    (``last_event_at``: the newest event received from it, ``last_command_at``: the
    newest command issued to it), so the home orbit's moving dots can follow real
    traffic instead of a clock (#1137).
    """

    def __init__(
        self,
        ledger: EventLedgerReader,
        delivery: Delivery,
        doorbell: Doorbell,
        clock: Callable[[], datetime],
        *,
        grace: float = 30,
        interval: float = 1,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.ledger = ledger
        self.delivery = delivery
        self.doorbell = doorbell
        self.clock = clock
        self.grace = grace
        self.interval = interval
        self.sleep = sleep
        self._after: dict[str, int] = {}
        self._stream: dict[tuple[str, str], StreamStatus] = {}
        self._upstream: dict[tuple[str, str], AppStatusPayload] = {}
        self._lost: dict[tuple[str, str], datetime] = {}
        self._seen: dict[tuple[str, str], datetime] = {}
        self._last_event: dict[tuple[str, str], datetime] = {}
        self._last_command: dict[tuple[str, str], datetime] = {}
        self._behind: set[str] = set()
        self._lock = asyncio.Lock()
        self._poll_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    async def _read(self, space: str) -> None:
        while page := await self.ledger.read(space, after=self._after.get(space, 0), limit=500):
            for entry in page:
                message = entry.message
                # Traffic stamps (#1137): one dot per direction on the home orbit. An event
                # from an app is traffic towards PPMA; a command is traffic out only when
                # PPMA itself issued it — another source's command record is not (#1137 F6).
                # PPMA's own records (stream status, failures) are neither.
                if message.kind is Kind.EVENT and message.source.app != "ppma":
                    self._last_event[(space, message.source.app)] = entry.recorded_at
                elif (
                    message.kind is Kind.COMMAND
                    and message.source.app == "ppma"
                    and message.target is not None
                ):
                    self._last_command[(space, message.target)] = entry.recorded_at
                try:
                    if message.type == STREAM_STATUS and message.source.app == "ppma":
                        status = StreamStatus.model_validate(message.payload)
                        self._stream[(space, status.app)] = status
                    elif message.type == APP_STATUS:
                        self._upstream[(space, message.source.app)] = (
                            AppStatusPayload.model_validate(message.payload)
                        )
                except ValueError:
                    # Before 0.5, app.* was unreserved. Historical data cannot prevent boot.
                    logger.warning("Ignoring malformed availability record %s", message.id)
            self._after[space] = page[-1].seq

    async def _read_behind(self) -> set[str]:
        """Re-read spaces whose reconcile read failed, returning those still unread.

        A space is behind when a transition was recorded but the read that should have moved the
        projection failed, so the projection may not carry a transition the ledger already does.
        """
        behind: set[str] = set()
        for space in tuple(self._behind):
            try:
                async with self._lock:
                    await self._read(space)
            except Exception:
                logger.warning("Could not read space %s back from the ledger", space, exc_info=True)
                behind.add(space)
        self._behind = behind
        return behind

    async def start(self, spaces: list[str]) -> None:
        async with self._lock:
            for space in spaces:
                await self._read(space)
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                await self.poll()
            except Exception:
                logger.exception("Could not record app availability; retrying")
            await self.sleep(self.interval)

    async def poll(self) -> None:
        """Record transitions only, including loss of streams remembered across a restart."""
        async with self._poll_lock:
            behind = await self._read_behind()
            # Sorted: a set's iteration order is unspecified and varies with the process's
            # hash seed, so streams observed in one poll would otherwise take their first
            # status events' order — and the ULIDs minted for them — in an arbitrary order.
            # Simultaneous transitions keep one ledger order (#1047).
            keys = set(self._stream) | set(self.delivery.listening)
            for space, app in sorted(keys):
                if space in behind:
                    # Composing from a projection that may lag the ledger would append a
                    # transition the ledger already holds.
                    continue
                async with self._lock:
                    listening = self.delivery.listening
                    now = self.clock()
                    key = (space, app)
                    previous = self._stream.get(key)
                    if key in listening:
                        self._lost.pop(key, None)
                        self._seen[key] = now
                        state = "ok"
                        since = now
                        reason = "Authenticated command stream connected."
                    else:
                        since = self._lost.setdefault(key, now)
                        if (now - since).total_seconds() < self.grace:
                            continue
                        state = "disconnected"
                        reason = "No command stream after the disconnect grace period."
                    if previous is not None and previous.state == state:
                        continue
                    status = StreamStatus(
                        app=app,
                        state=state,
                        reason=reason,
                        since=since,
                        initial=previous is None and state == "ok",
                    )
                    message = Message(
                        id=new_ulid(),
                        kind=Kind.EVENT,
                        type=STREAM_STATUS,
                        space=space,
                        source=Source(app="ppma", app_version="0.0.0"),
                        occurred_at=now,
                        payload=status.model_dump(mode="json"),
                    )
                # Trusted observation enters the same record-and-route seam; HTTP ingress
                # still rejects every PPMA-originated event submitted by an app.
                try:
                    await self.doorbell.record(space, message)
                finally:
                    # Reconcile even when recording fails: the projection must advance with the
                    # ledger, or the next poll appends the same transition again under a new id.
                    try:
                        async with self._lock:
                            await self._read(space)
                    except Exception:
                        # The append may have committed, so this space is not trusted to compose
                        # the next transition until it has been read back.
                        self._behind.add(space)
                        logger.warning(
                            "Could not reconcile space %s with the ledger", space, exc_info=True
                        )

    async def snapshot(self, space: str, app: str) -> dict[str, Any]:
        """Return the latest committed observations; an upstream failure survives reconnect."""
        async with self._lock:
            await self._read(space)
            stream = self._stream.get((space, app))
            upstream = self._upstream.get((space, app))
            connected = stream is not None and stream.state == "ok"
            if upstream is not None and upstream.state != "ok":
                connected = False
                reason = upstream.reason
            else:
                reason = stream.reason if stream else "No recorded command stream connection."
            # Freshness, not "since": a restarted observer knows only the instant the recorded
            # state began until a poll sees the stream itself.
            last_seen = None
            if stream is not None and stream.state == "ok":
                last_seen = self._seen.get((space, app), stream.since)
            return {
                "status": "connected" if connected else "disconnected",
                "status_detail": reason,
                "last_seen_at": last_seen,
                "last_event_at": self._last_event.get((space, app)),
                "last_command_at": self._last_command.get((space, app)),
                # A snapshot that answers has read the ledger, so its stamps are the truth even
                # when null ("no traffic"), not "unknown" like a degraded card's (#1137 F3).
                "traffic_known": True,
            }
