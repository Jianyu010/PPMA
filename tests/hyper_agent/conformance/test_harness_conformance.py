"""Every harness adapter passes the ``Harness``-port kit, and the kit itself bites (#161).

Each ``Test…`` subclass below is one adapter running the same rules from ``harness_kit``: the two
``ask``-port harnesses, the trust guard over one of them, and the JiuwenSwarm A2A harness (whose
engine is reached through a transport that asks the same scripted agent). The ``test_h…`` tests at
the end show a rule failing when a harness breaks it, so a rule that stopped checking cannot pass
silently.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents._sandbox import Sandboxer
from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import (
    A2ATransport,
    JiuwenSwarmA2AHarness,
)
from ppma.hyper_agent.adapters.harnesses.roster import Candidate, RosterHarness
from ppma.hyper_agent.adapters.harnesses.trust import ClearedHarness
from ppma.hyper_agent.adapters.harnesses.workspace import WorkspaceHarness
from ppma.hyper_agent.ports import (
    Agent,
    Artifact,
    AskRequest,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    EngineTrust,
    Harness,
    ModelProvenance,
    Task,
    TextShape,
    TrustLevel,
    Usage,
)
from tests.hyper_agent.conformance.harness_kit import (
    NOW,
    HarnessConformance,
    HarnessFactory,
    check_failure_is_typed,
    check_honesty,
    check_spent_budget,
    check_staged_result,
    check_transient_failure_is_typed,
)


def _clock() -> datetime:
    return NOW


def _ask_harness(agent: Agent, workspace: Path) -> Harness:
    return AskHarness(agent, clock=_clock)


def _workspace_harness(agent: Agent, workspace: Path) -> Harness:
    return WorkspaceHarness(lambda path: agent, clock=_clock)


def _cleared_harness(agent: Agent, workspace: Path) -> Harness:
    return ClearedHarness(AskHarness(agent, clock=_clock), EngineTrust.of(TrustLevel.LOCAL))


def _probe_request() -> AskRequest:
    """The ask the A2A transport makes of its engine: the mission task, free text."""
    return AskRequest(task=Task.MISSION_RUN, instructions="", question="", shape=TextShape())


def _transport_over(agent: Agent) -> A2ATransport:
    """An A2A transport whose engine is ``agent``: it asks it and frames its answer as a task."""

    async def transport(payload: dict[str, Any]) -> object:
        answer = await agent.ask(_probe_request())
        text = answer.text if answer.text is not None else json.dumps(answer.json)
        message = payload["params"]["message"]
        return {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "result": {
                "task": {
                    "id": "task-1",
                    "contextId": message["contextId"],
                    "status": {"state": "TASK_STATE_COMPLETED"},
                    "artifacts": [{"name": "response", "parts": [{"text": text}]}],
                }
            },
        }

    return transport


def _a2a_harness(agent: Agent, workspace: Path) -> Harness:
    return JiuwenSwarmA2AHarness(
        _transport_over(agent),
        trust=EngineTrust.of(TrustLevel.LOCAL),
        clock=_clock,
        new_id=lambda: "request1",
    )


class _ScriptedSource:
    """A roster source with exactly one checked-in slot: the scripted engine."""

    def __init__(self, agent: Agent) -> None:
        self._candidate = Candidate(
            id="slot",
            kind="openai",
            available=True,
            checked_in=True,
            workspace=False,
            trust=EngineTrust.of(TrustLevel.LOCAL),
            model="scripted",
            agent=agent,
        )

    async def dispatch_candidates(self) -> tuple[Candidate, ...]:
        """The one slot this source ever reports."""
        return (self._candidate,)


def _sandbox(kind: str, workspace: Path) -> Sandboxer:
    """A stand-in mission sandbox: no CLI runs in the kit, so the argv passes through."""

    def confine(
        argv: Sequence[str], hidden: Sequence[Path], *, environ: Mapping[str, str]
    ) -> tuple[str, ...]:
        return tuple(argv)

    return confine


def _roster_harness(agent: Agent, workspace: Path) -> Harness:
    """A roster with one ``openai`` slot; the fallback and the CLI builder are the same engine."""
    return RosterHarness(
        _ScriptedSource(agent),
        AskHarness(agent, clock=_clock),
        clock=_clock,
        claude=lambda path, model: agent,
        cli_sandbox=_sandbox,
    )


class TestAskHarness(HarnessConformance):
    """``AskHarness``: one ask of the shared agent."""

    @pytest.fixture
    def harness_factory(self) -> HarnessFactory:
        """The adapter under test."""
        return _ask_harness


class TestWorkspaceHarness(HarnessConformance):
    """``WorkspaceHarness``: one ask of a fresh agent made for the workspace."""

    @pytest.fixture
    def harness_factory(self) -> HarnessFactory:
        """The adapter under test."""
        return _workspace_harness


class TestClearedHarness(HarnessConformance):
    """``ClearedHarness``: the trust guard in front of an ``AskHarness``."""

    @pytest.fixture
    def harness_factory(self) -> HarnessFactory:
        """The adapter under test."""
        return _cleared_harness


class TestJiuwenSwarmA2AHarness(HarnessConformance):
    """``JiuwenSwarmA2AHarness``: the A2A harness, its engine reached through a transport."""

    @pytest.fixture
    def harness_factory(self) -> HarnessFactory:
        """The adapter under test."""
        return _a2a_harness


class TestRosterHarness(HarnessConformance):
    """``RosterHarness``: the checked-in slot answering, the fallback as the same engine."""

    @pytest.fixture
    def harness_factory(self) -> HarnessFactory:
        """The adapter under test."""
        return _roster_harness


class _ResultHarness:
    """Stages whatever ``build`` makes, so a check can be shown to refuse one bad result."""

    def __init__(self, build: Callable[[DispatchEnvelope], DispatchResult]) -> None:
        self._build = build

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        return "result"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """Stage the prepared result."""
        return self._build(envelope)


class _EscapingHarness:
    """Lets a failure escape as a bare exception: exactly what H3 refuses."""

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        return "escaping"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """Fail with a class nothing downstream classifies."""
        raise RuntimeError("boom")


class _IgnoresBudget:
    """Asks the engine even when the wall budget is spent: exactly what H4 refuses."""

    def __init__(self, agent: Agent) -> None:
        self._agent = agent

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        return "ignores-budget"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """Ask regardless of the envelope's budget."""
        answer = await self._agent.ask(_probe_request())
        return _result(envelope, usage=answer.usage, provenance=answer.provenance)


