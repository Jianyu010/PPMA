"""``RoutingAgent``: one agent per task, from a table built in ``bootstrap``.

Lookup is ``"<task>@<media>"`` (the media class of the request's attachments: ``image``,
``pdf`` or ``text``; skipped when there are none), then the exact task, then the longest dotted
prefix (``"ingest."`` matches ``ingest.gate``; a key without a trailing dot is treated as
``key + "."``), then ``default``. A multi-modal event is therefore routed to an agent that can
read it by configuration, not by a Core rule (spec §13.3). The answer's provenance is the chosen
agent's, so a decision still records who answered.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ppma.hyper_agent.adapters.agents._media import media_class
from ppma.hyper_agent.ports import Agent, AskAnswer, AskRequest, check_route_key


def matching_key(table: Mapping[str, object], task: str, media: str | None = None) -> str | None:
    """The key of ``table`` that serves ``task``, or ``None`` for the default.

    ``"<task>@<media>"`` first, then the exact task, then the longest dotted prefix (``"ingest."``
    matches ``ingest.gate``; a key without a trailing dot is treated as ``key + "."``). The lookup
    is a function so the runtime's chain routes and a router's table cannot drift apart (#156).
    """
    if media is not None:
        keyed = f"{task}@{media}"
        if keyed in table:
            return keyed
    if task in table:
        return task
    best: tuple[int, str] | None = None
    for key in table:
        prefix = key if key.endswith(".") else f"{key}."
        if task.startswith(prefix) and (best is None or len(prefix) > best[0]):
            best = (len(prefix), key)
    return None if best is None else best[1]


class RoutingAgent:
    """Delegate each ask to the agent configured for its task."""

    def __init__(self, table: Mapping[str, Agent], default: Agent) -> None:
        for key in table:
            check_route_key(key)
        self._table = dict(table)
        self._default = default

    @property
    def name(self) -> str:
        """The adapter id."""
        return "routing"

    def agent_for(self, task: str, media: str | None = None) -> Agent:
        """The agent for ``task``: ``task@media``, exact key, longest prefix, else default."""
        key = matching_key(self._table, task, media)
        return self._default if key is None else self._table[key]

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer through the agent for ``request.task`` and the request's media class."""
        return await self.agent_for(request.task, media_class(request)).ask(request)


if TYPE_CHECKING:
    from ppma.hyper_agent.adapters.agents.fake import FakeAgent

    _check_agent: Agent = RoutingAgent({}, default=FakeAgent())
