"""Failed dispatch diagnoses survive worker -> Core -> stores and demo projections (#253)."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.core import EpistemicCore
from ppma.core.deliberation import Deliberation
from ppma.core.gate import Gate
from ppma.core.pipeline import Pipeline
from ppma.core.triggers import BACKGROUND, DispatchResultTrigger
from ppma.hyper_agent.adapters.models.demo import DemoInference
from ppma.hyper_agent.ports import DispatchOutcome, DispatchResult, ModelProvenance, Usage
from ppma.missions.worker import run_dispatch
from ppma.runtime.demo.activity import DemoActivity
from ppma.runtime.demo.tap import CursorPool, DemoTap
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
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


@pytest.mark.anyio
@pytest.mark.parametrize("pipeline", [False, True])
@pytest.mark.parametrize(
    "outcome",
    [
        DispatchOutcome.FAILED,
        DispatchOutcome.TIMED_OUT,
        DispatchOutcome.BUDGET_EXCEEDED,
        DispatchOutcome.STOPPED,
    ],
)
async def test_failure_is_saved_and_projected(pipeline: bool, outcome: DispatchOutcome) -> None:
    await check_saved(result(outcome), pipeline)


def test_diagnostics_are_bounded_and_mark_truncation() -> None:
    from ppma.core.dispatch_diagnostics import failure_fields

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


async def check_saved(value: DispatchResult, pipeline: bool) -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    tap = DemoTap(CursorPool())
    committer = Committer(ledger, state, clock=lambda: NOW, observe=tap.observe)
    gate = Gate(state)
    inference = DemoInference(clock=lambda: NOW)
    phases = (
        Pipeline(state, inference, inference, inference, clock=lambda: NOW) if pipeline else None
    )
    core = EpistemicCore(
        Deliberation(inference, state, gate, pipeline=phases),
        gate,
        FixedCalibrator(),
        committer,
    )
    await state.commit(
        "demo",
        (
            StateChange(
                "dispatches/dispatch-1",
                {
                    "title": "Review missing inputs",
                    "decision_id": "start",
                    "status": "running",
                    "requested_by": "notes",
                    "context": [],
                    "tool_scope": [],
                    "created_at": NOW.isoformat(),
                },
            ),
        ),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )
    handled = await core.handle(
        DispatchResultTrigger(
            "demo",
            "dispatch-1",
            "start",
            value,
        ),
        BACKGROUND,
    )
    assert not handled.applied.commands
    record = await state.get("demo", "dispatches/dispatch-1")
    assert record is not None
    assert record.value["status"] == "failed"
    assert "expected completed" in record.value["summary"]
    assert (value.report or value.log) in record.value["summary"]
    assert record.value["diagnostics"]["report"] == value.report
    assert record.value["diagnostics"]["evidence"] == list(value.evidence)
    assert record.value["diagnostics"]["log"] == value.log
    _, entries = tap.snapshot("demo", after=0, limit=100)
    entry = next(item for item in entries if item["kind"] == "dispatch")
    assert entry["diagnostics"] == record.value["diagnostics"]
    status = await DemoActivity(
        sim_clock=lambda: NOW, wall_clock=lambda: NOW, state=state
    ).snapshot("demo")
    assert status["state"] == "idle"
    assert status["failed_dispatches"][0]["diagnostics"] == record.value["diagnostics"]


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
    await check_saved(staged, pipeline=True)
