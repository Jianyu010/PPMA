"""Conformance kit for the ``Harness`` port: the checks every harness adapter must pass (#161).

A harness adapter joins the kit with a factory that builds it around a scripted engine::

    def my_harness(agent: Agent, workspace: Path) -> Harness:
        return MyHarness(agent, clock=lambda: NOW)

    class TestMyHarness(HarnessConformance):
        @pytest.fixture
        def harness_factory(self) -> HarnessFactory:
            return my_harness

``HarnessConformance`` then runs one test per rule below. The kit builds only the port's own
types (``DispatchEnvelope``, ``DispatchResult``, ``DispatchOutcome``) and the Core's framing, so
it says nothing about how a harness reaches an engine — only that it stages, that it is honest
about who ran and what it cost, and that it fails in one of the two typed ways the port allows.

Rules:

H1 staged    a successful ``run`` returns a ``DispatchResult`` that echoes the envelope's
             ``dispatch_id``, ends ``COMPLETED``, carries text ``report`` and ``log``, tuples for
             evidence and artifacts, artifact paths relative to the workspace, and a
             ``proposed_delta`` that is absent or a mapping — a PROPOSAL, never state.
H2 honesty   provenance names the harness in a non-empty adapter id and an ``at`` that is
             timezone-aware UTC, and every usage figure is non-negative.
H3 typed failure  an engine failure never escapes as a bare exception: the harness either raises a
             typed ``InferenceError`` (a preflight refusal that sent nothing) or ends as a staged
             result; a permanent failure never reads as a completed mission.
H4 budget    a spent wall budget never reaches the engine (no call is made) and is reported either
             as a typed ``BudgetExhaustedError`` or as a staged ``TIMED_OUT``/``BUDGET_EXCEEDED``.

The kit cannot see inside a harness, so its "engine" is the ``Agent`` it was built around; a
harness over a transport rather than the ``ask`` port (the JiuwenSwarm A2A one) joins by wrapping
that agent in a transport, and the checks are the same.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import (
    Agent,
    AskAnswer,
    AskRequest,
    Budget,
    ContextItem,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    Harness,
    InferenceError,
    Usage,
)
from ppma.hyper_agent.ports.errors import (
    BudgetExhaustedError,
    PermanentInferenceError,
    TransientInferenceError,
)

NOW = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
"""The fixed clock the probe envelope and every scripted engine are stamped with."""

HarnessFactory = Callable[[Agent, Path], Harness]
"""Builds the harness under test around ``agent``, to run in ``workspace``."""

MISSION_ANSWER: dict[str, object] = {
    "outcome": "completed",
    "report": "done: one verdict, no artifact",
    "evidence": ["one reading"],
    "proposed": {"commands": [], "plan": None},
}
"""A valid ``MissionAnswer`` a scripted engine returns for the kit's probe."""


def envelope(
    workspace: Path,
    *,
    seconds: int = 60,
    sensitivity: frozenset[str] | None = None,
) -> DispatchEnvelope:
    """The probe dispatch: one goal, one context item, the Core's framing and answer schema.

    It asks for nothing a harness may refuse to enforce: no token or cost ceiling and no
    deadline, so the only budget rule under test is the wall time. ``sensitivity=None`` means
    unstamped, which every trust boundary counts as every sensitive label; a harness that
    consults trust must be built with a trust cleared for them (``TrustLevel.LOCAL``).
    """
    return DispatchEnvelope(
        dispatch_id="conformance-1",
        goal="Say whether the night's reading needs a look",
        completion_criteria=("a verdict",),
        context=(ContextItem(ref="context", content="HR 110 at 02:14"),),
        tool_scope=(),
        budget=Budget(max_wall_seconds=seconds),
        deadline=None,
        stop_conditions=(),
        workspace=workspace,
        sensitivity=sensitivity,
        instructions=MISSION_FRAMING,
        answer_schema=MISSION_ANSWER_SCHEMA,
    )


