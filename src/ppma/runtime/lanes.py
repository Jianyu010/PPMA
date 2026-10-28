"""Runtime lanes: per-lane queues with worker pools (ARCHITECTURE.md §2, 01; ADR-0009).

Each lane owns an ``asyncio.Queue`` and a fixed number of worker tasks that apply the lane's
profile and handler to submitted items. ``interactive``, ``background`` and ``dispatches`` differ
in profile and concurrency; new kinds of work add a lane, never a new reasoning path.

Failure semantics (PPMA#109): the lane's handler is retried with bounded exponential backoff when
it raises a **transient** south-port failure (``TransientInferenceError``; timeouts, 429s, dropped
connections). Backoff waits on wall time (``retry_sleep``, ``asyncio.sleep`` by default), never the
domain clock a test may freeze, so a retry is never stranded. An attempt that has already forwarded
a reply delta is never retried — streaming a prefix twice would corrupt the client's reply. Any
other failure is **permanent**. Once retries are exhausted the lane reports the failure to its
``on_failure`` handler — the Runtime records it through the Core — and settles the item's future
with the exception. A trigger failure is therefore never a silent drop.

This is the trigger-level retry. One engine call is retried by HyperAgent's call policy
(ADR-0028 §6), so a transient failure reaches the lane only once that policy has given up; with
a live agent the lane then tries once more (``bootstrap.LLM_LANE_RETRY``).
"""

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
from time import monotonic

from ppma.common.profiling import (
    NO_PROFILING,
    UNKNOWN_TRIGGER_KIND,
    Component,
    ProfilingWiring,
    QueueHandle,
)
from ppma.core.core import Handled
from ppma.core.triggers import (
    ContinuationTrigger,
    DispatchResultTrigger,
    EventTrigger,
    MissionMessageTrigger,
    Profile,
    SurfaceChangedTrigger,
    TimerTrigger,
    Trigger,
    UserMessageTrigger,
)
from ppma.hyper_agent.ports.errors import is_transient
from ppma.runtime.timers.activation import Sleeper, default_sleep

logger = logging.getLogger(__name__)

Handler = Callable[[Trigger, Profile, Callable[[str], Awaitable[None]] | None], Awaitable[Handled]]


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded exponential backoff for one lane item.

    ``max_attempts`` counts the first try; ``delay(attempt)`` is ``base_delay * 2**(attempt-1)``.
    """

    max_attempts: int = 3
    base_delay: float = 0.5

    def delay(self, attempt: int) -> float:
        """Seconds to wait before the ``attempt + 1``-th try."""
        return self.base_delay * (2.0 ** (attempt - 1))


DEFAULT_RETRY = RetryPolicy()
"""The backoff used by the Runtime's lanes when none is given."""

FailureHandler = Callable[["LaneItem", BaseException, bool], Awaitable[None]]
"""Called after retries are exhausted with ``(item, error, transient)``; records the failure."""

RetryCallback = Callable[[Trigger, int, int, float, BaseException], None]
"""Called ``(trigger, attempt, max_attempts, delay_seconds, error)`` just before a backoff sleep."""

RetryEndCallback = Callable[[Trigger], None]
"""Called with the trigger right after a backoff sleep, before the next attempt."""


def _retrieve_outcome(future: asyncio.Future[Handled]) -> None:
    """Consume a finished future's outcome so asyncio never logs it as never retrieved.

    Fire-and-forget submits never await their future, so a failed handler would otherwise leave an
    un-retrieved exception behind and asyncio would emit ``Future exception was never retrieved``.
    The worker has already logged the failure; this callback only retrieves (never re-raises) it.
    """

    if not future.cancelled():
        future.exception()


