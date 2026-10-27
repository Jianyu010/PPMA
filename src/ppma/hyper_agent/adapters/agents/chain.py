"""``ChainAgent``: an ordered chain of engines for one question, tried in turn (#156).

A routing table says which engines may serve a question and in what order (ADR-0028 §1). This is
that order, and nothing more: the first engine is asked, and only when it is **unavailable** —
not configured, offline, a CLI that will not run — is the next engine asked instead. The order is
configuration, not a Core decision: the Core asks once and HyperAgent tries the engines it was
given, in the order it was given them.

Only ``EngineUnavailableError`` falls through, and every exclusion is deliberate:

- **transient** (a timeout, a 429, a dropped connection) is already retried by the call policy,
  one level per call (ADR-0028 §6); falling through here would multiply retry levels and spend
  the same question twice on engines that may both answer;
- **permanent** failures — a bad request, an answer that still broke its shape after the one
  re-ask — would be raised by every engine, because what failed is the request, not the engine;
- ``BudgetExhaustedError`` means the ask's money is spent; another engine would spend more of it;
- ``NotClearedError`` is a trust refusal (ADR-0033): which engines may see a question is the
  Core's gate, and the refused engine stays named in the refusal rather than being routed around.

The answering engine's provenance passes through unchanged, so a decision still records who
answered (ADR-0028 §7) — with a chain, the named engine is the one in the chain that answered,
and that is how a switch is seen. An ask that ran out of engines re-raises the last engine's
failure with every attempt's calls added, so the Core's accounting sees the whole chain rather
than only its tail. The chain keeps no health of its own: an engine that is down is simply
unavailable now, and whether it stays out of its chains is the health registry's decision.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from ppma.hyper_agent.ports import Agent, AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import EngineUnavailableError, InferenceError


class ChainAgent:
    """Try the engines of one route in order until one answers."""

    def __init__(self, agents: Sequence[Agent]) -> None:
        if not agents:
            raise ValueError("a chain needs at least one engine")
        self._agents = tuple(agents)

    @property
    def name(self) -> str:
        """The adapter id; the chain is not an engine of its own."""
        return "chain"

    @property
    def engines(self) -> tuple[Agent, ...]:
        """The chain in the order it is tried."""
        return self._agents

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer from the first available engine, adding up what the unavailable ones spent."""
        spent = 0
        failure: EngineUnavailableError | None = None
        for agent in self._agents:
            try:
                answer = await agent.ask(request)
            except EngineUnavailableError as exc:
                spent += exc.calls
                failure = exc
                continue
            except InferenceError as exc:
                # Not a fall-through: the question fails at this engine for its own reason, and
                # that reason is what the Core must see. The unavailable engines' calls are still
                # this ask's cost, so they travel with the failure.
                exc.calls += spent
                raise
            # A fallback answer still carries the chain's full cost (the runtime does the same
            # for its System-1 fallback).
            return replace(answer, calls=answer.calls + spent) if spent else answer
        assert failure is not None  # the chain is never empty
        failure.calls = spent
        raise failure
