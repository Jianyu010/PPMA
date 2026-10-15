"""Generation-local call, trigger and beat accounting for live rehearsals (#263)."""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from time import perf_counter
from typing import Any

from ppma.hyper_agent.ports import Usage
from ppma.hyper_agent.ports.calls import ModelCall


@dataclass
class CallTotals:
    """Live and recorded work stay separate; summed call time is not end-to-end latency."""

    usage: Usage = field(default_factory=Usage)
    replay_usage: Usage = field(default_factory=Usage)
    failures: int = 0
    replay_hits: int = 0
    slow_calls: int = 0
    max_call_seconds: float = 0.0

    def add(self, call: ModelCall) -> None:
        if call.replay:
            self.replay_usage += call.usage
            self.replay_hits += 1
        else:
            self.usage += call.usage
            self.failures += int(call.status != "ok")
            self.slow_calls += int(call.usage.wall_seconds > 10)
            self.max_call_seconds = max(self.max_call_seconds, call.usage.wall_seconds)

    def render(self) -> dict[str, Any]:
        return {
            **asdict(self.usage),
            "failures": self.failures,
            "replay_hits": self.replay_hits,
            "recorded_usage": asdict(self.replay_usage),
            "slow_calls": self.slow_calls,
            "max_call_seconds": self.max_call_seconds,
        }


@dataclass
class Measurement:
    started: float
    ended: float | None = None
    budget_seconds: float | None = None
    totals: CallTotals = field(default_factory=CallTotals)
    tasks: dict[str, CallTotals] = field(default_factory=dict)

    def add(self, call: ModelCall) -> None:
        self.totals.add(call)
        self.tasks.setdefault(call.task, CallTotals()).add(call)

    def render(self, now: float) -> dict[str, Any]:
        elapsed = max(0.0, (self.ended if self.ended is not None else now) - self.started)
        return {
            **self.totals.render(),
            "elapsed_seconds": elapsed,
            "complete": self.ended is not None,
            "budget_seconds": self.budget_seconds,
            "within_budget": elapsed <= self.budget_seconds
            if self.budget_seconds is not None
            else None,
            "tasks": {task: totals.render() for task, totals in self.tasks.items()},
        }


class DemoMetrics:
    """Observe physical calls under a trigger's scope, including inherited dispatch tasks.

    A director explicitly brackets beats; unmarked work uses its simulated clock instant.
    Counters survive the activity window and are discarded with the generation on reset.
    """

    def __init__(self, *, monotonic: Callable[[], float] = perf_counter) -> None:
        self._now = monotonic
        self._takes: dict[str, Measurement] = {}
        self._beats: dict[str, dict[str, Measurement]] = {}
        self._current: dict[str, str] = {}

    def start_beat(self, space: str, name: str, budget_seconds: float | None = None) -> None:
        beats = self._beats.setdefault(space, {})
        if space in self._current:
            raise ValueError("end the current beat before starting another")
        if name in beats:
            raise ValueError("beat names must be unique within a take")
        now = self._now()
        self._takes.setdefault(space, Measurement(now))
        beats[name] = Measurement(now, budget_seconds=budget_seconds)
        self._current[space] = name

    def end_beat(self, space: str, name: str) -> None:
        if self._current.get(space) != name:
            raise ValueError("the named beat is not active")
        self._beats[space][name].ended = self._now()
        self._takes[space].ended = self._now()
        del self._current[space]

    def observer(
        self, space: str, clock_instant: str, trigger: CallTotals
    ) -> Callable[[ModelCall], None]:
        now = self._now()
        take = self._takes.setdefault(space, Measurement(now))
        take.ended = None
        name = self._current.get(space, f"clock:{clock_instant}")
        beat = self._beats.setdefault(space, {}).setdefault(name, Measurement(now))

        def record(call: ModelCall) -> None:
            trigger.add(call)
            take.add(call)
            beat.add(call)
            if take.ended is not None:
                take.ended = self._now()

        return record

    def finish_trigger(self, space: str) -> None:
        """Stop the take's wall span at the last completed trigger, excluding later polling."""
        if space in self._takes:
            self._takes[space].ended = self._now()

    def snapshot(self, space: str) -> dict[str, Any]:
        now = self._now()
        take = self._takes.get(space)
        return {
            "take": take.render(now) if take is not None else None,
            "current_beat": self._current.get(space),
            "beats": {name: beat.render(now) for name, beat in self._beats.get(space, {}).items()},
        }
