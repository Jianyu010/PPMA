"""Offline fail-closed tests for the non-activating #2054 decision slice."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from copy import deepcopy
from typing import Any

import pytest

from scripts.ci_regression_promotion import assess_complete_cadence

SHA = "a" * 40
OLD_SHA = "b" * 40
DIGEST = "c" * 64
CASE = "core-confidence/respond-once"
PINS = {
    "case_hash": "d" * 64,
    "backend": "fake",
    "model": "synthetic-model",
    "environment": "synthetic-linux",
    "price_revision": "test-price-v1",
    "measurement_source": "synthetic-provider",
    "rubric_revision": "synthetic-rubric",
    "reference_revision": "confirmed-test-v1",
}


def fixture() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Explicitly synthetic evidence; no actual Actions artifact is asserted."""
    source = {
        "sha": SHA,
        "run_id": 10,
        "attempt": 1,
        "workflow": ".github/workflows/cadence-evidence.yml",
        "artifact_id": 99,
        "artifact_sha256": DIGEST,
    }
    attempts = [
        {
            "repeat": i,
            "retry": 0,
            "state": "PASS",
            "model_calls": 1,
            "input_tokens": 100,
            "output_tokens": 100,
            "cost_usd": 1.0,
            "price_revision": "test-price-v1",
            "measurement_source": "synthetic-provider",
        }
        for i in (1, 2, 3)
    ]
    measurement = {
        "source": source,
        "state": "PASS",
        "cases": {
            CASE: {
                "pins": PINS,
                "state": "PASS",
                "hard_invariants": "PASS",
                "physical_ledger_complete": True,
                "physical_attempts": attempts,
                "totals": {
                    "model_calls": 3,
                    "input_tokens": 300,
                    "output_tokens": 300,
                    "cost_usd": 3.0,
                },
                "metrics": {
                    "cost_usd": 3.0,
                    "accuracy_score": 0.99,
                    "input_tokens": 300,
                    "output_tokens": 300,
                },
            }
        },
    }
    reference = {
        "source": {**source, "sha": OLD_SHA, "run_id": 4, "artifact_id": 50},
        "state": "CONFIRMED",
        "cohort_count": 6,
        "cases": {
            CASE: {
                "pins": PINS,
                "metrics": {
                    "cost_usd": 3.0,
                    "accuracy_score": 0.99,
                    "input_tokens": 300,
                    "output_tokens": 300,
                },
            }
        },
    }
    required = {
        CASE: {
            "pins": PINS,
            "metrics": {
                "cost_usd": {"direction": "lower", "tolerance": 0.05, "absolute_limit": 4.0},
                "accuracy_score": {
                    "direction": "higher",
                    "tolerance": 0.05,
                    "absolute_limit": 0.9,
                },
            },
        }
    }
    return required, measurement, reference