def _trigger_token(trigger: Trigger) -> str | None:
    """Hash direct-trigger ids only; a Commander wake may coalesce several requests."""
    if isinstance(trigger, SurfaceChangedTrigger):
        # A single entry in 'causes' is not an exclusive origin: pending wake
        # records may coalesce after this trigger was submitted.
        return None
    raw: str | None = None
    if isinstance(trigger, EventTrigger):
        raw = str(trigger.message.id)
    elif isinstance(trigger, UserMessageTrigger):
        raw = trigger.turn_id
    elif isinstance(trigger, TimerTrigger):
        raw = trigger.timer_id
    elif isinstance(trigger, DispatchResultTrigger):
        raw = trigger.dispatch_id
    elif isinstance(trigger, ContinuationTrigger):
        # The rest of one event's ingestion: the event id is what the reader needs to find the
        # user's message the early response already answered (#1838).
        raw = trigger.event_id
    elif isinstance(trigger, MissionMessageTrigger):
        raw = trigger.message.message_id
    return sha256(raw.encode("utf-8")).hexdigest()[:16] if raw is not None else None


def _trigger_kind(trigger: Trigger) -> str:
    """Which member of the profiler's closed vocabulary this trigger is (#1839).

    A subclass nothing maps is ``unknown`` rather than absent: a new trigger type then shows up in
    the log as a name worth adding, instead of as a trace that cannot say what started it.
    """
    if isinstance(trigger, EventTrigger):
        return "event"
    if isinstance(trigger, UserMessageTrigger):
        return "user_message"
    if isinstance(trigger, TimerTrigger):
        return "timer"
    if isinstance(trigger, DispatchResultTrigger):
        return "dispatch_result"
    if isinstance(trigger, SurfaceChangedTrigger):
        return "surface_change"
    if isinstance(trigger, ContinuationTrigger):
        return "continuation"
    if isinstance(trigger, MissionMessageTrigger):
        return "mission_message"
    return UNKNOWN_TRIGGER_KIND


def _cause_count(trigger: Trigger) -> int | None:
    """How many cause ids a wake carries; ``None`` for a trigger that is not a wake.

    Zero is a real answer: a wake that names no cause reviews every unreviewed change. That is a
    recovery wake, but also a wake derived from a trigger whose change has no ledger id to name (a
    converse turn, a mission message), so the count says how many were *named*, not how many were
    merged into this pass.
    """
    return len(trigger.causes) if isinstance(trigger, SurfaceChangedTrigger) else None


def _diagnosed[T](call: Callable[[], T]) -> T | None:
    """Run one diagnostic derivation; a broken one reports ``None`` instead of raising."""
    try:
        return call()
    except Exception:
        return None


def _diagnostic_trace(trigger: Trigger) -> tuple[str | None, str, int | None]:
    """The trigger's trace diagnostics: a broken one never strands the already-dequeued work.

    Each value is derived on its own: only the token can fail (it encodes an id), so a broken id
    must not relabel a perfectly known trigger as ``unknown`` or drop its cause count.
    """
    return (
        _diagnosed(lambda: _trigger_token(trigger)),
        _diagnosed(lambda: _trigger_kind(trigger)) or UNKNOWN_TRIGGER_KIND,
        _diagnosed(lambda: _cause_count(trigger)),
    )


@dataclass(frozen=True, slots=True)
class LaneItem:
    """One queued unit of work: a trigger plus an optional streamed-reply callback.

    ``handle`` is filled in by the lane at submission time when profiling is on: a worker task
    outlives many submissions and cannot inherit the submitter's context, so the trace pointer
    travels *with the item* (#1530 §6). It is ``None`` when profiling is off, which is the only
    cost the queue pays for diagnostics.
    """

    trigger: Trigger
    on_delta: Callable[[str], Awaitable[None]] | None = None
    handle: QueueHandle | None = None


def _fair_key(trigger: Trigger) -> str:
    """The source app of an app event; every other trigger shares the ``""`` key.

    One app flooding the lane (``code.*`` PR/CI traffic, #1093) then takes turns with the others
    instead of delaying them.
    """
    if isinstance(trigger, EventTrigger):
        return trigger.message.source.app
    return ""


