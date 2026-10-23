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
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from ppma.common.mission_protocol import MissionInbox
from ppma.common.trace import TRACE_TOKEN
from ppma.core import records
from ppma.core.commander.wakes import WAKE_PREFIX
from ppma.core.commit import CONVERSE_TURN
from ppma.core.core import Core, Handled
from ppma.core.decisions import Refusal
from ppma.core.triggers import (
    BACKGROUND,
    DISPATCHES,
    INTERACTIVE,
    MISSIONS,
    RESPONSES,
    SURFACE_TRIGGER_PREFIXES,
    EventTrigger,
    Profile,
    SurfaceChangedTrigger,
    TimerTrigger,
    Trigger,
    UserMessageTrigger,
    is_model_free,
)
from ppma.hyper_agent.ports.errors import EngineUnavailableError
from ppma.hyper_agent.ports.harness import Harness
from ppma.missions.sandbox import Sandbox
from ppma.runtime.delivery import Delivery
from ppma.runtime.dispatches import DispatchRunner
from ppma.runtime.filter import IntakeFilters
from ppma.runtime.ingress.doorbell import Doorbell, MissionFanout
from ppma.runtime.ingress.router import Routing
from ppma.runtime.lanes import (
    DEFAULT_RETRY,
    Lane,
    LaneItem,
    Lanes,
    RetryCallback,
    RetryPolicy,
    _trigger_token,
)
from ppma.runtime.mission_bridge import LaneTriggerSink, build_mission_bridge
from ppma.runtime.mission_delivery import (
    MissionCommitter,
    MissionDelivery,
    build_mission_delivery,
)
from ppma.runtime.mission_registration import MissionRegistration
from ppma.runtime.observe.activity import ActivityBoard
from ppma.runtime.observe.liveness import Liveness
from ppma.runtime.observe.owed import OwedAnswers
from ppma.runtime.timers.activation import Sleeper, default_sleep
from ppma.runtime.timers.backup import BackupTimer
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

BACKGROUND_WORKERS = 4
"""The background lane's workers (#859): a plain app event's gate and extract run before the
space's ingest lock, so up to four intakes read their event at once (jurisdiction, commits and
every other lane stay as they were)."""

REREAD_BATCH = 25
"""Re-reads handed to the background lane per wave (#902): a large re-read stays behind no more
than one wave, so app events arriving during it still reach the workers promptly."""

REREAD_WAVE_TIMEOUT = 600.0
"""Seconds the background lane may go with nothing finishing before the drain stops pacing (#902):
a re-read parked on a disconnected engine must not hold the rest of the backlog as pending for
the whole outage, while a slow wave, or one queued behind live work that keeps finishing, is
waited for (#1131)."""

REREAD_MAX_WINDOWS = 6
"""Windows in a row a re-read wave a worker has taken may finish nothing while the lane handles
other work (#1131): past this it counts as parked anyway, so a wave stuck in its handler is handed
back too. A wave none of whose re-reads a worker has taken yet is starved, not stuck, and has no
such cap."""

_UNKNOWN_APP_VERSION = "0.0.0"

SETTLE_QUIET_CHECKS = 3
"""Consecutive idle checks ``settle`` needs before it calls the work settled."""

SETTLE_POLL_S = 0.005
"""Wall seconds between ``settle``'s checks."""

MISSION_DRAIN_RETRY_S = 1.0
"""Wall seconds the *first* failed mission drain pass waits before trying again (§15).

A failed pass leaves the records it never attempted still due, and ``next_due_at`` skips a due
time that has already passed, so those records contribute no timer at all. The retry is bounded
and short: most failures (a locked database, a restarting peer) clear on the next pass.
"""

MISSION_DRAIN_BACKOFF_MAX_S = 30.0
"""Ceiling of the mission drain's retry ladder, in wall seconds (§15).

A failure that survives every pass is not transient, so retrying it at a fixed rate would rebuild
the whole due set and log a traceback once a second for the rest of the process's life. The wait
therefore doubles per consecutive failure up to this ceiling, which still returns owed work within
half a minute of the cause clearing.
"""


MISSION_DRAIN_MAX_STEPS = 6
"""Doublings the mission drain ladder takes before it is pinned at its ceiling (§15).

``2.0 ** 1024`` raises :exc:`OverflowError`, so a streak long enough to overflow would kill the
drain from inside the very handler that keeps it alive, and :meth:`Runtime.stop` gathers the
fire-and-forget task with ``return_exceptions=True``, so the failure would be invisible. Six
doublings already exceed :data:`MISSION_DRAIN_BACKOFF_MAX_S`, so capping the exponent changes no
delay the ladder can reach.
"""


def _mission_drain_delay(failures: int) -> float:
    """Wall seconds to wait before the next drain pass after ``failures`` failures in a row (§15).

    The first rung is :data:`MISSION_DRAIN_RETRY_S`; each further consecutive failure doubles it,
    and :data:`MISSION_DRAIN_BACKOFF_MAX_S` caps the ladder. The exponent is capped as well, not
    just the product: an outage long enough to overflow the power would otherwise raise
    :exc:`OverflowError` out of this helper and stop the drain for good.
    """
    steps = min(max(0, failures - 1), MISSION_DRAIN_MAX_STEPS)
    return min(MISSION_DRAIN_RETRY_S * 2.0**steps, MISSION_DRAIN_BACKOFF_MAX_S)


