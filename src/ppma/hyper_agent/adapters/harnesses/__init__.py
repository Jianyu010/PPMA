"""Agent-harness adapters for the HyperAgent ``Harness`` port.

``AskHarness`` runs a mission as one ``mission.run`` ask of the configured agent (Claude Code,
an OpenAI-compatible model, the fake agent, or a replay). ``WorkspaceHarness`` runs it as the
same ask of a tool-using agent made for the mission's workspace, in its own confined process.
``RosterHarness`` picks one checked-in engine per dispatch by its difficulty and delegates
(#855).
"""

from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.adapters.harnesses.roster import RosterHarness
from ppma.hyper_agent.adapters.harnesses.workspace import WorkspaceHarness

__all__ = ["AskHarness", "RosterHarness", "WorkspaceHarness"]
