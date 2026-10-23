"""One interactive ask, two possible engines, at most one switch (PPMA#773 §11).

The owner's dial picks which engine is tried *first*; it never decides what an engine may see
(ADR-0033 stays the authority on that). Either end of the dial still allows one failure switch,
because the two engines fall back for different reasons: the local model is the API's
availability fallback, and the API is the local model's quality fallback.

This adapter deliberately answers whole ``ask``\\ s: it switches before an answer exists, never
after one. A rejected answer is not resurrected by asking the other model — that is the quality
fallback's separate job (§13) — and a streamed reply that has already sent a delta is never
re-routed, because the caller has seen it.

With routing off, or with no local engine bound, the ask goes straight to the API leg: no extra
call, no shortened deadline, no changed provenance. An install that never attaches a local model
behaves exactly as it did before this module existed.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats, reason_for
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import (
    BudgetExhaustedError,
    NotClearedError,
    TransientInferenceError,
)
from ppma.hyper_agent.ports.settings import RouteTarget, RoutingView, SwitchReason

logger = logging.getLogger(__name__)

FIRST_SLICE_SECONDS = 15.0
"""The most the first target of an interactive reply may take (§11.2)."""
BACKUP_SLICE_SECONDS = 12.0
"""The most the other target gets after the first one failed."""
FINALIZE_RESERVE_SECONDS = 2.0
"""Time kept back from the owner's bound for the checks and the final answer."""
MIN_SLICE_SECONDS = 2.0
"""Below this an attempt cannot answer, so it is not started at all."""

Target = RouteTarget

_SWITCHABLE: tuple[type[BaseException], ...] = (
    TransientInferenceError,
    NotClearedError,
    BudgetExhaustedError,
    TimeoutError,
    OSError,
)
"""Failures the *other* target could survive: a timeout, a transport error, a refusal.

Anything else is a defect or a permanent configuration error and propagates at once: switching
would only pay twice for the same failure. Nothing here is ever retried by this adapter — each
leg's own call policy owns retries (ADR-0028 §6), so one switch means at most one second target.
"""


class LocalSends:
    """How many local sends are in flight, so an uninstall can wait for them (§8.2, D15).

    Deleting a model while a reply is being written turns that reply into a failure the owner did
    not cause, so the delete reads this first and gives the sends already running a bounded chance
    to finish. The count lives here because this adapter is the one place a local send is
    dispatched; the binding is forgotten before the wait, so no *new* send can join it.
    """

    def __init__(self) -> None:
        self._count = 0
        self._idle = asyncio.Event()
        self._idle.set()

    @property
    def count(self) -> int:
        """How many local sends are being written right now."""
        return self._count

    def begin(self) -> None:
        """Count one send as started."""
        self._count += 1
        self._idle.clear()

    def end(self) -> None:
        """Count one send as finished, waking a waiting uninstall when the last one does."""
        self._count = max(self._count - 1, 0)
        if self._count == 0:
            self._idle.set()

    async def wait_idle(self, seconds: float) -> bool:
        """Wait up to ``seconds`` for every send to finish; ``False`` when one is still running."""
        if self._count == 0:
            return True
        try:
            await asyncio.wait_for(self._idle.wait(), timeout=max(seconds, 0.0))
        except TimeoutError:
            return False
        return True


def slices(remaining: float) -> tuple[float, float]:
    """The first target's slice and the other's, from the time actually left of the bound."""
    budget = remaining - FINALIZE_RESERVE_SECONDS
    if budget < MIN_SLICE_SECONDS:
        return 0.0, 0.0
    # Keep a whole backup slice if that still leaves the first target a usable slice; otherwise
    # keep only the backup's minimum, so the first target gets the time instead of losing it.
    room = budget - BACKUP_SLICE_SECONDS
    if room < MIN_SLICE_SECONDS:
        room = budget - MIN_SLICE_SECONDS
    first = budget if room < MIN_SLICE_SECONDS else min(FIRST_SLICE_SECONDS, room)
    backup = min(BACKUP_SLICE_SECONDS, budget - first)
    return first, backup if backup >= MIN_SLICE_SECONDS else 0.0


def attempt_seconds(remaining: float, index: int) -> float:
    """How long attempt ``index`` may take, from the time actually left of the owner's bound.

    One reply, one bound: 30 s cover the queue, both attempts and the final answer. The first
    attempt gets at most 15 s and a later one at most 12 s, which keeps at least 3 s of a 30 s
    bound for the checks and the answer itself. When less time is left, the first attempt takes
    what is left (minus the reserve) instead of being split into two unusable slices, and a
    backup is only worth starting when its own minimum is still available.
    """
    first, backup = slices(remaining)
    return first if index == 0 else backup


