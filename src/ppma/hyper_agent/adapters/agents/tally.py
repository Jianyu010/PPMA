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

``classes`` splits the same take by service class (#154, #161): System-1 and System-2 asks each
get their ask and call counts, their re-asks, the mean wall latency of their completed answers,
the provider-reported cost (``None`` when any answer's cost was unknown) and their failures and
engine refusals. A fallback — the runtime answering a System-1 ask on the main engine because its
System-1 slot refused or failed — is invisible above the runtime, so the runtime reports each one
to ``note_fallback``; until a runtime agent is known to be behind the tally (``observe_fallbacks``)
the ``fallbacks`` and ``fallback_rate`` fields are ``None``, a measurement not made, never zero.
These are the numbers the Core surfaces and the nightly tier compares; they carry no prompt or
context text.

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

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.replay.cassette import REPLAY_MARK, CassetteStore, ReplayMiss
from ppma.hyper_agent.ports import (
    Agent,
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    InferenceError,
    NotClearedError,
    ServiceClass,
    TransientInferenceError,
    service_class,
)

RECENT_REFUSALS = 50
"""Engine refusals ``TallyAgent`` keeps, newest last (#530)."""

_TASK_COUNTS = (
    "live",
    "hits",
    "calls",
    "live_input_tokens",
    "live_output_tokens",
    "replay_input_tokens",
    "replay_output_tokens",
    "transient",
    "permanent",
    "not_cleared",
    "cache_read_tokens",
    "cache_write_tokens",
    "cache_read_unreported",
    "cache_write_unreported",
)
"""Per-task counts; the cache ones as ``_Side`` keeps them (#776), so a task's own prompt-cache
use is visible (mission calls in the ``workers`` block, #918)."""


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
        # Unlike retained unknown-egress liabilities, these asks are still running.
        self._in_flight = 0

    def admit(self) -> None:
        """Count one attempt about to be sent; raise ``BudgetExhaustedError`` once spent."""
        if self.sent + self._pending_reasks >= self.max_calls:
            self.refused += 1
            if self._in_flight:
                state = "reserved by in-flight attempts"
            elif self._pending_reasks:
                state = "reserved by retained unknown-egress attempts"
            else:
                state = "spent"
            error = BudgetExhaustedError(
                f"the take's cap of {self.max_calls} model calls is {state}; nothing was sent"
            )
            error.calls = 0
            raise error
        self.sent += 1
        self._pending_reasks += 1
        self._in_flight += 1

    def charge(self, calls: int) -> None:
        """Reconcile observed calls and release one pending re-ask reservation."""
        self.sent = max(0, self.sent + calls)
        self._pending_reasks -= 1
        self._in_flight -= 1

    def retain_unknown(self) -> None:
        """Keep conservatively reserved calls after the attempt has stopped."""
        self._in_flight -= 1

    def render(self) -> dict[str, int]:
        """JSON-ready: the cap, the attempts sent and the attempts refused."""
        return {"max_calls": self.max_calls, "sent": self.sent, "refused": self.refused}


class CappedAgent:
    """An agent whose every attempt is admitted by a ``CallCap`` before it is sent."""

    def __init__(self, inner: Agent, cap: CallCap) -> None:
        self._inner = inner
        self._cap = cap
        # Known linear wrappers cannot bypass the inner CappedAgent. Let the
        # closest cap to the engine account for each invocation (including
        # retries) instead of exempting requests by asyncio Task identity.
        self._already_capped = self._has_inner_cap(inner, cap)

    @staticmethod
    def _has_inner_cap(agent: Agent, cap: CallCap) -> bool:
        visited: set[int] = set()
        while isinstance(agent, (CappedAgent, ClearedAgent, CallPolicyAgent, TallyAgent, _Counted)):
            if id(agent) in visited:
                break
            visited.add(id(agent))
            if isinstance(agent, CappedAgent) and agent._cap is cap:
                return True
            agent = agent._inner
        return False

    @property
    def name(self) -> str:
        """The wrapped agent's id."""
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Reserve an attempt at the engine boundary and reconcile actual calls."""
        if self._already_capped:
            # The inner cap accounts for every engine attempt, even when a
            # CallPolicyAgent retries the very same request object.
            return await self._inner.ask(request)
        # Admission/reconciliation do not await, so engine I/O can overlap.
        self._cap.admit()
        try:
            answer = await self._inner.ask(request)
        except ReplayMiss:
            self._cap.charge(-1)  # Known zero-egress.
            raise
        except InferenceError as exc:
            self._cap.charge(exc.calls - 1)
            raise
        except BaseException:
            # Cancellation / unknown errors leave conservative liabilities,
            # but no longer count as an in-flight request once unwound.
            self._cap.retain_unknown()
            raise
        self._cap.charge(answer.calls - 1)
        return answer


@dataclass(slots=True)
class _Side:
    asks: int = 0
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # Prompt-cache tokens, summed over the asks whose engine reported them (#776): an ask that
    # did not report is counted in ``cache_unreported``, never as a zero.
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_unreported: int = 0
    cache_write_unreported: int = 0

    def add(self, answer: AskAnswer) -> None:
        self.asks += 1
        self.calls += answer.calls
        self.input_tokens += answer.usage.input_tokens
        self.output_tokens += answer.usage.output_tokens
        if answer.usage.cache_read_tokens is None:
            self.cache_read_unreported += 1
        else:
            self.cache_read_tokens += answer.usage.cache_read_tokens
        if answer.usage.cache_write_tokens is None:
            self.cache_write_unreported += 1
        else:
            self.cache_write_tokens += answer.usage.cache_write_tokens

    def render(self) -> dict[str, Any]:
        return {
            "asks": self.asks,
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "cache_unreported": {
                "read": self.cache_read_unreported,
                "write": self.cache_write_unreported,
            },
        }


@dataclass(slots=True)
class _ClassCounts:
    """What one service class cost and how it answered, at the take's edge (#161).

    ``seconds`` is the wall time of the answers only: a failed ask has no completed round trip
    to time, and is counted in ``failures`` instead. ``cost_known`` follows ``Usage``: one answer
    whose engine did not report a cost makes the class's cost unknown, never a smaller sum.
    ``fallbacks`` is counted by the runtime agent that holds the System-1 slot (``note_fallback``),
    so ``render`` reports it as ``None`` when no such agent is behind the tally.
    """

    asks: int = 0
    calls: int = 0
    seconds: float = 0.0
    cost_usd: float = 0.0
    cost_known: bool = True
    fallbacks: int = 0
    refusals: int = 0
    transient: int = 0
    permanent: int = 0

    def answered(self, answer: AskAnswer, seconds: float) -> None:
        self.asks += 1
        self.calls += answer.calls
        self.seconds += max(0.0, seconds)
        if answer.usage.cost_known:
            self.cost_usd += answer.usage.cost_usd
        else:
            self.cost_known = False

    def failed(self, exc: Exception) -> None:
        if isinstance(exc, TransientInferenceError):
            self.transient += 1
            return
        self.permanent += 1
        if isinstance(exc, NotClearedError):
            self.refusals += 1

    def render(self, *, observed_fallbacks: bool) -> dict[str, Any]:
        return {
            "asks": self.asks,
            "calls": self.calls,
            "reasks": max(0, self.calls - self.asks),
            "mean_latency_ms": round(self.seconds * 1000 / self.asks, 1) if self.asks else None,
            "cost_usd": round(self.cost_usd, 6) if self.asks and self.cost_known else None,
            "fallbacks": self.fallbacks if observed_fallbacks else None,
            "fallback_rate": (
                round(self.fallbacks / self.asks, 4) if observed_fallbacks and self.asks else None
            ),
            "refusals": self.refusals,
            "failures": {"transient": self.transient, "permanent": self.permanent},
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
        local_savings: Callable[[], dict[str, int]] | None = None,
    ) -> None:
        self._inner = inner
        self._local_savings = local_savings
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
        self._classes = {klass: _ClassCounts() for klass in ServiceClass}
        self._observes_fallbacks = False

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

    def observe_fallbacks(self, available: bool = True) -> None:
        """Note whether a runtime agent that can fall back is behind this tally now (#161).

        Without it a class's ``fallbacks``/``fallback_rate`` report ``None``: the take may have
        had no fallback route at all, so a zero would claim a measurement it never made. The
        runtime reports changes (``bind_fallback_route``): a System-1 engine connected or
        cleared later turns the measurement on or off with it.
        """
        self._observes_fallbacks = available

    async def counted(self, agent: Agent, request: AskRequest) -> AskAnswer:
        """Ask ``agent`` and count the answer in this tally."""
        task = self._tasks.setdefault(request.task, dict.fromkeys(_TASK_COUNTS, 0))
        klass = self._classes[service_class(request)]
        started = time.perf_counter()
        try:
            answer = await agent.ask(request)
        except ReplayMiss:
            self._misses += 1
            raise
        except Exception as exc:
            kind = "transient" if isinstance(exc, TransientInferenceError) else "permanent"
            self._failures[kind] += 1
            klass.failed(exc)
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
        klass.answered(answer, time.perf_counter() - started)
        (self._hits if hit else self._live).add(answer)
        task["hits" if hit else "live"] += 1
        task["calls"] += answer.calls
        side = "replay" if hit else "live"
        task[f"{side}_input_tokens"] += answer.usage.input_tokens
        task[f"{side}_output_tokens"] += answer.usage.output_tokens
        for side in ("read", "write"):
            tokens = getattr(answer.usage, f"cache_{side}_tokens")
            if tokens is None:
                task[f"cache_{side}_unreported"] += 1
            else:
                task[f"cache_{side}_tokens"] += tokens
        return answer

    def note_fallback(self, klass: ServiceClass) -> None:
        """Count one ask the runtime answered on its fallback engine (#161).

        ``RuntimeAgent`` calls this when its System-1 slot refuses or fails over to the main
        engine, which no wrapper above it can see: the fallback returns one ordinary answer.
        Until it is bound, the class rows report ``fallbacks``/``fallback_rate`` as ``None``
        (not measured), never zero.
        """
        self._classes[klass].fallbacks += 1

    def snapshot(self) -> dict[str, Any]:
        """The tally, JSON-ready: mode, cassette, live, hits, misses, failures, per-task and
        per-service-class counts (#161), the cap (``None`` without one) and the latest refusals.
        """
        cassette = (
            {"path": str(self._cassette.path), "records": len(self._cassette)}
            if self._cassette is not None
            else None
        )
        result = {
            "mode": self._mode,
            "cassette": cassette,
            "live": self._live.render(),
            "hits": self._hits.render(),
            "misses": self._misses,
            "failures": dict(self._failures),
            "tasks": {task: dict(counts) for task, counts in sorted(self._tasks.items())},
            "classes": {
                klass.value: counts.render(observed_fallbacks=self._observes_fallbacks)
                for klass, counts in self._classes.items()
            },
            "cap": self._cap.render() if self._cap is not None else None,
            "refused": list(self._refused),
        }
        if self._local_savings is not None:
            result["local_savings"] = self._local_savings()
        return result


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
