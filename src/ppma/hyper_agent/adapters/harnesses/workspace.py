"""A tool-using ``Harness``: each mission runs in its own confined process (#164, ADR-0029 d. 8).

``WorkspaceHarness`` builds a fresh agent for each envelope's workspace (``agent_for``) and puts
it the same ``mission.run`` ask ``AskHarness`` puts, with a framing that says the agent works in
the current directory and may write only there, and an answer that may name the files it
produced (``artifacts``, relative to the workspace). Bootstrap's agent for it is Claude Code with
the CLI's native tools in an OS sandbox that hides PPMA's config and data dirs and lets it write
only to the workspace and the engine's own state (web tools only for dispatches without a
sensitive label, #1466 F1); the worker kills it, with everything it started, on the mission's
wall time or deadline. The files are proposals like the rest of the answer: the worker
drops any path that escapes the workspace and staging any file that does not exist.

The framing and answer shape are the Core's (ADR-0028 decision 4, #763). This harness only adds
its own capability to them: the workspace rule in the instructions and the ``artifacts`` property
in the schema. It adds no task or domain text.
"""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

from ppma.hyper_agent.adapters.harnesses.ask import MissionHarness
from ppma.hyper_agent.ports import (
    Artifact,
    DispatchEnvelope,
    MissionAnswer,
    MoneyPolicy,
    WorkspaceMissionAnswer,
)
from ppma.hyper_agent.ports.ask import Agent

WORKSPACE_RULE = (
    "You work in the current directory, which is this task's private workspace. You may read "
    "and write files there and must not write anywhere else. If it holds a `repo` directory, "
    "it is this task's repository checkout: read and change it in place. Name every file you "
    "created or changed under `artifacts`, with its path relative to the current directory."
)
"""The sandbox rule for an engine with no shell tools, appended to the Core's framing."""

WORKSPACE_COMMAND_RULE = (
    "You work in the current directory, which is this task's private workspace. You may read "
    "and write files there, run shell commands there (tests, generators, installers, git) and "
    "must not write anywhere else. If it holds a `repo` directory, it is this task's repository "
    "checkout: work there. If that checkout has a `.git` directory, commit locally on the "
    "branch it started on; if it does not, you may initialize a local Git repository. Never "
    "push, never add or change a remote, and never rewrite its history: PPMA decides after "
    "review whether the work reaches GitHub. Name every file you created or changed under "
    "`artifacts`, with its path relative to the current directory."
)
"""The sandbox rule for an engine that runs commands, appended to the Core's mission framing.

It authorizes commands in the whole workspace, not only inside a `.git` checkout: an empty
workspace or an archive export has no history, and that is where the artifact generators this
policy exists for run (#1466 F5).
"""


class WorkspaceHarness(MissionHarness):
    """Runs each dispatch as one ``mission.run`` ask of an agent made for its workspace."""

    answer_shape: ClassVar[type[MissionAnswer]] = WorkspaceMissionAnswer

    def __init__(
        self,
        agent_for: Callable[[Path], Agent],
        *,
        clock: Callable[[], datetime],
        money: MoneyPolicy | None = None,
        live: bool = False,
        runs_commands: bool = False,
    ) -> None:
        """``runs_commands`` is declared by whoever knows the engine behind ``agent_for``.

        The factory may wrap an agent with no tools at all, so this class must not assume
        command execution from its own shape (#1466 F3): bootstrap's native-tool factory and
        the roster's CLI agents declare it; anything else stays file-only in the capability
        hints and in the workspace rule the mission is given (#1466 F5).
        """
        super().__init__(clock=clock, money=money, live=live)
        self._make = agent_for
        self._runs_commands = runs_commands

    @property
    def runs_commands(self) -> bool:
        """Whether the engine it makes can execute commands in the workspace (declared)."""
        return self._runs_commands

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        return "workspace"

    def _agent_for(self, envelope: DispatchEnvelope) -> Agent:
        return self._make(envelope.workspace)

    def _instructions(self, envelope: DispatchEnvelope) -> str:
        """The Core's framing plus this harness's workspace rule for the declared engine."""
        rule = WORKSPACE_COMMAND_RULE if self._runs_commands else WORKSPACE_RULE
        return f"{envelope.instructions}\n\n{rule}"

    def _schema(self, envelope: DispatchEnvelope) -> dict[str, Any]:
        """The Core's answer schema plus ``artifacts``, the field only this harness can fill."""
        schema = super()._schema(envelope)
        extension = WorkspaceMissionAnswer.model_json_schema()
        properties = dict(schema.get("properties", {}))
        properties["artifacts"] = extension["properties"]["artifacts"]
        defined = {**schema.get("$defs", {}), **extension.get("$defs", {})}
        extended = {**schema, "properties": properties}
        if defined:
            extended["$defs"] = defined
        return extended

    def _artifacts(self, parsed: MissionAnswer) -> tuple[Artifact, ...]:
        if not isinstance(parsed, WorkspaceMissionAnswer):
            return ()
        return tuple(
            Artifact(path=Path(item.path), mime_type=None, description=item.description)
            for item in parsed.artifacts
        )
