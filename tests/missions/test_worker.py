"""Tests for the dispatch worker (``ppma.missions.worker``)."""

import asyncio
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.hyper_agent.ports.harness import (
    Artifact,
    Budget,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    Harness,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.missions.worker import run_dispatch


def _envelope(tmp_path: Path, **fields: object) -> DispatchEnvelope:
    kwargs: dict[str, object] = {
        "dispatch_id": "dispatch-1",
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
    return DispatchEnvelope(**kwargs)  # type: ignore[arg-type]  # test overrides selected DispatchEnvelope fields


def _result(
    dispatch_id: str = "dispatch-1",
    *,
    artifacts: tuple[Artifact, ...] = (),
    usage: Usage | None = None,
    provenance: ModelProvenance | None = None,
    at: datetime | None = None,
) -> DispatchResult:
    return DispatchResult(
        dispatch_id=dispatch_id,
        outcome=DispatchOutcome.COMPLETED,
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
        self, result: DispatchResult, *, error: Exception | None = None, delay: float = 0.0
    ) -> None:
        self._result = result
        self._error = error
        self._delay = delay

    @property
    def name(self) -> str:
        return "stub"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        if self._error is not None:
            raise self._error
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._result


def test_run_dispatch_returns_staged_result(tmp_path: Path) -> None:
    (tmp_path / "out.txt").write_text("data")
    artifact = Artifact(Path("out.txt"), "text/plain", "output")
    harness: Harness = StubHarness(_result(artifacts=(artifact,)))
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.artifacts == (artifact,)


def test_run_dispatch_zero_budget_is_timed_out(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result())
    result = asyncio.run(
        run_dispatch(harness, _envelope(tmp_path, budget=Budget(max_wall_seconds=0)))
    )
    assert result.outcome is DispatchOutcome.TIMED_OUT
    assert result.report == ""
    assert result.evidence == ()
    assert result.artifacts == ()
    assert result.usage == Usage()
    assert result.provenance.adapter == "stub"
    assert result.provenance.model is None


def test_run_dispatch_past_deadline_is_timed_out(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result())
    deadline = datetime.now(UTC) - timedelta(seconds=1)
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path, deadline=deadline)))
    assert result.outcome is DispatchOutcome.TIMED_OUT


@pytest.mark.anyio
async def test_outer_timeout_retains_attempt_progress_after_cancellation(tmp_path: Path) -> None:
    observed = asyncio.Event()
    stopped = asyncio.Event()

    class ThinkingHarness:
        name = "roster"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            assert envelope.progress is not None
            envelope.progress.engine = "claude-code:test-model"
            envelope.progress.phase = "thinking"
            # An instrumented engine: zero is observed, not unknown (review F1).
            envelope.progress.tool_calls = 0
            envelope.progress.tool_results = 0
            observed.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
            raise AssertionError("not reached")

    async def timer(seconds: float) -> None:
        await observed.wait()

    result = await run_dispatch(ThinkingHarness(), _envelope(tmp_path), sleep=timer)
    assert result.outcome is DispatchOutcome.TIMED_OUT
    assert stopped.is_set()
    assert "engine=claude-code:test-model; phase=thinking" in result.log
    assert "tool_calls=0; tool_results=0" in result.log
    assert "not proof of completion or tool availability" in result.log
    assert not result.artifacts
    assert result.proposed_delta is None


