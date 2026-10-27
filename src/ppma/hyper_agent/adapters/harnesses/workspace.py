"""A tool-using ``Harness``: each mission runs in its own confined process (#164, ADR-0029 d. 8).

``WorkspaceHarness`` builds a fresh agent for each envelope's workspace (``agent_for``) and puts
it the same ``mission.run`` ask ``AskHarness`` puts, with a framing that says the agent works in
the current directory and may write only there, and an answer that may name the files it
produced (``artifacts``, relative to the workspace). Bootstrap's agent for it is Claude Code with
file tools in an OS sandbox that hides PPMA's config and data dirs and lets it write only to the
workspace and the engine's own state; the worker kills it, with everything it started, on the
mission's wall time or deadline. The files are proposals like the rest of the answer: the worker
drops any path that escapes the workspace and staging any file that does not exist.
"""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field

from ppma.hyper_agent.adapters.harnesses.ask import FRAMING, MissionAnswer, MissionHarness
from ppma.hyper_agent.ports import Artifact, DispatchEnvelope
from ppma.hyper_agent.ports.ask import Agent

WORKSPACE_FRAMING = (
    f"{FRAMING}\n\n"
    "You work in the current directory, which is this task's private workspace. You may read "
    "and write files there and must not write anywhere else. If it holds a `repo` directory, "
    "it is this task's repository checkout: read and change it in place. If that checkout has "
    "a `.git` directory, you may run shell commands inside it (tests, linters, git) and commit "
    "locally on the branch it started on. Never push, never add or change a remote, and never "
    "rewrite its history: PPMA decides after review whether the work reaches GitHub. Name "
    "every file you created or changed under `artifacts`, with its path relative to the "
    "current directory."
)
"""The mission framing plus the workspace rule (prompts doc §8)."""


class ProducedFile(BaseModel):
    """A file the mission wrote in its workspace."""

    model_config = ConfigDict(extra="ignore")

    path: str
    description: str = ""


class WorkspaceMissionAnswer(MissionAnswer):
    """``mission.run``'s answer with the files the mission produced."""

    artifacts: list[ProducedFile] = Field(default_factory=list)


class WorkspaceHarness(MissionHarness):
    """Runs each dispatch as one ``mission.run`` ask of an agent made for its workspace."""

    answer_shape: ClassVar[type[MissionAnswer]] = WorkspaceMissionAnswer
    framing: ClassVar[str] = WORKSPACE_FRAMING

    def __init__(
        self, agent_for: Callable[[Path], Agent], *, clock: Callable[[], datetime]
    ) -> None:
        super().__init__(clock=clock)
        self._make = agent_for

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        return "workspace"

    def _agent_for(self, envelope: DispatchEnvelope) -> Agent:
        return self._make(envelope.workspace)

    def _artifacts(self, parsed: MissionAnswer) -> tuple[Artifact, ...]:
        if not isinstance(parsed, WorkspaceMissionAnswer):
            return ()
        return tuple(
            Artifact(path=Path(item.path), mime_type=None, description=item.description)
            for item in parsed.artifacts
        )
