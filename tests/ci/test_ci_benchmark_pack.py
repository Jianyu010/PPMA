"""Offline proof of #2061's benchmark workload pack acceptance criterion.

A controlled slowdown / token-inflation example on the real pack workload —
``performance-task-pack/fixed-short-answer`` with the four required metrics
its ``case.yaml`` declares (``model_calls``, ``input_tokens``,
``output_tokens``, ``wall_seconds``) — yields the expected failing
performance input for #2054's ``assess_complete_cadence``, without modifying
its decision policy. Synthetic reports and references only: no model, no
network, no GitHub write.

The pack's real evidence shape plugs into #2054 through one trusted
caller-side projection: the join's cohort medians are float statistics,
while the consumer reconciles every counter metric in ``metrics`` against
the ledger ``totals`` exactly (ints for token/call counters), so the only
comparable projection of a counter is the cohort total the ledger already
publishes; latency stays the per-answer median. The consumer, the join and
the metrics module are used exactly as merged.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from scripts.ci_regression_measurement import (
    eligible_cohorts,
    join_task_measurements,
    qualified_cohort,
)
from scripts.ci_regression_promotion import assess_complete_cadence

CANDIDATE_SHA = "a" * 40
REFERENCE_SHA = "b" * 40
DIGEST = "c" * 64
OTHER_DIGEST = "d" * 64
HASH_ONE = "e" * 64
SOURCE = "status_inference_live+parent_monotonic_ns-v1"
PRICE = "price-table-2026-11"
SCENARIO = "performance-task-pack"
CASE_ID = "performance-task-pack/fixed-short-answer"
# The pack case's declared required metrics (case.yaml `metrics:`).
PACK_METRICS = ("model_calls", "input_tokens", "output_tokens", "wall_seconds")
CANDIDATE_SOURCE = {
    "sha": CANDIDATE_SHA,
    "run_id": 10,
    "attempt": 1,
    "workflow": ".github/workflows/cadence-evidence.yml",
    "artifact_id": 99,
    "artifact_sha256": DIGEST,
}
REFERENCE_SOURCE = {
    "sha": REFERENCE_SHA,
    "run_id": 4,
    "attempt": 1,
    "workflow": ".github/workflows/cadence-evidence.yml",
    "artifact_id": 50,
    "artifact_sha256": OTHER_DIGEST,
}
# Latency is lower-is-better with the positive reference's pinned at-most-5%
# tolerance; every absolute cap sits above its tolerance limit so the limit
# under test is the relative one.
REQUIRED_BARS: dict[str, dict[str, Any]] = {
    "model_calls": {"direction": "lower", "tolerance": 0.05, "absolute_limit": 8},
    "input_tokens": {"direction": "lower", "tolerance": 0.05, "absolute_limit": 800},
    "output_tokens": {"direction": "lower", "tolerance": 0.05, "absolute_limit": 400},
    "wall_seconds": {"direction": "lower", "tolerance": 0.05, "absolute_limit": 5.0},
}


def _pin(case_hash: str, sha: str) -> dict[str, Any]:
    return {
        "sha": sha,
        "case_hash": case_hash,
        "platform": "linux",
        "backend": "openai-compat",
        "agent": "claude-code",
        "model": "model-x",
        "prompt_version": "v1",
        "judge_model": "judge-1",
        "rubric_version": "rubric-1",
        "judge_prompt_version": "jp-1",
        "judge_min_score": 0.5,
    }


def _attempt(repeat: int, **metrics: Any) -> dict[str, Any]:
    """One planned first attempt of the pack workload's three-repeat cohort."""
    values: dict[str, Any] = {
        "model_calls": 1,
        "input_tokens": 100,
        "output_tokens": 50,
        "wall_seconds": 2.0,
        "queue_seconds": 0.1,
        "first_answer_seconds": 0.5,
        "complete_seconds": 1.8,
        "cache_read_tokens": 10,
        "cache_write_tokens": 5,
        "cost_usd": 0.02,
    }
    values.update(metrics)
    return {
        "repeat": repeat,
        "retry": 0,
        "verdict": "PASS",
        "hard_failure": False,
        "pin": _pin(HASH_ONE, CANDIDATE_SHA),
        "usage_class": "product",
        "metrics": values,
    }


