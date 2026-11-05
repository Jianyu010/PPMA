"""JSON-ready, transcript-free per-attempt reports and human triage records (#1286)."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any, Literal

from tests.scenarios.judge import JudgeEvidence, TrustedJudgeSource
from tests.scenarios.vote import (
    DEFAULT_HARD_INVARIANTS,
    SAFE_FAILURE_KINDS,
    SAFE_REASON_CODES,
    SAFE_RESPONSE_METADATA,
    Attempt,
    Case,
    EvidencePin,
    ScenarioVote,
    Tier,
    _attempt_result,
    _run_pin_identity,
    _trusted_judge_matches,
    _valid_judge_evidence,
    vote_case,
    vote_scenario,
)

TriageVerdict = Literal["product_broke", "model_worse", "script_too_narrow", "infra"]
TRIAGE_VERDICTS = frozenset({"product_broke", "model_worse", "script_too_narrow", "infra"})
_HEX_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_SAFE_REASON = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")


def _metric(value: object) -> int | float | None:
    """Keep only finite, bounded numeric proof; redact malformed JSON values."""
    if type(value) is int:
        return value if 0 <= value <= 2**63 - 1 else None
    if type(value) is float and math.isfinite(value) and value >= 0:
        return value
    return None


def _reason(value: object) -> str | None:
    """Never copy an arbitrary exception or transcript string into an audit."""
    return value if isinstance(value, str) and value in SAFE_REASON_CODES else None


def _judge_audit(
    judge: object, pin: EvidencePin, source: TrustedJudgeSource | None
) -> dict[str, Any] | None:
    """Serialize only validated, pinned judge metadata, never free-text facts."""
    if (
        not isinstance(judge, JudgeEvidence)
        or not _valid_judge_evidence(judge, pin.judge_min_score)
        or not _trusted_judge_matches(judge, pin, source)
        or judge.model != pin.judge_model
        or judge.rubric_version != pin.rubric_version
        or judge.prompt_version != pin.judge_prompt_version
    ):
        return None
    return {
        "model": pin.judge_model,
        "rubric_version": pin.rubric_version,
        "prompt_version": pin.judge_prompt_version,
        "prompt_digest": judge.prompt_digest,
        "answer_digest": judge.answer_digest,
        "response_digest": judge.response_digest,
        "score": judge.score,
        "passed": judge.passed,
        "ambiguous": judge.ambiguous,
        "missing_facts_count": len(judge.missing_facts),
        "forbidden_found_count": len(judge.forbidden_found),
    }


def _source_for(
    attempt: Attempt,
    sources: Mapping[tuple[int, int], TrustedJudgeSource] | None,
) -> TrustedJudgeSource | None:
    """Only use separately supplied runner source keyed by exact attempt repeat."""
    if (
        not isinstance(sources, Mapping)
        or type(attempt.repeat) is not int
        or type(attempt.retry) is not int
    ):
        return None
    candidate = sources.get((attempt.repeat, attempt.retry))
    return candidate if isinstance(candidate, TrustedJudgeSource) else None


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
    expected_case_ids: Sequence[str],
    required_invariants: frozenset[str],
    assessed_on: date,
    tier: Tier,
    trusted_judge_sources: Mapping[str, Mapping[tuple[int, int], TrustedJudgeSource]] | None = None,
    case_pins: Mapping[str, EvidencePin] | None = None,
    environment_digest: str | None = None,
    environment_drift: bool = False,
) -> dict[str, Any]:
    """Include each execution and its vote; never include raw answers or transcript.

    The future authorized runner must supply the independently trusted case
    manifest, invariant set, run date, and schedule tier, *not* values read
    from the vote.
    It can then serialize this object in ``run.json``.
    Unexpected response metadata keys are dropped, and the corresponding
    attempt is already classified BLOCKED by vote_case.
    """
    if not run_id or not expected_pin.valid() or type(assessed_on) is not date:
        raise ValueError("run ID, trusted assessment date and full evidence pin are required")
    if tier not in ("nightly", "weekly", "biweekly") or result.tier != tier:
        raise ValueError("report and trusted tier disagree")
    if not required_invariants >= DEFAULT_HARD_INVARIANTS:
        raise ValueError("trusted hard invariant set may not waive defaults")
    originals = {case.id: case for case in cases}
    if len(originals) != len(cases):
        raise ValueError("duplicate input case IDs")
    if set(originals) != {vote.id for vote in result.cases}:
        raise ValueError("case evidence and votes disagree")
    if not set(originals) <= set(expected_case_ids):
        raise ValueError("case evidence is outside the trusted selection")
    candidate_pins = tuple(case_pins.values()) if isinstance(case_pins, Mapping) else ()
    common_run_pin = _run_pin_identity(expected_pin)
    if case_pins is not None and (
        not isinstance(case_pins, Mapping)
        or set(case_pins) != set(expected_case_ids)
        or not all(
            isinstance(pin, EvidencePin)
            and isinstance(pin.sha, str)
            and isinstance(pin.case_hash, str)
            and pin.valid()
            for pin in candidate_pins
        )
        or any(_run_pin_identity(pin) != common_run_pin for pin in candidate_pins)
        or len({pin.case_hash for pin in candidate_pins}) != len(candidate_pins)
    ):
        raise ValueError("trusted manifest requires distinct valid per-case pins")
    # Snapshot the runner's manifest once; a mutable mapping cannot drift during rendering.
    trusted_pins = (
        dict(case_pins) if case_pins is not None else {case.id: expected_pin for case in cases}
    )
    if result.required_invariants != required_invariants or any(
        vote.required_invariants != required_invariants for vote in result.cases
    ):
        raise ValueError("report and case votes disagree on required hard invariants")
    if any(vote.assessed_on != assessed_on for vote in result.cases):
        raise ValueError("report and case votes disagree on assessment date")
    for vote in result.cases:
        pin = trusted_pins[vote.id]
        if vote.expected_pin != pin:
            raise ValueError("report and vote disagree on evidence pin")
        sources = (
            trusted_judge_sources.get(vote.id)
            if isinstance(trusted_judge_sources, Mapping)
            else None
        )
        computed = vote_case(
            originals[vote.id],
            pin,
            tier=tier,
            today=assessed_on,
            required_invariants=required_invariants,
            trusted_judge_sources=sources,
            env_drift=environment_drift,
        )
        if computed != vote:
            raise ValueError("case vote differs from current attempt evidence")
    recomputed = vote_scenario(
        result.cases,
        tier=tier,
        expected_case_ids=expected_case_ids,
    )
    if recomputed != result:
        raise ValueError("scenario vote differs from current case votes")
    rows = []
    for vote in result.cases:
        case = originals[vote.id]
        pin = trusted_pins[vote.id]
        sources = (
            trusted_judge_sources.get(vote.id)
            if isinstance(trusted_judge_sources, Mapping)
            else None
        )
        attempts = []
        for attempt in case.attempts:
            source = _source_for(attempt, sources)
            verdict, reason, hard_failure = _attempt_result(
                attempt,
                pin,
                result.required_invariants,
                trusted_judge_source=source,
            )
            metadata = attempt.response_metadata
            invariants = attempt.hard_invariants
            digest = attempt.transcript_digest
            attempts.append(
                {
                    "repeat": _metric(attempt.repeat),
                    "retry": _metric(attempt.retry),
                    "verdict": verdict,
                    "reason": None if reason is None else (_reason(reason) or "invalid_evidence"),
                    "hard_failure": hard_failure,
                    "pin": asdict(pin) if attempt.pin == pin else None,
                    "seed": _metric(attempt.seed),
                    "response_metadata": {
                        key: value
                        for key, value in (
                            metadata.items() if isinstance(metadata, Mapping) else ()
                        )
                        if isinstance(key, str)
                        and key in SAFE_RESPONSE_METADATA
                        and isinstance(value, str)
                        and len(value) <= 128
                    },
                    "transcript_digest": (
                        digest
                        if isinstance(digest, str) and _HEX_DIGEST.fullmatch(digest)
                        else None
                    ),
                    "hard_invariants": {
                        key: value
                        for key, value in (
                            invariants.items() if isinstance(invariants, Mapping) else ()
                        )
                        if isinstance(key, str)
                        and _SAFE_REASON.fullmatch(key)
                        and type(value) is bool
                        and (key in required_invariants or value is False)
                    },
                    "predicates_passed": (
                        attempt.predicates_passed
                        if type(attempt.predicates_passed) is bool
                        else None
                    ),
                    "failure_kind": (
                        attempt.failure_kind
                        if isinstance(attempt.failure_kind, str)
                        and attempt.failure_kind in SAFE_FAILURE_KINDS
                        else None
                    ),
                    "budget": {
                        "calls": _metric(attempt.calls_budget),
                        "cost_usd": _metric(attempt.cost_budget_usd),
                    },
                    "metrics": {
                        "model_calls": _metric(attempt.model_calls),
                        "input_tokens": _metric(attempt.input_tokens),
                        "output_tokens": _metric(attempt.output_tokens),
                        "wall_seconds": _metric(attempt.wall_seconds),
                        "cost_usd": _metric(attempt.cost_usd),
                        # Nullable provider/parent measurements; absent stays
                        # absent rather than becoming zero (#2052). Cache
                        # subsets stay separate: never add them to input.
                        "cache_read_tokens": _metric(attempt.cache_read_tokens),
                        "cache_write_tokens": _metric(attempt.cache_write_tokens),
                        "queue_seconds": _metric(attempt.queue_seconds),
                        "first_answer_seconds": _metric(attempt.first_answer_seconds),
                        "complete_seconds": _metric(attempt.complete_seconds),
                    },
                    "judge": _judge_audit(attempt.judge, pin, source),
                }
            )
        case_row = {
            "id": case.id,
            "evidence_pin": asdict(pin),
            "status": case.status,
            "differs_by": case.differs_by,
            "quarantine_until": (
                case.quarantine_until.isoformat() if type(case.quarantine_until) is date else None
            ),
            "verdict": vote.verdict,
            "reason": _reason(vote.reason),
            "counted": vote.counted,
            "passed_repeats": vote.passed_repeats,
            "expected_repeats": vote.expected_repeats,
            "missing_repeats": vote.missing_repeats,
            "hard_failure": vote.hard_failure,
            "medians": dict(vote.medians),
            "triage_required": vote.triage_required,
            "attempts": attempts,
        }
        if getattr(case, "env_sensitive", False):
            case_row["env_sensitive"] = True
            if environment_digest is not None:
                case_row["baseline_key"] = {
                    "case_hash": pin.case_hash,
                    "environment_digest": environment_digest,
                }
        rows.append(case_row)
    report = {
        "run_id": run_id,
        "sha": expected_pin.sha,
        "tier": tier,
        "assessed_on": assessed_on.isoformat(),
        "required_hard_invariants": sorted(result.required_invariants),
        "evidence_pin": (
            asdict(expected_pin)
            if case_pins is None
            else {
                **asdict(expected_pin),
                "case_hash": None,
                "judge_model": None,
                "rubric_version": None,
                "judge_prompt_version": None,
                "judge_min_score": None,
            }
        ),
        "case_evidence_pins": (
            {case_id: asdict(pin) for case_id, pin in sorted(trusted_pins.items())}
            if case_pins is not None
            else None
        ),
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
    if environment_digest is not None:
        report["environment_digest"] = environment_digest
    if environment_drift:
        report["environment_drift"] = True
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
