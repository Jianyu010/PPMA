"""Host-side outbound mission transport: durable outbox delivery (handoff §14, §15, §18).

The Core never hands a message to Missions directly: it commits a durable send intent (a
``mission_outbox/<message_id>`` record) in the same transaction as the state change the message
reports. This module is the Host side of that bargain:

* :class:`MissionDelivery` drains the outbox into a
  :class:`~ppma.common.mission_protocol.MissionInbox` and commits the transport outcome back
  through the Core's one mission commit seam.
* The three facts of §15 stay separate. An inbox acknowledgement (``DeliveryReceipt.received``) is
  receipt only: it advances the outbox record to ``acked`` and *keeps* the Host's obligation, which
  only Core-accepted assignment/processing evidence may discharge. ``retry`` is a schedule, never a
  state; a non-retryable refusal stops at ``blocked`` with its cause kept.
* Retry follows the ADR ladder (1/2/4/8/16/30 s, then every 30 s) from
  :func:`ppma.core.mission_control.inputs.retry_delay`, and the task-wide data budget (120/hour,
  burst 10) is restored from its committed record rather than reset, so a restart never hands back
  a full burst. Control and acknowledgement traffic is never queued behind the data budget.
* Every operation is re-checked against committed state at the moment it is performed
  (:class:`CommittedEgress`), so a withdrawal that commits between two sends is seen by the second
  one — while a committed stop control still reaches its own old attempt.

Nothing here reasons or calls a model; it moves committed bytes and reports what happened.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from ppma.common.mission_protocol import (
    ControlOperation,
    CoreToMission,
    DeliveryStatus,
    ExecutionCondition,
    MissionInbox,
    MissionProtocolError,
    TaskLifecycle,
    parse_mission_message,
)
from ppma.core.commit import MissionCommitted
from ppma.core.decisions import StaleDecision
from ppma.core.mission_control import inputs, keys
from ppma.core.mission_control.models import (
    MissionControl,
    MissionOutbox,
    MissionQuota,
    MissionRecord,
    MissionRoute,
    MissionTask,
    OutboxKind,
    OutboxState,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.storage.ports.read import StateReader
from ppma_contracts.envelope import Message

logger = logging.getLogger(__name__)

__all__ = [
    "DATA_QUOTA_BURST",
    "DATA_QUOTA_PER_HOUR",
    "OUTBOX_CAP",
    "CommittedEgress",
    "DeliveryFact",
    "EgressGate",
    "EgressRequest",
    "EgressVerdict",
    "MissionCommitter",
    "MissionDelivery",
    "QuotaCharge",
    "ScanBatch",
    "build_mission_delivery",
    "charge_quota",
    "coalesce",
    "new_quota",
    "scan_batch",
]

DATA_QUOTA_PER_HOUR = 120
"""Deliveries per task per hour shared by every route the task installs (handoff §15, §18)."""

DATA_QUOTA_BURST = 10
"""The burst a fresh budget starts with; a restart restores the committed balance (§15)."""

OUTBOX_CAP = inputs.PENDING_CAP
"""How many send intents are materialized for one task at a time; the rest stay durable (§18)."""

_SETTLE_ATTEMPTS = 3
"""How often one transport outcome is re-read and re-committed before giving up for this pass.

A concurrent write here is a registration pass widening the same row, which happens once per newly
matched route; three re-reads cover a widening that lands while the outcome commits, and a fourth
is already a pathological interleaving (§12.2).
"""

_SETTLED_STATES = frozenset({OutboxState.ACKED, OutboxState.DONE, OutboxState.BLOCKED})
"""Transport states a concurrent attempt may have reached, which this one must not overwrite."""


class MissionCommitter(Protocol):
    """The Core's one mission commit entry point (``core.commit.Committer``, handoff §12.2)."""

    async def commit_mission(
        self,
        space: str,
        plan: MissionCommit,
        *,
        trigger: str,
        actor: str = "epistemic.commit",
        basis: Sequence[str] = (),
        decision_id: str | None = None,
        expected_version: int | None = None,
    ) -> MissionCommitted:
        """Publish one authorized mutation all-or-nothing; never a second storage path."""
        ...


@dataclass(frozen=True, slots=True)
class EgressRequest:
    """One operation about to leave PPMA, with the facts the recheck must revalidate (§14.3)."""

    space: str
    task_id: str
    message_id: str
    kind: OutboxKind
    owner_epoch: int
    dispatch_id: str | None
    attempt_id: str | None
    route_id: str | None
    control_id: str | None
    required_refs: tuple[str, ...]
    body: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class EgressVerdict:
    """The per-operation answer: allowed, or a reason and whether retrying could ever help."""

    allowed: bool
    reason: str | None = None
    retryable: bool = False


SENDING_LIFECYCLES: frozenset[TaskLifecycle] = frozenset(
    {TaskLifecycle.READY, TaskLifecycle.RUNNING, TaskLifecycle.WAITING}
)
"""Lifecycles that may send new work; the same set every outbound operation is held to (§15)."""