def _result(
    envelope: DispatchEnvelope,
    *,
    artifacts: tuple[Artifact, ...] = (),
    usage: Usage | None = None,
    provenance: ModelProvenance | None = None,
) -> DispatchResult:
    """A well-formed staged result, which a test then spoils in exactly one way."""
    return DispatchResult(
        dispatch_id=envelope.dispatch_id,
        outcome=DispatchOutcome.COMPLETED,
        report="done",
        evidence=(),
        artifacts=artifacts,
        log="",
        proposed_delta=None,
        usage=usage if usage is not None else Usage(),
        provenance=provenance
        if provenance is not None
        else ModelProvenance(adapter="kit", model=None, at=NOW),
    )


def _outside_artifact_harness(agent: Agent, workspace: Path) -> Harness:
    """A harness whose artifact path escapes the workspace."""
    outside = Artifact(path=Path("/etc/passwd"), mime_type=None, description="outside")
    return _ResultHarness(lambda envelope: _result(envelope, artifacts=(outside,)))


def _naive_time_harness(agent: Agent, workspace: Path) -> Harness:
    """A harness whose provenance is stamped without a timezone."""
    naive = ModelProvenance(adapter="kit", model=None, at=NOW.replace(tzinfo=None))
    return _ResultHarness(lambda envelope: _result(envelope, provenance=naive))


def _escaping_harness(agent: Agent, workspace: Path) -> Harness:
    """A harness whose failure escapes untyped."""
    return _EscapingHarness()


def _ignoring_budget_harness(agent: Agent, workspace: Path) -> Harness:
    """A harness that asks with no budget left."""
    return _IgnoresBudget(agent)


def test_h1_refuses_an_artifact_outside_the_workspace(tmp_path: Path) -> None:
    """H1 bites: an absolute artifact path is not a path relative to the workspace."""
    with pytest.raises(AssertionError, match="staged: artifact"):
        check_staged_result(_outside_artifact_harness, tmp_path)


def test_h2_refuses_a_naive_timestamp(tmp_path: Path) -> None:
    """H2 bites: provenance stamped without a timezone is not honesty."""
    with pytest.raises(AssertionError, match=r"honesty: provenance\.at must be timezone-aware"):
        check_honesty(_naive_time_harness, tmp_path)


def test_h3_refuses_a_bare_failure(tmp_path: Path) -> None:
    """H3 bites: a permanent failure that escapes untyped fails the rule."""
    with pytest.raises(AssertionError, match="failure: expected a permanent InferenceError"):
        check_failure_is_typed(_escaping_harness, tmp_path)


def test_h3_refuses_a_bare_transient_failure(tmp_path: Path) -> None:
    """H3 bites for the transient class too."""
    with pytest.raises(AssertionError, match="failure: expected a typed InferenceError"):
        check_transient_failure_is_typed(_escaping_harness, tmp_path)


def test_h4_refuses_a_call_without_budget(tmp_path: Path) -> None:
    """H4 bites: an engine asked with no budget left fails the rule."""
    with pytest.raises(AssertionError, match="budget: the engine was asked 1 time"):
        check_spent_budget(_ignoring_budget_harness, tmp_path)
