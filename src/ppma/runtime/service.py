"""Runtime composition: doorbell, router, lanes, delivery, dispatches, converse
(ARCHITECTURE.md §2).

Builds the three lanes, wires their shared handler to ``core.handle`` plus lifecycle execution
(a DISPATCH decision launches ``DispatchRunner.start_dispatch`` as a background task), and
exposes the
doorbell and delivery streams plus converse streaming. The Runtime executes routing and lifecycle
only — it never decides domain truth and never commits state.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core import records
from ppma.core.commit import CONVERSE_TURN
from ppma.core.core import Core, Handled
from ppma.core.decisions import DecisionKind
from ppma.core.triggers import (
    BACKGROUND,
    DISPATCHES,
    INTERACTIVE,
    SURFACE_TRIGGER_PREFIXES,
    EventTrigger,
    Profile,
    SurfaceChangedTrigger,
    TimerTrigger,
    Trigger,
    UserMessageTrigger,
)
from ppma.hyper_agent.ports.harness import Harness
from ppma.missions.sandbox import Sandbox
from ppma.runtime.delivery import Delivery
from ppma.runtime.demo.activity import DemoActivity
from ppma.runtime.demo.owed import OwedAnswers
from ppma.runtime.dispatches import DispatchRunner
from ppma.runtime.ingress.doorbell import Doorbell
from ppma.runtime.ingress.router import Routing
from ppma.runtime.ingress.sequencer import InboundSequencer
from ppma.runtime.lanes import (
    DEFAULT_RETRY,
    Lane,
    LaneItem,
    Lanes,
    RetryCallback,
    RetryPolicy,
)
from ppma.runtime.timers.activation import ExpiryTimers, Sleeper, default_sleep
from ppma.runtime.timers.scheduler import MAX_TRANSIENT_REFIRES, Scheduler
from ppma.storage.ports.read import EventLedgerReader, StateReader
from ppma_contracts.converse import (
    ConverseDelta,
    ConverseDone,
    ConverseError,
    ConverseFrame,
    ConverseRequest,
)
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

logger = logging.getLogger(__name__)

_UNKNOWN_APP_VERSION = "0.0.0"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _causes(trigger: Trigger) -> tuple[str, ...]:
    """The cause ids under which intake recorded a trigger's surface change for review.

    A batched ``EventTrigger`` names its whole batch, so the first member's action pass can review
    everything the batch produced and the later members find it reviewed (PPMA#168).
    """
    if isinstance(trigger, EventTrigger):
        return tuple(message.id for message in trigger.batch) or (trigger.message.id,)
    if isinstance(trigger, TimerTrigger):
        return (f"timer:{trigger.timer_id}",)
    return ()


def _observe[T](call: Callable[[], T]) -> T | None:
    """Run one diagnostic activity-board call; a failure is logged, never raised into the lane."""
    try:
        return call()
    except Exception:
        logger.warning("demo activity board failed; processing continues", exc_info=True)
        return None


class Runtime:
    """Wires the doorbell, router, lanes, delivery, expiry timers and dispatch runner together.

    ``expiry_grace`` is added to each issued command's deadline before its expiry timer fires
    (ADR-0011); ``clock`` and ``sleep`` are injectable so tests can shorten the wait.
    ``retry_sleep`` waits out a lane's transient-failure backoff on wall time, deliberately
    separate from the domain/demo clock ``sleep`` (PPMA#140).
    """

    def __init__(
        self,
        core: Core,
        router: Routing,
        ledger: EventLedgerReader,
        harness: Harness,
        sandbox: Sandbox,
        *,
        expiry_grace: timedelta = timedelta(seconds=60),
        clock: Callable[[], datetime] = _utcnow,
        sleep: Sleeper = default_sleep,
        retry_sleep: Sleeper = default_sleep,
        state: StateReader | None = None,
        recovery_spaces: tuple[str, ...] = ("demo",),
        close: tuple[Callable[[], Awaitable[None]], ...] = (),
        inbound_quiet: float | None = None,
        inbound_max_hold: float = 60.0,
        intake_batch_size: int = 1,
        parked: Callable[[asyncio.Task[Any]], bool] = lambda task: False,
        retry: RetryPolicy = DEFAULT_RETRY,
        activity: DemoActivity | None = None,
    ) -> None:
        self._core = core
        self._router = router
        self._harness = harness
        self._sandbox = sandbox
        self._clock = clock
        self._tasks: set[asyncio.Task[None]] = set()
        self._state = state
        self.activity = activity
        self._recovery_spaces = recovery_spaces
        self._close = close
        self._scheduler = (
            Scheduler(state, clock=clock, sleep=sleep, submit=self._submit_timer_trigger)
            if state is not None
            else None
        )

        lanes: dict[str, Lane] = {
            INTERACTIVE.name: Lane(
                INTERACTIVE.name,
                INTERACTIVE,
                4,
                self._handle,
                on_failure=self._record_failure,
                retry=retry,
                retry_sleep=retry_sleep,
                on_retry=self._retry_notice(INTERACTIVE.name),
                on_retry_end=self._retry_clear if activity is not None else None,
            ),
            BACKGROUND.name: Lane(
                BACKGROUND.name,
                BACKGROUND,
                2,
                self._handle,
                on_failure=self._record_failure,
                retry=retry,
                retry_sleep=retry_sleep,
                on_retry=self._retry_notice(BACKGROUND.name),
                on_retry_end=self._retry_clear if activity is not None else None,
            ),
            DISPATCHES.name: Lane(
                DISPATCHES.name,
                DISPATCHES,
                1,
                self._handle,
                on_failure=self._record_failure,
                retry=retry,
                retry_sleep=retry_sleep,
                on_retry=self._retry_notice(DISPATCHES.name),
                on_retry_end=self._retry_clear if activity is not None else None,
            ),
        }
        self._lanes: Lanes = lanes
        self._dispatches = DispatchRunner(core, harness, sandbox, lanes, clock=clock, sleep=sleep)
        self._timers = ExpiryTimers(
            grace=expiry_grace, clock=clock, sleep=sleep, submit=self._submit_timer_trigger
        )
        self.doorbell = Doorbell(core, router, lanes)
        self.delivery = Delivery(ledger)
        # Demo profile: record concurrent app messages in a deterministic order (plan §9).
        self._sequencer = (
            InboundSequencer(
                ledger,
                core,
                self.doorbell.record,
                lambda: not self._working(parked),
                quiet=inbound_quiet,
                max_hold=inbound_max_hold,
                batch_size=intake_batch_size,
                record_batch=self.doorbell.record_batch,
            )
            if inbound_quiet is not None
            else None
        )
        self.doorbell.sequencer = self._sequencer
        self._owed: OwedAnswers | None = None

    def _retry_notice(self, lane_name: str) -> RetryCallback | None:
        """A lane's retry callback into the demo board, or ``None`` when no board is wired.

        Wrapped in ``_observe`` so a broken diagnostic board never breaks a lane (PPMA#202).
        """
        board = self.activity
        if board is None:
            return None

        def on_retry(
            trigger: Trigger,
            attempt: int,
            max_attempts: int,
            delay: float,
            exc: BaseException,
        ) -> None:
            _observe(lambda: board.retrying(trigger, lane_name, attempt, max_attempts, delay, exc))

        return on_retry

    def _retry_clear(self, trigger: Trigger) -> None:
        """Clear a lane's retry entry on the demo board once its backoff wait elapsed."""
        board = self.activity
        if board is None:
            return
        _observe(lambda: board.retry_done(trigger))

    async def start(self) -> None:
        """Start every lane's worker pool.

        The Core goes first: it rebuilds the in-memory flags the router reads (an open import
        session) and seeds its configured plug-ins before any message can be routed, on every
        generation (a demo reset builds a new Core over a fresh store).
        """
        await self._core.start()
        self.delivery.open()
        for lane in self._lanes.values():
            await lane.start()
        if self._sequencer is not None:
            await self._sequencer.start()
        if self._scheduler is not None and self._state is not None:
            # v0 marks every space it commits to (``spaces/`` in SYSTEM_SPACE); the legacy
            # demo profile recovers its fixed demo space as before.
            spaces = list(self._recovery_spaces)
            marked = await self._state.list(records.SYSTEM_SPACE, prefix=records.SPACES_PREFIX)
            for record in marked:
                space = record.key.removeprefix(records.SPACES_PREFIX)
                if space not in spaces:
                    spaces.append(space)
            for space in spaces:
                await self._scheduler.refresh(space)
                hubs = await self._state.list(space, prefix="surface/hubs/")
                # v0 wakes are state: a wake record left behind by a crash is re-queued here.
                wakes = await self._state.list(space, prefix="surface/wake/")
                pending = (*hubs, *wakes)
                if pending:
                    self._lanes[BACKGROUND.name].submit_detached(
                        LaneItem(
                            trigger=SurfaceChangedTrigger(
                                space,
                                tuple(record.key for record in pending),
                                self._clock(),
                                await self._state.version(space),
                            )
                        )
                    )

    def attach_owed(self, owed: OwedAnswers) -> None:
        """Make held work and clock steps wait for the answers apps owe (demo profile)."""
        self._owed = owed
        self.doorbell.on_outcome = owed.answered

    @property
    def stranded(self) -> int:
        """Accepted messages that could not be recorded and stay staged (demo profile)."""
        return 0 if self._sequencer is None else self._sequencer.stranded

    def draining(self) -> AbstractContextManager[None]:
        """A scope in which held inbound messages are recorded without a quiet window."""
        return nullcontext() if self._sequencer is None else self._sequencer.draining()

    def busy(self, parked: Callable[[asyncio.Task[Any]], bool]) -> bool:
        """Whether inbound is held, or lane work or a tracked task is outstanding and unparked."""
        held = self._sequencer is not None and self._sequencer.busy
        return held or self._working(parked)

    def _working(self, parked: Callable[[asyncio.Task[Any]], bool]) -> bool:
        """Whether lane work or a tracked task is outstanding and not parked on the clock."""
        tasks = (*self._tasks, *(self._scheduler.tasks() if self._scheduler else ()))
        if self._owed is not None and self._owed.count() > 0:
            return True
        return any(lane.busy for lane in self._lanes.values()) or any(
            not task.done() and not parked(task) for task in tasks
        )

    async def stop(self) -> None:
        """Stop every lane's worker pool, then cancel and await any outstanding dispatch tasks."""
        self.delivery.close()
        if self._sequencer is not None:
            await self._sequencer.stop()
        if self._scheduler is not None:
            await self._scheduler.stop()
        for lane in self._lanes.values():
            await lane.stop()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for close in self._close:
            await close()

    async def _handle(
        self,
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        board = self.activity
        activity = _observe(lambda: board.start(trigger, profile.name)) if board else None
        try:
            handled = await self._core.handle(trigger, profile, on_delta=on_delta)
        except BaseException:
            if board is not None and activity is not None:
                _observe(lambda: board.finish(activity, None))
            raise
        if board is not None and activity is not None:
            _observe(lambda: board.finish(activity, handled))
        if handled.decision.dispatch is not None and handled.dispatch_id is not None:
            task = asyncio.create_task(
                self._dispatches.start_dispatch(
                    trigger.space, handled.decision, handled.dispatch_id
                )
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        self._schedule_command_expiries(trigger.space, handled)
        if self._scheduler is not None:
            await self._scheduler.refresh(trigger.space)
            if not isinstance(trigger, SurfaceChangedTrigger):
                changed = tuple(
                    delta.key
                    for delta in handled.decision.deltas
                    if delta.key.startswith(SURFACE_TRIGGER_PREFIXES)
                )
                if (
                    isinstance(trigger, TimerTrigger)
                    and trigger.payload.get("timer_key")
                    and trigger.payload.get("kind") == "hub_action"
                    and handled.decision.kind is not DecisionKind.NOOP  # a stale timer is NOOP
                ):
                    changed = (*changed, str(trigger.payload["timer_key"]))
                if changed:
                    lane = self._lanes.get(profile.name, self._lanes[BACKGROUND.name])
                    lane.submit_detached(
                        LaneItem(
                            trigger=SurfaceChangedTrigger(
                                trigger.space,
                                changed,
                                self._clock(),
                                handled.applied.version,
                                _causes(trigger),
                            )
                        )
                    )
        return handled

    async def _record_failure(self, item: LaneItem, error: BaseException, transient: bool) -> None:
        """Record a trigger whose handling failed for good; re-arm or fail a timer (PPMA#109).

        Transient failures were already retried in the lane, so reaching here means the retries
        were exhausted (transient) or the failure was permanent. Either way the failure is
        committed through the Core — never a silent drop. A committed timer is re-armed when the
        failure was transient (the Core leaves it pending; the scheduler's ``refresh`` re-arms it
        after a grace) and marked ``failed`` when permanent.
        """
        trigger = item.trigger
        reason = f"{type(error).__name__}: {error}"
        permanent = not transient
        if transient and self._scheduler is not None and isinstance(trigger, TimerTrigger):
            # Re-arming is bounded: past the cap the failure is final and the timer is marked
            # failed, so a persistent outage cannot re-fire it on every clock move.
            key = trigger.payload.get("timer_key")
            version = trigger.payload.get("timer_version")
            if isinstance(key, str) and isinstance(version, int):
                count = self._scheduler.note_transient_failure(trigger.space, key, version)
                if count > MAX_TRANSIENT_REFIRES:
                    permanent = True
                    reason = f"{reason} (gave up after {count} transient failures)"
        try:
            await self._core.record_failure(trigger, reason, permanent=permanent)
        except Exception:
            logger.exception("could not record a failed trigger %r", trigger)
        if self._scheduler is not None and isinstance(trigger, TimerTrigger):
            await self._scheduler.refresh(trigger.space)

    def _schedule_command_expiries(self, space: str, handled: Handled) -> None:
        """Schedule one expiry timer per issued command (ADR-0011).

        ``handled.applied.commands`` holds the committed ledger entries aligned 1:1 with
        ``handled.decision.commands``; each entry's message id is the command id the timer keys on.
        """
        committed = {delta.key for delta in handled.decision.deltas}
        for draft, entry in zip(handled.decision.commands, handled.applied.commands, strict=True):
            if draft.expires_at is None:
                continue
            command_id = entry.message.id
            if f"scheduler/timers/expiry:{command_id}" in committed:
                continue  # v0 commits the expiry as a durable timer (plan §9.2)
            task = asyncio.create_task(
                self._timers.run(space, command_id, draft.expires_at),
                name=f"expiry:{command_id}",
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _submit_timer_trigger(self, trigger: TimerTrigger) -> None:
        self._lanes[BACKGROUND.name].submit_detached(LaneItem(trigger=trigger))

    def converse(self, space: str, request: ConverseRequest) -> AsyncIterator[ConverseFrame]:
        """Stream a converse turn as ``converse.delta`` frames and a terminal frame."""
        return self._stream_converse(space, request)

    async def _stream_converse(
        self, space: str, request: ConverseRequest
    ) -> AsyncIterator[ConverseFrame]:
        correlation_id = request.correlation_id or new_ulid()
        turn = Message(
            id=new_ulid(),
            kind=Kind.EVENT,
            type=CONVERSE_TURN,
            space=space,
            source=Source(app=request.app, app_version=_UNKNOWN_APP_VERSION),
            occurred_at=self._clock(),
            correlation_id=correlation_id,
            payload={"role": "user", "text": request.text},
        )
        await self._core.ingest(turn)

        queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def on_delta(chunk: str) -> None:
            await queue.put(chunk)

        future = self._lanes[INTERACTIVE.name].submit(
            LaneItem(
                trigger=UserMessageTrigger(
                    space=space,
                    turn_id=turn.id,
                    request=request.model_copy(update={"correlation_id": correlation_id}),
                ),
                on_delta=on_delta,
            )
        )

        result: Handled | None = None
        error: Exception | None = None

        async def finish() -> None:
            nonlocal result, error
            try:
                result = await future
            except Exception as exc:
                error = exc
            finally:
                await queue.put(None)

        finisher = asyncio.create_task(finish())
        try:
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                yield ConverseDelta(text=chunk)
        finally:
            await finisher

        if error is not None:
            yield ConverseError(detail=f"{type(error).__name__}: {error}")
            return
        assert result is not None
        yield ConverseDone(decision_id=result.decision.decision_id, correlation_id=correlation_id)
