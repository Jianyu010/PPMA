"""``WorkspaceHarness``: a mission runs in its own process, made for its workspace (#164).

The answer's files become artifacts; the mission ask is the one ``AskHarness`` puts, with the
workspace framing. A mission past its wall time is killed with everything it started: the agent
here is ``ClaudeCodeAgent`` over a stand-in ``claude`` script (no real CLI, invariant 12) that
starts a grandchild, and both count heartbeats into the workspace.
"""

import asyncio
import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.bootstrap.wiring import MISSION_TOOLS
from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.hyper_agent.adapters.agents._sandbox import SandboxUnavailable, confined
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.harnesses.workspace import (
    WORKSPACE_COMMAND_RULE,
    WORKSPACE_RULE,
    WorkspaceHarness,
)
from ppma.hyper_agent.ports import Budget, DispatchEnvelope, DispatchOutcome
from ppma.hyper_agent.ports.ask import Agent
from ppma.hyper_agent.ports.errors import BudgetExhaustedError
from ppma.missions.worker import run_dispatch

NOW = datetime(2026, 10, 17, 9, 0, tzinfo=UTC)


def _clock() -> datetime:
    return NOW


def _envelope(workspace: Path, seconds: int = 60) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id="d-1",
        goal="Summarise the week's runs into a file",
        completion_criteria=(),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=seconds),
        deadline=None,
        stop_conditions=(),
        workspace=workspace,
        instructions=MISSION_FRAMING,
        answer_schema=MISSION_ANSWER_SCHEMA,
    )


def test_the_answer_s_files_become_artifacts_of_an_agent_made_for_the_workspace(
    tmp_path: Path,
) -> None:
    (tmp_path / "summary.md").write_text("three runs")
    agent = FakeAgent(
        {
            "mission.run": {
                "outcome": "completed",
                "report": "Wrote the summary.",
                "artifacts": [{"path": "summary.md", "description": "the week's runs"}],
            }
        },
        clock=_clock,
    )
    made_for: list[Path] = []

    def agent_for(workspace: Path) -> Agent:
        made_for.append(workspace)
        return agent

    harness = WorkspaceHarness(agent_for, clock=_clock)
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path), clock=_clock))

    assert made_for == [tmp_path]
    assert result.outcome is DispatchOutcome.COMPLETED
    assert [(a.path, a.description) for a in result.artifacts] == [
        (Path("summary.md"), "the week's runs")
    ]
    assert result.provenance.adapter == "workspace:fake"
    request = agent.requests[-1]
    assert request.task == "mission.run"
    assert request.instructions.startswith(MISSION_FRAMING)
    assert request.instructions.endswith(WORKSPACE_RULE)
    assert "artifacts" in request.shape.schema["properties"]  # type: ignore[union-attr]


def test_a_command_capable_engine_is_told_commands_need_no_git_checkout(tmp_path: Path) -> None:
    """#1466 F5: an empty workspace or an export has no `.git`, and generators run there."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    harness = WorkspaceHarness(lambda _: agent, clock=_clock, runs_commands=True)
    asyncio.run(run_dispatch(harness, _envelope(tmp_path), clock=_clock))

    instructions = agent.requests[-1].instructions
    assert instructions.endswith(WORKSPACE_COMMAND_RULE)
    assert "run shell commands there" in instructions
    assert "initialize a local Git repository" in instructions


def test_a_file_only_engine_is_not_told_it_may_run_commands(tmp_path: Path) -> None:
    """#1466 F5/F3: the framing follows the engine's declared ability, like the hints."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    harness = WorkspaceHarness(lambda _: agent, clock=_clock)
    asyncio.run(run_dispatch(harness, _envelope(tmp_path), clock=_clock))

    instructions = agent.requests[-1].instructions
    assert instructions.endswith(WORKSPACE_RULE)
    assert "run shell commands" not in instructions


def test_the_workspace_schema_extends_the_cores_answer_shape(tmp_path: Path) -> None:
    """#763: the Core's shape is the base; ``artifacts`` is this harness's own capability."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    harness = WorkspaceHarness(lambda _: agent, clock=_clock)
    asyncio.run(run_dispatch(harness, _envelope(tmp_path), clock=_clock))

    schema = agent.requests[-1].shape.schema  # type: ignore[union-attr]
    for name, spec in MISSION_ANSWER_SCHEMA["properties"].items():
        assert schema["properties"][name] == spec, f"{name} is still the Core's"
    assert set(schema["properties"]) - set(MISSION_ANSWER_SCHEMA["properties"]) == {"artifacts"}


def test_the_workspace_mission_also_carries_the_stop_conditions(tmp_path: Path) -> None:
    """#763: both harnesses render a non-empty stop condition; neither drops it silently."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    envelope = replace(_envelope(tmp_path), stop_conditions=("the runs are unreadable",))
    harness = WorkspaceHarness(lambda _: agent, clock=_clock)
    asyncio.run(run_dispatch(harness, envelope, clock=_clock))

    labels = [block.label for block in agent.requests[-1].context]
    assert "STOP" in labels