def _log_drain_failure(what: str, error: BaseException, failures: int, delay: float) -> None:
    """Report a failed drain pass, keeping the traceback for the streak's first failure (§15).

    A persistent cause fails every pass, so a traceback each time repeats the same hundred lines
    once a second until it buries the rest of the log. The first failure of a streak names the bug;
    the ones after it only say it is still happening and how long the drain now waits.
    """
    if failures == 1:
        logger.warning("%s (%s); retrying in %gs", what, error, delay, exc_info=error)
    else:
        logger.warning("%s again (%d in a row: %s); retrying in %gs", what, failures, error, delay)


_REGISTRATION_ROUNDS = 64
"""Passes one space's registration drain may run back to back before yielding (§14.1).

One pass reads at most ``inputs.scan_room`` entries per route, so a backlog larger than that is
continued by the next pass in the same drain. The cursor advances by exactly what a pass read, so
the loop ends on its own; this bound only reports a cursor that fails to advance.

:data:`_REGISTRATION_STREAK` such bounds, in a row, is where the drain stops draining back to back
and paces itself: continuous work means either a backlog far past one batch (which a pause only
slows) or a pass that reports writing something it never advances past (a bug this loop must not
turn into an unpaced spin). The pause is long enough to cost nothing for the first case.
"""

_REGISTRATION_STREAK = 4
"""Registration bounds the drain continues back to back before it paces itself instead."""


@dataclass(frozen=True, slots=True)
class _Registered:
    """What one space's registration drain learned, for the pass that drives it."""

    left: bool
    """A pass hit :data:`_REGISTRATION_ROUNDS` with work still due."""
    delivered: bool
    """A pass committed a send intent, so the sender has work it has not been woken for."""


