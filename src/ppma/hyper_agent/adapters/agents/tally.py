"""``TallyAgent``: counts live calls against cassette hits for a take (PPMA#324).

A pass-through wrapper over the agent the Core asks. Each answer is classified by its provenance
(``ReplayAgent`` marks a cassette hit ``replay:``; anything else was answered live) and added to
that side's tally of asks, calls and tokens; a ``ReplayMiss`` is counted as a miss and
re-raised. Any other failed ask is counted by kind and re-raised: ``transient`` (the call policy
gave up on it; the lane may retry the trigger) or ``permanent``. ``tasks`` counts each task's
live answers, hits, calls and failures, which is what the nightly soak compares night to night
(PPMA#330). ``snapshot`` renders the tally for
``/_demo/status``. The wrapper changes no request and no answer.

``max_calls`` caps a take's live calls (the nightly soak, #442): once the live calls answered
plus the asks still running reach it, every further ask is refused with ``BudgetExhaustedError``
(permanent, nothing sent) and counted under ``cap.refused``. Asks already running finish, so an
ask that re-asks can overshoot the cap by its extra calls.
"""

from dataclasses import dataclass
from typing import Any

from ppma.hyper_agent.adapters.replay.cassette import REPLAY_MARK, CassetteStore, ReplayMiss
from ppma.hyper_agent.ports import (
    Agent,
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    TransientInferenceError,
)

_TASK_COUNTS = ("live", "hits", "calls", "transient", "permanent")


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
        max_calls: int | None = None,
    ) -> None:
        if max_calls is not None and max_calls < 0:
            raise ValueError(f"max_calls must be >= 0, got {max_calls}")
        self._inner = inner
        self._max_calls = max_calls
        self._running = 0
        self._refused = 0
        self._mode = mode
        self._cassette = cassette
        self._live = _Side()
        self._hits = _Side()
        self._misses = 0
        self._failures = {"transient": 0, "permanent": 0}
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
        return _Counted(self, other)

    async def counted(self, agent: Agent, request: AskRequest) -> AskAnswer:
        """Ask ``agent`` and count the answer in this tally."""
        task = self._tasks.setdefault(request.task, dict.fromkeys(_TASK_COUNTS, 0))
        if self._max_calls is not None and self._live.calls + self._running >= self._max_calls:
            self._refused += 1
            raise BudgetExhaustedError(
                f"the take's cap of {self._max_calls} model calls is spent; nothing was sent"
            )
        self._running += 1
        try:
            answer = await agent.ask(request)
        except ReplayMiss:
            self._misses += 1
            raise
        except Exception as exc:
            kind = "transient" if isinstance(exc, TransientInferenceError) else "permanent"
            self._failures[kind] += 1
            task[kind] += 1
            raise
        finally:
            self._running -= 1
        hit = answer.provenance.adapter.startswith(REPLAY_MARK)
        (self._hits if hit else self._live).add(answer)
        task["hits" if hit else "live"] += 1
        task["calls"] += answer.calls
        return answer

    def snapshot(self) -> dict[str, Any]:
        """The tally, JSON-ready: mode, cassette, live, hits, misses, failures, per-task counts,
        and the cap (``None`` without ``max_calls``)."""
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
            "cap": (
                {"max_calls": self._max_calls, "refused": self._refused}
                if self._max_calls is not None
                else None
            ),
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
