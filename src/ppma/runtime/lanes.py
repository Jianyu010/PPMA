"""Runtime lanes: per-lane queues with worker pools (ARCHITECTURE.md §2, 01; ADR-0009).

Each lane owns an ``asyncio.Queue`` and a fixed number of worker tasks that apply the lane's
profile and handler to submitted items. ``interactive``, ``background`` and ``dispatches`` differ
in profile and concurrency; new kinds of work add a lane, never a new reasoning path. A handler
failure fails that item's future and is logged, and the worker keeps running.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from ppma.epistemic.core import Handled
from ppma.epistemic.triggers import Profile, Trigger

logger = logging.getLogger(__name__)

Handler = Callable[[Trigger, Profile, Callable[[str], Awaitable[None]] | None], Awaitable[Handled]]


def _retrieve_outcome(future: asyncio.Future[Handled]) -> None:
    """Consume a finished future's outcome so asyncio never logs it as never retrieved.

    Fire-and-forget submits never await their future, so a failed handler would otherwise leave an
    un-retrieved exception behind and asyncio would emit ``Future exception was never retrieved``.
    The worker has already logged the failure; this callback only retrieves (never re-raises) it.
    """

    if not future.cancelled():
        future.exception()


@dataclass(frozen=True, slots=True)
class LaneItem:
    """One queued unit of work: a trigger plus an optional streamed-reply callback."""

    trigger: Trigger
    on_delta: Callable[[str], Awaitable[None]] | None = None


class Lane:
    """A bound queue of ``LaneItem``s processed by ``concurrency`` workers under ``profile``."""

    def __init__(self, name: str, profile: Profile, concurrency: int, handler: Handler) -> None:
        self._name = name
        self._profile = profile
        self._concurrency = concurrency
        self._handler = handler
        self._queue: asyncio.Queue[tuple[LaneItem, asyncio.Future[Handled]]] = asyncio.Queue()
        self._workers: list[asyncio.Task[None]] = []
        self._pending: set[asyncio.Future[Handled]] = set()

    async def start(self) -> None:
        """Spawn the worker pool."""
        for _ in range(self._concurrency):
            self._workers.append(asyncio.create_task(self._worker(), name=f"lane:{self._name}"))

    def submit(self, item: LaneItem) -> asyncio.Future[Handled]:
        """Queue ``item`` and return the future the worker will settle with the ``Handled``."""
        future: asyncio.Future[Handled] = asyncio.get_running_loop().create_future()
        self._pending.add(future)
        future.add_done_callback(self._pending.discard)
        self._queue.put_nowait((item, future))
        return future

    @property
    def busy(self) -> bool:
        """Whether any submitted item is still queued or being handled."""
        return any(not future.done() for future in self._pending)

    def submit_detached(self, item: LaneItem) -> None:
        """Queue ``item`` fire-and-forget; the worker logs failures, so consume the outcome."""
        future = self.submit(item)
        future.add_done_callback(_retrieve_outcome)

    async def stop(self) -> None:
        """Cancel the workers, then cancel every unsettled future (queued or in-flight).

        A worker cancelled mid-handler leaves its future pending; a caller awaiting that future
        (e.g. converse) would otherwise hang forever. Cancelling the leftover futures makes stop
        settle them all.
        """
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        for future in list(self._pending):
            if not future.done():
                future.cancel()
        self._pending.clear()

    async def _worker(self) -> None:
        while True:
            item, future = await self._queue.get()
            try:
                try:
                    result = await self._handler(item.trigger, self._profile, item.on_delta)
                except Exception as exc:
                    logger.exception("lane %s handler failed", self._name)
                    if not future.done():
                        future.set_exception(exc)
                else:
                    if not future.done():
                        future.set_result(result)
            finally:
                self._queue.task_done()


Lanes = Mapping[str, Lane]
"""The lanes a Runtime owns, keyed by name (``interactive``, ``background``, ``dispatches``)."""