STARTING_CONTROLS: frozenset[ControlOperation] = frozenset(
    {ControlOperation.START, ControlOperation.RESUME}
)
"""Controls that add work, as opposed to the ones that withdraw it (§13.2)."""

EgressGate = Callable[[EgressRequest], Awaitable[EgressVerdict]]
"""The per-operation egress check; called for every send, never once at install time (§14.3)."""


class CommittedEgress:
    """Rechecks every operation against committed state as it is performed (handoff §14.3).

    Nothing is cached between sends. Each call re-reads the task and, when the send is route- or
    control-scoped, the route or control it names, so a withdrawal committed between two sends is
    seen by the second one. A committed pause/revoke control is judged against its OWN target
    (control id, pair, fenced epoch) and is allowed even when the task is already revoked or the
    live epoch has advanced: withdrawing data must never suppress the stop that withdraws it.

    A control that *adds* work (``start``/``resume``) is the one exception, because it is the one
    direction that can undo a withdrawal: it is additionally held to the task's live lifecycle and
    to the binding it names, so a resume committed before a pause or a revoke is refused instead of
    starting a task the Core has since withdrawn (§13.2, §15).
    """

    def __init__(self, reader: StateReader, *, clock: Callable[[], datetime] | None = None) -> None:
        self._reader = reader
        self._clock = clock

    def _now(self) -> datetime:
        """The one clock every expiry decision reads, so a test can pin it (§10.1)."""
        return self._clock() if self._clock is not None else datetime.now(UTC)

    async def __call__(self, request: EgressRequest) -> EgressVerdict:
        """Re-validate one operation against the committed records, right now."""
        task = await self._record(request.space, keys.task_key(request.task_id))
        if not isinstance(task, MissionTask):
            return EgressVerdict(False, f"task {request.task_id} is not committed", False)
        if request.kind is OutboxKind.CONTROL and request.control_id is not None:
            return await self._control(request, task)
        if request.owner_epoch != task.owner_epoch:
            return EgressVerdict(
                False,
                f"owner_epoch {request.owner_epoch} is not the current {task.owner_epoch}",
                False,
            )
        if task.lifecycle not in SENDING_LIFECYCLES:
            return EgressVerdict(
                False, f"lifecycle {task.lifecycle.value} does not send new work", True
            )
        if request.route_id is not None:
            verdict = await self._route(request)
            if not verdict.allowed:
                return verdict
        elif request.required_refs:
            # A send backed by several routes can carry no single route id, so the route check
            # runs over the keys it does name: one live route authorizes it, and none leaves it
            # refused exactly as a withdrawn single-route send is (§14.1).
            verdict = await self._named_route(request)
            if not verdict.allowed:
                return verdict
        if request.dispatch_id is not None:
            binding = task.binding
            pair = None if binding is None else (binding.dispatch_id, binding.attempt_id)
            if pair != (request.dispatch_id, request.attempt_id):
                return EgressVerdict(
                    False, "the target execution pair is no longer the committed binding", False
                )
        return EgressVerdict(True)

    async def _control(self, request: EgressRequest, task: MissionTask) -> EgressVerdict:
        """A committed control is checked against its own target, never the live epoch (§14.3)."""
        control = await self._record(request.space, keys.control_key(request.control_id or ""))
        if not isinstance(control, MissionControl):
            return EgressVerdict(False, "the control is not committed", True)
        if control.task_id != request.task_id:
            return EgressVerdict(False, "the control names another task", False)
        if control.message_id != request.message_id:
            return EgressVerdict(False, "the send is not the control's committed message", False)
        if control.dispatch_id is not None and (
            control.dispatch_id,
            control.attempt_id,
        ) != (request.dispatch_id, request.attempt_id):
            return EgressVerdict(False, "the control targets another execution pair", False)
        if control.operation in STARTING_CONTROLS:
            return self._start_still_lawful(control, task)
        return EgressVerdict(True)

    @staticmethod
    def _start_still_lawful(control: MissionControl, task: MissionTask) -> EgressVerdict:
        """A control that adds work must still describe a task that may receive it (§13.2, §15).

        A pause or a revoke committed after the start supersedes it: sending the start anyway would
        run work the Core has withdrawn, and the Host would be the one resurrecting the task. The
        control's own pair is checked too, because a later resume binds a new execution and the
        older control then names one the task no longer runs.
        """
        if task.lifecycle not in SENDING_LIFECYCLES:
            return EgressVerdict(
                False,
                f"lifecycle {task.lifecycle.value} does not accept a {control.operation.value}",
                False,
            )
        binding = task.binding
        if (
            control.dispatch_id is not None
            and binding is not None
            and (binding.dispatch_id, binding.attempt_id)
            != (control.dispatch_id, control.attempt_id)
        ):
            return EgressVerdict(
                False,
                f"the {control.operation.value} targets an execution the task no longer runs",
                False,
            )
        return EgressVerdict(True)

    async def _route(self, request: EgressRequest) -> EgressVerdict:
        """A route-scoped send needs a delivered, unexpired route revision (§14.1, §10.1)."""
        route = await self._record(request.space, keys.route_key(request.route_id or ""))
        if not isinstance(route, MissionRoute):
            return EgressVerdict(False, f"route {request.route_id} is not committed", True)
        if not route.delivering:
            return EgressVerdict(False, f"route {request.route_id} is {route.state.value}", False)
        if route.expires_at is not None and route.expires_at <= self._now():
            # An expired subscription is gone for good: the grant that authorized it ran out, and
            # nothing later makes it deliver again, so the send is refused terminally (§10.1).
            return EgressVerdict(
                False, f"route {request.route_id} expired at {route.expires_at.isoformat()}", False
            )
        return EgressVerdict(True)

    async def _named_route(self, request: EgressRequest) -> EgressVerdict:
        """A send that names several routes needs at least one of them still delivering (§14.1).

        An input registered by two routes carries no single route id, so the single-route check
        cannot run; refusing to check anything would send input after every route that authorized
        it was withdrawn, which is the one direction that cannot be undone. A withdrawn or expired
        route must not authorize a send either, so only ``delivering`` refs that are still in date
        count — the same two facts :meth:`_route` checks, because one live route is the whole
        condition either way.

        The retryability mirrors :meth:`_route`: a ref that names no committed route may still be
        committed later, while a route that is committed and no longer delivering (or has expired)
        is a decision, not a transient failure.
        """
        named = [ref for ref in request.required_refs if ref.startswith(keys.ROUTES_PREFIX)]
        if not named:
            return EgressVerdict(True)
        now = self._now()
        committed = 0
        expired = 0
        for ref in named:
            route = await self._record(request.space, ref)
            if not isinstance(route, MissionRoute):
                continue
            committed += 1
            if route.expires_at is not None and route.expires_at <= now:
                expired += 1
                continue
            if route.delivering:
                return EgressVerdict(True)
        if expired and expired == committed:
            return EgressVerdict(False, "every route this send names has expired", False)
        return EgressVerdict(False, "no route this send names is still delivering", not committed)

    async def _record(self, space: str, key: str) -> MissionRecord | None:
        """Read one committed mission record, or ``None`` when it is absent or unreadable."""
        stored = await self._reader.get(space, key)
        if stored is None:
            return None
        try:
            return parse_mission_record(key, stored.value)
        except ValueError as exc:
            logger.warning("mission record %s is unreadable: %s", key, exc)
            return None


