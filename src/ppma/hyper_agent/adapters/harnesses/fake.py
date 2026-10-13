"""Deterministic ``fake`` agent-harness adapter for the ``ppma.hyper_agent.ports.Harness`` port.

``FakeHarness`` "runs" a bounded dispatch without executing a real agent: it writes a markdown
report into the envelope workspace and reports success. Used by tests and by
``ppma serve --profile fake`` (AGENTS.md §8). It never writes outside the dispatch workspace.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ppma.hyper_agent.ports import (
    Artifact,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    ModelProvenance,
    Usage,
)

if TYPE_CHECKING:
    from ppma.hyper_agent.ports import Harness


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _write_report(path: Path, report: str) -> None:
    """Write ``report`` to ``path`` (creating parent directories) — called off the event loop."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report, encoding="utf-8")


class FakeHarness:
    """A harness that produces a deterministic report without a real agent.

    A non-positive wall-clock budget yields ``timed_out`` with no artifacts. Otherwise the dispatch
    completes: ``report.md`` (a markdown report titled with the goal and listing completion
    criteria as checked items and context refs) is written into ``envelope.workspace``, and the
    result carries that report, one artifact, the context refs as evidence, a ``None`` proposed
    delta, and zero usage.
    """

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock if clock is not None else _utcnow

    @property
    def name(self) -> str:
        return "fake"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        if envelope.budget.max_wall_seconds <= 0:
            return DispatchResult(
                dispatch_id=envelope.dispatch_id,
                outcome=DispatchOutcome.TIMED_OUT,
                report="",
                evidence=(),
                artifacts=(),
                log="",
                proposed_delta=None,
                usage=Usage(),
                provenance=ModelProvenance(adapter="fake", model="fake-harness", at=self._clock()),
            )

        report = self._render_report(envelope)
        report_path = envelope.workspace / "report.md"
        assert report_path.resolve().is_relative_to(envelope.workspace.resolve()), (
            "fake harness must write inside the dispatch workspace"
        )

        await asyncio.to_thread(_write_report, report_path, report)

        artifact = Artifact(
            path=Path("report.md"),
            mime_type="text/markdown",
            description="Fake harness report.",
        )
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report=report,
            evidence=tuple(item.ref for item in envelope.context),
            artifacts=(artifact,),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter="fake", model="fake-harness", at=self._clock()),
        )

    def _render_report(self, envelope: DispatchEnvelope) -> str:
        lines = [f"# {envelope.goal}", "", "## Completion criteria", ""]
        lines.extend(f"- [x] {criterion}" for criterion in envelope.completion_criteria)
        lines.append("")
        lines.append("## Context")
        lines.extend(f"- {item.ref}" for item in envelope.context)
        lines.append("")
        return "\n".join(lines)


if TYPE_CHECKING:
    _check_harness: Harness = FakeHarness()
