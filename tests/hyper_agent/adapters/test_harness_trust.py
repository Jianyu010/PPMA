"""Offline regression tests: a remote Harness cannot bypass engine clearances (#807)."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.harnesses.trust import ClearedHarness, envelope_labels
from ppma.hyper_agent.ports.ask import HistoryMessage
from ppma.hyper_agent.ports.errors import NotClearedError
from ppma.hyper_agent.ports.harness import (
    Budget,
    ContextItem,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
)
from ppma.hyper_agent.ports.tasks import Task
from ppma.hyper_agent.ports.trust import SENSITIVE, EngineTrust, TrustLevel
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.missions.worker import run_dispatch


def _envelope(
    root: Path,
    *,
    sensitivity: frozenset[str] | None = frozenset({"general"}),
    context: tuple[ContextItem, ...] = (),
) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id="dispatch-807",
        goal="SENSITIVE_GOAL_MUST_NEVER_LEAK",
        completion_criteria=(),
        context=context,
        tool_scope=(),
        budget=Budget(max_wall_seconds=10),
        deadline=None,
        stop_conditions=(),
        workspace=root,
        sensitivity=sensitivity,
    )


class CountingHarness:
    """An outbound stand-in whose call counter reveals any leaked dispatch."""

    name = "a2a-probe"

    def __init__(self) -> None:
        self.calls = 0

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.calls += 1
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="safe",
            evidence=(),
            artifacts=(),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(
                adapter=self.name, model=None, at=datetime(2026, 10, 19, tzinfo=UTC)
            ),
        )


@pytest.mark.parametrize(
    ("outer", "context", "expected_missing"),
    [
        (None, (), SENSITIVE),
        (frozenset({"health"}), (), frozenset({"health"})),
        (frozenset({"general"}), (ContextItem("x", "SECRET", None),), SENSITIVE),
        (
            frozenset({"general"}),
            (ContextItem("x", "SECRET", frozenset({"financial"})),),
            frozenset({"financial"}),
        ),
        (
            frozenset({"future-secret"}),
            (),
            frozenset({"future-secret"}),
        ),
    ],
)
def test_harness_denies_uncleared_data_without_egress(
    tmp_path: Path,
    outer: frozenset[str] | None,
    context: tuple[ContextItem, ...],
    expected_missing: frozenset[str],
) -> None:
    probe = CountingHarness()
    guarded = ClearedHarness(probe, EngineTrust.of(TrustLevel.CLOUD))
    envelope = _envelope(tmp_path, sensitivity=outer, context=context)
    assert expected_missing <= envelope_labels(envelope)
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(guarded.run(envelope))
    assert probe.calls == 0
    assert raised.value.calls == 0
    assert raised.value.engine == probe.name
    assert raised.value.missing == expected_missing
    assert "SENSITIVE_GOAL_MUST_NEVER_LEAK" not in str(raised.value)
    assert "SECRET" not in str(raised.value)


def test_a_harness_refusal_names_the_task_like_the_agent_boundary(tmp_path: Path) -> None:
    """#2123: both trust boundaries report the same refused task.

    ``ClearedAgent`` refuses with ``task=request.task``; a harness has no request, so the constant
    of its own boundary is ``mission.run``. A consumer that groups refusals by task (#530) lost
    the harness ones while this boundary said ``None``, even though a dispatch is always a
    mission run.
    """
    probe = CountingHarness()
    guarded = ClearedHarness(probe, EngineTrust.of(TrustLevel.CLOUD))
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(guarded.run(_envelope(tmp_path, sensitivity=None)))
    assert raised.value.task == Task.MISSION_RUN
    assert str(raised.value).startswith("task=mission.run: ")
    assert raised.value.missing == SENSITIVE
    assert raised.value.calls == 0
    assert probe.calls == 0


def test_owner_pinned_clearance_allows_only_its_labels(tmp_path: Path) -> None:
    probe = CountingHarness()
    guarded = ClearedHarness(probe, EngineTrust.of(TrustLevel.CLOUD, cleared=("personal",)))
    assert guarded.name == "a2a-probe"
    assert guarded.trust.cleared == frozenset({"personal"})
    allowed = _envelope(
        tmp_path,
        sensitivity=frozenset({"personal"}),
        context=(ContextItem("a", "allowed", frozenset({"general"})),),
    )
    result = asyncio.run(guarded.run(allowed))
    assert result.report == "safe"
    assert probe.calls == 1

    refused = _envelope(
        tmp_path,
        sensitivity=frozenset({"personal"}),
        context=(ContextItem("b", "health data", frozenset({"health"})),),
    )
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(guarded.run(refused))
    assert raised.value.missing == frozenset({"health"})
    assert probe.calls == 1


def test_unstamped_context_not_downgraded_by_general_envelope(tmp_path: Path) -> None:
    envelope = _envelope(
        tmp_path,
        sensitivity=frozenset({"general"}),
        context=(ContextItem("a", "unknown"),),
    )
    assert envelope_labels(envelope) >= SENSITIVE


def test_worker_stages_a_trust_refusal_as_failed_without_disclosure(tmp_path: Path) -> None:
    probe = CountingHarness()
    guarded = ClearedHarness(probe, EngineTrust.of(TrustLevel.CLOUD))
    result = asyncio.run(run_dispatch(guarded, _envelope(tmp_path, sensitivity=None)))
    assert result.outcome is DispatchOutcome.FAILED
    assert result.report == ""
    assert result.proposed_delta is None
    assert result.artifacts == ()
    assert probe.calls == 0
    assert "SENSITIVE_GOAL_MUST_NEVER_LEAK" not in result.log


def test_refusal_logs_neither_dispatch_identity_nor_unknown_label(tmp_path: Path) -> None:
    probe = CountingHarness()
    guarded = ClearedHarness(probe, EngineTrust.of(TrustLevel.CLOUD))
    secret_id = "PRIVATE_DISPATCH_ID"
    secret_label = "PRIVATE_UNKNOWN_LABEL"
    envelope = replace(
        _envelope(tmp_path, sensitivity=frozenset({secret_label})),
        dispatch_id=secret_id,
    )
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(guarded.run(envelope))
    assert raised.value.missing == frozenset({secret_label})
    assert raised.value.calls == 0
    assert secret_id not in str(raised.value)
    assert secret_label not in str(raised.value)
    assert probe.calls == 0

    staged = asyncio.run(run_dispatch(guarded, envelope))
    assert staged.outcome is DispatchOutcome.FAILED
    assert secret_id not in staged.log
    assert secret_label not in staged.log
    assert probe.calls == 0


def test_transcript_labels_count_for_the_dispatch(tmp_path: Path) -> None:
    """#913: a Worker's transcript messages carry their own labels into the clearance."""
    envelope = replace(
        _envelope(tmp_path, sensitivity=frozenset({"general"})),
        transcript=(HistoryMessage("user", "x", sensitivity=frozenset({"financial"})),),
    )
    assert "financial" in envelope_labels(envelope)
    unstamped = replace(envelope, transcript=(HistoryMessage("user", "x"),))
    assert envelope_labels(unstamped) >= SENSITIVE