def _bounded(request: AskRequest, now: datetime, seconds: float) -> AskRequest:
    """``request`` ending at the attempt's slice, never later than the caller's own deadline."""
    expiry = now + timedelta(seconds=seconds)
    if request.deadline is not None and request.deadline <= expiry:
        return request
    return replace(request, deadline=expiry)


class LocalRouterAgent:
    """Try the preferred engine, then at most once the other one, inside one reply's bound.

    ``api`` is the engine the install already had (the runtime agent over the main slot);
    ``local`` reads the current local binding, because the owner attaches or detaches it while
    the process runs. ``state`` reads the saved preference on every ask, so flipping the switch
    or the dial in the app takes effect on the next question with no restart.
    """

    def __init__(
        self,
        api: Agent,
        local: Callable[[], Agent | None],
        *,
        state: Callable[[], RoutingView],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        stats: SwitchStats | None = None,
        sends: LocalSends | None = None,
    ) -> None:
        # Named ``_inner`` like every other decorator here, so the chain walks through to the
        # runtime agent it wraps (the API leg) without knowing about this adapter.
        self._inner = api
        self._local = local
        self._state = state
        self._clock = clock
        # Counts of what routing actually did (#773 §16); None keeps a bare router testable.
        self._stats = stats
        # Counts the local sends in flight, which an uninstall waits for before deleting (§8.2).
        self._sends = sends

    @property
    def name(self) -> str:
        """A stable adapter name for provenance and logs."""
        return "local-router"

    def _order(self, view: RoutingView) -> tuple[tuple[Target, Agent], ...]:
        """The targets in the order the dial asks for; ``50`` and above start with the API."""
        local = self._local()
        if local is None:
            return (("api", self._inner),)
        # 0-49 tries local first, 50-100 the API first: a tie goes to the API (§10.3), so the
        # dial's midpoint is the API's, and no position forbids the other target.
        if view.settings.strictness < 50:
            return (("local", local), ("api", self._inner))
        return (("api", self._inner), ("local", local))

    def _record(
        self, first: Target, answered: Target | None, reason: SwitchReason | None = None
    ) -> None:
        """Count one routed ask, if a counter was wired (#773 §16)."""
        if self._stats is not None:
            self._stats.record(first=first, answered=answered, reason=reason)

    async def _send(self, target: Target, agent: Agent, request: AskRequest) -> AskAnswer:
        """Ask one target, counting a local send so an uninstall can wait for it (§8.2, D15)."""
        if target != "local" or self._sends is None:
            return await agent.ask(request)
        self._sends.begin()
        try:
            return await agent.ask(request)
        finally:
            self._sends.end()

    async def ask(self, request: AskRequest) -> AskAnswer:
        view = self._state()
        if not view.settings.enabled or self._local() is None:
            # Off, or nothing local to try: the API leg answers exactly as it did before (#773).
            return await self._inner.ask(request)
        order = self._order(view)
        first = order[0][0]
        started = self._clock()
        bound = started + timedelta(seconds=view.settings.interactive_deadline_seconds)
        if request.deadline is not None and request.deadline < bound:
            bound = request.deadline
        last: BaseException | None = None
        reasons: list[SwitchReason] = []
        for index, (target, agent) in enumerate(order):
            if index > view.settings.max_target_switches:
                break
            seconds = attempt_seconds((bound - self._clock()).total_seconds(), index)
            if seconds < MIN_SLICE_SECONDS:
                break
            try:
                answer = await self._send(target, agent, _bounded(request, self._clock(), seconds))
            except _SWITCHABLE as exc:
                logger.info(
                    "routing: %s did not answer %s (%s); trying the other target",
                    target,
                    request.task,
                    type(exc).__name__,
                )
                reasons.append(reason_for(exc))
                last = exc
                continue
            if index:
                logger.info("routing: %s answered %s after one switch", target, request.task)
            # A switch is counted with the failure that caused it, so the reason belongs to the
            # target that did not answer rather than to the one that did.
            self._record(first, target, reasons[0] if reasons else None)
            return answer
        self._record(first, None, reasons[-1] if reasons else "out-of-time")
        if last is not None:
            raise last
        raise BudgetExhaustedError("the interactive reply deadline left no time to try an engine")
