"""Read-only, fail-closed complete-cadence performance assessment (#2054).

The legacy five-run comparator is advisory and cannot authorize a release.
Callers must independently authenticate both inputs against GitHub Actions
and a pinned best-verified reference before supplying an authenticator here.
No output from this module grants tag, checkpoint, or release permission.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from typing import Any, cast

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_WORKFLOWS = frozenset({".github/workflows/nightly.yml", ".github/workflows/cadence-evidence.yml"})
_COUNTERS = ("model_calls", "input_tokens", "output_tokens", "cost_usd")
_PIN_KEYS = frozenset(
    {
        "case_hash",
        "backend",
        "model",
        "environment",
        "price_revision",
        "measurement_source",
        "rubric_revision",
        "reference_revision",
    }
)


def _number(value: Any, *, nonnegative: bool = True) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("invalid_measurement")
    if nonnegative and value < 0:
        raise ValueError("invalid_measurement")
    return float(value)


def _same_total(name: str, declared: Any, observed: Any, *, cost_addends: int = 3) -> bool:
    """Reconcile integer usage exactly; allow only USD addition roundoff.

    Relative tolerance on large token/call totals can silently forgive a
    missing physical retry. USD is a float in the current report contract:
    allow bounded attempt-count float64 ULPs of summation roundoff, never
    a percentage of the declared spend. Integer usage remains exact.
    """
    if name != "cost_usd":
        return type(declared) is int and type(observed) is int and declared == observed
    actual, expected = _number(declared), _number(observed)
    roundoff = max(1e-12, (cost_addends + 1) * math.ulp(max(actual, expected)))
    return math.isclose(actual, expected, rel_tol=0.0, abs_tol=roundoff)


def _source(source: Any) -> bool:
    return (
        isinstance(source, Mapping)
        and type(source.get("artifact_id")) is int
        and source["artifact_id"] > 0
        and isinstance(source.get("artifact_sha256"), str)
        and _DIGEST.fullmatch(source["artifact_sha256"]) is not None
        and source.get("workflow") in _WORKFLOWS
        and type(source.get("run_id")) is int
        and source["run_id"] > 0
        and type(source.get("attempt")) is int
        and source["attempt"] > 0
        and isinstance(source.get("sha"), str)
        and _SHA.fullmatch(source["sha"]) is not None
    )


def _physical_attempts(case: Mapping[str, Any], pins: Mapping[str, Any]) -> None:
    attempts = case.get("physical_attempts")
    if not isinstance(attempts, list) or not 3 <= len(attempts) <= 200:
        raise ValueError("incomplete_physical_attempts")
    first: set[int] = set()
    identities: set[tuple[int, int]] = set()
    totals = {name: 0.0 if name == "cost_usd" else 0 for name in _COUNTERS}
    cost_values: list[float] = []
    for attempt in attempts:
        if not isinstance(attempt, Mapping):
            raise ValueError("incomplete_physical_attempts")
        repeat, retry = attempt.get("repeat"), attempt.get("retry")
        if type(repeat) is not int or repeat not in (1, 2, 3):
            raise ValueError("incomplete_physical_attempts")
        if type(retry) is not int or retry < 0 or (repeat, retry) in identities:
            raise ValueError("incomplete_physical_attempts")
        identities.add((repeat, retry))
        if retry == 0 and attempt.get("state") == "PASS":
            first.add(repeat)
        if attempt.get("state") not in ("PASS", "FAIL", "BLOCKED"):
            raise ValueError("incomplete_physical_attempts")
        if attempt.get("price_revision") != pins.get("price_revision"):
            raise ValueError("missing_price_provenance")
        if attempt.get("measurement_source") != pins.get("measurement_source"):
            raise ValueError("missing_measurement_source")
        for name in _COUNTERS:
            value = attempt.get(name)
            if name != "cost_usd" and (type(value) is not int or value < 0):
                raise ValueError("invalid_measurement")
            if name == "cost_usd":
                cost_values.append(_number(value))
            else:
                totals[name] += cast(int, value)
    totals["cost_usd"] = math.fsum(cost_values)
    if first != {1, 2, 3} or case.get("physical_ledger_complete") is not True:
        raise ValueError("incomplete_physical_attempts")
    declared = case.get("totals")
    if not isinstance(declared, Mapping):
        raise ValueError("incomplete_physical_attempts")
    for name in _COUNTERS:
        declared_value = declared.get(name)
        if name != "cost_usd" and (type(declared_value) is not int or declared_value < 0):
            raise ValueError("invalid_measurement")
        if not _same_total(name, declared_value, totals[name], cost_addends=len(attempts)):
            raise ValueError("retry_cost_omitted")


def assess_complete_cadence(
    *,
    candidate_sha: str,
    run_id: int,
    attempt: int,
    required: Mapping[str, Any],
    measurement: Mapping[str, Any] | None,
    reference: Mapping[str, Any] | None,
    authenticate: Callable[[Mapping[str, Any]], bool] | None = None,
    authenticate_ledger: Callable[[str, Mapping[str, Any], Mapping[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """Assess a pinned manifest without touching existing promotion controls.

    The authenticator must check independent Actions/API provenance and reference
    integrity, not a JSON authenticated flag. No authenticator means BLOCKED.
    The separate ledger verifier must independently reconcile all physical
    attempts against an authenticated external attempt inventory (#2052).
    Even a complete synthetic proof is only EVIDENCE_COMPLETE, never release PASS.
    """
    result: dict[str, Any] = {
        "complete_cadence": "BLOCKED",
        "legacy_checkpoint": "UNCHANGED",
        "promotion_authorized": False,
        "rollout": "REPORT_ONLY",
        "reason": "missing_verified_evidence",
        "critical_metrics": [],
        "completeness_warnings": [],
    }
    critical: list[str] = []
    completeness_warnings: list[str] = []
    try:
        if (
            not isinstance(candidate_sha, str)
            or _SHA.fullmatch(candidate_sha) is None
            or type(run_id) is not int
            or run_id <= 0
            or type(attempt) is not int
            or attempt <= 0
            or not isinstance(required, Mapping)
            or not required
            or not isinstance(measurement, Mapping)
            or not isinstance(reference, Mapping)
            or authenticate is None
        ):
            raise ValueError("missing_verified_evidence")
        for payload in (measurement, reference):
            source = payload.get("source")
            if not _source(source):
                raise ValueError("unverified_provenance")
            try:
                authenticated = authenticate(payload)
            except Exception:
                # Authenticator outages are not malformed evidence.
                # Do not disclose credentials or provider exception text.
                raise ValueError("unverified_provenance") from None
            if authenticated is not True:
                raise ValueError("unverified_provenance")
        source = measurement["source"]
        if (source["sha"], source["run_id"], source["attempt"]) != (
            candidate_sha,
            run_id,
            attempt,
        ):
            raise ValueError("stale_candidate")
        reference_source = reference["source"]
        if (
            reference_source["run_id"] == source["run_id"]
            or reference_source["artifact_id"] == source["artifact_id"]
        ):
            raise ValueError("self_referential_reference")
        if measurement.get("state") != "PASS" or reference.get("state") != "CONFIRMED":
            raise ValueError("no_confirmed_baseline")
        if type(reference.get("cohort_count")) is not int or reference["cohort_count"] < 6:
            raise ValueError("no_confirmed_baseline")
        cases, best_cases = measurement.get("cases"), reference.get("cases")
        if not isinstance(cases, Mapping) or not isinstance(best_cases, Mapping):
            raise ValueError("missing_case")
        if not set(required).issubset(cases) or not set(required).issubset(best_cases):
            raise ValueError("missing_case")
        breached = False
        for case_id, specification in required.items():
            if not isinstance(specification, Mapping):
                raise ValueError("missing_case")
            observed, best = cases[case_id], best_cases[case_id]
            if not isinstance(observed, Mapping) or not isinstance(best, Mapping):
                raise ValueError("missing_case")
            pins = specification.get("pins")
            if (
                not isinstance(pins, Mapping)
                or set(pins) != _PIN_KEYS
                or any(not isinstance(pins[key], str) or not pins[key] for key in _PIN_KEYS)
                or _DIGEST.fullmatch(pins["case_hash"]) is None
                or observed.get("pins") != pins
                or best.get("pins") != pins
            ):
                raise ValueError("mismatched_pins")
            if observed.get("state") != "PASS" or observed.get("hard_invariants") != "PASS":
                raise ValueError("hard_failure")
            price_revision = pins.get("price_revision")
            if not isinstance(price_revision, str) or not price_revision:
                raise ValueError("missing_price_provenance")
            _physical_attempts(observed, pins)
            if authenticate_ledger is None:
                raise ValueError("unverified_physical_ledger")
            try:
                ledger_verified = authenticate_ledger(case_id, observed, measurement)
            except Exception:
                # A verifier outage is not malformed candidate evidence.
                # Never surface exception text or credentials in the report.
                raise ValueError("unverified_physical_ledger") from None
            if ledger_verified is not True:
                raise ValueError("unverified_physical_ledger")
            metrics, baselines, required_metrics = (
                observed.get("metrics"),
                best.get("metrics"),
                specification.get("metrics"),
            )
            if not all(
                isinstance(item, Mapping) and item
                for item in (metrics, baselines, required_metrics)
            ):
                raise ValueError("missing_metric")
            metrics = cast(Mapping[str, Any], metrics)
            baselines = cast(Mapping[str, Any], baselines)
            required_metrics = cast(Mapping[str, Any], required_metrics)
            for name in _COUNTERS:
                if name not in metrics:
                    continue
                if name != "cost_usd" and (type(metrics[name]) is not int or metrics[name] < 0):
                    raise ValueError("invalid_measurement")
                if not _same_total(
                    name,
                    metrics[name],
                    observed["totals"][name],
                    cost_addends=len(observed["physical_attempts"]),
                ):
                    raise ValueError("retry_cost_omitted")
            # A sudden token decrease may mean truncation, even when a
            # lower-is-better cost/latency bar appears healthy. A complete
            # cadence requires both candidate and best-verified input/output
            # token counts; omitting both sides must not skip this check.
            for token_name in ("input_tokens", "output_tokens"):
                if token_name not in metrics or token_name not in baselines:
                    raise ValueError("missing_metric")
                current_tokens = _number(metrics[token_name])
                baseline_tokens = _number(baselines[token_name])
                if baseline_tokens <= 0:
                    raise ValueError("uncalibrated_metric")
                token_floor = baseline_tokens * 0.8
                if current_tokens < token_floor and not math.isclose(
                    current_tokens, token_floor, rel_tol=1e-12, abs_tol=1e-12
                ):
                    completeness_warnings.append(f"{case_id}:{token_name}:sharp_drop")
            for name, bar in required_metrics.items():
                if not isinstance(bar, Mapping) or name not in metrics or name not in baselines:
                    raise ValueError("missing_metric")
                direction = bar.get("direction")
                is_signed = direction == "signed_growth" or name == "rss_growth_bytes"
                current = _number(metrics[name], nonnegative=not is_signed)
                baseline = _number(baselines[name], nonnegative=not is_signed)
                tolerance = (
                    _number(bar.get("tolerance")) if bar.get("tolerance") is not None else 0.05
                )
                # Signed references require calibrated absolute growth bounds (#2053).
                # Check signed_growth before baseline == 0 because a signed baseline can be zero.
                if is_signed:
                    growth_val = (
                        bar.get("growth_limit")
                        if bar.get("growth_limit") is not None
                        else bar.get("absolute_limit")
                    )
                    if growth_val is None:
                        raise ValueError("uncalibrated_metric")
                    growth_limit = _number(growth_val)
                    limit = baseline + growth_limit
                    violation = current > limit and not math.isclose(
                        current, limit, rel_tol=1e-12, abs_tol=1e-12
                    )
                    critical_limit = baseline + growth_limit * 1.2
                    critical_change = current > critical_limit and not math.isclose(
                        current, critical_limit, rel_tol=1e-12, abs_tol=1e-12
                    )
                # Zero references require calibrated absolute allowances (#2053).
                elif baseline == 0:
                    if bar.get("zero_allowance") is None:
                        raise ValueError("uncalibrated_metric")
                    zero_allowance = _number(bar["zero_allowance"])
                    limit = zero_allowance
                    if direction == "higher":
                        violation = current < limit and not math.isclose(
                            current, limit, rel_tol=1e-12, abs_tol=1e-12
                        )
                        critical_limit = limit * 0.8
                        critical_change = current < critical_limit and not math.isclose(
                            current, critical_limit, rel_tol=1e-12, abs_tol=1e-12
                        )
                    else:
                        violation = current > limit and not math.isclose(
                            current, limit, rel_tol=1e-12, abs_tol=1e-12
                        )
                        critical_limit = limit * 1.2 if limit > 0 else 0.0
                        critical_change = (
                            (
                                current > critical_limit
                                and not math.isclose(
                                    current, critical_limit, rel_tol=1e-12, abs_tol=1e-12
                                )
                            )
                            if limit > 0
                            else current > 0
                        )
                else:
                    if bar.get("absolute_limit") is None:
                        raise ValueError("uncalibrated_metric")
                    absolute = _number(bar.get("absolute_limit"))
                    if baseline < 0 or tolerance > 0.05 or direction not in ("lower", "higher"):
                        raise ValueError("uncalibrated_metric")
                    if direction == "lower":
                        limit = min(baseline * (1 + tolerance), absolute)
                        violation = current > limit and not math.isclose(
                            current, limit, rel_tol=1e-12, abs_tol=1e-12
                        )
                        critical_limit = baseline * 1.2
                        critical_change = current > critical_limit and not math.isclose(
                            current, critical_limit, rel_tol=1e-12, abs_tol=1e-12
                        )
                    else:
                        floor = max(baseline * (1 - tolerance), absolute)
                        violation = current < floor and not math.isclose(
                            current, floor, rel_tol=1e-12, abs_tol=1e-12
                        )
                        critical_floor = baseline * 0.8
                        critical_change = current < critical_floor and not math.isclose(
                            current, critical_floor, rel_tol=1e-12, abs_tol=1e-12
                        )
                breached |= violation
                if critical_change:
                    critical.append(f"{case_id}:{name}")
        result["critical_metrics"] = sorted(critical)
        result["completeness_warnings"] = sorted(completeness_warnings)
        result["complete_cadence"] = (
            "FAIL" if breached else "BLOCKED" if completeness_warnings else "EVIDENCE_COMPLETE"
        )
        result["reason"] = (
            "metric_breach"
            if breached
            else "token_completeness_review"
            if completeness_warnings
            else "awaiting_activation_and_e2e"
        )
    except Exception as exc:
        # Preserve already-detected warnings if a later required case fails.
        result["critical_metrics"] = sorted(critical)
        result["completeness_warnings"] = sorted(completeness_warnings)
        # No untrusted evidence text, credentials, or filesystem paths in the report.
        reason = str(exc)
        result["reason"] = (
            reason
            if reason
            in {
                "missing_verified_evidence",
                "unverified_provenance",
                "stale_candidate",
                "self_referential_reference",
                "no_confirmed_baseline",
                "missing_case",
                "mismatched_pins",
                "hard_failure",
                "missing_price_provenance",
                "incomplete_physical_attempts",
                "missing_measurement_source",
                "unverified_physical_ledger",
                "invalid_measurement",
                "retry_cost_omitted",
                "missing_metric",
                "uncalibrated_metric",
            }
            else "invalid_evidence"
        )
    return result