@pytest.mark.anyio
async def test_a_timed_out_dispatch_carries_what_it_observed_as_evidence(
    tmp_path: Path,
) -> None:
    """#2240: the attempt's retained observations reach the Core as evidence, not only a log line.

    The dispatch is still ``TIMED_OUT`` with an empty report and no artifacts, so nothing
    unfinished reads as a completed result; what the engine did report is there for the review.
    """
    observed = asyncio.Event()

    class WorkingHarness:
        name = "roster"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            assert envelope.progress is not None
            envelope.progress.engine = "claude-code:test-model"
            envelope.progress.phase = "tool"
            envelope.progress.tool_calls = 46
            envelope.progress.tool_results = 45
            observed.set()
            await asyncio.Event().wait()
            raise AssertionError("not reached")

    async def timer(seconds: float) -> None:
        await observed.wait()

    result = await run_dispatch(WorkingHarness(), _envelope(tmp_path), sleep=timer)
    assert result.outcome is DispatchOutcome.TIMED_OUT
    assert result.report == ""
    assert result.artifacts == ()
    assert result.proposed_delta is None
    assert len(result.evidence) == 1
    assert result.evidence[0].startswith("PPMA observed: ")
    assert "engine=claude-code:test-model; phase=tool" in result.evidence[0]
    assert "tool_calls=46; tool_results=45" in result.evidence[0]


@pytest.mark.anyio
async def test_a_timed_out_dispatch_with_nothing_observed_reports_no_evidence(
    tmp_path: Path,
) -> None:
    """An uninstrumented engine says nothing rather than claiming a zero (#2240)."""

    class SilentHarness:
        name = "fake"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            await asyncio.Event().wait()
            raise AssertionError("not reached")

    async def timer(seconds: float) -> None:
        await asyncio.sleep(0)

    result = await run_dispatch(SilentHarness(), _envelope(tmp_path), sleep=timer)
    assert result.outcome is DispatchOutcome.TIMED_OUT
    assert result.evidence == ()


@pytest.mark.anyio
async def test_an_in_band_timeout_keeps_what_it_observed_as_evidence(tmp_path: Path) -> None:
    """A harness that reports its own timeout also hands the review what the attempt observed."""

    class InBandTimeoutHarness:
        name = "claude-code"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            assert envelope.progress is not None
            envelope.progress.engine = "claude-code:test-model"
            envelope.progress.phase = "tool"
            envelope.progress.tool_calls = 3
            envelope.progress.tool_results = 2
            return replace(_result(), outcome=DispatchOutcome.TIMED_OUT, log="provider timeout")

    result = await run_dispatch(InBandTimeoutHarness(), _envelope(tmp_path))
    assert result.outcome is DispatchOutcome.TIMED_OUT
    assert result.evidence[:-1] == ("e1",), "the harness's own evidence is kept verbatim"
    assert "tool_calls=3; tool_results=2" in result.evidence[-1]
    assert result.evidence[-1].startswith("PPMA observed: ")


@pytest.mark.anyio
async def test_an_in_band_timeout_stages_no_effect_from_the_unfinished_run(
    tmp_path: Path,
) -> None:
    """#2240 F1: a timed-out run offers no artifacts or proposed change, only diagnosis.

    The raised-timeout path returns no artifacts and stages nothing; a harness that reports its
    own timeout must not carry the unfinished attempt's effects into the staged result. Its own
    report, evidence and log stay as diagnosis, the way ``BUDGET_EXCEEDED`` keeps them.
    """
    (tmp_path / "half.txt").write_text("unfinished")
    artifact = Artifact(Path("half.txt"), "text/plain", "output")

    class InBandTimeoutHarness:
        name = "claude-code"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            assert envelope.progress is not None
            envelope.progress.tool_calls = 4
            return replace(
                _result(artifacts=(artifact,)),
                outcome=DispatchOutcome.TIMED_OUT,
                report="partial",
                proposed_delta={"space": "me"},
                log="provider timeout",
            )

    result = await run_dispatch(InBandTimeoutHarness(), _envelope(tmp_path))
    assert result.outcome is DispatchOutcome.TIMED_OUT
    assert result.artifacts == ()
    assert result.proposed_delta is None
    assert result.report == "partial", "the harness's own report stays as diagnosis"
    assert result.evidence[:-1] == ("e1",)
    assert "tool_calls=4" in result.evidence[-1]


