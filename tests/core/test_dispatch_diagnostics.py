"""Failed dispatch diagnoses stay bounded and survive the worker's own failures (#253).

The Core side (a failed mission keeps its ``diagnostics`` on the dispatch record) is asserted
through the API in ``tests/api/test_core_rules.py``.
"""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.core.dispatch_diagnostics import failure_fields
from ppma.hyper_agent.ports import DispatchOutcome, DispatchResult, ModelProvenance, Usage
from ppma.missions.worker import run_dispatch
from tests.missions.test_worker import StubHarness, _envelope

NOW = datetime(2026, 10, 15, tzinfo=UTC)


def result(outcome: DispatchOutcome) -> DispatchResult:
    return DispatchResult(
        dispatch_id="dispatch-1",
        outcome=outcome,
        report="Required calendar inputs are missing.",
        evidence=("No slot supplied", "No date"),
        log="worker diagnostic",
        artifacts=(),
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter="test", model="test", at=NOW),
    )


def test_diagnostics_are_bounded_and_mark_truncation() -> None:
    value = replace(
        result(DispatchOutcome.FAILED),
        report="r" * 10000,
        log="l" * 10000,
        evidence=tuple("e" * 1000 for _ in range(20)),
    )
    fields = failure_fields(value, ["g" * 1000] * 20)
    diagnosis = fields["diagnostics"]
    assert len(fields["summary"]) <= 1024
    assert len(diagnosis["report"]) <= 4096
    assert len(diagnosis["log"]) <= 2048
    assert len(diagnosis["evidence"]) == 8
    assert all(len(line) <= 512 for line in diagnosis["evidence"])
    assert len(diagnosis["gate_reasons"]) == 8
    assert diagnosis["truncated"] is True
    assert diagnosis["report"].endswith("[truncated]")


def test_diagnostics_keep_the_report_evidence_log_and_source() -> None:
    value = result(DispatchOutcome.TIMED_OUT)
    fields = failure_fields(value, ["mission timed_out"])
    diagnosis = fields["diagnostics"]
    assert diagnosis["outcome"] == "timed_out"
    assert diagnosis["report"] == value.report
    assert diagnosis["evidence"] == list(value.evidence)
    assert diagnosis["log"] == value.log
    assert diagnosis["truncated"] is False
    assert diagnosis["source"]["adapter"] == "test"
    assert "mission timed_out" in fields["summary"]
    assert value.report in fields["summary"]


def test_diagnostics_keep_the_engine_the_roster_chose() -> None:
    """#855: the record names the engine, model and effort that ran (None when none was chosen)."""
    value = replace(result(DispatchOutcome.FAILED), engine="claude-code:haiku effort=low")
    diagnosis = failure_fields(value, ["mission failed"])["diagnostics"]
    assert diagnosis["engine"] == "claude-code:haiku effort=low"
    assert (
        failure_fields(result(DispatchOutcome.FAILED), ["mission failed"])["diagnostics"]["engine"]
        is None
    )


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["exception", "timeout", "mismatch", "budget", "escape"])
async def test_worker_failures_keep_their_diagnosis(tmp_path: Path, kind: str) -> None:
    from ppma.hyper_agent.ports import Artifact, Budget

    value = result(DispatchOutcome.COMPLETED)
    envelope = _envelope(tmp_path)
    if kind == "exception":
        harness = StubHarness(value, error=RuntimeError("missing input file"))
    elif kind == "timeout":
        harness = StubHarness(value)
        envelope = replace(envelope, budget=Budget(max_wall_seconds=0))
    else:
        if kind == "mismatch":
            value = replace(value, dispatch_id="wrong")
        elif kind == "budget":
            value = replace(value, usage=Usage(cost_usd=2))
            envelope = replace(envelope, budget=Budget(max_wall_seconds=60, max_cost_usd=1))
        else:
            value = replace(value, artifacts=(Artifact(Path("../escape"), None, "bad"),))
        harness = StubHarness(value)
    staged = await run_dispatch(harness, envelope)
    assert staged.outcome is not DispatchOutcome.COMPLETED
    fields = failure_fields(staged, [f"mission {staged.outcome.value}"])
    diagnosis = fields["diagnostics"]
    assert diagnosis["outcome"] == staged.outcome.value
    assert diagnosis["log"], "the worker's reason is kept"
    if kind not in ("exception", "timeout"):
        assert diagnosis["report"] == value.report, "the harness's report survives the rejection"
        assert diagnosis["evidence"] == list(value.evidence)