def _report(attempts: list[dict[str, Any]], *, sha: str = CANDIDATE_SHA) -> dict[str, Any]:
    report_pin = _pin(HASH_ONE, sha)
    report_pin["case_hash"] = None
    return {
        "run_id": "actions-9-1",
        "sha": sha,
        "tier": "weekly",
        "assessed_on": "2026-11-04",
        "evidence_pin": report_pin,
        "verdict": "PASS",
        "cases": [
            {
                "id": "fixed-short-answer",
                "evidence_pin": _pin(HASH_ONE, sha),
                "status": "active",
                "verdict": "PASS",
                "attempts": attempts,
            }
        ],
    }


def _join(attempts: list[dict[str, Any]], *, sha: str = CANDIDATE_SHA) -> dict[str, Any]:
    """Join one pack-shaped scenario report with fully pinned caller inputs."""
    return join_task_measurements(
        [(SCENARIO, _report(attempts, sha=sha))],
        sha=sha,
        tier="weekly",
        run_id="actions-9-1",
        started_at="2026-11-04T10:00:00Z",
        finished_at="2026-11-04T11:00:00Z",
        environment={"os_version": "linux-6", "architecture": "x86_64", "runner_class": "ci"},
        environment_id="ci-linux-1",
        price_revision=PRICE,
        measurement_source=SOURCE,
    )


def _project_case_metrics(case: dict[str, Any]) -> dict[str, Any]:
    """Project the join's qualified cohort into #2054's metric input shape.

    #2054 reconciles every counter present in ``metrics`` against the ledger
    ``totals`` exactly, so a cohort counter's only comparable projection is
    the cohort total the ledger already publishes; ``wall_seconds`` is not a
    reconciled counter and stays the per-answer median the join publishes.
    """
    metrics = case["metrics"]
    totals = case["totals"]
    projected: dict[str, Any] = {}
    for name in PACK_METRICS:
        if name == "wall_seconds":
            projected[name] = metrics[name]
        else:
            projected[name] = totals[name]
    return projected


def _consumer_measurement(joined: dict[str, Any]) -> dict[str, Any]:
    """Stage the join output as #2054's candidate measurement input.

    Only a quality-qualified cohort publishes metrics at all; an unqualified
    case keeps its empty metrics, so it reaches #2054 as missing evidence
    rather than as zeros.
    """
    measurement = deepcopy(joined)
    measurement["source"] = deepcopy(CANDIDATE_SOURCE)
    measurement["state"] = "PASS"
    for case in measurement["cases"].values():
        if case["metrics"]:
            case["metrics"] = _project_case_metrics(case)
    return measurement


def _reference(joined: dict[str, Any]) -> dict[str, Any]:
    """A synthetic CONFIRMED best-verified reference from an equal-valued join."""
    cases = {
        case_id: {
            "pins": deepcopy(case["pins"]),
            "metrics": _project_case_metrics(case),
        }
        for case_id, case in joined["cases"].items()
    }
    return {
        "source": deepcopy(REFERENCE_SOURCE),
        "state": "CONFIRMED",
        "cohort_count": 6,
        "cases": cases,
    }


def _required(pins: dict[str, Any]) -> dict[str, Any]:
    return {CASE_ID: {"pins": deepcopy(pins), "metrics": deepcopy(REQUIRED_BARS)}}


def _assess(
    measurement: dict[str, Any], reference: dict[str, Any], required: dict[str, Any]
) -> dict[str, Any]:
    """Run the pure consumer with explicit independent-authenticator stubs."""
    return assess_complete_cadence(
        candidate_sha=CANDIDATE_SHA,
        run_id=10,
        attempt=1,
        required=required,
        measurement=measurement,
        reference=reference,
        authenticate=lambda _: True,
        # Synthetic fixture stubs; production must verify independent
        # authenticated provenance and a physical-attempt inventory.
        authenticate_ledger=lambda _case, _row, _payload: True,
    )


def _pack_attempts(**metrics: Any) -> list[dict[str, Any]]:
    return [_attempt(i, **metrics) for i in (1, 2, 3)]


