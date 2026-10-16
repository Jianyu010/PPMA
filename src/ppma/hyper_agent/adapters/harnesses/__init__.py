"""Agent-harness adapters for the HyperAgent ``Harness`` port.

``AskHarness`` runs a mission as one ``mission.run`` ask of the configured agent (Claude Code,
an OpenAI-compatible model, the fake agent, or a replay).
"""

from ppma.hyper_agent.adapters.harnesses.ask import AskHarness

__all__ = ["AskHarness"]