@dataclass(frozen=True, slots=True)
class QuotaCharge:
    """The task-wide data budget after one refill and, for a data send, one charge (§15, §18)."""

    allowed: bool
    tokens: float
    retry_at: datetime | None = None
    reason: str | None = None


def new_quota(
    task_id: str,
    now: datetime,
    *,
    burst: int = DATA_QUOTA_BURST,
    per_hour: int = DATA_QUOTA_PER_HOUR,
) -> MissionQuota:
    """A fresh task-wide data budget: a full burst, never a full hour of unearned credit."""
    return MissionQuota(
        task_id=task_id,
        burst_tokens=float(burst),
        capacity=burst,
        rate_per_hour=per_hour,
        refilled_at=now,
        delivered=0,
        created_at=now,
    )


def charge_quota(quota: MissionQuota, *, now: datetime, data: bool) -> QuotaCharge:
    """Refill the task-wide budget, then decide whether one send may go now (handoff §15, §18).

    Every route of one task shares the budget, and a grant that states a smaller cap rules; the
    record's own ``rate_per_hour``/``capacity`` are that effective bound. A control send and an
    acknowledgement are never queued behind data, so they are not charged and not held.
    """
    elapsed = max(0.0, (now - quota.refilled_at).total_seconds())
    rate = max(0, quota.rate_per_hour)
    tokens = min(float(quota.capacity), quota.burst_tokens + rate * elapsed / 3600.0)
    if not data:
        return QuotaCharge(True, tokens, None, "control and acknowledgement are not data")
    if tokens < 1.0:
        wait = (1.0 - tokens) * 3600.0 / max(1, rate)
        return QuotaCharge(
            False,
            tokens,
            now + timedelta(seconds=wait),
            "the task-wide data budget is exhausted",
        )
    return QuotaCharge(True, tokens - 1.0, None, "one data delivery charged")