@pytest.mark.anyio
async def test_an_escaping_artifact_still_fails_an_in_band_timeout(tmp_path: Path) -> None:
    """#2240 F2: clearing a timed-out run's effects must not hide its escaping artifact path.

    The containment check reads the harness's own artifacts, so a path that leaves the workspace
    is still the FAILED proposal it was rather than a TIMED_OUT whose guard never ran.
    """

    class EscapingHarness:
        name = "claude-code"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            return replace(
                _result(artifacts=(Artifact(Path("../outside.txt"), "text/plain", "output"),)),
                outcome=DispatchOutcome.TIMED_OUT,
                log="provider timeout",
            )

    result = await run_dispatch(EscapingHarness(), _envelope(tmp_path))
    assert result.outcome is DispatchOutcome.FAILED
    assert "artifact path escapes the dispatch workspace" in result.log
    assert result.artifacts == ()


@pytest.mark.anyio
async def test_failure_after_progress_keeps_the_diagnostic(tmp_path: Path) -> None:
    class FailingHarness:
        name = "claude-code"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            assert envelope.progress is not None
            envelope.progress.engine = "claude-code:test-model"
            envelope.progress.phase = "tool"
            envelope.progress.tool_calls = 2
            envelope.progress.tool_results = 1
            raise RuntimeError("provider timeout")

    result = await run_dispatch(FailingHarness(), _envelope(tmp_path))
    assert result.outcome is DispatchOutcome.FAILED
    assert "RuntimeError: provider timeout" in result.log
    assert "engine=claude-code:test-model; phase=tool" in result.log
    assert "tool_calls=2; tool_results=1" in result.log


@pytest.mark.anyio
async def test_in_band_failure_keeps_the_diagnostic(tmp_path: Path) -> None:
    """A harness may report failure as a result instead of raising (review F8).

    ``MissionHarness`` turns typed inference failures into a FAILED ``DispatchResult``, so
    neither ``except`` branch in the worker runs and the evidence would otherwise be lost.
    """

    class InBandFailingHarness:
        name = "claude-code"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            assert envelope.progress is not None
            envelope.progress.engine = "claude-code:test-model"
            envelope.progress.phase = "assistant"
            envelope.progress.tool_calls = 1
            envelope.progress.tool_results = 0
            return replace(_result(), outcome=DispatchOutcome.FAILED, log="provider error")

    result = await run_dispatch(InBandFailingHarness(), _envelope(tmp_path))
    assert result.outcome is DispatchOutcome.FAILED
    assert result.log.startswith("provider error")
    assert "engine=claude-code:test-model; phase=assistant" in result.log
    assert "tool_calls=1; tool_results=0" in result.log
    assert "not proof of completion or tool availability" in result.log


@pytest.mark.anyio
async def test_a_completed_dispatch_keeps_what_the_engine_executed(tmp_path: Path) -> None:
    """#1466: a completed report carries the attempt's observed execution, not just its text.

    The Core reviews a proposal from what the engine actually did; without this line a
    narrated success and an executed one look the same.
    """

    class InstrumentedHarness:
        name = "roster"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            assert envelope.progress is not None
            envelope.progress.engine = "claude-code:test-model"
            envelope.progress.phase = "result"
            envelope.progress.tool_calls = 2
            envelope.progress.tool_results = 2
            envelope.progress.tool_failures = 1
            return _result()

    result = await run_dispatch(InstrumentedHarness(), _envelope(tmp_path))
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.evidence[:-1] == ("e1",), "the mission's own evidence is kept verbatim"
    observed = result.evidence[-1]
    assert observed.startswith("PPMA observed: ")
    assert "engine=claude-code:test-model" in observed
    assert "tool_calls=2; tool_results=2; tool_failures=1" in observed


@pytest.mark.anyio
async def test_a_completed_dispatch_with_no_tool_execution_says_so(tmp_path: Path) -> None:
    """#1466: an instrumented engine that reported no tool call is narration, and says so.

    The line reports the zero the engine sent (review F1); it never claims that no tool ran,
    because a stream nobody parsed would report the same zero.
    """

    class NarrationHarness:
        name = "roster"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            assert envelope.progress is not None
            envelope.progress.engine = "claude-code:test-model"
            envelope.progress.tool_calls = 0
            envelope.progress.tool_results = 0
            return _result()

    result = await run_dispatch(NarrationHarness(), _envelope(tmp_path))
    assert "tool_calls=0; tool_results=0" in result.evidence[-1]
    assert "reported no tool call" in result.evidence[-1]


