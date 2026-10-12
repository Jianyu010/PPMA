"""Inbound sequencer: a deterministic ledger order for concurrent app messages (demo plan §9).

Apps answer PPMA's commands at the same time (several outcomes, plus the events they cause), so
the order their posts reach the doorbell, and with it the ledger order and every ``surface:N``
ref after it, depends on scheduling. Two takes of the same scenario would then differ.

For the demo profile the doorbell admits accepted messages here instead of recording them at
once. The sequencer records **one message at a time**, and only when the take is idle (no lane
work, no unparked task) and no message has arrived for ``quiet`` wall seconds; the next one waits
until everything the previous one caused has settled. Ledger order is therefore message, its
processing, next message, whatever the wall-clock gaps between the apps' posts were. The next
message is the canonical first of those held: each app's messages keep their arrival order (an
app's outbox posts its messages one by one, so that order is causal), and apps interleave by
``(occurred_at, app)``. Only a take busy for ``max_hold`` wall seconds (default 60 s) forces a
message out early, with a warning, since that order is no longer deterministic.

Serializing at the ingress, rather than running lanes with one worker, is what makes arrival order
irrelevant: lanes already commit one trigger per space at a time (the Core's space lock), and
their order follows the order messages were recorded.
"""

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from ppma.persistence.read import EventLedgerReader
from ppma_contracts.envelope import Message

logger = logging.getLogger(__name__)

Record = Callable[[str, Message], Awaitable[object]]
"""Records one message in a space and routes it (the doorbell's immediate path)."""


@dataclass(frozen=True, slots=True)
class _Held:
    space: str
    message: Message


def canonical(batch: Sequence[_Held]) -> list[_Held]:
    """Merge per-app arrival queues by ``(occurred_at, app)``, keeping each app's own order."""
    queues: dict[str, deque[_Held]] = {}
    for held in batch:
        queues.setdefault(held.message.source.app, deque()).append(held)
    ordered: list[_Held] = []
    while queues:
        app = min(queues, key=lambda name: (queues[name][0].message.occurred_at, name))
        ordered.append(queues[app].popleft())
        if not queues[app]:
            del queues[app]
    return ordered


class InboundSequencer:
    """Holds admitted messages and records them one per idle take, in canonical order."""

    def __init__(
        self,
        ledger: EventLedgerReader,
        record: Record,
        idle: Callable[[], bool],
        *,
        quiet: float,
        max_hold: float = 60.0,
    ) -> None:
        self._ledger = ledger
        self._record = record
        self._idle = idle
        self._quiet = quiet
        self._max_hold = max_hold
        self._held: list[_Held] = []
        self._last = float("-inf")
        self._arrived = asyncio.Event()
        self._recording = False
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Start the flushing task."""
        self._task = asyncio.create_task(self._run(), name="inbound-sequencer")

    async def stop(self) -> None:
        """Stop flushing; held messages belong to the take being discarded."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    @property
    def busy(self) -> bool:
        """Whether messages are held or being recorded, or one arrived within the quiet window."""
        recent = asyncio.get_running_loop().time() - self._last < self._quiet
        return bool(self._held) or self._recording or recent

    async def admit(self, space: str, message: Message) -> bool:
        """Hold ``message`` for the next batch; ``False`` if it is a duplicate."""
        if any(held.message.id == message.id for held in self._held):
            return False
        if await self._ledger.get(space, message.id) is not None:
            return False
        self._held.append(_Held(space, message))
        self._last = asyncio.get_running_loop().time()
        self._arrived.set()
        return True

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await self._arrived.wait()
            first = loop.time()
            while True:
                await asyncio.sleep(min(self._quiet / 4, 0.005))
                now = loop.time()
                if now - self._last < self._quiet:
                    continue
                if self._idle():
                    break
                if now - first >= self._max_hold:
                    logger.warning("inbound message held %.1fs without an idle take", now - first)
                    break
            held = canonical(self._held)[0]
            self._held.remove(held)
            if not self._held:
                self._arrived.clear()
            self._recording = True
            try:
                await self._record(held.space, held.message)
            except Exception:
                logger.exception("recording inbound message %s failed", held.message.id)
            finally:
                self._recording = False
