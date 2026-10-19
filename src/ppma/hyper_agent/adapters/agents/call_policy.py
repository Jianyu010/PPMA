"""``CallPolicyAgent``: HyperAgent's one retry level for an engine call (ADR-0028 §6, #157).

A pass-through wrapper over a live agent. A ``TransientInferenceError`` (timeout, 429, 5xx, a
dropped connection) is retried with exponential backoff, up to ``CallPolicy.max_attempts``; any
other failure, ``BudgetExhaustedError`` included, is raised at once (``is_transient``). Adapters do
not retry on their own, so this is the only place one engine call is tried again.

Bounds: when an absolute ``deadline`` is supplied it bounds the retry sequence,
while ``AskBudget.max_seconds`` remains the per-attempt cap. Without a deadline,
``AskBudget.max_seconds`` bounds the entire sequence, including backoff and re-asks.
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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from ppma.hyper_agent.ports import (
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    InferenceError,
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
    """

    max_attempts: int = 5
    base_delay: float = 2.0
    max_delay: float = 16.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("CallPolicy.max_attempts must be at least 1")
        if self.base_delay < 0 or self.max_delay < 0:
            raise ValueError("CallPolicy delays must not be negative")

    def delay(self, attempt: int) -> float:
        """Seconds to wait after failed attempt ``attempt`` before the next one."""
        return float(min(self.max_delay, self.base_delay * (2.0 ** (attempt - 1))))


DEFAULT_CALL_POLICY = CallPolicy()


class CallPolicyAgent:
    """Retries the inner agent's transient failures; see the module docstring."""

    def __init__(
        self,
        inner: Agent,
        *,
        clock: Callable[[], datetime],
        policy: CallPolicy = DEFAULT_CALL_POLICY,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._inner = inner
        self._clock = clock
        self._policy = policy
        self._sleep = sleep

    @property
    def name(self) -> str:
        """The wrapped agent's id (provenance names the agent that answered)."""
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Bound the entire retry sequence by one wall-clock budget and deadline."""
        loop = asyncio.get_running_loop()
        limit = (
            (request.deadline - self._clock()).total_seconds()
            if request.deadline is not None
            else request.budget.max_seconds
        )
        if limit <= 0 or request.budget.max_seconds <= 0:
            error = BudgetExhaustedError("ask time budget exhausted")
            error.calls = 0  # No adapter invocation was attempted.
            raise error

        expires = loop.time() + limit
        timeout_scope = asyncio.timeout_at(expires)
        failed_calls = 0
        in_flight = False
        try:
            async with timeout_scope:
                attempt = 1
                while True:
                    remaining = expires - loop.time()
                    if remaining <= 0:
                        error = BudgetExhaustedError("ask time budget exhausted")
                        error.calls = failed_calls
                        raise error
                    # The adapter receives the *remaining* wall budget, not a fresh
                    # full budget on every attempt (including its shape re-ask).
                    bounded = replace(
                        request,
                        budget=replace(
                            request.budget,
                            max_seconds=min(request.budget.max_seconds, remaining),
                        ),
                    )
                    try:
                        in_flight = True
                        answer = await self._inner.ask(bounded)
                        in_flight = False
                    except Exception as exc:
                        in_flight = False
                        if (
                            isinstance(exc, EngineUnavailableError)
                            or not is_transient(exc)
                            or attempt >= self._policy.max_attempts
                        ):
                            if isinstance(exc, InferenceError):
                                exc.calls += failed_calls
                            raise
                        failed_calls += exc.calls if isinstance(exc, InferenceError) else 1
                        delay = self._policy.delay(attempt)
                        if delay >= expires - loop.time() or not self._fits(request, delay):
                            if isinstance(exc, InferenceError):
                                exc.calls += failed_calls - exc.calls
                            raise
                        _LOG.warning(
                            "ask task=%s transient failure (attempt %d/%d), retrying in %.2fs: %s",
                            request.task,
                            attempt,
                            self._policy.max_attempts,
                            delay,
                            exc,
                        )
                        await self._sleep(delay)
                        attempt += 1
                        continue
                    if failed_calls == 0:
                        return answer
                    return replace(answer, calls=answer.calls + failed_calls)
        except TimeoutError as exc:
            if not timeout_scope.expired():
                raise  # Preserve a bare adapter TimeoutError as permanent.
            error = BudgetExhaustedError("ask time budget exhausted")
            error.calls = failed_calls + int(in_flight)
            raise error from exc

    def _fits(self, request: AskRequest, delay: float) -> bool:
        """Whether a retry after delay still starts before the absolute deadline."""
        if request.deadline is None:
            return True
        return self._clock() + timedelta(seconds=delay) < request.deadline


if TYPE_CHECKING:
    from ppma.hyper_agent.adapters.agents.fake import FakeAgent

    _check_agent: Agent = CallPolicyAgent(FakeAgent(clock=datetime.now), clock=datetime.now)
