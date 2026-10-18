"""``TallyAgent``: counts live calls against cassette hits for a take (PPMA#324).

A pass-through wrapper over the agent the Core asks. Each answer is classified by its provenance
(``ReplayAgent`` marks a cassette hit ``replay:``; anything else was answered live) and added to
that side's tally of asks, calls and tokens; a ``ReplayMiss`` is counted as a miss and
re-raised. Any other failed ask is counted by kind and re-raised: ``transient`` (the call policy
gave up on it; the lane may retry the trigger) or ``permanent``. ``tasks`` counts each task's
live answers, hits, calls and failures, which is what the nightly soak compares night to night
(PPMA#330). An engine's refusal (``NotClearedError``, ADR-0033) is a permanent failure and is also
counted as ``not_cleared``, per task and in total, so over-blocking is measurable (#437), and
the latest ``RECENT_REFUSALS`` are kept with their task, engine, level and missing labels
(``refused``), so the home screen can say what was set aside while it still applies (#530).
``snapshot`` renders the tally for ``/_local/status``. The wrapper changes no request and no answer.

``CallCap`` caps a take's engine calls (the nightly soak, #442). ``CappedAgent`` sits at the engine
edge, under the call policy, so every attempt counts when it is sent: a failed attempt and each of
the policy's retries included (a cassette hit too, which only ``replay`` has). Once ``max_calls``
attempts were sent, every further attempt is refused with ``BudgetExhaustedError`` (permanent:
nothing sent, no retry) and counted under ``cap.refused``. An adapter's shape re-ask (spec §15) is
a second engine call inside one attempt: it is counted when the attempt returns (``calls`` on the
answer or the error), so a take can end at most one call over its cap but never runs on past it.
A ``TallyAgent`` given the cap reports it and puts a mission's own agent (``over``) under it too.
Each admitted ask reserves one potential shape re-ask until it settles. Multiple asks may
run concurrently without exceeding the documented one-extra-call bound (for adapters that
make at most one shape re-ask per attempt). While reservations are pending, a new attempt
may be conservatively refused even if final usage proves smaller. A cancelled/unknown
in-flight ask retains its reservation because actual egress cannot be confirmed.
"""

import asyncio
from collections import deque
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ppma.hyper_agent.adapters.replay.cassette import REPLAY_MARK, CassetteStore, ReplayMiss
from ppma.hyper_agent.ports import (
    Agent,
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    InferenceError,
    NotClearedError,
    TransientInferenceError,
)

RECENT_REFUSALS = 50
"""Engine refusals ``TallyAgent`` keeps, newest last (#530)."""

_TASK_COUNTS = ("live", "hits", "calls", "transient", "permanent", "not_cleared")


class CallCap:
    """A take's budget of engine calls: ``admit`` counts one sent attempt, or refuses it."""

    def __init__(self, max_calls: int) -> None:
        if max_calls < 0:
            raise ValueError(f"max_calls must be >= 0, got {max_calls}")
        self.max_calls = max_calls
        self.sent = 0
        self.refused = 0
        # A take runs on one event loop. Every admitted attempt can spend one
        # additional shape re-ask; reserve it before any asynchronous engine I/O.
        self._pending_reasks = 0
        # Mark one logical request forwarded through nested pass-through wrappers.
        # A changed request or child task must still undergo its own admission.
        self._active_call: ContextVar[
            tuple[asyncio.Task[Any] | None, AskRequest] | None
        ] = ContextVar("ppma_call_cap_active_request", default=None)

    def admit(self) -> None:
        """Count one attempt about to be sent; raise ``BudgetExhaustedError`` once spent."""
        if self.sent + self._pending_reasks >= self.max_calls:
            self.refused += 1
            state = "reserved by in-flight attempts" if self._pending_reasks else "spent"
            error = BudgetExhaustedError(
                f"the take's cap of {self.max_calls} model calls is {state}; nothing was sent"
            )
            error.calls = 0
            raise error
        self.sent += 1
        self._pending_reasks += 1

    def charge(self, calls: int) -> None:
        """Reconcile observed calls and release one pending re-ask reservation."""
        self.sent = max(0, self.sent + calls)
        self._pending_reasks -= 1

    def render(self) -> dict[str, int]:
        """JSON-ready: the cap, the attempts sent and the attempts refused."""
        return {"max_calls": self.max_calls, "sent": self.sent, "refused": self.refused}