def test_pack_shaped_equal_values_control_is_evidence_complete() -> None:
    """Positive control: the pack's real evidence shape plugs into #2054."""
    joined = _join(_pack_attempts())
    case = joined["cases"][CASE_ID]
    assert case["qualified"] is True
    assert case["metrics"]["wall_seconds"] == 2.0
    measurement = _consumer_measurement(joined)
    projected = measurement["cases"][CASE_ID]["metrics"]
    # Counters reconcile exactly against the ledger totals they project.
    assert projected["model_calls"] == case["totals"]["model_calls"] == 3
    assert projected["input_tokens"] == case["totals"]["input_tokens"] == 300
    assert projected["output_tokens"] == case["totals"]["output_tokens"] == 150
    reference = _reference(joined)
    result = _assess(measurement, reference, _required(case["pins"]))
    assert result["complete_cadence"] == "EVIDENCE_COMPLETE"
    assert result["reason"] == "awaiting_activation_and_e2e"
    assert result["critical_metrics"] == []
    assert result["completeness_warnings"] == []
    # Report-only: even a complete proof never authorizes promotion.
    assert result["promotion_authorized"] is False


def test_controlled_slowdown_fails_with_latency_metric_flagged() -> None:
    """wall_seconds at 1.5x the reference busts the 5% latency tolerance."""
    joined = _join(_pack_attempts(wall_seconds=3.0))
    case = joined["cases"][CASE_ID]
    assert case["metrics"]["wall_seconds"] == 3.0
    measurement = _consumer_measurement(joined)
    reference = _reference(_join(_pack_attempts()))
    result = _assess(measurement, reference, _required(case["pins"]))
    assert result["complete_cadence"] == "FAIL"
    assert result["reason"] == "metric_breach"
    assert result["promotion_authorized"] is False
    # 1.5x also exceeds the >20% critical threshold, so the latency metric is
    # listed among the failing (critical) metrics.
    assert result["critical_metrics"] == [f"{CASE_ID}:wall_seconds"]
    assert result["completeness_warnings"] == []


def test_token_inflation_is_a_critical_regression() -> None:
    """output_tokens at 1.3x the reference is a >20% worsening: critical."""
    joined = _join(_pack_attempts(output_tokens=65))
    case = joined["cases"][CASE_ID]
    measurement = _consumer_measurement(joined)
    reference = _reference(_join(_pack_attempts()))
    result = _assess(measurement, reference, _required(case["pins"]))
    assert result["complete_cadence"] == "FAIL"
    assert result["reason"] == "metric_breach"
    assert result["critical_metrics"] == [f"{CASE_ID}:output_tokens"]
    assert result["promotion_authorized"] is False


def test_truncated_pack_answer_fails_closed_on_token_completeness() -> None:
    """output_tokens at 0.7x the reference is a >20% comparable drop."""
    joined = _join(_pack_attempts(output_tokens=35))
    case = joined["cases"][CASE_ID]
    measurement = _consumer_measurement(joined)
    reference = _reference(_join(_pack_attempts()))
    result = _assess(measurement, reference, _required(case["pins"]))
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "token_completeness_review"
    assert result["completeness_warnings"] == [f"{CASE_ID}:output_tokens:sharp_drop"]
    assert result["promotion_authorized"] is False


def test_cohort_with_skipped_latency_measurement_cannot_seed_a_best() -> None:
    """A repeat with a missing measurement never yields comparable metrics.

    The quality-qualification gate keeps the cohort out entirely, so a repeat
    with a skipped ``wall_seconds`` cannot seed or confirm a best reference;
    fed to #2054 anyway, the empty projection is refused as missing evidence.
    """
    attempts = [_attempt(1), _attempt(2), _attempt(3, wall_seconds=None)]
    joined = _join(attempts)
    case = joined["cases"][CASE_ID]
    # Missing stays missing — never zero-filled, never a qualified cohort.
    assert case["qualified"] is False
    assert case["metrics"] == {}
    assert qualified_cohort(case) is None
    assert eligible_cohorts(joined) == []
    measurement = _consumer_measurement(joined)
    reference = _reference(_join(_pack_attempts()))
    result = _assess(measurement, reference, _required(case["pins"]))
    assert result["complete_cadence"] == "BLOCKED"
    assert result["reason"] == "missing_metric"
    assert result["promotion_authorized"] is False
