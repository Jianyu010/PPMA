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
        usage=Usage(),
        provenance=ModelProvenance(adapter="stub", model=None, at=at or datetime.now(UTC)),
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
