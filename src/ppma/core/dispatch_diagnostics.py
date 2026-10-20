"""Bounded, untrusted dispatch diagnoses retained separately from accepted effects (#253)."""

from collections.abc import Sequence
from typing import Any

from ppma.hyper_agent.ports import DispatchResult

REPORT_LIMIT = 4096
LOG_LIMIT = 2048
EVIDENCE_LIMIT = 8
LINE_LIMIT = 512


def clip(text: str, limit: int) -> str:
    """Keep a bounded prefix with an explicit truncation marker."""
    marker = "... [truncated]"
    return text if len(text) <= limit else text[: limit - len(marker)] + marker


def failure_fields(result: DispatchResult, reasons: Sequence[str]) -> dict[str, Any]:
    """Preserve the Gate verdict and harness/worker explanation; grant no authority to either."""
    bounded_reasons = [clip(reason, LINE_LIMIT) for reason in reasons[:EVIDENCE_LIMIT]]
    evidence = [clip(line, LINE_LIMIT) for line in result.evidence[:EVIDENCE_LIMIT]]
    report, log = clip(result.report, REPORT_LIMIT), clip(result.log, LOG_LIMIT)
    summary = clip("; ".join(reasons), 320)
    if report.strip():
        summary += "; Harness: " + clip(" ".join(report.split()), 448)
    if log.strip():
        summary += "; Worker: " + clip(" ".join(log.split()), 192)
    source = result.provenance
    return {
        "summary": clip(summary, 1024),
        "diagnostics": {
            "outcome": result.outcome.value,
            "gate_reasons": bounded_reasons,
            "report": report,
            "evidence": evidence,
            "log": log,
            "truncated": report != result.report
            or log != result.log
            or evidence != list(result.evidence)
            or bounded_reasons != list(reasons),
            "engine": result.engine,
            "source": {
                "adapter": source.adapter,
                "model": source.model,
                "request_id": source.request_id,
                "at": source.at.isoformat(),
            },
        },
    }