@pytest.mark.anyio
async def test_an_uninstrumented_engine_adds_no_evidence(tmp_path: Path) -> None:
    """A harness that reports no observation says nothing rather than claiming a zero."""

    class SilentHarness:
        name = "fake"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            return _result()

    result = await run_dispatch(SilentHarness(), _envelope(tmp_path))
    assert result.evidence == ("e1",)


def test_run_dispatch_harness_sleeping_past_budget_is_timed_out(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result(), delay=10.0)
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=1))
    result = asyncio.run(run_dispatch(harness, envelope))
    assert result.outcome is DispatchOutcome.TIMED_OUT


@pytest.mark.anyio
async def test_dispatch_completion_cancels_its_timeout_waiter(tmp_path: Path) -> None:
    timer_stopped = asyncio.Event()

    async def sleep(seconds: float) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            timer_stopped.set()

    result = await run_dispatch(StubHarness(_result()), _envelope(tmp_path), sleep=sleep)
    assert result.outcome is DispatchOutcome.COMPLETED
    assert timer_stopped.is_set()


@pytest.mark.anyio
async def test_cancelling_dispatch_settles_harness_and_timer(tmp_path: Path) -> None:
    timer_started = asyncio.Event()
    timer_stopped = asyncio.Event()
    harness_stopped = asyncio.Event()

    async def sleep(seconds: float) -> None:
        timer_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            timer_stopped.set()

    class BlockedHarness:
        name = "blocked"

        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            try:
                await asyncio.Event().wait()
                raise AssertionError("unreachable")
            finally:
                harness_stopped.set()

    task = asyncio.create_task(run_dispatch(BlockedHarness(), _envelope(tmp_path), sleep=sleep))
    await timer_started.wait()
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    assert timer_stopped.is_set()
    assert harness_stopped.is_set()


def test_run_dispatch_harness_exception_becomes_failed(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result(), error=RuntimeError("boom"))
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.FAILED
    assert "RuntimeError" in result.log
    assert "boom" in result.log
    assert result.artifacts == ()
    assert result.usage == Usage()


def test_run_dispatch_mismatched_dispatch_id_becomes_failed(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result(dispatch_id="other"))
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.FAILED
    assert "other" in result.log


def test_run_dispatch_artifact_escape_becomes_failed(tmp_path: Path) -> None:
    artifact = Artifact(Path("../escape.txt"), None, "escape")
    harness: Harness = StubHarness(_result(artifacts=(artifact,)))
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.FAILED
    assert result.artifacts == ()


def test_run_dispatch_drops_missing_artifact(tmp_path: Path) -> None:
    (tmp_path / "kept.txt").write_text("x")
    kept = Artifact(Path("kept.txt"), None, "kept")
    missing = Artifact(Path("missing.txt"), None, "missing")
    harness: Harness = StubHarness(_result(artifacts=(kept, missing)))
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.artifacts == (kept,)


def test_run_dispatch_cost_over_budget_is_budget_exceeded(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result(usage=Usage(cost_usd=0.5, cost_known=True)))
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_cost_usd=0.1))
    result = asyncio.run(run_dispatch(harness, envelope))
    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert "cost budget exceeded" in result.log
    assert result.report == "done"  # retained as diagnosis, not an accepted brief
    assert result.artifacts == ()
    assert result.proposed_delta is None
    assert result.usage == Usage(cost_usd=0.5, cost_known=True)
    assert result.provenance.adapter == "stub"


def test_run_dispatch_cost_at_budget_completes(tmp_path: Path) -> None:
    harness: Harness = StubHarness(_result(usage=Usage(cost_usd=0.1, cost_known=True)))
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_cost_usd=0.1))
    result = asyncio.run(run_dispatch(harness, envelope))
    assert result.outcome is DispatchOutcome.COMPLETED


