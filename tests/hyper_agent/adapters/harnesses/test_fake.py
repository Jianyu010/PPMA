"""Tests for the deterministic ``fake`` harness adapter (``..adapters.harnesses.fake``)."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from ppma.hyper_agent.adapters.harnesses.fake import FakeHarness
from ppma.hyper_agent.ports import Budget, ContextItem, DispatchEnvelope, DispatchOutcome

FIXED_TIME = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _envelope(workspace: Path, max_wall_seconds: int = 60) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id="dispatch-1",
        goal="Write a summary",
        completion_criteria=("crit-a", "crit-b"),
        context=(ContextItem(ref="stmt-1", content="some context"),),
        tool_scope=(),
        budget=Budget(max_wall_seconds=max_wall_seconds),
        deadline=None,
        stop_conditions=(),
        workspace=workspace,
    )


def test_harness_name_is_fake() -> None:
    assert FakeHarness().name == "fake"


def test_harness_completes_and_writes_report(tmp_path: Path) -> None:
    harness = FakeHarness(clock=_fixed_clock)
    workspace = tmp_path / "ws"
    result = asyncio.run(harness.run(_envelope(workspace)))

    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.dispatch_id == "dispatch-1"
    report_path = workspace / "report.md"
    assert report_path.exists()
    assert report_path.read_text(encoding="utf-8") == result.report
    assert result.report.startswith("# Write a summary")
    assert "- [x] crit-a" in result.report
    assert "- [x] crit-b" in result.report
    assert "- stmt-1" in result.report


def test_harness_returns_report_artifact(tmp_path: Path) -> None:
    harness = FakeHarness()
    result = asyncio.run(harness.run(_envelope(tmp_path / "ws")))
    assert len(result.artifacts) == 1
    artifact = result.artifacts[0]
    assert artifact.path == Path("report.md")
    assert artifact.mime_type == "text/markdown"


def test_harness_returns_context_refs_as_evidence(tmp_path: Path) -> None:
    harness = FakeHarness()
    result = asyncio.run(harness.run(_envelope(tmp_path / "ws")))
    assert result.evidence == ("stmt-1",)


def test_harness_reports_no_delta_and_zero_usage(tmp_path: Path) -> None:
    harness = FakeHarness()
    result = asyncio.run(harness.run(_envelope(tmp_path / "ws")))
    assert result.proposed_delta is None
    assert result.usage.input_tokens == 0
    assert result.usage.output_tokens == 0
    assert result.usage.cost_usd == 0.0


def test_harness_times_out_on_non_positive_budget(tmp_path: Path) -> None:
    harness = FakeHarness(clock=_fixed_clock)
    workspace = tmp_path / "ws"
    result = asyncio.run(harness.run(_envelope(workspace, max_wall_seconds=0)))
    assert result.outcome is DispatchOutcome.TIMED_OUT
    assert result.artifacts == ()
    assert result.report == ""
    assert not workspace.exists()


def test_harness_writes_only_inside_workspace(tmp_path: Path) -> None:
    harness = FakeHarness()
    workspace = tmp_path / "ws"
    asyncio.run(harness.run(_envelope(workspace)))

    report = workspace / "report.md"
    assert report.exists()
    written_files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert [path.resolve() for path in written_files] == [report.resolve()]


def test_harness_is_deterministic(tmp_path: Path) -> None:
    harness = FakeHarness(clock=_fixed_clock)
    envelope = _envelope(tmp_path / "ws")
    first = asyncio.run(harness.run(envelope))
    second = asyncio.run(harness.run(envelope))
    assert first == second