class _FairQueue[T]:
    """FIFO per key, round-robin across keys: a key with a deep backlog cannot starve the rest."""

    def __init__(self, key: Callable[[T], str]) -> None:
        self._key = key
        self._by_key: dict[str, deque[T]] = {}
        self._ring: deque[str] = deque()
        self._waiters: deque[asyncio.Future[None]] = deque()
        self._unfinished = 0

    def put_nowait(self, item: T) -> None:
        key = self._key(item)
        backlog = self._by_key.get(key)
        if backlog is None:
            backlog = self._by_key[key] = deque()
            self._ring.append(key)
        backlog.append(item)
        self._unfinished += 1
        self._wake_next()

    def _wake_next(self) -> None:
        """Wake the first getter still waiting, if any."""
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)
                break

    async def get(self) -> T:
        while not self._ring:
            waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            try:
                await waiter
            except BaseException:
                waiter.cancel()
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
                # As ``asyncio.Queue.get``: ``put_nowait`` may already have woken (and popped)
                # this getter; the item it was woken for is still queued, so pass the wakeup on
                # rather than strand it until the next put (#1115 F1).
                if self._ring and not waiter.cancelled():
                    self._wake_next()
                raise
        key = self._ring.popleft()
        backlog = self._by_key[key]
        item = backlog.popleft()
        if backlog:
            self._ring.append(key)
        else:
            del self._by_key[key]
        return item

    def task_done(self) -> None:
        self._unfinished -= 1


