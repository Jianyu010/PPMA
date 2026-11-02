"""One concurrency pool per service class, so System-2 work cannot starve System-1 (#154).

The lanes decide *what work* runs; this keeps the *engines* behind them from sharing one
bottleneck. A System-2 flood — a history import asking for hundreds of extractions — would
otherwise sit in the engine's queue in front of the next triage decision, and System 1 would wait
for work that has no deadline to miss.

So the pool keeps headroom: System-2 asks together never hold more than ``capacity`` minus
``system1_headroom`` slots, whether or not a System-1 ask is waiting, and a System-1 ask always
gets the next free slot ahead of any queued System-2 ask. System 1 can use the whole pool. No
rate limit is implied (ADR-0028 Amendment 1): a slot is a slot in flight, never a count per
second, and a freed slot is handed straight to the next waiter.

The pool bounds concurrency, and a queued ask's wait by the deadline it carries: an ask that
cannot get a slot by then is refused with ``BudgetExhaustedError`` (nothing sent) rather than
blocking a lane past its budget, so the Core can answer by rule (ADR-0028 §7). A System-1 ask
that names no deadline is given one from the wall bound it already has — its own
``AskBudget.max_seconds``, or the deployment's ``ask_seconds`` (#564) — so a gate ask, which
carries no deadline of its own, cannot queue past the time the runtime was willing to give it
either (#154). System 2 keeps the wait it always had: it has no deadline to miss. Retries, the
per-attempt timeout and the money budget stay where they are (``call_policy``, ``tally``); the
pool adds no retry of its own and passes every answer and every failure through unchanged.

Waiters are plain futures, like ``core.facade.locks.UrgentFirstLock``: the event loop hands the
slot over synchronously on release, so no lock or condition binds the pool to one loop, and an
ask cancelled while it waits never holds a slot nobody can free.
"""

from __future__ import annotations

import asyncio
import math
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from ppma.hyper_agent.ports import (
    DEFAULT_ASK_SECONDS,
    Agent,
    AskAnswer,
    AskRequest,
    ServiceClass,
    service_class,
)
from ppma.hyper_agent.ports.errors import BudgetExhaustedError


def _now() -> datetime:
    """The default clock: the wall time a request's deadline is measured against."""
    return datetime.now(UTC)


CAPACITY = 14
"""How many asks may be at an engine at once, both classes together.

The Runtime's lanes can have about eleven asks in flight (one response, four interactive, four
background, one dispatch, one mission), so System 2 alone never queues either: ``capacity`` minus
``system1_headroom`` is 12, above that peak. The bound is for a runaway producer, not a rate.
"""

SYSTEM1_HEADROOM = 2
"""Slots System-2 asks never use, so a System-1 ask always finds one free."""


