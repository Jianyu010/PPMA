"""Result staging — sanitize a dispatch proposal before the Core reviews it (ARCHITECTURE.md §2).

Agents propose, never commit (AGENTS.md invariant 4); staging is the last proposal-side check.
``stage`` drops artifacts whose files no longer exist on disk so a proposal never references a
missing file. It is pure: it returns a copy via ``dataclasses.replace`` and touches nothing.
"""

from dataclasses import replace
from pathlib import Path

from ppma.hyper_agent.ports.harness import DispatchResult


def stage(result: DispatchResult, workspace: Path) -> DispatchResult:
    """Return ``result`` with artifacts whose files do not exist on disk dropped."""
    artifacts = tuple(a for a in result.artifacts if (workspace / a.path).exists())
    return replace(result, artifacts=artifacts)
