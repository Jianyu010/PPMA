"""Agent adapters: implementations of the ``ask`` port (``ppma.hyper_agent.ports.ask``).

``fake`` (tests, CI; invariant 12), ``claude_code`` (headless Claude Code CLI), ``openai_compat``
(any OpenAI-compatible chat-completions endpoint), ``replay`` (record/replay over a cassette) and
``routing`` (one agent per task). ``_render`` builds the prompt and parses the answer shape;
``_schema`` is the small stdlib JSON-Schema checker both real adapters validate with; ``_media``
resolves ``data:`` URI attachments and names a request's media class for routing. Answer
validation and the one re-ask after a shape failure live here, behind ``ask`` (spec §13.4, §15).
Stdlib only: no vendor SDK is needed for any of these.
"""

from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent

__all__ = ["ClaudeCodeAgent", "FakeAgent", "OpenAIAgent", "ReplayAgent", "RoutingAgent"]