def coalesce(
    observations: Sequence[inputs.InputObservation],
    *,
    window: float = inputs.COALESCE_WINDOW_SECONDS,
) -> tuple[str, ...]:
    """The event ids that collapse into a kept earlier observation inside the window (§15).

    Only the same exact resource and version inside five seconds merges, and the kept earlier
    event id is the one that carries them; a distinct terminal outcome is a different observation
    and is kept, so rate limiting and debouncing can never swallow a necessary CI result.
    """
    kept: list[inputs.InputObservation] = []
    collapsed: list[str] = []
    for observation in observations:
        if any(inputs.may_coalesce(one, observation, window=window) for one in kept):
            collapsed.append(observation.event_id)
        else:
            kept.append(observation)
    return tuple(collapsed)


@dataclass(frozen=True, slots=True)
class ScanBatch:
    """One bounded scan step for an installing route (handoff §14.1 step 4, §18)."""

    window: inputs.ScanWindow
    backlog: bool
    live: bool


def scan_batch(
    *,
    boundary: int,
    cursor: int,
    registered: int,
    lifecycle: TaskLifecycle,
    execution: ExecutionCondition | None,
    backlog: int = 0,
    cap: int = inputs.PENDING_CAP,
) -> ScanBatch:
    """The next bounded scan step; the 1,000 materialized-refs cap is never relaxed (§14.1).

    ``window.empty`` means the backlog is full: the caller must drain the inputs it already
    registered instead of waiting for the route to become ``active``, which is the wait loop that
    would otherwise deadlock an install of more than 1,000 refs. ``live`` says whether a newly
    installed route may join live delivery, and ``backlog`` that it still owes unregistered events.
    """
    room = inputs.scan_room(registered, cap=cap)
    return ScanBatch(
        window=inputs.scan_window(boundary, cursor, room=room),
        backlog=backlog > 0 or boundary > cursor + room,
        live=inputs.joins_live(lifecycle, execution),
    )


@dataclass(frozen=True, slots=True)
class DeliveryFact:
    """What one outbox send established; the three facts stay separate (handoff §15).

    ``acked`` is the inbox's receipt and nothing more. ``obligation_kept`` says the Host still owes
    the assignment and the accepted processed claim, which only Core-accepted evidence moves — an
    acknowledgement never does. ``retry_at`` is the transport schedule, never a state.
    """

    message_id: str
    task_id: str
    kind: OutboxKind
    state: OutboxState
    acked: bool
    obligation_kept: bool
    attempts: int
    retry_at: datetime | None = None
    reason: str | None = None


