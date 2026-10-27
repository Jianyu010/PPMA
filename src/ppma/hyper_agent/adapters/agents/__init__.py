"""Agent adapters: implementations of the ``ask`` port (``ppma.hyper_agent.ports.ask``).

``fake`` (tests, CI; invariant 12), ``claude_code`` (headless Claude Code CLI), ``openai_compat``
(any OpenAI-compatible chat-completions endpoint), ``replay`` (record/replay over a cassette),
``routing`` (one agent per task), ``chain`` (an ordered fallback chain for one route, #156),
``call_policy`` (the one retry level for an engine call,
ADR-0028 §6), ``tally`` (live calls against cassette hits) and ``pool`` (one concurrency pool per
service class, so System-2 work cannot take the slots System 1 needs, #154). ``_render`` builds
the prompt and parses the answer shape; ``_schema`` is the small stdlib JSON-Schema checker both
real adapters validate with; ``_media`` resolves ``data:`` URI attachments and names a request's
media class for routing. Answer
validation and the one re-ask after a shape failure live here, behind ``ask`` (spec §13.4, §15).
Stdlib only: no vendor SDK is needed for any of these.
"""

from ppma.hyper_agent.adapters.agents.call_policy import CallPolicy, CallPolicyAgent
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent

__all__ = [
    "CallPolicy",
    "CallPolicyAgent",
    "ClaudeCodeAgent",
    "FakeAgent",
    "OpenAIAgent",
    "ReplayAgent",
    "RoutingAgent",
]
