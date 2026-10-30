"""``CallPolicyAgent``: HyperAgent's one retry level for an engine call (ADR-0028 §6, #157).

A pass-through wrapper over a live agent. A ``TransientInferenceError`` (timeout, 429, 5xx, a
dropped connection) is retried with exponential backoff, up to ``CallPolicy.max_attempts``; any
other failure, ``BudgetExhaustedError`` included, is raised at once (``is_transient``). Adapters do
not retry on their own, so this is the only place one engine call is tried again.

Bounds: when an absolute ``deadline`` is supplied it bounds the retry sequence,
while ``AskBudget.max_seconds`` remains the per-attempt cap. Without a deadline,
``AskBudget.max_seconds`` bounds the entire sequence, including backoff and re-asks.
An ask that sets no ``max_seconds`` takes the deployment's configured ``ask_seconds`` (#564):
``DEFAULT_ASK_SECONDS`` unless ``--agent-timeout`` names a longer limit, so a slow model can be
given more time without every task naming it. An ask that sets its own bound keeps it.
Each attempt receives at most the remaining time; token/cost limits remain adapter-enforced.
No retry starts when the backoff would consume the remaining time. ``ask`` forwards no reply
deltas, so a retry never repeats output a caller already saw. The lane's trigger-level retry
(two attempts for a live agent) is only for outages longer than this policy's waits.

An answer after a retry adds the engine calls of the failed attempts to ``calls`` (each failure's
``InferenceError.calls``: 1, or 2 when the adapter's one re-ask was the call that failed), so a
decision's cost basis shows every call that was made. A retry asks the whole question again,
including a first call that already answered before its re-ask failed; the extra spend is in
``calls``, not hidden.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.hyper_agent.adapters.agents._render import add_known, with_unmeasured
from ppma.hyper_agent.ports import (
    DEFAULT_ASK_SECONDS,
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    InferenceError,
    TransientInferenceError,
    Usage,
    is_transient,
)
from ppma.hyper_agent.ports.errors import EngineUnavailableError

if TYPE_CHECKING:
    from ppma.hyper_agent.ports import Agent

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CallPolicy:
    """How often and how patiently one engine call is retried.

    ``max_attempts`` counts the first try; the wait before attempt ``n + 1`` is
    ``min(max_delay, base_delay * 2**(n - 1))``. The default waits 2, 4, 8 and 16 s (30 s in
    all), long enough for the ssh tunnel to a model to reconnect (5-30 s, PPMA#200).

    ``jitter`` spreads a wait by up to that fraction (``0.25``: +0-25 %, still inside
    ``max_delay``) so callers sharing one gateway do not retry in step. An engine's
    ``retry_after`` (a 429's ``Retry-After``) raises the wait to at least that long, never above
    ``max_retry_after`` (default 0: ignored); with that cap and the ask's wall budget the
    sequence stays bounded.
    """

    max_attempts: int = 5
    base_delay: float = 2.0
    max_delay: float = 16.0
    jitter: float = 0.0
    max_retry_after: float = 0.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("CallPolicy.max_attempts must be at least 1")
        if self.base_delay < 0 or self.max_delay < 0:
            raise ValueError("CallPolicy delays must not be negative")
        if self.jitter < 0 or self.max_retry_after < 0:
            raise ValueError("CallPolicy jitter and max_retry_after must not be negative")

    def delay(self, attempt: int, retry_after: float | None = None, roll: float = 0.0) -> float:
        """Seconds to wait after failed attempt ``attempt`` before the next one.

        ``roll`` in [0, 1) scales the jitter; ``retry_after`` is the engine's own request.
        """
        wait = min(self.max_delay, self.base_delay * (2.0 ** (attempt - 1)))
        cap = self.max_delay
        if retry_after is not None and retry_after > 0:
            # The engine's request lifts the wait, and the ceiling with it, only as far as
            # ``max_retry_after``; a header naming less than the backoff changes nothing.
            requested = min(retry_after, self.max_retry_after)
            if requested > wait:
                wait = requested
                cap = max(cap, requested)
        # Jitter is spread inside the ceiling, so no wait exceeds it.
        return float(min(cap, wait * (1.0 + self.jitter * roll)))


DEFAULT_CALL_POLICY = CallPolicy()

LOCAL_RETRY = CallPolicy(max_attempts=2, base_delay=1.0, max_delay=2.0, jitter=0.25)
"""The local leg's own retry level (#2125): exactly one retry, inside the router's local slice.

A loopback engine fails for reasons that pass in a second - a model load on first use, a cold-start
read timeout, a daemon restart - and without a retry each of them moved the ask to the paid API with
the owner's context in it. One retry, not the paid engines' five: the local slice is the scarce
resource here, and the API still has to get its turn inside the same ask. ``LocalQueueTimeoutError``
is not retried at all (``is_transient``), because nothing was sent and another attempt would only
queue behind the send that held the slot.
"""


class CallPolicyAgent:
    """Retries the inner agent's transient failures; see the module docstring."""

    def __init__(
        self,
        inner: Agent,
        *,
        clock: Callable[[], datetime],
        policy: CallPolicy = DEFAULT_CALL_POLICY,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        ask_seconds: float = DEFAULT_ASK_SECONDS,
        roll: Callable[[], float] = random.random,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        if not math.isfinite(ask_seconds) or ask_seconds <= 0:
            raise ValueError("CallPolicyAgent.ask_seconds must be a positive, finite number")
        self._inner = inner
        self._clock = clock
        self._policy = policy
        self._sleep = sleep
        self._roll = roll
        self._ask_seconds = ask_seconds
        self._profiling = profiling

    @property
    def name(self) -> str:
        """The wrapped agent's id (provenance names the agent that answered)."""
        return self._inner.name

    def _budgeted(self, request: AskRequest) -> AskRequest:
        """``request`` with the deployment's wall limit where it sets none (#564).

        A task that needs its own bound sets ``AskBudget.max_seconds`` and keeps it; a deadline
        still bounds the ask whatever this is.
        """
        if request.budget.max_seconds is not None:
            return request
        return replace(request, budget=replace(request.budget, max_seconds=self._ask_seconds))

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Bound the entire retry sequence by one wall-clock budget and deadline."""
        request = self._budgeted(request)
        # ``_budgeted`` filled an unset bound; the fallback keeps the type concrete.
        budget_seconds = (
            request.budget.max_seconds
            if request.budget.max_seconds is not None
            else self._ask_seconds
        )
        loop = asyncio.get_running_loop()
        limit = (
            (request.deadline - self._clock()).total_seconds()
            if request.deadline is not None
            else budget_seconds
        )
        if limit <= 0 or budget_seconds <= 0:
            error = BudgetExhaustedError("ask time budget exhausted")
            error.calls = 0  # No adapter invocation was attempted.
            raise error

        expires = loop.time() + limit
        timeout_scope = asyncio.timeout_at(expires)
        failed_calls = 0
        failed_usage: Usage | None = None
        unmeasured = False
        """Whether a failed leg reported no usage at all, so the total is a lower bound (#2021)."""
        in_flight = False
        try:
            async with timeout_scope:
                attempt = 1
                while True:
                    remaining = expires - loop.time()
                    if remaining <= 0:
                        error = BudgetExhaustedError("ask time budget exhausted")
                        error.calls = failed_calls
                        error.usage = with_unmeasured(failed_usage, unmeasured)
                        raise error
                    # The adapter receives the *remaining* wall budget, not a fresh
                    # full budget on every attempt (including its shape re-ask).
                    bounded = replace(
                        request,
                        budget=replace(
                            request.budget,
                            max_seconds=min(budget_seconds, remaining),
                        ),
                    )
                    try:
                        in_flight = True
                        # One span per real attempt: the retry policy's own layer (#1530 §7).
                        with self._profiling.profiler.span(
                            "engine.attempt",
                            component=Component.HYPER_AGENT,
                            attempt=attempt,
                        ):
                            answer = await self._inner.ask(bounded)
                        in_flight = False
                    except Exception as exc:
                        in_flight = False
                        # A leg that reported nothing leaves its usage unknown, never a measured
                        # zero; the total is then marked a lower bound (#2021).
                        leg_usage = exc.usage if isinstance(exc, InferenceError) else None
                        if leg_usage is None:
                            unmeasured = True
                        if (
                            isinstance(exc, EngineUnavailableError)
                            or not is_transient(exc)
                            or attempt >= self._policy.max_attempts
                        ):
                            if isinstance(exc, InferenceError):
                                exc.calls += failed_calls
                                if failed_usage is not None:
                                    exc.usage = with_unmeasured(
                                        add_known(failed_usage, leg_usage), unmeasured
                                    )
                            raise
                        failed_calls += exc.calls if isinstance(exc, InferenceError) else 1
                        failed_usage = add_known(failed_usage, leg_usage)
                        delay = self._policy.delay(
                            attempt,
                            exc.retry_after if isinstance(exc, TransientInferenceError) else None,
                            self._roll() if self._policy.jitter else 0.0,
                        )
                        if delay >= expires - loop.time() or not self._fits(request, delay):
                            if isinstance(exc, InferenceError):
                                exc.calls += failed_calls - exc.calls
                                exc.usage = with_unmeasured(failed_usage, unmeasured)
                            raise
                        # The error's *type* is named, never its text (#773 A05): a provider that
                        # quotes the prompt back in its error message would otherwise put the
                        # question in the log, and this line now also covers the local leg (#2125).
                        _LOG.warning(
                            "ask task=%s transient failure (attempt %d/%d), retrying in %.2fs: %s",
                            request.task,
                            attempt,
                            self._policy.max_attempts,
                            delay,
                            type(exc).__name__,
                        )
                        with self._profiling.profiler.span(
                            "engine.retry_wait", component=Component.HYPER_AGENT
                        ):
                            await self._sleep(delay)
                        attempt += 1
                        continue
                    if failed_calls == 0:
                        return answer
                    return replace(
                        answer,
                        calls=answer.calls + failed_calls,
                        usage=with_unmeasured(add_known(failed_usage, answer.usage), unmeasured),
                    )
        except TimeoutError as exc:
            if not timeout_scope.expired():
                raise  # Preserve a bare adapter TimeoutError as permanent.
            error = BudgetExhaustedError("ask time budget exhausted")
            error.calls = failed_calls + int(in_flight)
            error.usage = with_unmeasured(failed_usage, unmeasured)
            raise error from exc

    def _fits(self, request: AskRequest, delay: float) -> bool:
        """Whether a retry after delay still starts before the absolute deadline."""
        if request.deadline is None:
            return True
        return self._clock() + timedelta(seconds=delay) < request.deadline


if TYPE_CHECKING:
    from ppma.hyper_agent.adapters.agents.fake import FakeAgent

    _check_agent: Agent = CallPolicyAgent(FakeAgent(clock=datetime.now), clock=datetime.now)