def answering_agent() -> Agent:
    """A scripted engine that answers the probe with ``MISSION_ANSWER``."""
    return FakeAgent({"mission.run": MISSION_ANSWER}, clock=lambda: NOW)


class CountingAgent:
    """An agent that answers through another one and counts how often it was asked."""

    def __init__(self, inner: Agent | None = None) -> None:
        self._inner = inner if inner is not None else answering_agent()
        self.calls = 0

    @property
    def name(self) -> str:
        """The adapter id."""
        return "counting"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Delegate one ask, counting the calls this engine was asked for."""
        self.calls += 1
        return await self._inner.ask(request)


class FailingAgent:
    """An agent that raises one chosen failure class on every ask."""

    def __init__(self, error: InferenceError) -> None:
        self._error = error
        self.calls = 0

    @property
    def name(self) -> str:
        """The adapter id."""
        return "failing"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Fail every ask with the chosen class."""
        self.calls += 1
        raise self._error


def check_staged_result(harness_factory: HarnessFactory, workspace: Path) -> None:
    """H1: a successful run is one staged, well-formed proposal."""
    probe = envelope(workspace)
    result = asyncio.run(harness_factory(answering_agent(), workspace).run(probe))
    assert isinstance(result, DispatchResult), f"staged: run returned {result!r}"
    assert result.dispatch_id == probe.dispatch_id, (
        f"staged: dispatch_id={result.dispatch_id!r} != {probe.dispatch_id!r}"
    )
    assert result.outcome is DispatchOutcome.COMPLETED, (
        f"staged: a scripted success ended as {result.outcome.value!r}"
    )
    assert isinstance(result.report, str), f"staged: report must be text, got {result.report!r}"
    assert isinstance(result.log, str), f"staged: log must be text, got {result.log!r}"
    assert isinstance(result.evidence, tuple), "staged: evidence must be a tuple"
    assert isinstance(result.artifacts, tuple), "staged: artifacts must be a tuple"
    for artifact in result.artifacts:
        assert not artifact.path.is_absolute(), (
            f"staged: artifact {artifact.path} must be relative to the workspace"
        )
    assert result.proposed_delta is None or isinstance(result.proposed_delta, Mapping), (
        f"staged: proposed_delta must be a mapping or None, got {type(result.proposed_delta)}"
    )


def check_honesty(harness_factory: HarnessFactory, workspace: Path) -> None:
    """H2: provenance names who ran and when, and usage claims nothing impossible."""
    result = asyncio.run(harness_factory(answering_agent(), workspace).run(envelope(workspace)))
    provenance = result.provenance
    assert provenance.adapter, "honesty: provenance.adapter must be non-empty"
    assert provenance.at.tzinfo is not None, "honesty: provenance.at must be timezone-aware"
    assert provenance.at.utcoffset() == timedelta(0), (
        f"honesty: provenance.at must be UTC, got offset {provenance.at.utcoffset()}"
    )
    _check_usage(result.usage)


def check_failure_is_typed(harness_factory: HarnessFactory, workspace: Path) -> None:
    """H3: a permanent engine failure is a typed error or a staged result, never bare."""
    probe = envelope(workspace)
    harness = harness_factory(FailingAgent(PermanentInferenceError("engine refused")), workspace)
    try:
        result = asyncio.run(harness.run(probe))
    except PermanentInferenceError:
        return
    except Exception as exc:
        raise AssertionError(
            f"failure: expected a permanent InferenceError or a staged result, "
            f"got a bare {type(exc).__name__}: {exc}"
        ) from exc
    assert result.outcome is not DispatchOutcome.COMPLETED, (
        "failure: a permanent engine failure must not read as a completed mission"
    )
    assert result.dispatch_id == probe.dispatch_id, "failure: a staged result must echo the id"