class MissionDelivery:
    """Delivers committed outbox intents to Missions and commits what actually happened (§15).

    The Runtime registers it with the doorbell as a mission consumer, so a recorded message wakes
    its drain (``ingest_recorded``) instead of leaving new outbox work to a signal nobody sends.
    The wake is only a hint: what is owed is read from the durable outbox, never from the signal.
    """

    def __init__(
        self,
        reader: StateReader,
        committer: MissionCommitter,
        inbox: MissionInbox,
        *,
        clock: Callable[[], datetime],
        egress: EgressGate | None = None,
        batch: int = 32,
        cap: int = OUTBOX_CAP,
    ) -> None:
        self._reader = reader
        self._committer = committer
        self._inbox = inbox
        self._clock = clock
        # The default egress shares this sender's clock, so "expired" means the same instant to
        # the sender that decides due-ness and to the gate that decides delivery (§10.1).
        self._egress = egress if egress is not None else CommittedEgress(reader, clock=clock)
        self._batch = max(1, batch)
        self._cap = cap
        self._locks: dict[str, asyncio.Lock] = {}
        # Created here, not on the first wait: the doorbell may record a message (and the Runtime
        # may commit an intent) before the drain reaches ``wait_for_wake``, and a signal that
        # arrived then must not be dropped (§14.2).
        self._wake = asyncio.Event()
        self._woken = 0

    @property
    def woken(self) -> int:
        """How many doorbell recordings woke the scan; observability only, never correctness."""
        return self._woken

    def ingest_recorded(self, space: str, message: Message, seq: int) -> None:
        """The doorbell fan-out hook: wake the durable scan WITHOUT blocking (§14.2).

        The signal is only a wake-up: the scan cursor is durable, so the consumer re-reads the
        ledger from its committed position and never depends on this call for correctness. It
        therefore never awaits anything and never waits on Missions. The event exists from
        construction, so a wake raised here before the drain's first ``wait_for_wake`` is kept
        rather than lost.
        """
        logger.debug("mission scan woken by %s at seq %s in %s", message.id, seq, space)
        self._wake.set()
        self._woken += 1

    def notify(self, why: str) -> None:
        """Wake the drain for work this process just committed, with no recording behind it (§15).

        ``ingest_recorded`` is the doorbell's hint about a newly recorded message. A registration
        pass produces the opposite shape: it commits an outbox row for an event that was recorded
        earlier, possibly before this drain last looked, so no doorbell will ring for it. Only the
        durable outbox decides what is owed, so an extra wake can delay or duplicate nothing; it
        just makes the pass that just did the work ask for the next one.
        """
        logger.debug("mission delivery woken by %s", why)
        self._wake.set()

    async def wait_for_wake(self) -> None:
        """Block until the doorbell rings; the durable outbox is always the real source.

        It rings for a recorded message (:meth:`ingest_recorded`) or for a send intent this process
        just committed (:meth:`notify`), and the caller treats both the same way: re-read the
        durable outbox and deliver what is owed. The event is created at construction and only
        cleared once a wait consumes it, so either signal raised before this first call still wakes
        the caller: the owed work it may have committed is attempted instead of waiting for a later
        signal that need never come.
        """
        await self._wake.wait()
        self._wake.clear()

    async def pending(self, space: str, *, task_id: str | None = None) -> tuple[MissionOutbox, ...]:
        """Each task's durable send intents still owed, oldest first, capped per task (§18).

        Only records that are still owed (``pending`` or ``sent``) count against the task's
        materialization bound, so finishing one lets the next one surface: a task with more than
        1,000 sends advances instead of starving behind its own acknowledged ones. At most
        :data:`OUTBOX_CAP` owed records are returned for one task; the rest stay durable and are
        reached as the ones ahead of them settle, so a backlog of more than 1,000 can never lose a
        message or be refused.
        """
        owed = (OutboxState.PENDING, OutboxState.SENT)
        outbox: list[MissionOutbox] = []
        for stored in await self._reader.list(space, prefix=keys.OUTBOX_PREFIX):
            record = self._outbox(stored.key, stored.value)
            if record is None or record.state not in owed:
                continue
            if task_id is not None and record.task_id != task_id:
                continue
            outbox.append(record)
        outbox.sort(key=lambda item: (item.created_at, item.message_id))
        if task_id is not None:
            return tuple(outbox[: self._cap])
        per_task: dict[str, int] = {}
        kept: list[MissionOutbox] = []
        for record in outbox:
            seen = per_task.get(record.task_id, 0)
            if seen >= self._cap:
                continue
            per_task[record.task_id] = seen + 1
            kept.append(record)
        return tuple(kept)

    async def due(
        self,
        space: str,
        *,
        task_id: str | None = None,
        now: datetime | None = None,
        limit: int | None = None,
    ) -> tuple[MissionOutbox, ...]:
        """The send intents that may be attempted now: due, not terminal, oldest first (§15).

        A record already ``sent`` is retried with the same message id and body, because a crash
        between the send and its acknowledgement must re-send rather than lose the message.
        """
        at = self._clock() if now is None else now
        ready = [
            record
            for record in await self.pending(space, task_id=task_id)
            if record.state in (OutboxState.PENDING, OutboxState.SENT)
            and (record.next_due_at is None or record.next_due_at <= at)
        ]
        return tuple(ready[: (self._batch if limit is None else limit)])

    def now(self) -> datetime:
        """The clock every due decision is made against; the drain needs it to sleep wisely."""
        return self._clock()

    async def next_due_at(self, space: str) -> datetime | None:
        """When the earliest owed send in ``space`` becomes due again, or ``None`` if none waits.

        A send that failed for a retryable reason is parked on ``next_due_at``, and only a timer
        brings it back: the doorbell wakes the scan for newly recorded messages, not for the retry
        ladder. Without this the drain would wait for a signal that may never come and a retry in a
        quiet space would never be attempted (§15).
        """
        at = self._clock()
        soonest: datetime | None = None
        for record in await self.pending(space):
            moment = record.next_due_at
            if moment is None or moment <= at:
                continue
            if soonest is None or moment < soonest:
                soonest = moment
        return soonest

    async def drain(
        self, space: str, *, task_id: str | None = None, limit: int | None = None
    ) -> tuple[DeliveryFact, ...]:
        """Attempt every send intent that is due now and report each outcome honestly."""
        facts = []
        for record in await self.due(space, task_id=task_id, limit=limit):
            facts.append(await self.deliver_once(space, record))
        return tuple(facts)

    async def deliver_once(self, space: str, record: MissionOutbox) -> DeliveryFact:
        """Attempt one send, then commit its transport outcome in ONE transaction (§12.2, §15)."""
        async with self._lock_for(space, record.task_id):
            return await self._attempt(space, record)

    async def _attempt(self, space: str, record: MissionOutbox) -> DeliveryFact:
        """The send itself: render, recheck egress, charge data quota, deliver, then commit."""
        now = self._clock()
        # The row this attempt decides from is read HERE, under the task's send lock, not taken
        # from whatever the drain listed: a registration pass may have widened its body or refs
        # in between, and the message that leaves must be the one the row now authorizes (§12.2).
        record = await self._fresh(space, record.message_id) or record
        if record.state in _SETTLED_STATES:
            # ``ACKED`` belongs here with ``DONE``: another attempt already handed this message
            # over and the inbox answered, so re-sending it would deliver the same id twice (the
            # Mission must dedupe it) and charge the data budget again. Reporting it as not
            # acknowledged would also deny a receipt the row records (§15).
            return self._fact(
                record,
                acked=record.state is not OutboxState.BLOCKED,
                reason=f"terminal transport state {record.state.value}",
            )
        if record.next_due_at is not None and now < record.next_due_at:
            return self._fact(record, acked=False, retry_at=record.next_due_at, reason="not due")
        message = self._render(record)
        if message is None:
            return await self._settle(
                space,
                record,
                state=OutboxState.BLOCKED,
                acked=False,
                attempts=record.attempts,
                retry_at=None,
                reason="the outbox body is not a committed Core -> Missions message",
            )
        verdict = await self._egress(self._request(message, record))
        if not verdict.allowed:
            return await self._refuse(space, record, now=now, verdict=verdict)
        quota_after: MissionQuota | None = None
        if record.kind is OutboxKind.EVENT_INPUT:
            quota = await self._quota(space, record.task_id)
            charge = charge_quota(quota, now=now, data=True)
            if not charge.allowed:
                return await self._settle(
                    space,
                    record,
                    state=OutboxState.PENDING,
                    acked=False,
                    attempts=record.attempts,
                    retry_at=charge.retry_at,
                    reason=charge.reason,
                    quota=quota.model_copy(
                        update={"burst_tokens": charge.tokens, "refilled_at": now}
                    ),
                )
            # The refill and this charge are committed with the send's own outcome, so a restart
            # resumes from the balance this delivery actually spent, never a fresh burst (§15).
            quota_after = quota.model_copy(
                update={
                    "burst_tokens": charge.tokens,
                    "refilled_at": now,
                    "delivered": quota.delivered + 1,
                }
            )
        attempts = record.attempts + 1
        try:
            receipt = await self._inbox.deliver(message)
        except Exception as exc:  # an unsettled inbox call is transport, not a refusal
            logger.warning("mission send %s did not settle: %s", record.message_id, exc)
            return await self._settle(
                space,
                record,
                state=OutboxState.PENDING,
                acked=False,
                attempts=attempts,
                retry_at=now + timedelta(seconds=inputs.retry_delay(attempts)),
                reason=f"the inbox call did not settle: {exc}",
                sent_at=now,
                quota=quota_after,
            )
        if receipt.status is DeliveryStatus.RECEIVED:
            # Receipt only. The obligation (assignment and accepted processed evidence) stays.
            return await self._settle(
                space,
                record,
                state=OutboxState.ACKED,
                acked=True,
                attempts=attempts,
                retry_at=None,
                reason=None,
                sent_at=now,
                acked_at=now,
                quota=quota_after,
            )
        error = receipt.error
        explanation = error.explanation if error is not None else "the inbox refused the message"
        retryable = bool(error is not None and error.retryable)
        return await self._settle(
            space,
            record,
            state=OutboxState.PENDING if retryable else OutboxState.BLOCKED,
            acked=False,
            attempts=attempts,
            retry_at=(now + timedelta(seconds=inputs.retry_delay(attempts)) if retryable else None),
            reason=explanation,
            sent_at=now,
            quota=quota_after,
        )

    async def _refuse(
        self, space: str, record: MissionOutbox, *, now: datetime, verdict: EgressVerdict
    ) -> DeliveryFact:
        """A refused egress: a retryable one is rescheduled, a terminal one is kept blocked.

        A retryable refusal advances ``attempts`` like a failed send does. Keeping the counter
        still (the previous shape) pinned every retry to the ladder's first rung, so a task parked
        behind a lifecycle refusal was re-committed once a second for as long as it stayed paused
        instead of backing off to the documented 30 s interval (ADR ladder, §12.3).
        """
        attempts = record.attempts + 1
        return await self._settle(
            space,
            record,
            state=OutboxState.PENDING if verdict.retryable else OutboxState.BLOCKED,
            acked=False,
            attempts=attempts,
            retry_at=(
                now + timedelta(seconds=inputs.retry_delay(attempts)) if verdict.retryable else None
            ),
            reason=verdict.reason or "egress refused",
            sent_at=None,
        )

    async def _settle(
        self,
        space: str,
        record: MissionOutbox,
        *,
        state: OutboxState,
        acked: bool,
        attempts: int,
        retry_at: datetime | None,
        reason: str | None,
        sent_at: datetime | None = None,
        acked_at: datetime | None = None,
        quota: MissionQuota | None = None,
    ) -> DeliveryFact:
        """Commit the new transport state (and any quota refill) in one versioned transaction.

        The row handed in is the snapshot this attempt decided from, and it can be stale by the
        time the commit lands: registering a later route rewrites the SAME row's body, refs and
        route id while this sender is between its read and its write. Committing the stale copy
        would quietly revert that widening, and the delivered message would then name routes the
        row no longer does — or, worse, the row would keep refs egress had already re-authorized.

        So the transport fields are applied to a freshly read row and the write is CAS-tokened by
        the space version: a commit that landed in between makes this one fail with
        ``StaleDecision`` rather than overwrite it, and the attempt re-reads and retries. If the
        fresh row has meanwhile reached a terminal transport state, another attempt won the race
        and its answer stands; nothing is written over it.
        """
        for _ in range(_SETTLE_ATTEMPTS):
            # The version is read BEFORE the row: a commit landing in between then makes this
            # write stale instead of silently applying an older view, which is the safe order.
            version = await self._reader.version(space)
            current = await self._fresh(space, record.message_id) or record
            if current.state is not record.state and current.state in _SETTLED_STATES:
                return self._fact(
                    current,
                    acked=current.state is not OutboxState.BLOCKED,
                    reason="another attempt already settled this send",
                )
            if sent_at is None and (
                current.body_hash,
                current.route_id,
                current.required_refs,
            ) != (record.body_hash, record.route_id, record.required_refs):
                # Nothing left the house this attempt, and the authorization changed under it: a
                # later route widened the row after the egress verdict was reached on the old one.
                # That verdict was about facts that no longer hold, so the widening wins and the
                # send is retried against it instead of being settled with an answer it never
                # earned (§12.2). When the message DID go out, the same change is only provenance:
                # settling applies the transport fields to the widened row and keeps its bytes,
                # because re-sending under the same id would change what the id means (§12.1).
                return self._fact(
                    current,
                    acked=False,
                    retry_at=self._clock(),
                    reason="the send was re-authorized while it was being delivered",
                )
            updated = current.model_copy(
                update={
                    "state": state,
                    "attempts": max(attempts, current.attempts),
                    "next_due_at": retry_at,
                    "sent_at": sent_at if sent_at is not None else current.sent_at,
                    "acked_at": acked_at if acked_at is not None else current.acked_at,
                    "blocked_cause": reason if state is OutboxState.BLOCKED else None,
                }
            )
            extra: tuple[MissionWrite, ...] = ()
            if quota is not None:
                extra = (
                    MissionWrite(
                        key=keys.quota_key(quota.task_id), value=quota.model_dump(mode="json")
                    ),
                )
            try:
                await self._committer.commit_mission(
                    space,
                    MissionCommit(records=(updated,), extra=extra),
                    trigger="mission.delivery",
                    expected_version=version,
                )
            except StaleDecision:
                logger.debug(
                    "mission send %s changed while its transport outcome was being committed",
                    record.message_id,
                )
                continue
            return DeliveryFact(
                message_id=updated.message_id,
                task_id=updated.task_id,
                kind=updated.kind,
                state=state,
                acked=acked,
                obligation_kept=state is not OutboxState.DONE,
                attempts=updated.attempts,
                retry_at=retry_at,
                reason=reason,
            )
        # Every retry lost the race. Nothing was written, so the next drain decides again from the
        # state that actually won; when nothing left the house that is all there is to say (§12.2).
        if sent_at is None:
            return self._fact(
                record,
                acked=False,
                retry_at=self._clock(),
                reason="the transport outcome lost every race with a concurrent write",
            )
        # But a transport outcome is not the only thing worth keeping: this attempt may have put
        # bytes on the wire, and an unstamped row stays re-widenable, so a later route could
        # re-render a message the Mission already holds (§12.1). Stamp that fact on its own.
        stamped = await self._stamp(space, record, sent_at=sent_at, attempts=attempts, quota=quota)
        if stamped is None:
            logger.warning(
                "mission send %s may have left but its outcome could not be recorded",
                record.message_id,
            )
            return self._fact(
                record,
                acked=False,
                retry_at=self._clock(),
                reason="the transport outcome lost every race with a concurrent write",
            )
        settled = stamped.state in _SETTLED_STATES
        return self._fact(
            stamped,
            acked=settled and stamped.state is not OutboxState.BLOCKED,
            retry_at=None if settled else self._clock(),
            reason=(
                "another attempt already settled this send"
                if settled
                else "the transport outcome lost every race with a concurrent write"
            ),
        )

    async def _stamp(
        self,
        space: str,
        record: MissionOutbox,
        *,
        sent_at: datetime,
        attempts: int,
        quota: MissionQuota | None = None,
    ) -> MissionOutbox | None:
        """Record the one outcome that cannot wait: the bytes may have left (§12.1, §12.2).

        Called only after the full outcome lost every versioned race. ``sent_at`` is what keeps a
        later registration pass from re-rendering a message the Mission may already hold, so it is
        worth its own bounded retry; the attempt it cost is stamped with it so the ladder stays
        honest. Returns the row that was left behind, or ``None`` when nothing could be written.

        ``quota`` is the refill and charge this attempt computed before it handed the message over.
        A stamp that dropped it would leave the delivered budget one short of the bytes that did go
        out, and the sender would spend past its own ceiling until an unrelated commit caught the
        charge up (§15). It rides in the same transaction as the stamp, so the row can never say
        "this left" while the budget says nothing was spent.
        """
        extra: tuple[MissionWrite, ...] = ()
        if quota is not None:
            extra = (
                MissionWrite(
                    key=keys.quota_key(quota.task_id), value=quota.model_dump(mode="json")
                ),
            )
        for _ in range(_SETTLE_ATTEMPTS):
            version = await self._reader.version(space)
            current = await self._fresh(space, record.message_id) or record
            if current.state in _SETTLED_STATES:
                return current
            updated = current.model_copy(
                update={"attempts": max(attempts, current.attempts), "sent_at": sent_at}
            )
            try:
                await self._committer.commit_mission(
                    space,
                    MissionCommit(records=(updated,), extra=extra),
                    trigger="mission.delivery",
                    expected_version=version,
                )
            except StaleDecision:
                logger.debug(
                    "mission send %s changed while its sent stamp was being committed",
                    record.message_id,
                )
                continue
            return updated
        return None

    @staticmethod
    def _fact(
        record: MissionOutbox,
        *,
        acked: bool,
        retry_at: datetime | None = None,
        reason: str | None = None,
    ) -> DeliveryFact:
        """A fact for a record nothing was attempted on: no state change, no commit."""
        return DeliveryFact(
            message_id=record.message_id,
            task_id=record.task_id,
            kind=record.kind,
            state=record.state,
            acked=acked,
            obligation_kept=record.state is not OutboxState.DONE,
            attempts=record.attempts,
            retry_at=retry_at,
            reason=reason,
        )

    @staticmethod
    def _render(record: MissionOutbox) -> CoreToMission | None:
        """Render the committed send intent into its typed message; ``None`` when it is not one."""
        try:
            message = parse_mission_message(dict(record.body))
        except MissionProtocolError as exc:
            logger.warning("outbox %s has an unrenderable body: %s", record.message_id, exc)
            return None
        return message if isinstance(message, CoreToMission) else None

    @staticmethod
    def _request(message: CoreToMission, record: MissionOutbox) -> EgressRequest:
        """The egress facts of one pmessage, taken from its committed intent, never a cache."""
        return EgressRequest(
            space=message.space,
            task_id=record.task_id,
            message_id=record.message_id,
            kind=record.kind,
            owner_epoch=record.owner_epoch,
            dispatch_id=record.dispatch_id,
            attempt_id=record.attempt_id,
            route_id=record.route_id,
            control_id=record.control_id,
            required_refs=record.required_refs,
            body=dict(record.body),
        )

    async def _fresh(self, space: str, message_id: str) -> MissionOutbox | None:
        """The committed row for one send, read now, or ``None`` when it is absent or unreadable."""
        key = keys.outbox_key(message_id)
        stored = await self._reader.get(space, key)
        if stored is None:
            return None
        try:
            record = parse_mission_record(key, stored.value)
        except ValueError as exc:
            logger.warning("mission outbox row %s is unreadable: %s", key, exc)
            return None
        return record if isinstance(record, MissionOutbox) else None

    async def _quota(self, space: str, task_id: str) -> MissionQuota:
        """The task-wide data budget, restored across restarts rather than reset (§15)."""
        key = keys.quota_key(task_id)
        stored = await self._reader.get(space, key)
        if stored is not None:
            try:
                record = parse_mission_record(key, stored.value)
            except ValueError as exc:
                logger.warning("mission quota %s is unreadable: %s", key, exc)
            else:
                if isinstance(record, MissionQuota):
                    return record
        return new_quota(task_id, self._clock())

    @staticmethod
    def _outbox(key: str, value: Mapping[str, Any]) -> MissionOutbox | None:
        """Parse one stored send intent; an unreadable row is skipped, never guessed at."""
        try:
            record = parse_mission_record(key, value)
        except ValueError as exc:
            logger.warning("mission outbox %s is unreadable: %s", key, exc)
            return None
        return record if isinstance(record, MissionOutbox) else None

    def _lock_for(self, space: str, task_id: str) -> asyncio.Lock:
        """One drain at a time per task, so two sends never race the same outbox record.

        The lock is per task and not global, so a slow, high-traffic task cannot stall a normal
        one, normal ingress or a control (handoff §21.5 D16).
        """
        return self._locks.setdefault(f"{space}\x00{task_id}", asyncio.Lock())


def build_mission_delivery(
    reader: StateReader,
    committer: MissionCommitter,
    inbox: MissionInbox,
    *,
    clock: Callable[[], datetime],
    egress: EgressGate | None = None,
    batch: int = 32,
) -> MissionDelivery:
    """Build the Host outbox sender the Runtime holds (handoff §19, §20 slice 6).

    The composition root wires ``build_mission_delivery(state, core, missions_inbox, clock=...)``
    and keeps the result as ``Runtime.mission_delivery``.
    """
    return MissionDelivery(reader, committer, inbox, clock=clock, egress=egress, batch=batch)
