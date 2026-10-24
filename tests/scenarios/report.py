"""JSON-ready, transcript-free per-attempt reports and human triage records (#1286)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from tests.scenarios.vote import (
    SAFE_RESPONSE_METADATA,
    Case,
    EvidencePin,
    ScenarioVote,
    _attempt_result,
)

TriageVerdict = Literal["product_broke", "model_worse", "script_too_narrow", "infra"]
TRIAGE_VERDICTS = frozenset({"product_broke", "model_worse", "script_too_narrow", "infra"})


@dataclass(frozen=True)
class TriageRecord:
    """One human classification, linked to a failed case and follow-up issue."""

    run: str
    case: str
    verdict: TriageVerdict
    reviewer: str
    issue: int


def render_scenario(
    result: ScenarioVote,
    cases: Sequence[Case],
    expected_pin: EvidencePin,
    *,
    run_id: str,
) -> dict[str, Any]:
    """Include each execution and its vote; never include raw answers or transcript.

    The future authorized runner can serialize this object in ``run.json``.
    Unexpected response metadata keys are dropped, and the corresponding
    attempt is already classified BLOCKED by vote_case.
    """
    if not run_id or not expected_pin.valid():
        raise ValueError("run ID and full evidence pin are required")
    originals = {case.id: case for case in cases}
    if len(originals) != len(cases):
        raise ValueError("duplicate input case IDs")
    if set(originals) != {vote.id for vote in result.cases}:
        raise ValueError("case evidence and votes disagree")
    if any(vote.required_invariants != result.required_invariants for vote in result.cases):
        raise ValueError("report and case votes disagree on required hard invariants")
    rows = []
    for vote in result.cases:
        case = originals[vote.id]
        attempts = []
        for attempt in case.attempts:
            verdict, reason, hard_failure = _attempt_result(
                attempt, expected_pin, result.required_invariants
            )
            attempts.append(
                {
                    "repeat": attempt.repeat,
                    "retry": attempt.retry,
                    "verdict": verdict,
                    "reason": reason,
                    "hard_failure": hard_failure,
                    "pin": asdict(attempt.pin),
                    "seed": attempt.seed,
                    "response_metadata": {
                        key: value
                        for key, value in attempt.response_metadata.items()
                        if key in SAFE_RESPONSE_METADATA
                        and isinstance(value, str)
                        and len(value) <= 128
                    },
                    "transcript_digest": attempt.transcript_digest,
                    "hard_invariants": dict(attempt.hard_invariants),
                    "predicates_passed": attempt.predicates_passed,
                    "failure_kind": attempt.failure_kind,
                    "budget": {
                        "calls": attempt.calls_budget,
                        "cost_usd": attempt.cost_budget_usd,
                    },
                    "metrics": {
                        "model_calls": attempt.model_calls,
                        "input_tokens": attempt.input_tokens,
                        "output_tokens": attempt.output_tokens,
                        "wall_seconds": attempt.wall_seconds,
                        "cost_usd": attempt.cost_usd,
                    },
                    "judge": asdict(attempt.judge) if attempt.judge else None,
                }
            )
        rows.append(
            {
                "id": case.id,
                "status": case.status,
                "differs_by": case.differs_by,
                "verdict": vote.verdict,
                "reason": vote.reason,
                "counted": vote.counted,
                "passed_repeats": vote.passed_repeats,
                "expected_repeats": vote.expected_repeats,
                "missing_repeats": vote.missing_repeats,
                "hard_failure": vote.hard_failure,
                "medians": dict(vote.medians),
                "triage_required": vote.triage_required,
                "attempts": attempts,
            }
        )
    report = {
        "run_id": run_id,
        "sha": expected_pin.sha,
        "tier": result.tier,
        "required_hard_invariants": sorted(result.required_invariants),
        "evidence_pin": asdict(expected_pin),
        "verdict": result.verdict,
        "vote": {
            "rule": result.rule,
            "passed": result.passed,
            "counted": result.counted,
            "not_counted": result.not_counted,
            "blocked": result.blocked,
            "missing_cases": list(result.missing_cases),
        },
        "cases": rows,
        "triage_required": result.triage_required,
    }
    # JSON cannot silently normalize non-finite token/cost/latency metrics.
    json.dumps(report, allow_nan=False)
    return report


def triage_templates(run_id: str, result: ScenarioVote) -> list[dict[str, str | None]]:
    """Leave failed case classifications blank for a human; never auto-approve."""
    if not run_id:
        raise ValueError("run ID is required")
    return [
        {"run": run_id, "case": case.id, "verdict": None, "reviewer": None, "issue": None}
        for case in result.cases
        if case.verdict == "FAIL"
    ]


def validate_triage(
    run_id: str, required_cases: Sequence[str], records: Sequence[TriageRecord]
) -> None:
    """Reject absent/duplicate/non-human triage; classification never flips a vote."""
    if not run_id or len(set(required_cases)) != len(required_cases):
        raise ValueError("invalid triage run or required cases")
    actual = [record.case for record in records]
    if len(set(actual)) != len(actual) or set(actual) != set(required_cases):
        raise ValueError("triage records do not cover exactly the failed cases")
    for record in records:
        if (
            record.run != run_id
            or record.verdict not in TRIAGE_VERDICTS
            or not record.reviewer.startswith("@")
            or len(record.reviewer) < 2
            or record.issue <= 0
        ):
            raise ValueError("triage needs a human reviewer, issue and valid classification")