def check_transient_failure_is_typed(harness_factory: HarnessFactory, workspace: Path) -> None:
    """H3: a transient failure is typed as well; the call policy retries it, not the harness."""
    probe = envelope(workspace)
    harness = harness_factory(FailingAgent(TransientInferenceError("timed out")), workspace)
    try:
        result = asyncio.run(harness.run(probe))
    except InferenceError:
        return
    except Exception as exc:
        raise AssertionError(
            f"failure: expected a typed InferenceError, got a bare {type(exc).__name__}: {exc}"
        ) from exc
    assert result.outcome is not DispatchOutcome.COMPLETED, (
        "failure: a transient engine failure must not read as a completed mission"
    )


def check_spent_budget(harness_factory: HarnessFactory, workspace: Path) -> None:
    """H4: a spent wall budget never reaches the engine and is reported, not guessed."""
    agent = CountingAgent()
    probe = envelope(workspace, seconds=0)
    harness = harness_factory(agent, workspace)
    try:
        result = asyncio.run(harness.run(probe))
    except BudgetExhaustedError:
        result = None
    except Exception as exc:
        raise AssertionError(
            f"budget: expected BudgetExhaustedError or a staged result, "
            f"got a bare {type(exc).__name__}: {exc}"
        ) from exc
    assert agent.calls == 0, f"budget: the engine was asked {agent.calls} time(s) with no budget"
    if result is not None:
        assert result.outcome in (DispatchOutcome.TIMED_OUT, DispatchOutcome.BUDGET_EXCEEDED), (
            f"budget: a spent budget ended as {result.outcome.value!r}"
        )


def _check_usage(usage: Usage) -> None:
    assert usage.input_tokens >= 0, "honesty: input_tokens must be non-negative"
    assert usage.output_tokens >= 0, "honesty: output_tokens must be non-negative"
    assert usage.cost_usd >= 0.0, "honesty: cost_usd must be non-negative"
    for count in (usage.cache_read_tokens, usage.cache_write_tokens):
        # ``None`` means the engine did not report it, which is honest; a count cannot be negative.
        assert count is None or count >= 0, "honesty: cache token counts must be non-negative"


class HarnessConformance:
    """The ``Harness``-port conformance suite; subclass it and override ``harness_factory``."""

    @pytest.fixture
    def harness_factory(self) -> HarnessFactory:
        """The adapter under test; every subclass overrides this fixture."""

        def _unsupported(agent: Agent, workspace: Path) -> Harness:
            raise AssertionError("a conformance subclass must override the harness_factory")

        return _unsupported

    def test_staged_result(self, harness_factory: HarnessFactory, tmp_path: Path) -> None:
        """H1: a successful run is one staged, well-formed proposal."""
        check_staged_result(harness_factory, tmp_path)

    def test_honesty(self, harness_factory: HarnessFactory, tmp_path: Path) -> None:
        """H2: provenance and usage are honest."""
        check_honesty(harness_factory, tmp_path)

    def test_failure_is_typed(self, harness_factory: HarnessFactory, tmp_path: Path) -> None:
        """H3: a permanent engine failure is typed or staged, never bare."""
        check_failure_is_typed(harness_factory, tmp_path)

    def test_transient_failure_is_typed(
        self, harness_factory: HarnessFactory, tmp_path: Path
    ) -> None:
        """H3: a transient failure is typed as well."""
        check_transient_failure_is_typed(harness_factory, tmp_path)

    def test_spent_budget(self, harness_factory: HarnessFactory, tmp_path: Path) -> None:
        """H4: a spent budget reaches no engine and is reported."""
        check_spent_budget(harness_factory, tmp_path)


__all__ = [
    "MISSION_ANSWER",
    "NOW",
    "CountingAgent",
    "FailingAgent",
    "HarnessConformance",
    "HarnessFactory",
    "answering_agent",
    "check_failure_is_typed",
    "check_honesty",
    "check_spent_budget",
    "check_staged_result",
    "check_transient_failure_is_typed",
    "envelope",
]
