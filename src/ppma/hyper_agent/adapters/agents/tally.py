"""``TallyAgent``: counts live calls against cassette hits for a take (PPMA#324).

A pass-through wrapper over the agent the Core asks. Each answer is classified by its provenance
(``ReplayAgent`` marks a cassette hit ``replay:``; anything else was answered live) and added to
that side's tally of asks, calls, tokens and cost; a ``ReplayMiss`` is counted as a miss and
re-raised; ``tasks`` counts each task's live answers and hits. ``snapshot`` renders the tally for
``/_demo/status``. The wrapper changes no request
and no answer.
"""

from dataclasses import dataclass
from typing import Any

from ppma.hyper_agent.adapters.replay.cassette import REPLAY_MARK, CassetteStore, ReplayMiss
from ppma.hyper_agent.ports import Agent, AskAnswer, AskRequest


@dataclass(slots=True)
class _Side:
    asks: int = 0
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, answer: AskAnswer) -> None:
        self.asks += 1
        self.calls += answer.calls
        self.input_tokens += answer.usage.input_tokens
        self.output_tokens += answer.usage.output_tokens
        self.cost_usd += answer.usage.cost_usd

    def render(self) -> dict[str, Any]:
        return {
            "asks": self.asks,
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
        }


class TallyAgent:
    """Counts each answer as live or a cassette hit; see the module docstring.

    ``mode`` is the ``--inference`` mode and ``cassette`` the store behind it (``None`` for
    ``live``); both are reported as they are. A hit's cost is what the recorded call cost when it
    was made, so ``hits.cost_usd`` is what the cassette saved this take.
    """

    def __init__(
        self, inner: Agent, *, mode: str = "live", cassette: CassetteStore | None = None
    ) -> None:
        self._inner = inner
        self._mode = mode
        self._cassette = cassette
        self._live = _Side()
        self._hits = _Side()
        self._misses = 0
        self._tasks: dict[str, dict[str, int]] = {}

    @property
    def name(self) -> str:
        """The wrapped agent's id."""
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Ask the inner agent and count the answer by where it came from."""
        try:
            answer = await self._inner.ask(request)
        except ReplayMiss:
            self._misses += 1
            raise
        hit = answer.provenance.adapter.startswith(REPLAY_MARK)
        (self._hits if hit else self._live).add(answer)
        task = self._tasks.setdefault(request.task, {"live": 0, "hits": 0})
        task["hits" if hit else "live"] += 1
        return answer

    def snapshot(self) -> dict[str, Any]:
        """The tally, JSON-ready: mode, cassette, live, hits, misses and per-task counts."""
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
            "tasks": {task: dict(counts) for task, counts in sorted(self._tasks.items())},
        }