class Lane:
    """A bound queue of ``LaneItem``s processed by ``concurrency`` workers under ``profile``."""

    def __init__(
        self,
        name: str,
        profile: Profile,
        concurrency: int,
        handler: Handler,
        *,
        on_failure: FailureHandler | None = None,
        retry: RetryPolicy = DEFAULT_RETRY,
        retry_sleep: Sleeper = default_sleep,
        on_retry: RetryCallback | None = None,
        on_retry_end: RetryEndCallback | None = None,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        self._name = name
        self._profiler = profiling.profiler
        self._profile = profile
        self._concurrency = concurrency
        self._handler = handler
        self._on_failure = on_failure
        self._retry = retry
        self._sleep = retry_sleep
        self._on_retry = on_retry
        self._on_retry_end = on_retry_end
        self._queue = _FairQueue[tuple[LaneItem, asyncio.Future[Handled], float]](
            lambda entry: _fair_key(entry[0].trigger)
        )
        self._workers: list[asyncio.Task[None]] = []
        self._pending: set[asyncio.Future[Handled]] = set()
        self._handled = 0
        self._queued: set[asyncio.Future[Handled]] = set()

    async def start(self) -> None:
        """Spawn the worker pool."""
        for _ in range(self._concurrency):
            self._workers.append(asyncio.create_task(self._worker(), name=f"lane:{self._name}"))

    def submit(self, item: LaneItem) -> asyncio.Future[Handled]:
        """Queue ``item`` and return the future the worker will settle with the ``Handled``."""
        handle = self._profiler.enqueue()
        if handle is not None:
            # Only copy the frozen item when there is something to carry: the OFF path queues it.
            item = replace(item, handle=handle)
        future: asyncio.Future[Handled] = asyncio.get_running_loop().create_future()
        self._pending.add(future)
        future.add_done_callback(self._pending.discard)
        future.add_done_callback(self._count_handled)
        future.add_done_callback(self._queued.discard)
        self._queued.add(future)
        self._queue.put_nowait((item, future, monotonic()))
        return future

    def _count_handled(self, future: asyncio.Future[Handled]) -> None:
        # A failure or a cancellation is not progress: an outage settles items with errors.
        if not future.cancelled() and future.exception() is None:
            self._handled += 1

    @property
    def handled(self) -> int:
        """How many submitted items were handled: a rising count is a lane making progress."""
        return self._handled

    def queued(self, future: asyncio.Future[Handled]) -> bool:
        """Whether ``future``'s item still waits in the queue, no worker has taken it yet."""
        return future in self._queued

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

    async def _attempt(self, item: LaneItem) -> Handled:
        """Run the handler, retrying a transient failure with bounded exponential backoff.

        An attempt that has already forwarded a reply delta via ``item.on_delta`` is never retried:
        replaying the stream from the start would forward the prefix twice and corrupt the client's
        reply. Such a failure is treated as final and reported like any other exhausted failure.
        """
        attempt = 1
        while True:
            emitted = False

            async def on_delta(chunk: str) -> None:
                nonlocal emitted
                emitted = True
                if item.on_delta is not None:
                    await item.on_delta(chunk)

            callback = on_delta if item.on_delta is not None else None
            try:
                with self._profiler.span(
                    "runtime.attempt", component=Component.RUNTIME, attempt=attempt
                ):
                    return await self._handler(item.trigger, self._profile, callback)
            except Exception as exc:
                if emitted or not is_transient(exc) or attempt >= self._retry.max_attempts:
                    raise
                delay = self._retry.delay(attempt)
                logger.warning(
                    "lane %s handler transient failure (attempt %d/%d), retrying in %.2fs: %s",
                    self._name,
                    attempt,
                    self._retry.max_attempts,
                    delay,
                    exc,
                )
                if self._on_retry is not None:
                    self._on_retry(item.trigger, attempt, self._retry.max_attempts, delay, exc)
                with self._profiler.span(
                    "runtime.retry_wait", component=Component.RUNTIME, attempt=attempt
                ):
                    await self._sleep(delay)
                if self._on_retry_end is not None:
                    self._on_retry_end(item.trigger)
                attempt += 1

    def _log_dequeue(self, item: LaneItem, queued_at: float, token: str | None) -> None:
        """Record queue wait while keeping the diagnostic entirely failure-isolated."""
        try:
            wait_s = max(0.0, monotonic() - queued_at)
            if self._name == "interactive" or wait_s >= 1.0:
                logger.info(
                    "lane dequeued lane=%s trigger=%s token=%s wait_s=%.3f",
                    self._name,
                    type(item.trigger).__name__,
                    token or "none",
                    wait_s,
                )
        except Exception:
            # A failed diagnostic cannot strand the worker's already-dequeued future.
            return

    async def _worker(self) -> None:
        while True:
            item, future, queued_at = await self._queue.get()
            self._queued.discard(future)
            try:
                token, trigger_kind, cause_count = _diagnostic_trace(item.trigger)
                self._log_dequeue(item, queued_at, token)
                try:
                    # One bounded root per dequeued item, carrying this item's retries. The
                    # handle restores the submitter's trace when there was one, and the root
                    # joins it rather than opening a second one for the same work (#1530 §6).
                    with (
                        self._profiler.adopt(item.handle),
                        self._profiler.trace(
                            "runtime.accept",
                            trigger_token=token,
                            trigger_kind=trigger_kind,
                            cause_count=cause_count,
                        ),
                    ):
                        result = await self._attempt(item)
                except Exception as exc:
                    # Outside the scope on purpose: the trace saw the failure, so its summary
                    # reports ``error`` instead of a dishonest ``ok``.
                    logger.exception("lane %s handler failed", self._name)
                    await self._report_failure(item, exc)
                    if not future.done():
                        future.set_exception(exc)
                else:
                    if not future.done():
                        future.set_result(result)
            finally:
                self._queue.task_done()

    async def _report_failure(self, item: LaneItem, exc: BaseException) -> None:
        """Hand a permanently-failed item to the lane's failure handler, if it has one."""
        if self._on_failure is None:
            return
        try:
            await self._on_failure(item, exc, is_transient(exc))
        except Exception:
            logger.exception("lane %s failure handler failed", self._name)


Lanes = Mapping[str, Lane]
"""The lanes a Runtime owns, keyed by name (``interactive``, ``background``, ``dispatches``)."""
