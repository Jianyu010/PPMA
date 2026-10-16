"""Pure bounded-diagnosis test; worker/Core/store orchestration stays in its own layer."""

from datetime import UTC, datetime

from ppma.core.dispatch_diagnostics import failure_fields
from ppma.hyper_agent.ports import DispatchOutcome, DispatchResult, ModelProvenance, Usage


def test_diagnostics_are_bounded_and_mark_truncation() -> None:
    value = DispatchResult(
        dispatch_id="dispatch-1",
        outcome=DispatchOutcome.FAILED,
        report="r" * 10000,
        evidence=tuple("e" * 1000 for _ in range(20)),
        log="l" * 10000,
        artifacts=(),
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(
            adapter="test", model="test", at=datetime(2026, 10, 15, tzinfo=UTC)
        ),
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