class CappedAgent:
    """An agent whose every attempt is admitted by a ``CallCap`` before it is sent."""

    def __init__(self, inner: Agent, cap: CallCap) -> None:
        self._inner = inner
        self._cap = cap

    @property
    def name(self) -> str:
        """The wrapped agent's id."""
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Reserve an attempt, then reconcile its actual calls (including zero-call refusal)."""
        current = asyncio.current_task()
        # Reentrant wrappers forwarding the same request via trust/tally are one
        # logical invocation. A retry using a replaced request is NOT exempt.
        active = self._cap._active_call.get()
        if (
            current is not None
            and active is not None
            and active[0] is current
            and active[1] is request
        ):
            return await self._inner.ask(request)
        token = self._cap._active_call.set((current, request))
        try:
            # Admission/reconciliation never await on the take's event loop, so
            # actual engine I/O may overlap with other independently capped tasks.
            self._cap.admit()
            try:
                answer = await self._inner.ask(request)
            except ReplayMiss:
                # Replay misses are known zero-egress, unlike an unknown failure.
                self._cap.charge(-1)
                raise
            except InferenceError as exc:
                self._cap.charge(exc.calls - 1)
                raise
            # Cancellation/unknown failures keep their possible re-ask reservation.
            self._cap.charge(answer.calls - 1)
            return answer
        finally:
            self._cap._active_call.reset(token)


@dataclass(slots=True)
class _Side:
    asks: int = 0
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, answer: AskAnswer) -> None:
        self.asks += 1
        self.calls += answer.calls
        self.input_tokens += answer.usage.input_tokens
        self.output_tokens += answer.usage.output_tokens

    def render(self) -> dict[str, Any]:
        return {
            "asks": self.asks,
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }


class TallyAgent:
    """Counts each answer as live or a cassette hit; see the module docstring.

    ``mode`` is the ``--inference`` mode and ``cassette`` the store behind it (``None`` for
    ``live``); both are reported as they are. A hit's calls and tokens are what the recorded call
    used when it was made, so ``hits`` is what the cassette saved this take.
    """

    def __init__(
        self,
        inner: Agent,
        *,
        mode: str = "live",
        cassette: CassetteStore | None = None,
        cap: CallCap | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._inner = inner
        self._clock = clock
        self._refused: deque[dict[str, Any]] = deque(maxlen=RECENT_REFUSALS)
        self._cap = cap
        self._mode = mode
        self._cassette = cassette
        self._live = _Side()
        self._hits = _Side()
        self._misses = 0
        self._failures = {"transient": 0, "permanent": 0, "not_cleared": 0}
        self._tasks: dict[str, dict[str, int]] = {}

    @property
    def name(self) -> str:
        """The wrapped agent's id."""
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Ask the inner agent and count the answer by where it came from."""
        return await self.counted(self._inner, request)

    def over(self, other: Agent) -> Agent:
        """``other`` with its asks counted in this tally (a mission's own agent, #164)."""
        return _Counted(self, CappedAgent(other, self._cap) if self._cap else other)

    async def counted(self, agent: Agent, request: AskRequest) -> AskAnswer:
        """Ask ``agent`` and count the answer in this tally."""
        task = self._tasks.setdefault(request.task, dict.fromkeys(_TASK_COUNTS, 0))
        try:
            answer = await agent.ask(request)
        except ReplayMiss:
            self._misses += 1
            raise
        except Exception as exc:
            kind = "transient" if isinstance(exc, TransientInferenceError) else "permanent"
            self._failures[kind] += 1
            task[kind] += 1
            if isinstance(exc, NotClearedError):
                self._failures["not_cleared"] += 1
                task["not_cleared"] += 1
                self._refused.append(
                    {
                        "at": self._clock().isoformat(),
                        "task": request.task,
                        "engine": exc.engine,
                        "level": exc.level,
                        "missing": sorted(exc.missing),
                    }
                )
            raise
        hit = answer.provenance.adapter.startswith(REPLAY_MARK)
        (self._hits if hit else self._live).add(answer)
        task["hits" if hit else "live"] += 1
        task["calls"] += answer.calls
        return answer

    def snapshot(self) -> dict[str, Any]:
        """The tally, JSON-ready: mode, cassette, live, hits, misses, failures, per-task counts,
        the cap (``None`` without one) and the latest refusals."""
        cassette = (
            {"path": str(self._cassette.path), "records": len(self._cassette)}
            if self._cassette is not None
            else None
        )
        return {
            "mode": self._mode,
            "cassette": cassette,
            "live": self._live.render(),
            "hits": self._hits.render(),
            "misses": self._misses,
            "failures": dict(self._failures),
            "tasks": {task: dict(counts) for task, counts in sorted(self._tasks.items())},
            "cap": self._cap.render() if self._cap is not None else None,
            "refused": list(self._refused),
        }


class _Counted:
    """An agent whose asks a ``TallyAgent`` counts as its own (``TallyAgent.over``)."""

    def __init__(self, tally: TallyAgent, inner: Agent) -> None:
        self._tally = tally
        self._inner = inner

    @property
    def name(self) -> str:
        """The wrapped agent's id."""
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Ask the wrapped agent; the tally counts the answer."""
        return await self._tally.counted(self._inner, request)