def test_workspace_harness_preserves_budget_refusal(tmp_path: Path) -> None:
    """The shared mission base must also classify a tool-using agent's budget refusal."""
    agent = FakeAgent(
        {"mission.run": BudgetExhaustedError("CLI spending limit reached")}, clock=_clock
    )
    harness = WorkspaceHarness(lambda _: agent, clock=_clock)
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path), clock=_clock))

    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert "CLI spending limit reached" in result.log
    assert result.proposed_delta is None
    assert result.artifacts == ()
    assert len(agent.requests) == 1


def test_a_file_outside_the_workspace_fails_the_mission(tmp_path: Path) -> None:
    agent = FakeAgent(
        {"mission.run": {"outcome": "completed", "artifacts": [{"path": "../escape"}]}},
        clock=_clock,
    )
    harness = WorkspaceHarness(lambda _: agent, clock=_clock)
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path), clock=_clock))
    assert result.outcome is DispatchOutcome.FAILED
    assert result.artifacts == ()


_FAKE_CLAUDE = """#!/bin/sh
beat() { echo $1 > "$PWD/$2.tmp" && mv "$PWD/$2.tmp" "$PWD/$2"; }
(i=0; while :; do i=$((i+1)); beat $i child; sleep 0.05; done) &
i=0; while :; do i=$((i+1)); beat $i cli; sleep 0.05; done
"""
# The stand-in CLI and the process it started each count a heartbeat into the workspace (written
# whole, so a read never sees a half-written beat). A pid
# would not do: a sandbox with its own PID namespace (Linux bwrap) writes pids this process
# cannot see, and the kill is to be checked with the sandbox on.
_HEARTBEATS = ("cli", "child")


def _sandbox_for(workspace: Path):  # type: ignore[no-untyped-def]
    """The mission sandbox when this host has one, else none (the kill is what is tested)."""
    try:
        probe = confined(("true",), (), writable=(workspace,), environ={})
        usable = subprocess.run(probe, capture_output=True, check=False).returncode == 0
    except SandboxUnavailable:
        usable = False

    def sandbox(
        argv: Sequence[str], hidden: Sequence[Path], *, environ: Mapping[str, str]
    ) -> tuple[str, ...]:
        if not usable:
            return tuple(argv)
        return confined(argv, hidden, writable=(workspace,), environ={})

    return sandbox


def _beats(workspace: Path) -> tuple[str, ...]:
    return tuple((workspace / name).read_text() for name in _HEARTBEATS)


async def _stopped(workspace: Path) -> bool:
    """Whether both heartbeats stand still for two 1 s windows in a row, within about 6 s.

    One still second could be a starved but living process; two in a row, while this test keeps
    running, is the group gone.
    """
    still = 0
    before = _beats(workspace)
    for _ in range(6):
        await asyncio.sleep(1)
        now = _beats(workspace)
        still = still + 1 if now == before else 0
        if still == 2:
            return True
        before = now
    return False


async def _expire_after_both_processes_start(workspace: Path, _seconds: float) -> None:
    """Expire the injected mission timer after both processes have actually run.

    The production wall timer is covered in ``tests/missions/test_worker.py``. This test is about
    cancellation reaching the CLI's process group, so tying its expiry to a fixed wall interval
    made process startup contend with the whole test suite and occasionally killed the stand-in
    before it could prove that either process existed (#843).
    """
    loop = asyncio.get_running_loop()
    watchdog = loop.time() + 30
    while not all((workspace / name).exists() for name in _HEARTBEATS):
        if loop.time() >= watchdog:
            raise AssertionError("the stand-in processes did not start within the watchdog")
        await asyncio.sleep(0.01)


@pytest.mark.anyio
async def test_a_mission_past_its_wall_time_is_killed_with_what_it_started(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = workspace / ".bin" / "claude"  # inside the sandbox: Linux bwrap hides the rest of /tmp
    script.parent.mkdir()
    script.write_text(_FAKE_CLAUDE)
    script.chmod(0o755)

    def agent_for(path: Path) -> Agent:
        return ClaudeCodeAgent(
            command=str(script),
            clock=_clock,
            hidden=(),
            cwd=path,
            tools=MISSION_TOOLS,
            environ={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            sandbox=_sandbox_for(path),
        )

    harness = WorkspaceHarness(agent_for, clock=_clock)
    # The budget is long because it also reaches the agent: the mission ask carries it as
    # ``AskBudget.max_seconds``, which ``ClaudeCodeAgent`` uses as the CLI's own process timeout,
    # and under load that limit, not this test's injected timer, ended the run as FAILED (#1236).
    result = await run_dispatch(
        harness,
        _envelope(workspace, seconds=600),
        sleep=lambda seconds: _expire_after_both_processes_start(workspace, seconds),
    )

    assert result.outcome is DispatchOutcome.TIMED_OUT
    missing = [name for name in _HEARTBEATS if not (workspace / name).exists()]
    assert not missing, f"the stand-in never beat ({missing}): killed before it started?"
    assert await _stopped(workspace)  # the stand-in CLI and the process it started