@pytest.mark.parametrize(
    "usage",
    [
        Usage(),
        Usage(input_tokens=5, cost_usd=0.0),
        Usage(input_tokens=5, cost_usd=0.01),
        Usage(cost_usd=float("nan"), cost_known=True),
        Usage(cost_usd=float("inf"), cost_known=True),
        Usage(cost_usd=10**400, cost_known=True),
        Usage(cost_usd=-0.01, cost_known=True),
    ],
)
def test_run_dispatch_unknown_or_invalid_cost_cannot_authorize_completion(
    tmp_path: Path, usage: Usage
) -> None:
    """Postflight guard discards proposed effects; it does not claim a hard cap."""
    from dataclasses import replace

    candidate = replace(_result(usage=usage), proposed_delta={"commands": [{"type": "send"}]})
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_cost_usd=0.1))
    result = asyncio.run(run_dispatch(StubHarness(candidate), envelope))
    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert "cost budget unverified" in result.log
    assert result.report == "done"
    assert result.proposed_delta is None
    assert result.artifacts == ()
    assert result.usage is usage


def test_run_dispatch_reported_zero_cost_meets_budget(tmp_path: Path) -> None:
    usage = Usage(cost_usd=0.0, cost_known=True)
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_cost_usd=0.0))
    result = asyncio.run(run_dispatch(StubHarness(_result(usage=usage)), envelope))
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.usage.cost_known


def test_run_dispatch_tokens_over_budget_is_budget_exceeded(tmp_path: Path) -> None:
    usage = Usage(input_tokens=50, output_tokens=60)
    harness: Harness = StubHarness(_result(usage=usage))
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_tokens=100))
    result = asyncio.run(run_dispatch(harness, envelope))
    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert "token budget exceeded" in result.log
    assert result.usage == usage


def test_run_dispatch_budget_exceeded_preserves_usage_and_provenance(tmp_path: Path) -> None:
    at = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)
    provenance = ModelProvenance(adapter="stub", model="sonnet", at=at, request_id="req-1")
    harness: Harness = StubHarness(
        _result(usage=Usage(cost_usd=0.5, cost_known=True), provenance=provenance)
    )
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_cost_usd=0.1))
    result = asyncio.run(run_dispatch(harness, envelope))
    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert result.usage == Usage(cost_usd=0.5, cost_known=True)
    assert result.provenance == provenance
    assert result.evidence == ("e1",)
    assert result.report == "done"
    assert result.artifacts == ()
    assert result.proposed_delta is None


def test_run_dispatch_tokens_at_budget_completes(tmp_path: Path) -> None:
    usage = Usage(input_tokens=50, output_tokens=50)
    harness: Harness = StubHarness(_result(usage=usage))
    envelope = _envelope(tmp_path, budget=Budget(max_wall_seconds=60, max_tokens=100))
    result = asyncio.run(run_dispatch(harness, envelope))
    assert result.outcome is DispatchOutcome.COMPLETED


def test_run_dispatch_unset_budgets_never_exceeded(tmp_path: Path) -> None:
    usage = Usage(input_tokens=1000, output_tokens=1000, cost_usd=100.0)
    harness: Harness = StubHarness(_result(usage=usage))
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.COMPLETED


def test_run_dispatch_artifact_symlink_loop_is_failed(tmp_path: Path) -> None:
    (tmp_path / "a").symlink_to(tmp_path / "b", target_is_directory=True)
    (tmp_path / "b").symlink_to(tmp_path / "a", target_is_directory=True)
    artifact = Artifact(Path("a") / "loop.txt", None, "loop")
    harness: Harness = StubHarness(_result(artifacts=(artifact,)))
    result = asyncio.run(run_dispatch(harness, _envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.FAILED
    assert "Symlink loop" in result.log
    assert result.artifacts == ()
