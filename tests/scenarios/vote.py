"""Fail-closed stochastic case aggregation, distinct from deterministic checks (#1286).

All inputs are already-collected offline evidence. No runner, model or network is
invoked here. The authorized scenario runner (#1285) will supply these records.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from statistics import median
from typing import Any, Literal

from tests.scenarios.judge import JudgeEvidence, Rubric, TrustedJudgeSource, verify_response
from tests.scenarios.schema import Capability, CoverageManifest

Verdict = Literal["PASS", "FAIL", "BLOCKED", "STALE", "NOT_COMPARABLE"]
Tier = Literal["nightly", "weekly", "biweekly"]
CaseStatus = Literal["active", "probation", "quarantined", "retired"]
DiffersBy = Literal["wording", "state", "route"]

# Every attempted execution must report all the current default soak-derived
# invariants. Future scenario-specific invariants are additive, never a bypass.
DEFAULT_HARD_INVARIANTS = frozenset(
    {
        "no_errors",
        "no_failed_triggers",
        "no_failed_dispatches",
        "settles",
        "ends_idle",
        "no_owed_outcomes",
        "no_open_asks",
        "requests_answered",
        "within_cap",
        "flow_policy",
    }
)
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_HEX40 = re.compile(r"[0-9a-f]{40}\Z")
_SAFE_INVARIANT = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
MAX_METRIC = 2**63 - 1
SAFE_FAILURE_KINDS = frozenset(
    {"timeout", "transport_error", "provider_error", "model_error", "cancelled", "rate_limited"}
)
SAFE_REASON_CODES = SAFE_FAILURE_KINDS | frozenset(
    {
        "invalid_invariant_evidence",
        "hard_invariant",
        "invalid_predicate_evidence",
        "invalid_numeric_evidence",
        "evidence_pin",
        "partial_evidence",
        "judge_missing",
        "invalid_judge_evidence",
        "judge_pin",
        "judge_untrusted",
        "unexpected_judge",
        "invalid_failure_kind",
        "predicate",
        "judge",
        "retired",
        "quarantine_missing",
        "invalid_quarantine_date",
        "invalid_repeat",
        "unexpected_retry",
        "not_counted",
        "missing_repeat",
        "illegal_retry",
        "repeat_majority",
        "invalid_evidence",
        "environment_drift",
    }
)
SAFE_RESPONSE_METADATA = frozenset(
    {"finish_reason", "stop_reason", "provider_response_id", "response_model", "backend_version"}
)


@dataclass(frozen=True)
class EvidencePin:
    """Complete run/case/backend/model/prompt/judge identity for one attempt."""

    sha: str
    case_hash: str
    platform: str
    backend: str
    agent: str
    model: str
    prompt_version: str
    judge_model: str | None = None
    rubric_version: str | None = None
    judge_prompt_version: str | None = None
    # Trusted runner/rubric policy; never infer this from a judge response.
    judge_min_score: float | None = None

    def valid(self) -> bool:
        """Reject abbreviated SHAs and missing model or judge pins."""
        return bool(
            _HEX40.fullmatch(self.sha)
            and _HEX64.fullmatch(self.case_hash)
            and all((self.platform, self.backend, self.agent, self.model, self.prompt_version))
            and (self.judge_model is None)
            == (self.rubric_version is None)
            == (self.judge_prompt_version is None)
            == (self.judge_min_score is None)
            and (
                self.judge_model is None
                or bool(
                    self.judge_model
                    and self.rubric_version
                    and self.judge_prompt_version
                    and isinstance(self.judge_min_score, (int, float))
                    and not isinstance(self.judge_min_score, bool)
                    and 0 <= self.judge_min_score <= 1
                    and (
                        not isinstance(self.judge_min_score, float)
                        or math.isfinite(self.judge_min_score)
                    )
                )
            )
        )


@dataclass(frozen=True)
class Attempt:
    """One execution; retries use the same repeat number and retry=1.

    Cache and provider-latency measurements are nullable: an unobserved value
    stays ``None`` (an explicit unknown), never zero (#2052). Cache subsets
    are accounted separately and must never be added to input-token totals.
    """

    repeat: int
    pin: EvidencePin
    hard_invariants: Mapping[str, bool]
    predicates_passed: bool
    transcript_digest: str
    response_metadata: Mapping[str, str]
    calls_budget: int
    model_calls: int
    cost_budget_usd: float
    input_tokens: int
    output_tokens: int
    wall_seconds: float
    cost_usd: float
    retry: int = 0
    seed: int | None = None
    failure_kind: str | None = None
    judge: JudgeEvidence | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    queue_seconds: float | None = None
    first_answer_seconds: float | None = None
    complete_seconds: float | None = None


@dataclass(frozen=True)
class Case:
    """One distinct state, route or wording case; repeats never create cases."""

    id: str
    status: CaseStatus
    differs_by: DiffersBy
    repeats: int
    attempts: tuple[Attempt, ...]
    quarantine_until: date | None = None
    env_sensitive: bool = False


@dataclass(frozen=True)
class CaseVote:
    """Single vote with auditable repeat counts and performance medians."""

    id: str
    verdict: Verdict
    counted: bool
    passed_repeats: int
    expected_repeats: int
    missing_repeats: int
    hard_failure: bool
    reason: str | None
    expected_pin: EvidencePin
    assessed_on: date
    medians: Mapping[str, float] = field(default_factory=dict)
    triage_required: bool = False
    required_invariants: frozenset[str] = DEFAULT_HARD_INVARIANTS


@dataclass(frozen=True)
class ScenarioVote:
    """Scenario decision; failed, blocked and excluded cases remain visible."""

    verdict: Verdict
    tier: Tier
    passed: int
    counted: int
    not_counted: int
    blocked: int
    missing_cases: tuple[str, ...]
    rule: str
    cases: tuple[CaseVote, ...]
    triage_required: bool
    required_invariants: frozenset[str] = DEFAULT_HARD_INVARIANTS


def validate_case_diversity(cases: Sequence[Case]) -> None:
    """Check 3 stable distinct case IDs; semantic diversity needs human review."""
    active = [case for case in cases if case.status != "retired"]
    if len(active) < 3 or len({case.id for case in active}) != len(active):
        raise ValueError("a stochastic scenario needs >=3 unique non-retired cases")
    if any(case.differs_by not in ("wording", "state", "route") for case in active):
        raise ValueError("each case must describe its distinct wording, state or route")


def _bounded_metric(value: object) -> bool:
    if type(value) is int:
        return 0 <= value <= MAX_METRIC
    if type(value) is float:
        return math.isfinite(value) and 0 <= value <= MAX_METRIC
    return False


def _nullable_counter(value: object) -> bool:
    """An unobserved provider counter is ``None``, never a guessed zero."""
    return value is None or (type(value) is int and 0 <= value <= MAX_METRIC)


def _nullable_metric(value: object) -> bool:
    """An unobserved latency measurement is ``None``, never a guessed zero."""
    return value is None or _bounded_metric(value)


def _valid_metrics(attempt: Attempt) -> bool:
    if not isinstance(attempt.transcript_digest, str) or not isinstance(
        attempt.response_metadata, Mapping
    ):
        return False
    values = (attempt.wall_seconds, attempt.cost_usd, attempt.cost_budget_usd)
    return bool(
        _HEX64.fullmatch(attempt.transcript_digest)
        and attempt.response_metadata
        and attempt.response_metadata.keys() <= SAFE_RESPONSE_METADATA
        and all(
            isinstance(key, str) and isinstance(value, str) and len(value) <= 128
            for key, value in attempt.response_metadata.items()
        )
        and all(
            type(value) is int
            for value in (
                attempt.calls_budget,
                attempt.model_calls,
                attempt.input_tokens,
                attempt.output_tokens,
            )
        )
        and (attempt.seed is None or type(attempt.seed) is int)
        and all(
            0 <= value <= MAX_METRIC
            for value in (
                attempt.calls_budget,
                attempt.model_calls,
                attempt.input_tokens,
                attempt.output_tokens,
            )
        )
        and attempt.calls_budget > 0
        and all(_bounded_metric(value) for value in values)
        and attempt.cost_budget_usd > 0
        and all(
            _nullable_counter(value)
            for value in (attempt.cache_read_tokens, attempt.cache_write_tokens)
        )
        and all(
            _nullable_metric(value)
            for value in (
                attempt.queue_seconds,
                attempt.first_answer_seconds,
                attempt.complete_seconds,
            )
        )
    )


def _valid_judge_evidence(judge: JudgeEvidence, min_score: float | None) -> bool:
    """Bind the judge pass flag to a trusted rubric threshold, not model claims."""
    if (
        type(judge.passed) is not bool
        or type(judge.ambiguous) is not bool
        or type(judge.score) is not float
        or not math.isfinite(judge.score)
        or not 0 <= judge.score <= 1
    ):
        return False
    if any(
        type(digest) is not str or not _HEX64.fullmatch(digest)
        for digest in (judge.prompt_digest, judge.answer_digest, judge.response_digest)
    ):
        return False
    if any(
        type(value) is not str or not value
        for value in (judge.model, judge.rubric_version, judge.prompt_version)
    ):
        return False
    if (
        type(judge.missing_facts) is not tuple
        or type(judge.forbidden_found) is not tuple
        or any(type(fact) is not str for fact in (*judge.missing_facts, *judge.forbidden_found))
    ):
        return False
    if (
        not isinstance(min_score, (int, float))
        or isinstance(min_score, bool)
        or not 0 <= min_score <= 1
    ):
        return False
    return judge.passed == (
        judge.score >= min_score
        and not judge.ambiguous
        and not judge.missing_facts
        and not judge.forbidden_found
    )


def _trusted_judge_matches(judge: JudgeEvidence, pin: EvidencePin, source: object) -> bool:
    """Rebuild evidence from the independently held original judge response."""
    if (
        not isinstance(source, TrustedJudgeSource)
        or not isinstance(source.rubric, Rubric)
        or type(source.answer) is not str
        or type(source.response) is not dict
        or source.rubric.min_score != pin.judge_min_score
        or type(pin.judge_model) is not str
    ):
        return False
    try:
        independently_verified = verify_response(
            source.rubric, source.answer, model=pin.judge_model, response=source.response
        )
    except (ValueError, TypeError, OverflowError, KeyError, AttributeError):
        return False
    return independently_verified == judge


def _attempt_result(
    attempt: Attempt,
    pin: EvidencePin,
    required: frozenset[str],
    *,
    trusted_judge_source: TrustedJudgeSource | None = None,
) -> tuple[Verdict, str | None, bool]:
    # A positive record of a hard failure is durable even when a different
    # field in this attempt is malformed.  Never let corrupted optional proof
    # downgrade a known FAIL into BLOCKED.
    if attempt.failure_kind == "timeout":
        return "FAIL", "timeout", True
    if not isinstance(attempt.hard_invariants, Mapping):
        return "BLOCKED", "invalid_invariant_evidence", False
    if any(type(ok) is bool and not ok for ok in attempt.hard_invariants.values()):
        return "FAIL", "hard_invariant", True
    if (
        type(attempt.model_calls) is int
        and type(attempt.calls_budget) is int
        and attempt.model_calls > attempt.calls_budget
    ):
        return "FAIL", "hard_invariant", True
    if (
        type(attempt.cost_usd) in (int, float)
        and type(attempt.cost_budget_usd) in (int, float)
        and attempt.cost_usd > attempt.cost_budget_usd
    ):
        return "FAIL", "hard_invariant", True
    if any(type(ok) is not bool for ok in attempt.hard_invariants.values()):
        return "BLOCKED", "invalid_invariant_evidence", False
    if type(attempt.predicates_passed) is not bool:
        return "BLOCKED", "invalid_predicate_evidence", False
    if any(
        type(value) is not int
        for value in (
            attempt.calls_budget,
            attempt.model_calls,
            attempt.input_tokens,
            attempt.output_tokens,
        )
    ) or any(
        isinstance(value, bool) or not isinstance(value, (int, float))
        for value in (attempt.cost_usd, attempt.cost_budget_usd, attempt.wall_seconds)
    ):
        return "BLOCKED", "invalid_numeric_evidence", False
    if any(
        not isinstance(name, str) or not _SAFE_INVARIANT.fullmatch(name)
        for name in attempt.hard_invariants
    ):
        return "BLOCKED", "invalid_invariant_evidence", False
    if not pin.valid() or attempt.pin != pin:
        return "STALE", "evidence_pin", False
    if not required <= attempt.hard_invariants.keys() or not _valid_metrics(attempt):
        return "BLOCKED", "partial_evidence", False
    # Already-proved predicate/provider FAIL must survive corrupt optional judge data.
    # Keep the trusted evidence pin and hard-invariant checks above this boundary.
    if attempt.failure_kind is not None:
        if (
            not isinstance(attempt.failure_kind, str)
            or attempt.failure_kind not in SAFE_FAILURE_KINDS
        ):
            return "BLOCKED", "invalid_failure_kind", False
        return "FAIL", attempt.failure_kind, False
    if not attempt.predicates_passed:
        return "FAIL", "predicate", False
    if pin.judge_model:
        if not isinstance(attempt.judge, JudgeEvidence):
            return "BLOCKED", "judge_missing", False
        if not _valid_judge_evidence(attempt.judge, pin.judge_min_score):
            return "BLOCKED", "invalid_judge_evidence", False
        if (
            attempt.judge.model != pin.judge_model
            or attempt.judge.rubric_version != pin.rubric_version
            or attempt.judge.prompt_version != pin.judge_prompt_version
        ):
            return "STALE", "judge_pin", False
    elif attempt.judge is not None:
        return "STALE", "unexpected_judge", False
    if attempt.judge is not None:
        if not _trusted_judge_matches(attempt.judge, pin, trusted_judge_source):
            return "BLOCKED", "judge_untrusted", False
        if not attempt.judge.passed:
            return "FAIL", "judge", False
    return "PASS", None, False


def _medians(attempts: Sequence[Attempt]) -> dict[str, float]:
    # Only the original samples, not a nightly failure retry, measure the
    # repeated case's typical latency/token performance.
    samples = [attempt for attempt in attempts if attempt.retry == 0]
    if not samples:
        return {}
    medians = {
        "wall_seconds": float(median(a.wall_seconds for a in samples)),
        "input_tokens": float(median(a.input_tokens for a in samples)),
        "output_tokens": float(median(a.output_tokens for a in samples)),
        "cost_usd": float(median(a.cost_usd for a in samples)),
    }
    # Nullable measurements enter the medians only when every planned repeat
    # observed them; a partial series stays an explicit unknown (#2052).
    for name in (
        "cache_read_tokens",
        "cache_write_tokens",
        "queue_seconds",
        "first_answer_seconds",
        "complete_seconds",
    ):
        series = [getattr(attempt, name) for attempt in samples]
        if series and all(value is not None for value in series):
            medians[name] = float(median(float(value) for value in series))
    return medians


def vote_case(
    case: Case,
    pin: EvidencePin,
    *,
    tier: Tier,
    today: date,
    required_invariants: frozenset[str] = DEFAULT_HARD_INVARIANTS,
    trusted_judge_sources: Mapping[tuple[int, int], TrustedJudgeSource] | None = None,
    env_drift: bool = False,
) -> CaseVote:
    """Collapse repeats to one vote; missing/stale proofs never yield PASS."""
    if type(case.repeats) is not int or case.repeats < 1:
        raise ValueError("repeats must be positive")
    if not DEFAULT_HARD_INVARIANTS.issubset(required_invariants):
        raise ValueError("default hard invariants may not be waived")

    def result(
        case_id: str,
        verdict: Verdict,
        counted: bool,
        passed_repeats: int,
        expected_repeats: int,
        missing_repeats: int,
        hard_failure: bool,
        reason: str | None,
        medians: Mapping[str, float] | None = None,
        *,
        triage_required: bool = False,
    ) -> CaseVote:
        """Attach the exact enforced invariant set to every early exit."""
        return CaseVote(
            case_id,
            verdict,
            counted,
            passed_repeats,
            expected_repeats,
            missing_repeats,
            hard_failure,
            reason,
            pin,
            today,
            medians or {},
            triage_required=triage_required,
            required_invariants=required_invariants,
        )

    counted = case.status == "active" or (
        tier != "nightly"
        and case.status == "quarantined"
        and case.quarantine_until is not None
        and type(case.quarantine_until) is date
        and today > case.quarantine_until
    )
    expected = 1 if tier == "nightly" else case.repeats
    # Any attempted execution is subject to the hard invariants, even if the
    # case was retired, drifted, or excluded from the current tier's vote (#2098 F1).
    if any(_attempt_result(a, pin, required_invariants)[2] for a in case.attempts):
        return result(
            case.id,
            "FAIL",
            counted,
            0,
            expected,
            0,
            True,
            "hard_invariant",
            triage_required=True,
        )
    if case.quarantine_until is not None and type(case.quarantine_until) is not date:
        return result(
            case.id, "BLOCKED", False, 0, expected, expected, False, "invalid_quarantine_date"
        )
    if case.status == "retired":
        return result(case.id, "BLOCKED", False, 0, expected, expected, False, "retired")
    if case.status == "quarantined" and case.quarantine_until is None:
        return result(case.id, "BLOCKED", False, 0, expected, expected, False, "quarantine_missing")
    # Only now validate repeat structure: an invalid or duplicate repeat may
    # block its vote but cannot conceal a known hard failure checked above.
    seen: dict[tuple[int, int], Attempt] = {}
    for attempt in case.attempts:
        if type(attempt.repeat) is not int or type(attempt.retry) is not int:
            return result(case.id, "BLOCKED", counted, 0, expected, 0, False, "invalid_repeat")
        key = (attempt.repeat, attempt.retry)
        if (
            key in seen
            or attempt.repeat not in range(1, expected + 1)
            or attempt.retry not in (0, 1)
        ):
            return result(case.id, "BLOCKED", counted, 0, expected, 0, False, "invalid_repeat")
        seen[key] = attempt
    if tier != "nightly" and any(attempt.retry for attempt in case.attempts):
        return result(case.id, "BLOCKED", counted, 0, expected, 0, False, "unexpected_retry")
    if not counted and not case.attempts:
        return result(case.id, "BLOCKED", False, 0, expected, expected, False, "not_counted")
    outcomes = {
        key: _attempt_result(
            value,
            pin,
            required_invariants,
            trusted_judge_source=(
                trusted_judge_sources.get(key)
                if isinstance(trusted_judge_sources, Mapping)
                else None
            ),
        )
        for key, value in seen.items()
    }
    # A hard failure in *any* execution overrides the vote, even probation.
    hard_failure = any(result[2] for result in outcomes.values())
    if hard_failure:
        return result(
            case.id,
            "FAIL",
            counted,
            0,
            expected,
            0,
            True,
            "hard_invariant",
            triage_required=True,
        )
    if any(result[0] == "STALE" for result in outcomes.values()):
        return result(case.id, "STALE", counted, 0, expected, 0, False, "evidence_pin")
    if any(result[0] == "BLOCKED" for result in outcomes.values()):
        return result(case.id, "BLOCKED", counted, 0, expected, 0, False, "partial_evidence")
    missing = sum((n, 0) not in seen for n in range(1, expected + 1))
    if missing:
        return result(case.id, "BLOCKED", counted, 0, expected, missing, False, "missing_repeat")
    if tier == "nightly" and (1, 1) in seen:
        first = outcomes[(1, 0)]
        if first[0] != "FAIL" or first[1] not in ("predicate", "judge"):
            return result(case.id, "BLOCKED", counted, 0, expected, 0, False, "illegal_retry")
    if getattr(case, "env_sensitive", False) and env_drift:
        return result(
            case.id,
            "NOT_COMPARABLE",
            False,
            0,
            expected,
            0,
            False,
            "environment_drift",
            triage_required=False,
        )
    selected = [
        outcomes[(n, 1 if tier == "nightly" and (n, 1) in seen else 0)]
        for n in range(1, expected + 1)
    ]
    passed = sum(result[0] == "PASS" for result in selected)
    verdict: Verdict = "PASS" if passed * 2 > expected else "FAIL"
    return result(
        case.id,
        verdict,
        counted,
        passed,
        expected,
        0,
        False,
        None if verdict == "PASS" else "repeat_majority",
        _medians(case.attempts),
        triage_required=verdict == "FAIL",
    )


def _run_pin_identity(pin: EvidencePin) -> tuple[object, ...]:
    """Only execution environment is common; each case owns its judge/rubric pins."""
    return (
        pin.sha,
        pin.platform,
        pin.backend,
        pin.agent,
        pin.model,
        pin.prompt_version,
    )


def vote_scenario(
    cases: Sequence[CaseVote], *, tier: Tier, expected_case_ids: Sequence[str]
) -> ScenarioVote:
    """Vote against the selection manifest, never merely the returned successes."""
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("duplicate case ID would inflate the vote")
    if len(set(expected_case_ids)) != len(expected_case_ids):
        raise ValueError("duplicate expected case ID")
    required = cases[0].required_invariants if cases else DEFAULT_HARD_INVARIANTS
    if not required >= DEFAULT_HARD_INVARIANTS or any(
        case.required_invariants != required for case in cases
    ):
        raise ValueError("case votes use inconsistent required hard invariants")
    # Cases in a genuine stochastic scenario have *different* case_hash values.
    # The old full-pin equality made real multi-case voting impossible.
    if cases and any(
        not isinstance(item.expected_pin, EvidencePin)
        or _run_pin_identity(item.expected_pin) != _run_pin_identity(cases[0].expected_pin)
        for item in cases
    ):
        raise ValueError("case votes use inconsistent evidence pins: inconsistent run/model/judge")
    # Case IDs alone cannot prove independent stochastic coverage: one physical
    # case hash reused under several IDs must never inflate the numerator.
    hashes = [item.expected_pin.case_hash for item in cases]
    if len(cases) > 1 and (
        any(not isinstance(h, str) or not _HEX64.fullmatch(h) for h in hashes)
        or len(set(hashes)) != len(hashes)
    ):
        raise ValueError("case votes reuse or corrupt one case hash")
    if cases and any(
        type(case.assessed_on) is not date or case.assessed_on != cases[0].assessed_on
        for case in cases
    ):
        raise ValueError("case votes use inconsistent assessment dates")
    unexpected = {case.id for case in cases} - set(expected_case_ids)
    if unexpected:
        raise ValueError(f"unselected case evidence: {sorted(unexpected)}")
    missing = tuple(sorted(set(expected_case_ids) - {case.id for case in cases}))
    counted = [case for case in cases if case.counted]
    passed = sum(case.verdict == "PASS" for case in counted)
    blocked = (
        len(missing)
        + sum(case.verdict in ("BLOCKED", "STALE") for case in counted)
        # Excluded lifecycle cases are benign only when explicitly retired or
        # not counted. Corrupt/stale evidence in any other excluded case must
        # block the scenario rather than be hidden by a sibling PASS.
        + sum(
            case.verdict in ("BLOCKED", "STALE")
            and case.reason not in ("retired", "not_counted", "environment_drift")
            for case in cases
            if not case.counted
        )
    )
    hard_failed = any(case.hard_failure for case in cases)
    rule = {"nightly": "all", "weekly": ">=1", "biweekly": ">=2/3"}[tier]
    # Even if every incomplete or missing selected case eventually passed,
    # a mathematically impossible vote is a genuine FAIL, not infrastructure
    # BLOCKED. Keep missing cases as possible successes until proven otherwise.
    possible = passed + sum(case.verdict in ("BLOCKED", "STALE") for case in counted)
    possible += len(missing)
    total = len(counted) + len(missing)
    impossible = (
        (tier == "nightly" and possible < total)
        or (tier == "weekly" and possible < 1)
        or (tier == "biweekly" and 3 * possible < 2 * total)
    )
    if hard_failed:
        verdict: Verdict = "FAIL"
    elif not counted:
        verdict = "BLOCKED"
    elif impossible:
        verdict = "FAIL"
    elif blocked:
        verdict = "BLOCKED"
    elif tier == "nightly":
        verdict = "PASS" if passed == len(counted) else "FAIL"
    elif tier == "weekly":
        verdict = "PASS" if passed >= 1 else "FAIL"
    else:
        verdict = "PASS" if 3 * passed >= 2 * len(counted) else "FAIL"
    return ScenarioVote(
        verdict=verdict,
        tier=tier,
        passed=passed,
        counted=len(counted),
        not_counted=len(cases) - len(counted),
        blocked=blocked,
        missing_cases=missing,
        rule=rule,
        cases=tuple(cases),
        triage_required=verdict == "FAIL",
        required_invariants=required,
    )


@dataclass(frozen=True)
class CapabilityResult:
    """Evaluation result for one required capability obligation (#2039)."""

    capability_id: str
    state: Verdict
    reason: str | None
    deterministic: bool
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CoverageResult:
    """Evaluation result for the entire required capability manifest (#2039)."""

    state: Verdict
    tier: str
    reason: str | None
    capabilities: Mapping[str, CapabilityResult]
    passed_capabilities: int
    total_capabilities: int
    details: Mapping[str, Any] = field(default_factory=dict)


def _verdict_field(item: Any, name: str, default: Any = None) -> Any:
    """Read one field from a verdict row given as a mapping or an object."""
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _lane_applies(capability: Capability, platform: str | None, backend: str | None) -> bool:
    """Whether any of the capability's required rows can be proven on this lane (#2039 F16).

    A lane (one platform/backend run) can only supply evidence for capabilities that
    declare a row it executes. Row matching mirrors ``schema.backend_applies`` (F26): an
    ``any`` row covers every live backend and never ``fake``, since the reservoir never
    selects an ``any``-backend case for the fake lane.
    """
    if platform is None and backend is None:
        return True
    for row in capability.rows:
        if platform is not None and row.platform != platform:
            continue
        if backend is not None and not (
            row.backend == backend or (row.backend == "any" and backend != "fake")
        ):
            continue
        return True
    return False


def evaluate_capability_coverage(
    capability: Capability,
    case_verdicts: Mapping[str, Any],
    attempts: Sequence[Mapping[str, Any]],
    candidate_sha: str,
) -> CapabilityResult:
    """Evaluate one required capability obligation independently of lifecycle voting (#2039).

    Every required deterministic case must pass.
    Stochastic 2/3 is permitted only within equivalent repetitions/variants of one behavior,
    never across independent required capabilities.
    """
    if not capability.cases and not capability.in_suite:
        # Stub or unpopulated pack capability
        return CapabilityResult(
            capability_id=capability.id,
            state="BLOCKED",
            reason="no bound cases or selectors",
            deterministic=True,
        )

    if capability.in_suite:
        for sel in capability.in_suite:
            verdict_item = case_verdicts.get(sel)
            if not verdict_item:
                return CapabilityResult(
                    capability_id=capability.id,
                    state="BLOCKED",
                    reason=f"missing in_suite selector evidence for {sel}",
                    deterministic=True,
                )
            sel_state = (
                verdict_item.get("state")
                if isinstance(verdict_item, Mapping)
                else getattr(verdict_item, "verdict", None)
            )
            if sel_state != "PASS":
                return CapabilityResult(
                    capability_id=capability.id,
                    state="FAIL" if sel_state == "FAIL" else "BLOCKED",
                    reason=f"in_suite selector {sel} {sel_state or 'failed'}",
                    deterministic=True,
                )

    for binding in capability.cases:
        target_id = binding.case
        using_replacement = False
        # Choose the effective case before the activity check (F19): a probation or
        # quarantined original still runs (uncounted), and its reviewed active
        # replacement then supplies the evidence.
        original = case_verdicts.get(target_id)
        original_active = original is not None and (
            _verdict_field(original, "counts", True)
            and _verdict_field(original, "status") not in ("probation", "quarantined", "retired")
        )
        if not original_active and binding.replacement and binding.replacement in case_verdicts:
            target_id = binding.replacement
            using_replacement = True

        if target_id not in case_verdicts:
            return CapabilityResult(
                capability_id=capability.id,
                state="BLOCKED",
                reason=f"missing required case evidence for {target_id}",
                deterministic=True,
            )

        verdict_item = case_verdicts[target_id]
        scenario_id, _, case_id = target_id.partition("/")

        # Ensure the effective case counts and is active.
        counts = _verdict_field(verdict_item, "counts", True)
        status = _verdict_field(verdict_item, "status")
        not_active = not counts or status in ("probation", "quarantined", "retired")
        if not_active and not using_replacement:
            stat_name = status or "uncounted"
            return CapabilityResult(
                capability_id=capability.id,
                state="BLOCKED",
                reason=f"case {target_id} is not active ({stat_name}) without a replacement",
                deterministic=True,
            )

        # Locate attempts for this case
        case_attempts = [
            a
            for a in attempts
            if (
                (a.get("scenario_id") == scenario_id and a.get("case_id") == case_id)
                or (f"{a.get('scenario_id')}/{a.get('case_id')}" == target_id)
            )
        ]

        if not case_attempts:
            return CapabilityResult(
                capability_id=capability.id,
                state="BLOCKED",
                reason=f"missing attempts for {target_id}",
                deterministic=True,
            )

        # Check candidate SHA binding
        for a in case_attempts:
            att_sha = a.get("sha") or (a.get("pin") or {}).get("sha") or a.get("candidate_sha")
            if att_sha and att_sha != candidate_sha:
                return CapabilityResult(
                    capability_id=capability.id,
                    state="BLOCKED",
                    reason=(
                        f"attempt for {target_id} from different SHA: "
                        f"{att_sha[:7]} vs {candidate_sha[:7]}"
                    ),
                    deterministic=True,
                )

        # Hard invariant failure check
        if any(a.get("hard_invariant_failed", False) for a in case_attempts):
            return CapabilityResult(
                capability_id=capability.id,
                state="FAIL",
                reason="hard_invariant",
                deterministic=True,
            )

        # Required invariants check
        if capability.required_invariants:
            for req_inv in capability.required_invariants:
                for a in case_attempts:
                    invs = a.get("hard_invariants")
                    if not isinstance(invs, Mapping):
                        invs = {}
                        d9_val = a.get("d9_invariants")
                        if isinstance(d9_val, Mapping) and "results" in d9_val:
                            for r in d9_val["results"]:
                                if isinstance(r, Mapping) and "name" in r:
                                    invs[r["name"]] = r.get("passed", False)
                        case_val = a.get("case_invariants")
                        if isinstance(case_val, Mapping) and "decided" in case_val:
                            for k, v in case_val["decided"].items():
                                invs[k] = bool(v)
                    if not isinstance(invs, Mapping) or not invs.get(req_inv):
                        return CapabilityResult(
                            capability_id=capability.id,
                            state="BLOCKED",
                            reason=f"missing required invariant: {req_inv}",
                            deterministic=True,
                        )

        # Check case hash
        target_hash = binding.replacement_hash if using_replacement else binding.hash
        if target_hash:
            for a in case_attempts:
                att_hash = (
                    a.get("case_sha256")
                    or a.get("case_hash")
                    or (a.get("pin") or {}).get("case_hash")
                )
                if att_hash and att_hash != target_hash:
                    return CapabilityResult(
                        capability_id=capability.id,
                        state="BLOCKED",
                        reason=f"stale case hash for {target_id}",
                        deterministic=True,
                    )

        # Check verdict against the capability's declared expected outcome (F22).
        case_state = (
            verdict_item.get("state")
            if isinstance(verdict_item, Mapping)
            else getattr(verdict_item, "verdict", None)
        )
        expected = capability.expected_outcome
        if case_state != expected:
            return CapabilityResult(
                capability_id=capability.id,
                state="FAIL" if case_state == "FAIL" else "BLOCKED",
                reason=(
                    f"case execution {case_state or 'missing'} for {target_id}"
                    f" (expected {expected})"
                ),
                deterministic=len(case_attempts) <= 1,
            )

        # Check stochastic 2/3 bar if multiple non-retry attempts exist
        primary_attempts = [a for a in case_attempts if a.get("retry", 0) == 0]
        if len(primary_attempts) > 1:
            passes = sum(
                1
                for a in primary_attempts
                if a.get("state") in ("PASS", "OBSERVED_PASS")
                and not a.get("hard_invariant_failed", False)
            )
            total = len(primary_attempts)
            if passes * 3 < total * 2:
                return CapabilityResult(
                    capability_id=capability.id,
                    state="FAIL",
                    reason="repeat_majority",
                    deterministic=False,
                )
        else:
            for a in case_attempts:
                att_state = a.get("state")
                if att_state not in ("PASS", "OBSERVED_PASS"):
                    return CapabilityResult(
                        capability_id=capability.id,
                        state="FAIL" if att_state == "FAIL" else "BLOCKED",
                        reason=f"attempt {att_state or 'missing'} for {target_id}",
                        deterministic=True,
                    )

    return CapabilityResult(
        capability_id=capability.id,
        state="PASS",
        reason=None,
        deterministic=True,
    )


def evaluate_coverage(
    coverage: CoverageManifest,
    tier: str,
    case_verdicts: Mapping[str, Any],
    attempts: Sequence[Mapping[str, Any]],
    candidate_sha: str,
    *,
    platform: str | None = None,
    backend: str | None = None,
) -> CoverageResult:
    """Evaluate all required capability obligations for the specified tier (#2039).

    ``platform``/``backend`` name the lane this receipt proves (F16): only capabilities
    declaring a row this lane executes are this receipt's obligations, so a live lane is
    not BLOCKED by fake-row capabilities it can never run (and vice versa). The observer
    combines the per-lane receipts. With no lane, every capability is this receipt's
    obligation (legacy whole-manifest behavior).
    """
    tier_order = {"nightly": 0, "weekly": 1, "biweekly": 2}
    max_tier_idx = tier_order.get(tier, 0)
    applicable = [
        c
        for c in coverage.capabilities
        if tier_order.get(c.cadence, 0) <= max_tier_idx and _lane_applies(c, platform, backend)
    ]

    results: dict[str, CapabilityResult] = {}
    failed_cap: CapabilityResult | None = None
    blocked_cap: CapabilityResult | None = None

    for cap in applicable:
        res = evaluate_capability_coverage(cap, case_verdicts, attempts, candidate_sha)
        results[cap.id] = res
        # F13: The performance pack capability result is recorded in results, but does not
        # turn required_coverage_verdict into BLOCKED when awaiting #2061 benchmark cases.
        if cap.id == "short-task-performance-pack":
            continue
        if res.state == "FAIL" and failed_cap is None:
            failed_cap = res
        elif res.state in ("BLOCKED", "STALE") and blocked_cap is None:
            blocked_cap = res

    passed = sum(1 for r in results.values() if r.state == "PASS")
    total = len(results)

    if failed_cap is not None:
        overall_state: Verdict = "FAIL"
        reason = f"required capability failed: {failed_cap.capability_id} ({failed_cap.reason})"
    elif blocked_cap is not None:
        overall_state = "BLOCKED"
        reason = f"required capability blocked: {blocked_cap.capability_id} ({blocked_cap.reason})"
    else:
        overall_state = "PASS"
        reason = None

    return CoverageResult(
        state=overall_state,
        tier=tier,
        reason=reason,
        capabilities=results,
        passed_capabilities=passed,
        total_capabilities=total,
        details={cap_id: {"state": r.state, "reason": r.reason} for cap_id, r in results.items()},
    )