def evaluate(
    required: dict[str, Any],
    measurement: dict[str, Any],
    reference: dict[str, Any],
    *,
    authenticate: Callable[[Mapping[str, Any]], bool] | None = None,
    authenticate_ledger: Callable[[str, Mapping[str, Any], Mapping[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """Run the pure consumer with an explicit independent-authenticator stub."""
    return assess_complete_cadence(
        candidate_sha=SHA,
        run_id=10,
        attempt=1,
        required=required,
        measurement=measurement,
        reference=reference,
        authenticate=authenticate,
        # Only a synthetic fixture stub; production must verify an independent
        # authenticated source inventory for every physical attempt.
        authenticate_ledger=authenticate_ledger or (lambda _case, _row, _payload: True),
    )


def test_complete_synthetic_proof_is_not_release_authorization() -> None:
    required, measurement, reference = fixture()
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "EVIDENCE_COMPLETE"
    assert result["promotion_authorized"] is False
    assert result["legacy_checkpoint"] == "UNCHANGED"
    assert result["rollout"] == "REPORT_ONLY"


@pytest.mark.parametrize("token_name", ["input_tokens", "output_tokens"])
@pytest.mark.parametrize("missing_from", ["candidate", "reference", "both"])
def test_missing_token_pair_cannot_bypass_completeness_review(
    token_name: str, missing_from: str
) -> None:
    required, measurement, reference = fixture()
    if missing_from in ("candidate", "both"):
        measurement["cases"][CASE]["metrics"].pop(token_name)
    if missing_from in ("reference", "both"):
        reference["cases"][CASE]["metrics"].pop(token_name)
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "missing_metric"
    assert result["promotion_authorized"] is False


def test_no_independent_authenticator_never_accepts_a_self_claim() -> None:
    required, measurement, reference = fixture()
    measurement["authenticated"] = True
    assert evaluate(required, measurement, reference)["complete_cadence"] == "BLOCKED"
    assert (
        evaluate(required, measurement, reference, authenticate=lambda _: False)["reason"]
        == "unverified_provenance"
    )


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        ("sha", "stale_candidate"),
        ("missing_case", "missing_case"),
        ("no_baseline", "no_confirmed_baseline"),
        ("hard_failure", "hard_failure"),
        ("retry_omitted", "retry_cost_omitted"),
        ("unknown_cost", "invalid_measurement"),
        ("wrong_price", "missing_price_provenance"),
        ("wrong_source", "missing_measurement_source"),
        ("fractional_calls", "invalid_measurement"),
        ("fractional_tokens", "invalid_measurement"),
        ("fractional_totals", "invalid_measurement"),
        ("wrong_pin", "mismatched_pins"),
        ("missing_metric", "missing_metric"),
        ("unverified_digest", "unverified_provenance"),
        ("missing_repeat", "incomplete_physical_attempts"),
        ("not_run", "no_confirmed_baseline"),
    ],
)
def test_missing_stale_or_forged_proof_is_blocked(mutation: str, expected: str) -> None:
    required, measurement, reference = fixture()
    if mutation == "sha":
        measurement["source"]["sha"] = OLD_SHA
    elif mutation == "missing_case":
        measurement["cases"].clear()
    elif mutation == "no_baseline":
        reference["cohort_count"] = 5
    elif mutation == "hard_failure":
        measurement["cases"][CASE]["hard_invariants"] = "FAIL"
    elif mutation == "retry_omitted":
        row = deepcopy(measurement["cases"][CASE]["physical_attempts"][0])
        row["retry"] = 1
        row["state"] = "FAIL"
        measurement["cases"][CASE]["physical_attempts"].append(row)
    elif mutation == "unknown_cost":
        measurement["cases"][CASE]["physical_attempts"][0]["cost_usd"] = None
    elif mutation == "wrong_price":
        measurement["cases"][CASE]["physical_attempts"][0]["price_revision"] = "unknown"
    elif mutation == "wrong_source":
        measurement["cases"][CASE]["physical_attempts"][0]["measurement_source"] = "other"
    elif mutation == "fractional_calls":
        measurement["cases"][CASE]["physical_attempts"][0]["model_calls"] = 0.5
    elif mutation == "fractional_tokens":
        measurement["cases"][CASE]["physical_attempts"][0]["input_tokens"] = 99.5
    elif mutation == "fractional_totals":
        measurement["cases"][CASE]["totals"]["model_calls"] = 3.0
    elif mutation == "wrong_pin":
        measurement["cases"][CASE]["pins"] = {**PINS, "model": "other"}
    elif mutation == "missing_metric":
        measurement["cases"][CASE]["metrics"].pop("cost_usd")
    elif mutation == "unverified_digest":
        measurement["source"]["artifact_sha256"] = "invalid"
    elif mutation == "missing_repeat":
        measurement["cases"][CASE]["physical_attempts"].pop()
    elif mutation == "not_run":
        measurement["state"] = "NOT_RUN"
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == expected
    assert result["promotion_authorized"] is False


@pytest.mark.parametrize(
    "missing_pin",
    [
        "measurement_source",
        "model",
        "environment",
        "case_hash",
        "rubric_revision",
        "reference_revision",
    ],
)
def test_missing_pin_in_all_three_inputs_is_blocked(missing_pin: str) -> None:
    required, measurement, reference = fixture()
    missing = {key: value for key, value in PINS.items() if key != missing_pin}
    required[CASE]["pins"] = missing
    measurement["cases"][CASE]["pins"] = missing
    reference["cases"][CASE]["pins"] = missing
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "mismatched_pins"


@pytest.mark.parametrize("invalid", ["", None, 42])
def test_non_string_required_pin_is_blocked(invalid: object) -> None:
    required, measurement, reference = fixture()
    bad_pins = {**PINS, "measurement_source": invalid}
    required[CASE]["pins"] = bad_pins
    measurement["cases"][CASE]["pins"] = bad_pins
    reference["cases"][CASE]["pins"] = bad_pins
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "mismatched_pins"


@pytest.mark.parametrize("alias_field", ["run_id", "artifact_id"])
def test_reference_must_not_alias_candidate_source(alias_field: str) -> None:
    required, measurement, reference = fixture()
    reference["source"][alias_field] = measurement["source"][alias_field]
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "self_referential_reference"


def test_sustained_regression_fails_without_relaxing_reference() -> None:
    required, measurement, reference = fixture()
    measurement["cases"][CASE]["metrics"]["cost_usd"] = 3.5
    measurement["cases"][CASE]["physical_attempts"][0]["cost_usd"] = 1.5
    measurement["cases"][CASE]["totals"]["cost_usd"] = 3.5
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "FAIL"
    assert result["reason"] == "metric_breach"
    assert result["promotion_authorized"] is False


def test_critical_regression_is_reported_separately() -> None:
    required, measurement, reference = fixture()
    measurement["cases"][CASE]["metrics"]["accuracy_score"] = 0.7
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "FAIL"
    assert result["critical_metrics"] == [f"{CASE}:accuracy_score"]


def test_zero_reference_is_blocked_until_absolute_calibration() -> None:
    required, measurement, reference = fixture()
    reference["cases"][CASE]["metrics"]["cost_usd"] = 0
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "uncalibrated_metric"


def test_calibrated_zero_allowance_permits_zero_baseline() -> None:
    required, measurement, reference = fixture()
    reference["cases"][CASE]["metrics"]["cost_usd"] = 0
    required[CASE]["metrics"]["cost_usd"] = {
        "direction": "lower",
        "zero_allowance": 0.05,
    }
    measurement["cases"][CASE]["metrics"]["cost_usd"] = 0.03
    for attempt in measurement["cases"][CASE]["physical_attempts"]:
        attempt["cost_usd"] = 0.01
    measurement["cases"][CASE]["totals"]["cost_usd"] = 0.03
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "EVIDENCE_COMPLETE"


def test_signed_growth_limit_with_growth_limit_none_falls_back_to_absolute_limit() -> None:
    required, measurement, reference = fixture()
    reference["cases"][CASE]["metrics"]["rss_growth_bytes"] = 0
    required[CASE]["metrics"]["rss_growth_bytes"] = {
        "direction": "signed_growth",
        "growth_limit": None,
        "absolute_limit": 50000,
    }
    measurement["cases"][CASE]["metrics"]["rss_growth_bytes"] = 10000
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "EVIDENCE_COMPLETE"


def test_zero_reference_for_signed_growth_uses_growth_limit_not_zero_allowance() -> None:
    required, measurement, reference = fixture()
    reference["cases"][CASE]["metrics"]["rss_growth_bytes"] = 0
    required[CASE]["metrics"]["rss_growth_bytes"] = {
        "direction": "signed_growth",
        "growth_limit": 50000,
    }
    measurement["cases"][CASE]["metrics"]["rss_growth_bytes"] = 10000
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "EVIDENCE_COMPLETE"


def test_negative_signed_growth_baseline_is_permitted() -> None:
    required, measurement, reference = fixture()
    reference["cases"][CASE]["metrics"]["rss_growth_bytes"] = -500
    required[CASE]["metrics"]["rss_growth_bytes"] = {
        "direction": "signed_growth",
        "growth_limit": 50000,
    }
    measurement["cases"][CASE]["metrics"]["rss_growth_bytes"] = -200
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "EVIDENCE_COMPLETE"


def test_metric_projection_cannot_disagree_with_physical_cost() -> None:
    required, measurement, reference = fixture()
    measurement["cases"][CASE]["metrics"]["cost_usd"] = 1.0
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "retry_cost_omitted"


def test_authenticator_error_is_redacted_and_blocks() -> None:
    required, measurement, reference = fixture()

    def broken(_: Mapping[str, Any]) -> bool:
        raise RuntimeError("private-provider-token")

    result = evaluate(required, measurement, reference, authenticate=broken)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "unverified_provenance"
    assert "private-provider-token" not in str(result)


def test_optional_measured_case_does_not_block_required_subset() -> None:
    required, measurement, reference = fixture()
    measurement["cases"]["optional/extra-case"] = {"unrelated": "not a required case"}
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "EVIDENCE_COMPLETE"
    assert result["promotion_authorized"] is False


@pytest.mark.parametrize(
    ("cost", "verdict", "critical"),
    [
        (3.15, "EVIDENCE_COMPLETE", False),
        (3.15001, "FAIL", False),
        (3.6, "FAIL", False),
        (3.60001, "FAIL", True),
    ],
)
def test_lower_is_better_cost_threshold_boundaries(
    cost: float, verdict: str, critical: bool
) -> None:
    required, measurement, reference = fixture()
    measured = measurement["cases"][CASE]
    measured["physical_attempts"][0]["cost_usd"] = cost - 2.0
    measured["totals"]["cost_usd"] = cost
    measured["metrics"]["cost_usd"] = cost
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == verdict
    assert (f"{CASE}:cost_usd" in result["critical_metrics"]) is critical
    assert result["promotion_authorized"] is False


@pytest.mark.parametrize(
    ("accuracy", "verdict", "critical"),
    [
        (0.9405, "EVIDENCE_COMPLETE", False),
        (0.9404, "FAIL", False),
        (0.792, "FAIL", False),
        (0.7919, "FAIL", True),
    ],
)
def test_higher_is_better_accuracy_threshold_boundaries(
    accuracy: float, verdict: str, critical: bool
) -> None:
    required, measurement, reference = fixture()
    measurement["cases"][CASE]["metrics"]["accuracy_score"] = accuracy
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == verdict
    assert (f"{CASE}:accuracy_score" in result["critical_metrics"]) is critical
    assert result["promotion_authorized"] is False


def test_missing_independent_ledger_verifier_blocks_a_complete_self_claim() -> None:
    required, measurement, reference = fixture()
    result = assess_complete_cadence(
        candidate_sha=SHA,
        run_id=10,
        attempt=1,
        required=required,
        measurement=measurement,
        reference=reference,
        authenticate=lambda _: True,
    )
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "unverified_physical_ledger"


def test_independent_ledger_rejects_an_omitted_retry_with_rebalanced_totals() -> None:
    required, measurement, reference = fixture()
    # Trusted external inventory includes a failed paid retry. The untrusted
    # candidate omits it, adjusts its totals and self-asserts completeness.
    independent = deepcopy(measurement["cases"][CASE]["physical_attempts"])
    independent.append({**independent[0], "retry": 1, "state": "FAIL"})

    def verify_ledger(case_id: str, row: Mapping[str, Any], payload: Mapping[str, Any]) -> bool:
        return (
            case_id == CASE
            and payload["source"]["run_id"] == 10
            and row["physical_attempts"] == independent
        )

    result = evaluate(
        required,
        measurement,
        reference,
        authenticate=lambda _: True,
        authenticate_ledger=verify_ledger,
    )
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "unverified_physical_ledger"


@pytest.mark.parametrize(
    ("name", "tokens", "warn"),
    [
        ("output_tokens", 239, True),
        ("output_tokens", 240, False),
        ("input_tokens", 200, True),
    ],
)
def test_sharp_token_drop_requires_completeness_review(name: str, tokens: int, warn: bool) -> None:
    required, measurement, reference = fixture()
    row = measurement["cases"][CASE]
    row["physical_attempts"][0][name] = tokens - 200
    row["totals"][name] = tokens
    row["metrics"][name] = tokens
    reference["cases"][CASE]["metrics"][name] = 300
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    if warn:
        assert result["complete_cadence"] == "BLOCKED"
        assert result["reason"] == "token_completeness_review"
        assert result["completeness_warnings"] == [f"{CASE}:{name}:sharp_drop"]
    else:
        assert result["complete_cadence"] == "EVIDENCE_COMPLETE"
        assert result["completeness_warnings"] == []
    assert result["promotion_authorized"] is False


def test_unpaired_token_metric_is_not_silently_ignored() -> None:
    required, measurement, reference = fixture()
    reference["cases"][CASE]["metrics"].pop("output_tokens")
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "missing_metric"


def test_ledger_verifier_exception_is_redacted() -> None:
    required, measurement, reference = fixture()

    def broken(_case: str, _row: Mapping[str, Any], _payload: Mapping[str, Any]) -> bool:
        raise RuntimeError("secret-ledger-credential")

    result = evaluate(
        required,
        measurement,
        reference,
        authenticate=lambda _: True,
        authenticate_ledger=broken,
    )
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "unverified_physical_ledger"
    assert "secret-ledger-credential" not in str(result)


@pytest.mark.parametrize("failing_run_id", [10, 4])
def test_provenance_authenticator_outage_is_not_invalid_evidence(
    failing_run_id: int,
) -> None:
    required, measurement, reference = fixture()

    def broken(payload: Mapping[str, Any]) -> bool:
        if payload["source"]["run_id"] == failing_run_id:
            raise RuntimeError("private-provenance-credential")
        return True

    result = evaluate(required, measurement, reference, authenticate=broken)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "unverified_provenance"
    assert "private-provenance-credential" not in str(result)


def test_token_warning_survives_a_later_required_case_failure() -> None:
    required, measurement, reference = fixture()
    other_case = "core-confidence/second-case"
    required[other_case] = deepcopy(required[CASE])
    measurement["cases"][other_case] = deepcopy(measurement["cases"][CASE])
    reference["cases"][other_case] = deepcopy(reference["cases"][CASE])
    measurement["cases"][other_case]["metrics"].pop("cost_usd")

    row = measurement["cases"][CASE]
    row["physical_attempts"][0]["output_tokens"] = 39
    row["totals"]["output_tokens"] = 239
    row["metrics"]["output_tokens"] = 239
    reference["cases"][CASE]["metrics"]["output_tokens"] = 300

    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "missing_metric"
    assert result["completeness_warnings"] == [f"{CASE}:output_tokens:sharp_drop"]
    assert result["promotion_authorized"] is False


@pytest.mark.parametrize("name", ["model_calls", "input_tokens", "output_tokens"])
def test_one_missing_physical_counter_is_not_hidden_by_relative_tolerance(name: str) -> None:
    required, measurement, reference = fixture()
    row = measurement["cases"][CASE]
    for attempt in row["physical_attempts"]:
        attempt[name] = 1_000_000_000
    row["totals"][name] = 2_999_999_999
    row["metrics"][name] = 2_999_999_999
    if name != "model_calls":
        reference["cases"][CASE]["metrics"][name] = 3_000_000_000
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "retry_cost_omitted"


@pytest.mark.parametrize("name", ["model_calls", "input_tokens", "output_tokens"])
def test_one_missing_projected_counter_is_not_hidden_by_relative_tolerance(
    name: str,
) -> None:
    required, measurement, reference = fixture()
    row = measurement["cases"][CASE]
    for attempt in row["physical_attempts"]:
        attempt[name] = 1_000_000_000
    row["totals"][name] = 3_000_000_000
    row["metrics"][name] = 2_999_999_999
    if name != "model_calls":
        reference["cases"][CASE]["metrics"][name] = 3_000_000_000
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "retry_cost_omitted"


@pytest.mark.parametrize("discrepancy", ["physical_totals", "metric_projection"])
def test_large_cost_cannot_hide_a_micro_usd_discrepancy(discrepancy: str) -> None:
    required, measurement, reference = fixture()
    row = measurement["cases"][CASE]
    for attempt in row["physical_attempts"]:
        attempt["cost_usd"] = 1000.0
    row["totals"]["cost_usd"] = 3000.0
    row["metrics"]["cost_usd"] = 3000.0
    if discrepancy == "physical_totals":
        row["totals"]["cost_usd"] -= 0.000002
        row["metrics"]["cost_usd"] -= 0.000002
    else:
        row["metrics"]["cost_usd"] -= 0.000002
    reference["cases"][CASE]["metrics"]["cost_usd"] = 3000.0
    required[CASE]["metrics"]["cost_usd"]["absolute_limit"] = 4000.0
    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "retry_cost_omitted"


@pytest.mark.parametrize("where", ["physical_totals", "metric_projection"])
def test_large_cost_accepts_only_bounded_float_roundoff(where: str) -> None:
    required, measurement, reference = fixture()
    row = measurement["cases"][CASE]
    for attempt, amount in zip(row["physical_attempts"], (2000.0, 2000.0, 1000.0), strict=True):
        attempt["cost_usd"] = amount
    row["totals"]["cost_usd"] = 5000.0
    row["metrics"]["cost_usd"] = 5000.0
    # Three float64 ULPs exceed the former fixed 1e-12 tolerance.
    if where == "physical_totals":
        row["totals"]["cost_usd"] += 3 * math.ulp(5000.0)
        row["metrics"]["cost_usd"] = row["totals"]["cost_usd"]
    else:
        row["metrics"]["cost_usd"] += 3 * math.ulp(5000.0)
    reference["cases"][CASE]["metrics"]["cost_usd"] = 5000.0
    required[CASE]["metrics"]["cost_usd"]["absolute_limit"] = 6000.0

    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "EVIDENCE_COMPLETE"
    assert result["promotion_authorized"] is False


@pytest.mark.parametrize("name", ["model_calls", "input_tokens", "output_tokens"])
@pytest.mark.parametrize("bad", [300.0, 300.5, float("nan"), "300", True, -1])
def test_malformed_projected_counter_is_invalid_measurement(name: str, bad: Any) -> None:
    required, measurement, reference = fixture()
    row = measurement["cases"][CASE]
    row["metrics"][name] = bad

    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "invalid_measurement"
    assert result["promotion_authorized"] is False


@pytest.mark.parametrize("name", ["model_calls", "input_tokens", "output_tokens"])
def test_negative_declared_integer_total_is_invalid_measurement(name: str) -> None:
    required, measurement, reference = fixture()
    measurement["cases"][CASE]["totals"][name] = -1

    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "invalid_measurement"
    assert result["promotion_authorized"] is False


@pytest.mark.parametrize("attempt_count", [100, 200])
@pytest.mark.parametrize("amount", [0.1, 1000.1])
@pytest.mark.parametrize("omission", [0.0, 0.000002])
def test_many_paid_attempts_allow_roundoff_but_reject_omissions(
    attempt_count: int, amount: float, omission: float
) -> None:
    required, measurement, reference = fixture()
    row = measurement["cases"][CASE]
    base = row["physical_attempts"][0]
    attempts = [{**base, "repeat": i, "retry": 0, "cost_usd": amount} for i in (1, 2, 3)]
    attempts.extend(
        {**base, "repeat": 1, "retry": i, "state": "FAIL", "cost_usd": amount}
        for i in range(1, attempt_count - 2)
    )
    row["physical_attempts"] = attempts
    for name in ("model_calls", "input_tokens", "output_tokens"):
        total = sum(attempt[name] for attempt in attempts)
        row["totals"][name] = total
        row["metrics"][name] = total
        if name != "model_calls":
            reference["cases"][CASE]["metrics"][name] = total

    # Deliberately reproduce a producer's left-to-right float accumulation.
    naive_cost = 0.0
    for attempt in attempts:
        naive_cost += attempt["cost_usd"]
    accurate_cost = math.fsum(attempt["cost_usd"] for attempt in attempts)
    row["totals"]["cost_usd"] = naive_cost - omission
    row["metrics"]["cost_usd"] = accurate_cost - omission
    reference["cases"][CASE]["metrics"]["cost_usd"] = accurate_cost
    required[CASE]["metrics"]["cost_usd"]["absolute_limit"] = accurate_cost * 1.1

    result = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result["complete_cadence"] == ("BLOCKED" if omission else "EVIDENCE_COMPLETE")
    if omission:
        assert result["reason"] == "retry_cost_omitted"
    assert result["promotion_authorized"] is False


def test_zero_baseline_higher_is_better_metric_direction() -> None:
    required, measurement, reference = fixture()
    required[CASE]["metrics"]["accuracy_score"] = {
        "direction": "higher",
        "tolerance": 0.05,
        "zero_allowance": 0.8,
    }
    reference["cases"][CASE]["metrics"]["accuracy_score"] = 0.0

    # Candidate above zero allowance floor passes
    measurement["cases"][CASE]["metrics"]["accuracy_score"] = 0.9
    for att in measurement["cases"][CASE]["physical_attempts"]:
        att["accuracy_score"] = 0.9
    result_pass = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result_pass["complete_cadence"] == "EVIDENCE_COMPLETE"

    # Candidate below zero allowance floor fails
    measurement["cases"][CASE]["metrics"]["accuracy_score"] = 0.5
    for att in measurement["cases"][CASE]["physical_attempts"]:
        att["accuracy_score"] = 0.5
    result_fail = evaluate(required, measurement, reference, authenticate=lambda _: True)
    assert result_fail["complete_cadence"] == "FAIL"
    assert result_fail["reason"] == "metric_breach"
