"""Tests for the job worker (``ppma.agents.worker``)."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ppma.agents.worker import run_job
from ppma.gateway.harness import (
    Artifact,
    Budget,
    Harness,
    JobEnvelope,
    JobOutcome,
    JobResult,
)
from ppma.gateway.types import ModelProvenance, Usage


def _envelope(tmp_path: Path, **fields: object) -> JobEnvelope:
    kwargs: dict[str, object] = {
        "job_id": "job-1",
        "goal": "goal",
        "completion_criteria": (),
        "context": (),
        "tool_scope": (),
        "budget": Budget(max_wall_seconds=60),
        "deadline": None,
        "stop_conditions": (),
        "workspace": tmp_path,
    }
    kwargs.update(fields)
    return JobEnvelope(**kwargs)  # type: ignore[arg-type]  # test overrides selected JobEnvelope fields


def _result(
    job_id: str = "job-1",
    *,
    artifacts: tuple[Artifact, ...] = (),
    usage: Usage | None = None,
    provenance: ModelProvenance | None = None,
    at: datetime | None = None,
) -> JobResult:
    return JobResult(
        job_id=job_id,
        outcome=JobOutcome.COMPLETED,
        report="done",
        evidence=("e1",),
        artifacts=artifacts,
        log="log",
        proposed_delta=None,
        usage=usage or Usage(),
        provenance=provenance
        or ModelProvenance(adapter="stub", model=None, at=at or datetime.now(UTC)),
    )


class StubHarness:
    """A configurable in-memory harness: returns a fixed result, raises, or sleeps."""

    def __init__(
        self, result: JobResult, *, error: Exception | None = None, delay: float = 0.0
    ) -> None:
        self._result = result
        self._error = error
        self._delay = delay

    @property
    def name(self) -> str:
        return "stub"

    async def run(self, envelope: JobEnvelope) -> JobResult:
        if self._error is not None:
            raise self._error
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._result


def test_run_job_returns_staged_result(tmp_path: Path) -> None:
    (tmp_path / "out.txt").write_text("data")
    artifact = Artifact(Path("out.txt"), "text/plain", "output")
    harness: Harness = StubHarness(_result(artifacts=(artifact,)))
    result = asyncio.run(run_job(harness, _envelope(tmp_path)))
    assert result.outcome is JobOutcome.COMPLETED
    assert result.artifacts == (artifact,)


def test_run_job_zero_budget_is_timed_out(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result())
    result = asyncio.run(run_job(harness, _envelope(tmp_path, budget=Budget(max_wall_seconds=0))))
    assert result.outcome is JobOutcome.TIMED_OUT
    assert result.report == ""
    assert result.evidence == ()
    assert result.artifacts == ()
    assert result.usage == Usage()
    assert result.provenance.adapter == "stub"
    assert result.provenance.model is None


def test_run_job_past_deadline_is_timed_out(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result())
    deadline = datetime.now(UTC) - timedelta(seconds=1)
    result = asyncio.run(run_job(harness, _envelope(tmp_path, deadline=deadline)))
    assert result.outcome is JobOutcome.TIMED_OUT


def test_run_job_harness_sleeping_past_budget_is_timed_out(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result(), delay=10.0)
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=1))
    result = asyncio.run(run_job(harness, envelope))
    assert result.outcome is JobOutcome.TIMED_OUT


def test_run_job_harness_exception_becomes_failed(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result(), error=RuntimeError("boom"))
    result = asyncio.run(run_job(harness, _envelope(tmp_path)))
    assert result.outcome is JobOutcome.FAILED
    assert "RuntimeError" in result.log
    assert "boom" in result.log
    assert result.artifacts == ()
    assert result.usage == Usage()


def test_run_job_mismatched_job_id_becomes_failed(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result(job_id="other"))
    result = asyncio.run(run_job(harness, _envelope(tmp_path)))
    assert result.outcome is JobOutcome.FAILED
    assert "other" in result.log


def test_run_job_artifact_escape_becomes_failed(tmp_path: Path) -> None:
    artifact = Artifact(Path("../escape.txt"), None, "escape")
    harness: Harness = StubHarness(_result(artifacts=(artifact,)))
    result = asyncio.run(run_job(harness, _envelope(tmp_path)))
    assert result.outcome is JobOutcome.FAILED
    assert result.artifacts == ()


def test_run_job_drops_missing_artifact(tmp_path: Path) -> None:
    (tmp_path / "kept.txt").write_text("x")
    kept = Artifact(Path("kept.txt"), None, "kept")
    missing = Artifact(Path("missing.txt"), None, "missing")
    harness: Harness = StubHarness(_result(artifacts=(kept, missing)))
    result = asyncio.run(run_job(harness, _envelope(tmp_path)))
    assert result.outcome is JobOutcome.COMPLETED
    assert result.artifacts == (kept,)


def test_run_job_cost_over_budget_is_budget_exceeded(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result(usage=Usage(cost_usd=0.5)))
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_cost_usd=0.1))
    result = asyncio.run(run_job(harness, envelope))
    assert result.outcome is JobOutcome.BUDGET_EXCEEDED
    assert "cost budget exceeded" in result.log
    assert result.report == ""
    assert result.artifacts == ()
    assert result.proposed_delta is None
    assert result.usage == Usage(cost_usd=0.5)
    assert result.provenance.adapter == "stub"


def test_run_job_cost_at_budget_completes(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result(usage=Usage(cost_usd=0.1)))
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_cost_usd=0.1))
    result = asyncio.run(run_job(harness, envelope))
    assert result.outcome is JobOutcome.COMPLETED


def test_run_job_tokens_over_budget_is_budget_exceeded(tmp_path: Path) -> None:
    usage = Usage(input_tokens=50, output_tokens=60)
    harness: Harness = StubHarness(_result(usage=usage))
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_tokens=100))
    result = asyncio.run(run_job(harness, envelope))
    assert result.outcome is JobOutcome.BUDGET_EXCEEDED
    assert "token budget exceeded" in result.log
    assert result.usage == usage


def test_run_job_budget_exceeded_preserves_usage_and_provenance(tmp_path: Path) -> None:
    at = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)
    provenance = ModelProvenance(adapter="stub", model="sonnet", at=at, request_id="req-1")
    harness: Harness = StubHarness(_result(usage=Usage(cost_usd=0.5), provenance=provenance))
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_cost_usd=0.1))
    result = asyncio.run(run_job(harness, envelope))
    assert result.outcome is JobOutcome.BUDGET_EXCEEDED
    assert result.usage == Usage(cost_usd=0.5)
    assert result.provenance == provenance
    assert result.evidence == ("e1",)
    assert result.report == ""
    assert result.artifacts == ()
    assert result.proposed_delta is None


def test_run_job_tokens_at_budget_completes(tmp_path: Path) -> None:
    usage = Usage(input_tokens=50, output_tokens=50)
    harness: Harness = StubHarness(_result(usage=usage))
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_tokens=100))
    result = asyncio.run(run_job(harness, envelope))
    assert result.outcome is JobOutcome.COMPLETED


def test_run_job_unset_budgets_never_exceeded(tmp_path: Path) -> None:
    usage = Usage(input_tokens=1000, output_tokens=1000, cost_usd=100.0)
    harness: Harness = StubHarness(_result(usage=usage))
    result = asyncio.run(run_job(harness, _envelope(tmp_path)))
    assert result.outcome is JobOutcome.COMPLETED


def test_run_job_artifact_symlink_loop_is_failed(tmp_path: Path) -> None:
    (tmp_path / "a").symlink_to(tmp_path / "b", target_is_directory=True)
    (tmp_path / "b").symlink_to(tmp_path / "a", target_is_directory=True)
    artifact = Artifact(Path("a") / "loop.txt", None, "loop")
    harness: Harness = StubHarness(_result(artifacts=(artifact,)))
    result = asyncio.run(run_job(harness, _envelope(tmp_path)))
    assert result.outcome is JobOutcome.FAILED
    assert "Symlink loop" in result.log
    assert result.artifacts == ()
