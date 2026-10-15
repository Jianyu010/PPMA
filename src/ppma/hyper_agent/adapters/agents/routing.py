"""``RoutingAgent``: one agent per task, from a table built in ``bootstrap``.

Lookup is the exact task, then the longest dotted prefix (``"ingest."`` matches
``ingest.gate``; a key without a trailing dot is treated as ``key + "."``), then ``default``.
The answer's provenance is the chosen agent's, so a decision still records who answered.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ppma.hyper_agent.ports import Agent, AskAnswer, AskRequest


class RoutingAgent:
    """Delegate each ask to the agent configured for its task."""

    def __init__(self, table: Mapping[str, Agent], default: Agent) -> None:
        self._table = dict(table)
        self._default = default

    @property
    def name(self) -> str:
        """The adapter id."""
        return "routing"

    def agent_for(self, task: str) -> Agent:
        """The agent that answers ``task``: exact key, longest dotted prefix, else default."""
        exact = self._table.get(task)
        if exact is not None:
            return exact
        best: tuple[int, Agent] | None = None
        for key, agent in self._table.items():
            prefix = key if key.endswith(".") else f"{key}."
            if task.startswith(prefix) and (best is None or len(prefix) > best[0]):
                best = (len(prefix), agent)
        return best[1] if best is not None else self._default

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer through the agent for ``request.task``."""
        return await self.agent_for(request.task).ask(request)


if TYPE_CHECKING:
    from ppma.hyper_agent.adapters.agents.fake import FakeAgent

    _check_agent: Agent = RoutingAgent({}, default=FakeAgent())