class _DrainPass(StrEnum):
    """What one space's drain pass left behind (§15)."""

    CLEAN = "clean"
    """Nothing is due now: the pass wrote everything the space owed."""

    PARKED = "parked"
    """Records are still due, but the pass wrote nothing for them.

    A clock that stepped backwards between ``due`` and the attempt is the one way this happens:
    the attempt finds its record not due yet and commits nothing. Nothing is broken, but the
    records are still owed, and a due moment already in the past contributes no deadline at all,
    so the drain has to come back on its own rather than wait for a doorbell that may never ring.
    """

    FAILED = "failed"
    """The pass raised: the streak was logged and the drain returns on the retry ladder."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _causes(trigger: Trigger) -> tuple[str, ...]:
    """The cause ids a ``SurfaceChangedTrigger`` carries: the event or timer that changed it."""
    if isinstance(trigger, EventTrigger):
        return (trigger.message.id,)
    if isinstance(trigger, TimerTrigger):
        return (f"timer:{trigger.timer_id}",)
    return ()


def _observe[T](call: Callable[[], T]) -> T | None:
    """Run one diagnostic activity-board call; a failure is logged, never raised into the lane."""
    try:
        return call()
    except Exception:
        logger.warning("activity board failed; processing continues", exc_info=True)
        return None


class Runtime:
    """Wires the doorbell, router, lanes, delivery, the scheduler and dispatch runner together.

    Every timer is committed state the scheduler reads back (command expiries, plan steps,
    ``until`` checks, import idle checks); ``clock`` and ``sleep`` are injectable so tests can
    shorten the wait.
    ``retry_sleep`` waits out a lane's transient-failure backoff, deliberately separate from the
    domain ``sleep`` (PPMA#140). ``parked`` says whether a tracked task is asleep until a deadline
    (``ParkingSleep.parked``), which ``settle`` treats as idle. ``owed`` tracks commands a
    listening app has not answered yet; ``settle`` waits for them too. ``backups`` runs the
    automatic backup once the Runtime has started (#461).
    """

    def __init__(
        self,
        core: Core,
        router: Routing,
        ledger: EventLedgerReader,
        harness: Harness,
        sandbox: Sandbox,
        *,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Sleeper = default_sleep,
        retry_sleep: Sleeper = default_sleep,
        state: StateReader | None = None,
        close: tuple[Callable[[], Awaitable[None]], ...] = (),
        parked: Callable[[asyncio.Task[Any]], bool] = lambda task: False,
        retry: RetryPolicy = DEFAULT_RETRY,
        activity: ActivityBoard | None = None,
        owed: OwedAnswers | None = None,
        backups: BackupTimer | None = None,
        engine_ready: Callable[[], bool] | None = None,
        engine_sleep: Sleeper = default_sleep,
        mission_committer: MissionCommitter | None = None,
        mission_inbox: MissionInbox | None = None,
    ) -> None:
        self._core = core
        self._engine_ready = engine_ready
        self._engine_sleep = engine_sleep
        self._ledger = ledger
        self.backups = backups
        self._router = router
        self._harness = harness
        self._sandbox = sandbox
        self._clock = clock
        self._tasks: set[asyncio.Task[None]] = set()
        self._state = state
        self.activity = activity
        self._parked = parked
        self._close = close
        self._scheduler = (
            Scheduler(state, clock=clock, sleep=sleep, submit=self._submit_timer_trigger)
            if state is not None
            else None
        )

        lanes: dict[str, Lane] = {
            RESPONSES.name: Lane(
                RESPONSES.name,
                RESPONSES,
                1,
                self._handle,
                on_failure=self._record_failure,
                retry=retry,
                retry_sleep=retry_sleep,
            ),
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
                BACKGROUND_WORKERS,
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
            MISSIONS.name: Lane(
                MISSIONS.name,
                MISSIONS,
                1,
                self._handle,
                on_failure=self._record_failure,
                retry=retry,
                retry_sleep=retry_sleep,
            ),
        }
        self._lanes: Lanes = lanes
        self._dispatches = DispatchRunner(
            core, harness, sandbox, lanes, clock=clock, sleep=sleep, state=state
        )
        # The Host gateway Missions reaches: it validates an envelope, queues it as a typed trigger
        # on the missions lane and reads the Core's committed receipt back. It never commits, so the
        # Core stays the sole commit authority and a recorded envelope is never lost (handoff §9).
        self.missions = build_mission_bridge(core, LaneTriggerSink(lanes), clock=clock)
        # The outbox sender is composed only when a transport exists: with no Missions inbox
        # there is nothing to deliver to, and the committed intents stay durable until one is
        # wired by the composition root (handoff 2026-10-22 §15, §20 slice 6).
        self.mission_delivery: MissionDelivery | None = (
            build_mission_delivery(state, mission_committer, mission_inbox, clock=clock)
            if state is not None and mission_committer is not None and mission_inbox is not None
            else None
        )
        self._mission_spaces: tuple[str, ...] = ()
        self._mission_drain: asyncio.Task[None] | None = None
        # The registration pass is the producer half of §14.1 and it needs no transport: with no
        # Missions inbox the input it registers stays pending, which is exactly what a pause or a
        # missing peer must look like (§6.2). It is composed where missions are composed — the
        # committer the sender reports through says this Runtime serves missions — so a Runtime
        # that does not speak the protocol pays nothing for it.
        self.mission_registration: MissionRegistration | None = (
            MissionRegistration() if mission_committer is not None else None
        )
        self._registration_drain: asyncio.Task[None] | None = None
        # Both mission consumers are woken by the doorbell: the sender and the registrar. An
        # intent or a recorded message committed after start must wake its drain, or the work
        # would wait on a signal nothing raises (handoff §14.2, §15).
        consumers: list[MissionFanout] = [self.missions]
        if self.mission_delivery is not None:
            consumers.append(self.mission_delivery)
        if self.mission_registration is not None:
            consumers.append(self.mission_registration)
        self.doorbell = Doorbell(
            core, router, lanes, filters=IntakeFilters(core), missions=tuple(consumers)
        )
        self.delivery = Delivery(ledger)
        self.liveness = Liveness(ledger, self.delivery, self.doorbell, clock)
        self._owed = owed
        if owed is not None:
            self.doorbell.on_outcome = owed.answered

    def _retry_notice(self, lane_name: str) -> RetryCallback | None:
        """A lane's retry callback into the activity board, or ``None`` when no board is wired.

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
        """Clear a lane's retry entry on the activity board once its backoff wait elapsed."""
        board = self.activity
        if board is None:
            return
        _observe(lambda: board.retry_done(trigger))

    async def start(self) -> None:
        """Start every lane's worker pool.

        The Core goes first: it rebuilds the in-memory flags the router reads (an open import
        session) and seeds its configured plug-ins before any message can be routed. Then every
        space marked in the system space is recovered: its committed timers are re-armed, an
        accepted event no decision names is routed again, a wake record left behind by a
        crash is re-queued, and a dispatch a restart cut off runs again (#171). None of this
        asks a model before the resumed run.
        """
        await self._core.start()
        resumed_dispatches = self._core.resumed_dispatches()
        # Before any lane runs: no dispatch can be starting, so a leftover is safe to remove.
        await self._dispatches.sweep({resumed.dispatch_id for resumed in resumed_dispatches})
        self.delivery.open()
        for lane in self._lanes.values():
            await lane.start()
        known_spaces = (
            [
                record.key.removeprefix(records.SPACES_PREFIX)
                for record in await self._state.list(
                    records.SYSTEM_SPACE, prefix=records.SPACES_PREFIX
                )
            ]
            if self._state is not None
            else []
        )
        await self.liveness.start(known_spaces)
        if self._scheduler is not None and self._state is not None:
            # v0 marks every space it commits to (``spaces/`` in SYSTEM_SPACE).
            marked = await self._state.list(records.SYSTEM_SPACE, prefix=records.SPACES_PREFIX)
            for record in marked:
                space = record.key.removeprefix(records.SPACES_PREFIX)
                # §17: the committed survey and its one resume commit run before this space is
                # re-armed or routed, and they ask no model, so a stop is still confirmed with
                # every engine offline. A failure here blocks nothing else: the records stay
                # committed and the next restart surveys them again.
                try:
                    await self._core.resume_missions(space)
                except Exception:
                    logger.warning("mission recovery failed in %s", space, exc_info=True)
                await self._scheduler.refresh(space)
                # An event accepted (202) but not handled when PPMA stopped is routed again.
                owed = await self._core.unhandled(space)
                screen = self.doorbell.filters
                for entry in owed:
                    lane_name = await self._router.route(entry.message)
                    # ADR-0042: an owed event an active filter matches is held, not re-read.
                    if screen is not None and await screen.screen(
                        space, entry.seq, entry.message, lane_name
                    ):
                        continue
                    if lane_name is not None:
                        self._lanes[lane_name].submit_detached(
                            LaneItem(
                                trigger=EventTrigger(
                                    space=space, seq=entry.seq, message=entry.message
                                )
                            )
                        )
                await self._core.mark_recovered(space, owed)
                if self._owed is not None:
                    # Commands issued before the restart that no app answered are still owed.
                    commands = await self._state.list(space, prefix="commands/")
                    labels = await self._state.list(space, prefix="calibration/labels/")
                    self._owed.restore(
                        space,
                        [(r.key.removeprefix("commands/"), dict(r.value)) for r in commands],
                        {r.key.removeprefix("calibration/labels/") for r in labels},
                    )
                # v0 wakes are state: a wake record left behind by a crash is re-queued here.
                await self.wake_due(space)
                # #405: after the wakes, an ingestion a crash interrupted. Its early wake is
                # queued just above when still due. Keep its continuation on that same
                # single-worker lane while the fast wake record remains outstanding.
                pending_wakes = await self._state.list(space, prefix=WAKE_PREFIX)
                fast_wake_pending = any(
                    "fast_event" in record.value.get("kinds", ()) for record in pending_wakes
                )
                continuation_lane = RESPONSES.name if fast_wake_pending else BACKGROUND.name
                for continuation in await self._core.owed_continuations(space):
                    self._lanes[continuation_lane].submit_detached(LaneItem(trigger=continuation))
                # A read-again claim was committed before queueing; a crash may cut the handoff.
                queued = list(await self._core.queued_refusals(space))
                if queued:
                    self._start_reread(space, queued)
        self._mission_spaces = tuple(known_spaces)
        if self.mission_delivery is not None:
            # Recovery has re-armed whatever a crash left owed, so the sender's first pass
            # delivers it before it starts waiting for a doorbell wake (§17 step 5). The drain is
            # raised even with no space marked yet: a space can be created while the runtime is
            # serving, and the drain picks it up on its next pass (§15, F4).
            self._mission_drain = asyncio.create_task(self._drain_missions())
        if self.mission_registration is not None:
            # Same bargain for the producer: whatever the delivering routes should have scanned
            # while PPMA was down is registered before the drain settles, then it waits on the
            # doorbell. Its cursor is committed, so this first pass replays exactly the events no
            # earlier pass covered (§14.1, §17 step 5).
            self._registration_drain = asyncio.create_task(self._drain_registrations())
        # A dispatch a restart cut off runs again from the envelope its record kept (#171).
        for resumed in resumed_dispatches:
            task = asyncio.create_task(self._dispatches.resume_dispatch(resumed))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        if self.backups is not None:
            self.backups.start()

    async def intake_filters(self, space: str) -> Sequence[Mapping[str, Any]]:
        """Every intake filter of ``space``, active and lifted, with what each held (ADR-0042)."""
        return await self._core.filter_report(space)

    async def lift_filter(
        self, space: str, filter_id: str, *, reread: int = 0
    ) -> dict[str, Any] | None:
        """The owner's *Stop filtering* (ADR-0042 Amendment 2, #1149): the Core commits the
        lift, then its released events are queued as ordinary background events, the same as a
        Commander lift's; ``None`` when no active filter has that id."""
        lift = await self._core.lift_filter(space, filter_id, reread=reread)
        if lift is None:
            return None
        for released in lift.released:
            self._lanes[BACKGROUND.name].submit_detached(LaneItem(trigger=released))
        return {
            "filter_id": filter_id,
            "decision_id": lift.decision_id,
            "released": len(lift.released),
        }

    async def reread_available(self, space: str) -> int:
        """Number of refused app events the owner can ask to re-read (#560)."""
        return await self._core.available_refusals(space)

    async def reread_pending(self, space: str) -> int:
        """Refused events claimed and owed a re-read that has not finished yet (#902)."""
        return len(await self._core.queued_refusals(space))

    async def reread_refused(self, space: str) -> int:
        """Claim every eligible refusal durably, then re-read them on the background lane.

        One durable claim makes the queued count match the count the owner's card showed; the
        drain paces the lane so a large re-read cannot starve incoming app events (#560, #902).
        """
        claimed = list(await self._core.claim_refusals(space, limit=None))
        if claimed:
            self._start_reread(space, claimed)
        return len(claimed)

    def _start_reread(self, space: str, event_ids: Sequence[str]) -> None:
        """Hand a claimed re-read to a background drain task, fire-and-forget (#902)."""
        task = asyncio.create_task(self._drain_rereads(space, event_ids))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _drain_rereads(self, space: str, event_ids: Sequence[str]) -> None:
        """Queue the claimed events on the background lane ``REREAD_BATCH`` at a time (#902).

        Each wave settles before the next is submitted, so the lane holds at most one wave of
        re-reads and app events submitted meanwhile keep their place. Do not pass through the
        doorbell: its dedupe is correct. This is a new Core trigger with the kept event, not a
        second app message or a bypass of the engine trust check.
        """
        lane = self._lanes[BACKGROUND.name]
        # Claims handed to the lane or already retired: a failure never hands these back, since
        # their re-read is in flight (its own decision settles the claim) or they are gone.
        settled: set[str] = set()
        try:
            for start in range(0, len(event_ids), REREAD_BATCH):
                futures: list[asyncio.Future[Handled]] = []
                missing: list[str] = []
                for event_id in event_ids[start : start + REREAD_BATCH]:
                    entry = await self._ledger.get(space, event_id)
                    if entry is None:
                        logger.error(
                            "clearance reread: missing ledger event %s in %s", event_id, space
                        )
                        missing.append(event_id)
                        continue
                    futures.append(
                        lane.submit(
                            LaneItem(
                                trigger=EventTrigger(space, entry.seq, entry.message, reread=True)
                            )
                        )
                    )
                    settled.add(event_id)
                # A claim whose event left the ledger is retired, never left pending forever.
                if missing:
                    await self._core.release_refusals(space, missing)
                    settled.update(missing)
                waiting: set[asyncio.Future[Handled]] = set(futures)
                stalled = False
                idle = 0
                while waiting:
                    # Slow is not parked: keep waiting while the lane handles anything within a
                    # window, a re-read of the wave or the live work it is queued behind (#1131).
                    # A whole window in which the lane handles nothing counts as parked, and so
                    # does a wave that finishes nothing for REREAD_MAX_WINDOWS windows in a row
                    # while a worker holds one of its re-reads; a wave none of whose re-reads a
                    # worker has taken only waits its turn.
                    handled = lane.handled
                    done, waiting = await asyncio.wait(waiting, timeout=REREAD_WAVE_TIMEOUT)
                    taken = any(not lane.queued(future) for future in waiting)
                    idle = idle + 1 if taken and not done else 0
                    if not done and (lane.handled == handled or idle >= REREAD_MAX_WINDOWS):
                        stalled = True
                        break
                if stalled:
                    # A parked re-read (engine down) settles its own claim when it runs; the
                    # claims never handed on go back to the owner instead of waiting on it.
                    logger.warning(
                        "clearance reread: %d re-read(s) still waiting in %s; "
                        "handing the rest back",
                        len(waiting),
                        space,
                    )
                    await self._core.release_refusals(
                        space, [event_id for event_id in event_ids if event_id not in settled]
                    )
                    return
        except asyncio.CancelledError:
            raise  # shutdown: the claims stay queued and resume on restart
        except Exception:
            # A failed drain must not strand the rest as pending: hand them back to the owner.
            logger.exception("clearance reread: drain failed in %s", space)
            try:
                await self._core.release_refusals(
                    space, [event_id for event_id in event_ids if event_id not in settled]
                )
            except Exception:
                logger.exception("clearance reread: could not release claims in %s", space)

    async def wake_due(self, space: str, *, kind: str | None = None) -> bool:
        """Queue a Commander wake for ``space``'s wake records, if it has any; ``True`` if queued.

        For records committed outside ``handle``: one a crash left behind (``start``) or one an
        owner route committed (a clearance to ``full`` on a held pair, #437). With ``kind``, only
        when a record of that kind is among them (the route's own wake, not an unrelated one a
        running wake will take).
        """
        if self._state is None:
            return False
        pending = await self._state.list(space, prefix=WAKE_PREFIX)
        if kind is not None and not any(kind in (r.value.get("kinds") or ()) for r in pending):
            return False
        if not pending:
            return False
        lane_name = (
            RESPONSES.name
            if any("fast_event" in record.value.get("kinds", ()) for record in pending)
            else BACKGROUND.name
        )
        self._lanes[lane_name].submit_detached(
            LaneItem(
                trigger=SurfaceChangedTrigger(
                    space,
                    tuple(record.key for record in pending),
                    self._clock(),
                    await self._state.version(space),
                )
            )
        )
        return True

    def busy(self) -> bool:
        """Whether lane work, a running task or an owed answer is outstanding.

        A timer or dispatch task asleep until a deadline is parked, so it does not count.
        """
        tasks = (*self._tasks, *(self._scheduler.tasks() if self._scheduler else ()))
        if self._owed is not None and self._owed.count() > 0:
            return True
        return any(lane.busy for lane in self._lanes.values()) or any(
            not task.done() and not self._parked(task) for task in tasks
        )

    async def settle(self, timeout: float) -> bool:
        """Wait until the work accepted so far has settled (``busy`` is false several checks in a
        row); ``False`` if it has not within ``timeout`` wall seconds. No clock moves: a timer
        due later stays parked (``POST /_local/settle``)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        quiet = 0
        while quiet < SETTLE_QUIET_CHECKS:
            await asyncio.sleep(0)
            # Observe connections already open before declaring the accepted work quiet;
            # otherwise the periodic observer can enqueue their first record just after us.
            try:
                # Observing can wait on a durable append, so bound it by what is left of the
                # deadline: a stall then reports unsettled instead of hanging past it.
                async with asyncio.timeout(max(0.0, deadline - loop.time())):
                    await self.liveness.poll()
            except Exception:
                logger.exception("Could not record app availability during settle; retrying")
                quiet = 0
                if loop.time() >= deadline:
                    return False
                await asyncio.sleep(SETTLE_POLL_S)
                continue
            if self.busy():
                quiet = 0
                if loop.time() >= deadline:
                    return False
                await asyncio.sleep(SETTLE_POLL_S)
            else:
                quiet += 1
                await asyncio.sleep(SETTLE_POLL_S if quiet > 1 else 0)
        return True

    async def close_storage(self) -> None:
        """Close the stores without starting (a server that may not run, e.g. a refused lock)."""
        for close in self._close:
            await close()

    async def stop(self) -> None:
        """Stop every lane's worker pool, then cancel and await any outstanding dispatch tasks."""
        await self.liveness.stop()
        if self._mission_drain is not None:
            self._mission_drain.cancel()
            await asyncio.gather(self._mission_drain, return_exceptions=True)
            self._mission_drain = None
        if self._registration_drain is not None:
            self._registration_drain.cancel()
            await asyncio.gather(self._registration_drain, return_exceptions=True)
            self._registration_drain = None
        self.delivery.close()
        if self.backups is not None:
            await self.backups.stop()  # a run in progress finishes before the stores close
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

    async def _drain_registrations(self) -> None:
        """Register what the delivering routes match in every marked space, then wait (§14.1).

        The pass is attempt-then-wait for the same reason the sender is: a restart owes whatever
        was committed while PPMA was down, and the committed cursor is what says how much. Each
        space is drained until a pass records nothing new, because one pass reads at most
        ``inputs.scan_room`` entries per route: a backlog past that bound is continued here, or it
        would wait for a signal that may never ring.

        The wake is only a hint. ``register_mission_inputs`` decides from committed state, so this
        loop may run late, run twice, or miss a wake entirely without losing or duplicating input.

        This task is fire-and-forget like the sender's drain, so an escaping exception would stop
        registration for the process's life: the whole pass is guarded and retried on the same
        ladder (:func:`_mission_drain_delay`), the traceback only on the first failure of a streak.
        One space's failure delays the spaces after it by that rung rather than skipping them: the
        pass restarts from the first marked space and serves all of them again, because a pass that
        raises lost nothing (the cursor it read is committed) and the next one reads the same
        records.

        A pass that committed an outbox row wakes the sender itself: ``ingest_recorded`` rings for
        the message that was *recorded*, and that bell has already rung — the delivery drain runs
        first, found nothing, and parked. Only the durable outbox decides what is owed, so the
        extra wake costs a pass and can duplicate nothing.

        A pass that hit :data:`_REGISTRATION_ROUNDS` with work still due does NOT wait: a backlog
        larger than the bound would otherwise sit until an unrelated doorbell rang. It continues at
        once, yielding to the loop between rounds so a stop or an unrelated task is never starved,
        for up to :data:`_REGISTRATION_STREAK` bounds; past that it pauses on the ladder's first
        rung, because work that never ends within a bound is a stuck cursor rather than a backlog.
        """
        registration = self.mission_registration
        if registration is None:
            return
        failures = 0
        streak = 0
        while True:
            prior = failures
            try:
                left = False
                for space in await self._mission_spaces_now():
                    outcome = await self._register_space(space)
                    left = outcome.left or left
                    if outcome.delivered and self.mission_delivery is not None:
                        # Notified per space, not once after the loop: a later space that raises
                        # would otherwise swallow the wake for an intent already committed, and the
                        # retry pass reports nothing new (the input is registered), so nothing
                        # would ring for that row until an unrelated recording did.
                        self.mission_delivery.notify("a registration pass committed a send intent")
                failures = 0
                if not left:
                    streak = 0
                    await registration.wait_for_wake()
                elif streak < _REGISTRATION_STREAK:
                    streak += 1
                    await asyncio.sleep(0)
                else:
                    streak = 0
                    delay = _mission_drain_delay(1)
                    logger.warning(
                        "mission registration outlasted %d bounds of %d passes; pacing it %gs",
                        _REGISTRATION_STREAK,
                        _REGISTRATION_ROUNDS,
                        delay,
                    )
                    await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                # A pass that failed once advances the streak once, whatever layer reported it:
                # the space read is as fallible as the registration itself.
                failures = prior + 1
                delay = _mission_drain_delay(failures)
                _log_drain_failure("a mission registration pass failed", error, failures, delay)
                await asyncio.sleep(delay)

    async def _register_space(self, space: str) -> _Registered:
        """Register in ``space`` until a pass records nothing new.

        A pass writes only what its committed cursor does not already cover, so the loop ends on
        its own: the cursor moves forward by exactly the entries read. The round bound is a safety
        net against a cursor that stops advancing (a bug, not a state the protocol allows) and a
        cap for a backlog far past one batch: the rest stays durable and the drain continues from
        wherever it stopped, so stopping early delays input but can never lose it.

        ``blocked`` is deliberately not "work": a pass that could not materialize because the
        task's open-input cap is full cannot be retried into success, since only a settling input
        makes room. It is logged once and left to the next real wake.
        """
        delivered = False
        for _ in range(_REGISTRATION_ROUNDS):
            result = await self._core.register_mission_inputs(space)
            delivered = delivered or bool(result.deliveries)
            if result.blocked:
                logger.debug(
                    "mission registration in %s is waiting on %d blocked route(s) of a full "
                    "open-input cap",
                    space,
                    result.blocked,
                )
            if not result.inputs and not result.deliveries and not result.scans:
                return _Registered(left=False, delivered=delivered)
        logger.warning(
            "mission registration in %s still had work after %d passes; continuing",
            space,
            _REGISTRATION_ROUNDS,
        )
        return _Registered(left=True, delivered=delivered)

    async def _drain_missions(self) -> None:
        """Send what the outbox owes in every marked space, then wait for the next wake (§15).

        The send is attempt-then-wait, not wait-then-send, so a restart delivers what it owed
        before it settles; the doorbell wake is only a hint that more may now be owed. One
        space's failure never stops another's, and nothing here is retried beyond what the
        durable outbox already schedules.

        This task is fire-and-forget: nothing inspects it and nothing restarts it, so an exception
        escaping a pass would end mission delivery for the rest of the process's life. The whole
        pass is guarded, because the space read and the timer computation are as fallible as the
        sends themselves, and it is retried after a bounded pause rather than abandoned.

        ``failures`` counts consecutive failed passes. It paces the retry (the ladder in
        :func:`_mission_drain_delay`), and it decides how loud the log is: the first failure of a
        streak carries its traceback, later ones a single line, because a persistent cause would
        otherwise print the same traceback once a second forever. ``parked`` counts consecutive
        passes that left records due without raising (:class:`_DrainPass`): that is owed work too,
        so it is paced by the same ladder, but it is not an error and does not log like one.
        """
        delivery = self.mission_delivery
        if delivery is None:
            return
        failures = 0
        parked = 0
        while True:
            # The streak this pass began with: the clean pass below clears `failures` before the
            # wait runs, so a wait that fails must grow from here, not from the cleared value.
            prior = failures
            failed = False
            left_owed = False
            try:
                for space in await self._mission_spaces_now():
                    outcome = await self._drain_space(delivery, space, failures=failures)
                    failed = failed or outcome is _DrainPass.FAILED
                    left_owed = left_owed or outcome is _DrainPass.PARKED
                failures = failures + 1 if failed else 0
                parked = parked + 1 if left_owed else 0
                # Both a failed pass and a parked one leave work this pass could not do, so both
                # are paced by the ladder; the longer streak sets the wait.
                streak = max(failures, parked)
                await self._wait_for_mission_work(
                    delivery, cap=None if streak == 0 else _mission_drain_delay(streak)
                )
            except asyncio.CancelledError:
                raise
            except Exception as error:
                # One failed pass counts once, however many layers reported it: a space that
                # failed already advanced the streak by one, and a wait that failed after a clean
                # pass has to grow the streak the pass began with — reading the cleared value
                # would restart the ladder at one second and reprint the traceback every pass.
                failures = prior + 1
                delay = _mission_drain_delay(max(failures, parked))
                _log_drain_failure("a mission drain pass failed", error, failures, delay)
                await asyncio.sleep(delay)

    async def _mission_spaces_now(self) -> tuple[str, ...]:
        """Every space the mission drain must cover, refreshed from the committed marks (§15).

        ``start`` only takes a snapshot, but a space can appear while the runtime is serving: the
        Core marks a space when it commits a mission message there (``commit_mission`` marks it
        first, like ``record_inbound``), and that mark is the durable signal a snapshot misses. The
        set only grows — a space is never unmarked — so a drain never forgets one, and a space
        registered by hand (tests, an embedding caller) is kept too.
        """
        marked = set(self._mission_spaces)
        if self._state is not None:
            marked.update(
                record.key.removeprefix(records.SPACES_PREFIX)
                for record in await self._state.list(
                    records.SYSTEM_SPACE, prefix=records.SPACES_PREFIX
                )
            )
        self._mission_spaces = tuple(sorted(marked))
        return self._mission_spaces

    async def _wait_for_mission_work(
        self, delivery: MissionDelivery, *, cap: float | None = None
    ) -> None:
        """Wait for a doorbell recording, but never past the next scheduled retry (§15).

        ``wait_for_wake`` alone is not enough: a send parked on ``next_due_at`` has nothing coming
        to wake it, so in a quiet space its retry would wait for a signal that is never sent. The
        sleep is capped at the soonest of those moments and then the drain runs again. When nothing
        is parked there is no deadline and the wait is unbounded, which is what a doorbell is for.

        ``cap`` bounds the wait when the pass before this one failed. The records it never attempted
        are still due, and a due moment already in the past contributes no deadline at all, so
        without a bounded wait those records would sit owed until an unrelated doorbell rang. The
        caller passes the ladder's rung for the current streak, or ``None`` once a pass succeeded.
        """
        soonest: datetime | None = None
        for space in self._mission_spaces:
            moment = await delivery.next_due_at(space)
            if moment is not None and (soonest is None or moment < soonest):
                soonest = moment
        timeout = None
        if soonest is not None:
            timeout = max(0.0, (soonest - delivery.now()).total_seconds())
        if cap is not None:
            timeout = cap if timeout is None else min(timeout, cap)
        try:
            await asyncio.wait_for(delivery.wait_for_wake(), timeout)
        except TimeoutError:
            # The deadline is what woke us: the next pass retries what the ladder parked.
            return

    async def _drain_space(
        self, delivery: MissionDelivery, space: str, *, failures: int = 0
    ) -> _DrainPass:
        """Drain one space until nothing more is due now, so a backlog past ``batch`` continues.

        ``MissionDelivery.drain`` stops at its ``batch`` (32), while a restart can owe one control
        plus one intent per resumed task; a single batch per wake would leave the rest waiting for
        a signal that may never come, so each wake keeps draining until ``due`` is empty.

        Each pass normally shrinks the due set: an attempt settles its record either into a
        terminal transport state (acked, blocked, done) or onto a later ``next_due_at`` — the retry
        ladder starts at one second and the clock is read afresh on each pass — so the same record
        is not due twice in a row. The one way a whole pass can leave every due record due is a
        clock that stepped backwards between ``due`` and the attempt (an attempt that finds its
        record not due commits nothing), so that case stops after this one pass instead of
        spinning; the records stay owed and the next wake retries them. A failed pass ends this
        space's turn too, and the other spaces still get theirs.

        Returns what the pass left behind, which tells the drain whether to come back on its own.
        Both a failed pass and a pass that committed nothing while records were still due leave
        work that no ``next_due_at`` deadline covers; only a clean pass may wait for a doorbell.
        ``failures`` is the streak the drain has already recorded, so this pass knows how loudly to
        report its own failure.
        """
        try:
            while True:
                before = {record.message_id for record in await delivery.due(space)}
                if not before:
                    return _DrainPass.CLEAN
                await delivery.drain(space)
                if {record.message_id for record in await delivery.due(space)} == before:
                    return _DrainPass.PARKED
        except asyncio.CancelledError:
            raise
        except Exception as error:
            streak = failures + 1
            _log_drain_failure(
                f"a mission delivery pass failed in {space}",
                error,
                streak,
                _mission_drain_delay(streak),
            )
            return _DrainPass.FAILED

    async def _handle(
        self,
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        """Keep accepted work pending while its engine is disconnected (#679).

        The doorbell continues recording independently. Cancellation at shutdown leaves the
        event without a terminal decision, so normal ledger recovery resumes it on restart.
        Only the explicit availability error parks work; malformed answers and trust refusals
        keep their existing failure handling. Recovery starts a fresh Core view and ask budget.
        """
        while True:
            while (
                not isinstance(trigger, TimerTrigger)
                # A mechanical mission commit must not queue behind an offline engine: the work
                # the Core owes here needs no model, so holding it would strand a stop confirmation
                # or a receipt while the engine is down (handoff §21.7 I06, I10).
                and not is_model_free(trigger)
                and self._engine_ready is not None
                and not self._engine_ready()
            ):
                await self._engine_sleep(1.0)
            emitted = False

            async def delta(chunk: str) -> None:
                nonlocal emitted
                emitted = True
                if on_delta is not None:
                    await on_delta(chunk)

            try:
                return await self._handle_once(trigger, profile, delta if on_delta else None)
            except EngineUnavailableError:
                if emitted:
                    raise  # Never replay a streamed prefix the caller already received.
                # No tight retry loop (in particular when /models works but quota is empty).
                # This wait is outside the ask budget and is cancelled with the lane worker.
                logger.warning("lane %s waiting for its model to recover", profile.name)
                await self._engine_sleep(30.0)

    async def _handle_once(
        self,
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        board = self.activity
        activity = _observe(lambda: board.start(trigger, profile.name)) if board else None
        # Diagnostics only: use the same hashed token as the lane dequeue log.
        # ContextVar confines the token to this asyncio task, including its awaits.
        trace_scope = TRACE_TOKEN.set(_observe(lambda: _trigger_token(trigger)))
        try:
            try:
                handled = await self._core.handle(trigger, profile, on_delta=on_delta)
            except BaseException:
                if board is not None and activity is not None:
                    _observe(lambda: board.finish(activity, None))
                raise
        finally:
            TRACE_TOKEN.reset(trace_scope)
        if board is not None and activity is not None:
            _observe(lambda: board.finish(activity, handled))
        for queued in handled.dispatches():
            assert queued.dispatch_id is not None  # ``dispatches`` keeps only those with one
            task = asyncio.create_task(
                self._dispatches.start_dispatch(trigger.space, queued.decision, queued.dispatch_id)
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        fast_wake = False
        if self._scheduler is not None:
            await self._scheduler.refresh(trigger.space)
            if not isinstance(trigger, SurfaceChangedTrigger):
                changed = tuple(
                    delta.key
                    for delta in handled.decision.deltas
                    if delta.key.startswith(SURFACE_TRIGGER_PREFIXES)
                )
                if changed:
                    fast_wake = any(
                        delta.key.startswith(WAKE_PREFIX)
                        and delta.value is not None
                        and "fast_event" in delta.value.get("kinds", ())
                        for delta in handled.decision.deltas
                    )
                    lane = (
                        self._lanes[RESPONSES.name]
                        if fast_wake
                        else self._lanes.get(profile.name, self._lanes[BACKGROUND.name])
                    )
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
        # #405: an event whose gate verdict woke the Commander early owes the rest of its
        # ingestion. It is queued *after* the surface change above. For a fast wake both items
        # use the reserved, single-worker responses lane, so the early wake finishes before
        # extraction starts; otherwise the continuation uses the event's normal lane. Its own
        # commit wakes the Commander again for content the early wake could not read.
        # ADR-0042: a lifted filter's held events are read again as ordinary background events.
        for released in handled.rereads():
            self._lanes[BACKGROUND.name].submit_detached(LaneItem(trigger=released))
        for continuation in handled.continuations():
            lane_name = (
                RESPONSES.name
                if fast_wake
                else profile.name
                if profile.name in self._lanes
                else BACKGROUND.name
            )
            self._lanes[lane_name].submit_detached(LaneItem(trigger=continuation))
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
            await self._core.record_failure(
                trigger, reason, permanent=permanent, refusal=Refusal.from_error(error)
            )
        except Exception:
            logger.exception("could not record a failed trigger %r", trigger)
        if self._scheduler is not None and isinstance(trigger, TimerTrigger):
            await self._scheduler.refresh(trigger.space)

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
