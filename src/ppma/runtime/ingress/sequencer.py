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
``(occurred_at, app)``. Only a message held for ``max_hold`` wall seconds (default 60 s) without a
quiet, idle take (busy lanes or continuous inbound traffic) is forced out early, with a warning,
since that order is no longer deterministic.

Serializing at the ingress, rather than running lanes with one worker, is what makes arrival order
irrelevant: lanes already commit one trigger per space at a time (the Core's space lock), and
their order follows the order messages were recorded.

Durability: ``202 accepted`` must mean the message is kept (docs/contract.md §8), yet appending it
to the ledger on arrival would give it an arrival-ordered ledger seq. So ``admit`` first stages
the message durably in the take's store (the Core's inbound stage, ``SYSTEM_SPACE``, unobserved:
no ledger entry, no tap row, no space version), and only then answers. The ledger append, which
assigns the seq, still happens at the canonical step; the stage entry is released after it. A
failed record keeps the message staged and retries it; a stop or crash before the flush leaves it
staged, and the next sequencer over the same store recovers it (dedupe on the ledger makes a
record-then-crash-before-release harmless).
"""

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

from ppma.storage.ports.read import EventLedgerReader
from ppma_contracts.envelope import Message

logger = logging.getLogger(__name__)

Record = Callable[[str, Message], Awaitable[object]]
"""Records one message in a space and routes it (the doorbell's immediate path)."""

RecordBatch = Callable[[str, Sequence[Message]], Awaitable[object]]
"""Records a canonical-ordered batch in a space and routes each of its messages (PPMA#168)."""

RECORD_ATTEMPTS = 3
"""Attempts to record a staged message before leaving it staged for recovery."""


class BatchRecordFailed(Exception):
    """A message in a batch could not be recorded; ``recorded`` are the ids recorded first.

    The sequencer releases those ids from the stage and re-holds the rest, so a mid-batch failure
    keeps the not-yet-recorded messages in canonical order (PPMA#168).
    """

    def __init__(self, recorded: tuple[str, ...], cause: BaseException) -> None:
        self.recorded = recorded
        self.__cause__ = cause
        super().__init__(str(cause))


class InboundStage(Protocol):
    """Durable staging for accepted, not yet recorded messages (the Core implements it)."""

    async def hold_inbound(self, message: Message, arrival: int) -> bool: ...

    async def release_inbound(self, space: str, message_id: str) -> None: ...

    async def held_inbound(self) -> list[tuple[int, Message]]: ...


@dataclass(frozen=True, slots=True)
class _Held:
    space: str
    message: Message
    since: float
    """Loop time it was staged or recovered; its hold deadline is ``since + max_hold``."""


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
    """Stages admitted messages durably and records them one per idle take, in canonical order."""

    def __init__(
        self,
        ledger: EventLedgerReader,
        stage: InboundStage,
        record: Record,
        idle: Callable[[], bool],
        *,
        quiet: float,
        max_hold: float = 60.0,
        batch_size: int = 1,
        record_batch: RecordBatch | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError(f"batch_size must be at least 1, got {batch_size!r}")
        if batch_size > 1 and record_batch is None:
            raise ValueError("batch_size > 1 requires a record_batch callable")
        self._ledger = ledger
        self._stage = stage
        self._record = record
        self._record_batch = record_batch
        self._batch_size = batch_size
        self._idle = idle
        self._quiet = quiet
        self._max_hold = max_hold
        self._held: list[_Held] = []
        self._reserved: set[str] = set()
        self._failures: dict[str, int] = {}
        self._stranded: set[str] = set()
        self._arrivals = 0
        self._last = float("-inf")
        self._progress = float("-inf")
        self._arrived = asyncio.Event()
        self._recording = False
        self._draining = 0
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Recover messages a previous run staged but never recorded, then start flushing."""
        for arrival, message in await self._stage.held_inbound():
            self._arrivals = max(self._arrivals, arrival + 1)
            if await self._ledger.get(message.space, message.id) is not None:
                await self._stage.release_inbound(message.space, message.id)
                continue
            self._reserved.add(message.id)
            self._held.append(_Held(message.space, message, asyncio.get_running_loop().time()))
        if self._held:
            self._last = asyncio.get_running_loop().time()
            self._arrived.set()
        self._task = asyncio.create_task(self._run(), name="inbound-sequencer")

    async def stop(self) -> None:
        """Stop flushing; staged messages stay staged in the store of the take being stopped."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    @property
    def stranded(self) -> int:
        """Messages accepted but never recorded: they stay staged for recovery after repeated
        failures, so a settled take that has any holds an incomplete ledger."""
        return len(self._stranded)

    @contextmanager
    def draining(self) -> Iterator[None]:
        """While open, held messages are recorded without waiting for the quiet window.

        A caller that knows everything it sent is admitted (it holds the 202s) has no need to
        guess whether more is on its way; ``busy`` then reports only held and recording work.
        """
        self._draining += 1
        try:
            yield
        finally:
            self._draining -= 1

    @property
    def busy(self) -> bool:
        """Whether messages are held or being recorded, or one arrived within the quiet window."""
        recent = not self._draining and asyncio.get_running_loop().time() - self._last < self._quiet
        return bool(self._held) or self._recording or recent

    async def admit(self, space: str, message: Message) -> bool:
        """Stage ``message`` durably for the next batch; ``False`` if it is a duplicate."""
        if message.id in self._reserved:
            return False
        self._reserved.add(message.id)
        arrival = self._arrivals
        self._arrivals += 1
        try:
            fresh = await self._ledger.get(space, message.id) is None and (
                await self._stage.hold_inbound(message, arrival)
            )
        except BaseException:
            self._reserved.discard(message.id)
            raise
        if not fresh:
            self._reserved.discard(message.id)
            return False
        self._last = asyncio.get_running_loop().time()
        self._held.append(_Held(space, message, self._last))
        self._arrived.set()
        return True

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await self._arrived.wait()
            if not self._held:
                self._arrived.clear()
                continue
            while True:
                await asyncio.sleep(min(self._quiet / 4, 0.005))
                now = loop.time()
                # The hold deadline comes first: continuous inbound traffic never leaves a quiet
                # window, and must not hold the oldest message past ``max_hold`` either.
                # A deep backlog (a history import) legitimately waits its turn: the hold is
                # measured from the later of the message's arrival and the last record, so only
                # a take that has made no progress for ``max_hold`` is forced.
                stalled = now - max(min(held.since for held in self._held), self._progress)
                if stalled >= self._max_hold:
                    logger.warning("inbound message held %.1fs without a quiet, idle take", stalled)
                    break
                if now - self._last < self._quiet and not self._draining:
                    continue
                if self._idle():
                    break
            batch = self._select_batch()
            for held in batch:
                self._held.remove(held)
            self._recording = True
            try:
                await self._flush_batch(batch)
            finally:
                self._recording = False
                self._progress = loop.time()
                if not self._held:
                    self._arrived.clear()

    def _select_batch(self) -> list[_Held]:
        """The canonical first held message plus same-space non-``user.*`` messages up to the size.

        With ``batch_size`` 1 this is exactly the historical single-message flush. A ``user.*``
        message is always flushed alone, as today, because a user is waiting.
        """
        ordered = canonical(self._held)
        first = ordered[0]
        if self._batch_size <= 1 or first.message.type.startswith("user."):
            return [first]
        batch = [first]
        for held in ordered[1:]:
            if len(batch) >= self._batch_size:
                break
            if held.space != first.space or held.message.type.startswith("user."):
                continue
            batch.append(held)
        return batch

    async def _flush_batch(self, batch: list[_Held]) -> None:
        """Record a batch, releasing each recorded message; re-hold the rest on a failure."""
        if len(batch) == 1 or self._record_batch is None:
            await self._flush(batch[0])
            return
        space = batch[0].space
        error: BaseException | None = None
        try:
            await self._record_batch(space, [held.message for held in batch])
        except BatchRecordFailed as failed:
            done = set(failed.recorded)
            error = failed.__cause__ or failed
        except Exception as exc:
            done = set()
            error = exc
        else:
            done = {held.message.id for held in batch}
        for held in batch:
            if held.message.id not in done:
                continue
            await self._stage.release_inbound(space, held.message.id)
            self._failures.pop(held.message.id, None)
            self._reserved.discard(held.message.id)
        requeue: list[_Held] = []
        for held in batch:
            if held.message.id in done:
                continue
            message = held.message
            failures = self._failures.get(message.id, 0) + 1
            if failures < RECORD_ATTEMPTS:
                self._failures[message.id] = failures
                logger.error(
                    "recording inbound message %s failed; retrying",
                    message.id,
                    exc_info=error,
                )
                requeue.append(held)
                continue
            logger.error(
                "recording inbound message %s failed %d times; it stays staged for recovery",
                message.id,
                failures,
                exc_info=error,
            )
            self._stranded.add(message.id)
            self._failures.pop(message.id, None)
            self._reserved.discard(message.id)
        self._held[0:0] = requeue  # canonical order holds

    async def _flush(self, held: _Held) -> None:
        """Record one staged message, then release it; on failure keep it staged and retry."""
        message = held.message
        try:
            await self._record(held.space, message)
            await self._stage.release_inbound(held.space, message.id)
        except Exception:
            failures = self._failures.get(message.id, 0) + 1
            if failures < RECORD_ATTEMPTS:
                self._failures[message.id] = failures
                logger.exception("recording inbound message %s failed; retrying", message.id)
                self._held.insert(0, held)  # still first of its app: canonical order holds
                return
            logger.exception(
                "recording inbound message %s failed %d times; it stays staged for recovery",
                message.id,
                failures,
            )
            self._stranded.add(message.id)
        self._failures.pop(message.id, None)
        self._reserved.discard(message.id)
