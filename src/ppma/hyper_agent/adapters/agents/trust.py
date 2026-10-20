"""``ClearedAgent``: the engine trust check in front of one engine (ADR-0033 decision 6, #159).

Wraps the agent that talks to an engine. A request whose labels (``ports.trust.request_labels``)
include one the engine is not cleared for is refused with ``NotClearedError`` before anything is
sent; the Core records it like any failed ask. The message names the task, the labels and the
engine, never request content (ADR-0028 decision 5).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ppma.hyper_agent.ports import (
    Agent,
    AskAnswer,
    AskRequest,
    EngineTrust,
    NotClearedError,
    request_labels,
)


class ClearedAgent:
    """Lets through only the requests ``trust`` clears; everything else is refused unsent."""

    def __init__(self, inner: Agent, trust: EngineTrust) -> None:
        self._inner = inner
        self._trust = trust

    @property
    def name(self) -> str:
        """The wrapped agent's id: the trust check is not an engine of its own."""
        return self._inner.name

    @property
    def inner(self) -> Agent:
        """The agent behind the check."""
        return self._inner

    @property
    def trust(self) -> EngineTrust:
        """The engine's trust level and cleared labels."""
        return self._trust

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Refuse a request the engine may not see; send the rest unchanged."""
        missing = self._trust.missing(request_labels(request))
        if missing:
            raise NotClearedError(
                f"task={request.task}: {self._inner.name} ({self._trust.level.value}) is not "
                f"cleared for {', '.join(sorted(missing))}; nothing was sent",
                engine=self._inner.name,
                level=self._trust.level.value,
                missing=frozenset(missing),
                task=request.task,
            )
        return await self._inner.ask(request)


if TYPE_CHECKING:
    from ppma.hyper_agent.adapters.agents.fake import FakeAgent
    from ppma.hyper_agent.ports import TrustLevel

    _check_agent: Agent = ClearedAgent(FakeAgent(), EngineTrust.of(TrustLevel.LOCAL))
