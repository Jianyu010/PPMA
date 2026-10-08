"""Agent-harness port (docs/architecture.md §2, 03 Agent Module; ADR-0008).

The ``Harness`` runs a bounded, goal-oriented job in an isolated sandbox and returns a staged
result. A ``JobResult`` is a PROPOSAL — it is never authoritative state and stays pending until
the Epistemic Core reviews it (AGENTS.md invariant 4: agents propose, never commit).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from ppma.gateway.types import ModelProvenance, Usage


@dataclass(frozen=True, slots=True)
class Budget:
    """Spending limits for one job run (wall clock, cost, tokens)."""

    max_wall_seconds: int
    max_cost_usd: float | None = None
    max_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class ContextItem:
    """A piece of read-only context handed to the job (a statement id or resource uri + content)."""

    ref: str
    content: str


@dataclass(frozen=True, slots=True)
class JobEnvelope:
    """Everything the harness needs to run one bounded job (docs/architecture.md §2, 03).

    ``tool_scope`` lists the tools the worker may use (empty = none); ``workspace`` is the only
    directory the harness may write to. ``deadline`` is timezone-aware UTC.
    """

    job_id: str
    goal: str
    completion_criteria: tuple[str, ...]
    context: tuple[ContextItem, ...]
    tool_scope: tuple[str, ...]
    budget: Budget
    deadline: datetime | None
    stop_conditions: tuple[str, ...]
    workspace: Path


class JobOutcome(StrEnum):
    """How a job ended."""

    completed = "completed"
    failed = "failed"
    stopped = "stopped"
    budget_exceeded = "budget_exceeded"
    timed_out = "timed_out"


@dataclass(frozen=True, slots=True)
class Artifact:
    """A produced file. ``path`` is relative to the job's workspace."""

    path: Path
    mime_type: str | None
    description: str


@dataclass(frozen=True, slots=True)
class JobResult:
    """A staged job outcome — a PROPOSAL, not authoritative state (AGENTS.md invariant 4).

    ``proposed_delta`` is the state change the worker suggests; the Epistemic Core reviews it
    before anything is committed.
    """

    job_id: str
    outcome: JobOutcome
    report: str
    evidence: tuple[str, ...]
    artifacts: tuple[Artifact, ...]
    log: str
    proposed_delta: Mapping[str, Any] | None
    usage: Usage
    provenance: ModelProvenance


class Harness(Protocol):
    """Runs one bounded job in a sandbox.

    ``name`` identifies the harness (e.g. ``"claude_code"``, ``"fake"``).
    """

    @property
    def name(self) -> str: ...

    async def run(self, envelope: JobEnvelope) -> JobResult: ...