class PooledAgent:
    """An agent whose asks share a concurrency pool split by service class (#154)."""

    def __init__(
        self,
        inner: Agent,
        *,
        capacity: int = CAPACITY,
        system1_headroom: int = SYSTEM1_HEADROOM,
        clock: Callable[[], datetime] = _now,
        ask_seconds: float = DEFAULT_ASK_SECONDS,
    ) -> None:
        if capacity < 1:
            raise ValueError("the pool needs at least one slot")
        if not 0 <= system1_headroom < capacity:
            raise ValueError("the System-1 headroom must be at least 0 and smaller than capacity")
        if not math.isfinite(ask_seconds) or ask_seconds <= 0:
            raise ValueError("the pool's ask_seconds must be a positive, finite number")
        self._inner = inner
        self._capacity = capacity
        self._system2_capacity = capacity - system1_headroom
        self._clock = clock
        self._ask_seconds = ask_seconds
        self._in_flight: dict[ServiceClass, int] = {
            ServiceClass.SYSTEM1: 0,
            ServiceClass.SYSTEM2: 0,
        }
        self._system1_waiters: deque[asyncio.Future[None]] = deque()
        self._system2_waiters: deque[asyncio.Future[None]] = deque()

    @property
    def name(self) -> str:
        """The wrapped agent's id; the pool adds no engine of its own."""
        return self._inner.name

    @property
    def in_flight(self) -> dict[ServiceClass, int]:
        """How many asks of each class the inner agent is running right now."""
        return dict(self._in_flight)

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer through the inner agent, holding one slot of the request's class."""
        klass = service_class(request)
        request = self._deadlined(request, klass)
        await self._acquire(klass, request.deadline)
        try:
            return await self._inner.ask(request)
        finally:
            self._release(klass)

    def _deadlined(self, request: AskRequest, klass: ServiceClass) -> AskRequest:
        """A System-1 ``request`` with an absolute deadline when it names none (#154).

        The Core sets a deadline where the answer stops being wanted (a wake-relative exit
        check, say), and that one is kept. A System-1 ask that names none still has the wall
        bound the deployment gives it — its own ``AskBudget.max_seconds``, else ``ask_seconds``
        (#564) — and stamping it is what lets the pool refuse a slot that arrives too late,
        instead of letting the ask queue behind another System-1 ask with no bound.

        System 2 is left exactly as it was: open work has no deadline to miss, and its share of
        the pool is held back so it never makes a System-1 ask wait. Giving it one here would
        refuse a sustained backlog that used to be answered, not keep System 1 from waiting.
        """
        if klass is not ServiceClass.SYSTEM1 or request.deadline is not None:
            return request
        seconds = request.budget.max_seconds
        return replace(
            request,
            deadline=self._clock()
            + timedelta(seconds=self._ask_seconds if seconds is None else seconds),
        )

    def _admits(self, klass: ServiceClass) -> bool:
        """Whether an ask of ``klass`` may take a slot now."""
        total = self._in_flight[ServiceClass.SYSTEM1] + self._in_flight[ServiceClass.SYSTEM2]
        if total >= self._capacity:
            return False
        if klass is ServiceClass.SYSTEM1:
            return True
        # A waiting System-1 ask takes the next free slot: System 1 never queues behind work it
        # did not ask for.
        return (
            self._in_flight[ServiceClass.SYSTEM2] < self._system2_capacity
            and not self._system1_waiters
        )

    async def _acquire(self, klass: ServiceClass, deadline: datetime | None) -> None:
        if self._admits(klass):
            self._in_flight[klass] += 1
            return
        wait = None if deadline is None else (deadline - self._clock()).total_seconds()
        if wait is not None and wait <= 0:
            raise _spent(klass)
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        queue = self._system1_waiters if klass is ServiceClass.SYSTEM1 else self._system2_waiters
        queue.append(waiter)
        try:
            if wait is None:
                await waiter
            else:
                # Never hold a lane past the budget the Core set for this ask: a slot that
                # arrives too late is no use, and the Core answers by rule.
                async with asyncio.timeout(wait):
                    await waiter
        except TimeoutError:
            self._abandon(klass, waiter, queue)
            raise _spent(klass) from None
        except asyncio.CancelledError:
            self._abandon(klass, waiter, queue)
            raise

    def _abandon(
        self, klass: ServiceClass, waiter: asyncio.Future[None], queue: deque[asyncio.Future[None]]
    ) -> None:
        """Give up on a queued slot: release one handed over anyway, else leave the queue."""
        if waiter.done() and not waiter.cancelled():
            # Handed a slot just as the ask gave up: pass it on, never keep it.
            self._release(klass)
        elif waiter in queue:  # a release may already have dropped it
            queue.remove(waiter)

    def _release(self, klass: ServiceClass) -> None:
        self._in_flight[klass] -= 1
        self._hand_over()

    def _hand_over(self) -> None:
        """Give a free slot to the oldest waiting System-1 ask first, else the oldest System-2."""
        for klass, queue in (
            (ServiceClass.SYSTEM1, self._system1_waiters),
            (ServiceClass.SYSTEM2, self._system2_waiters),
        ):
            while queue:
                waiter = queue.popleft()
                if waiter.done():
                    continue
                if not self._admits(klass):
                    queue.appendleft(waiter)
                    return
                self._in_flight[klass] += 1
                waiter.set_result(None)
                return


def _spent(klass: ServiceClass) -> BudgetExhaustedError:
    """The refusal for an ask that could not get a slot by its deadline: nothing was sent."""
    error = BudgetExhaustedError(f"no {klass.value} slot before the ask's deadline")
    error.calls = 0
    return error
