"""Offline tests for required-capability manifest and coverage checks (#2039).

Covers offline refusal semantics:
- Omissions, duplicate/ambiguous selectors, unsupported rows
- Deleted, deselected, documented-only, or unexecutable required cases
- Probation/quarantine/retirement without a reviewed replacement
- Changed case hash or required row
- Missing invariant or stale/incomplete evidence
- Unrelated passing case substituted for a required one
- Deterministic required failure
- Distinct required behaviors incorrectly passing through aggregate 2/3 voting
- Equivalent stochastic variants passing under the permitted rule
- Performance pack membership, repeats, and call/minute reservation
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from tests.scenarios.schema import (
    Budget,
    Capability,
    Case,
    CaseBinding,
    CoverageManifest,
    RequiredRow,
    Scenario,
    ValidationProblem,
    load_coverage,
    validate_performance_pack,
)
from tests.scenarios.vote import (
    DEFAULT_HARD_INVARIANTS,
    evaluate_coverage,
)


def _make_dummy_case(
    *,
    case_id: str = "test-case",
    tier: str = "nightly",
    status: str = "active",
    implementation: str = "automated",
    platforms: list[str] | None = None,
    backends: list[str] | None = None,
    budget_calls: int = 10,
    budget_minutes: int = 5,
    entrypoint: str | None = "tests/scenarios/fake_entrypoint.py::run_case",
    repeats: int = 1,
    metrics: list[str] | None = None,
    retired_reason: str | None = None,
) -> Case:
    if status == "retired" and not retired_reason:
        retired_reason = "retired for test"
    return Case(
        id=case_id,
        title=f"Test {case_id}",
        tier=tier,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        implementation=implementation,  # type: ignore[arg-type]
        differs_by="route",
        platforms=platforms or ["linux"],
        backends=backends or ["openai-compat"],
        budget=Budget(calls=budget_calls, minutes=budget_minutes),
        setup={"state": "clean"},
        steps=[{"request": "hello"}],
        predicates=[{"status": {"path": "workers.refusals", "value": 0}}],
        entrypoint=entrypoint,
        repeats=repeats,
        metrics=metrics or [],
        retired_reason=retired_reason,
    )


def _make_dummy_scenario(
    *, scenario_id: str = "dummy-scenario", floor: str = "nightly"
) -> Scenario:
    return Scenario(
        id=scenario_id,
        title="Dummy scenario",
        goal="Demonstrate coverage refusal semantics offline",
        family="core",
        owner="test-owner",
        floor=floor,  # type: ignore[arg-type]
        hard_invariants="default",
    )


def test_coverage_schema_rejects_omissions(tmp_path: Path) -> None:
    """Schema rejects missing fields or capabilities with no cases/selectors."""
    cov_file = tmp_path / "coverage.yaml"

    # Capability missing cases and in_suite
    cov_file.write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "missing-selectors",
                        "title": "Missing selectors",
                        "description": "Has neither cases nor in_suite",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "fake"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(
        ValidationProblem, match="must declare at least one case or in-suite selector"
    ):
        load_coverage(tmp_path)


def test_critical_capability_requires_nightly_anchor(tmp_path: Path) -> None:
    """A declared critical capability must have minimum cadence nightly and a nightly anchor."""
    scenario = _make_dummy_scenario()
    weekly_case = _make_dummy_case(case_id="weekly-case", tier="weekly")
    entries = [(scenario, [(weekly_case, "a" * 64)])]

    cov_file = tmp_path / "coverage.yaml"
    cov_file.write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "critical-cap",
                        "title": "Critical Cap",
                        "description": "Critical capability with no nightly anchor",
                        "cadence": "weekly",
                        "critical": True,
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": ["dummy-scenario/weekly-case"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match="critical capability requires nightly"):
        load_coverage(tmp_path, entries=entries)


def test_refuse_deleted_or_unknown_required_case(tmp_path: Path) -> None:
    """A required capability referencing an unknown or deleted case is refused."""
    scenario = _make_dummy_scenario()
    case = _make_dummy_case(case_id="known-case")
    entries = [(scenario, [(case, "a" * 64)])]

    cov_file = tmp_path / "coverage.yaml"
    cov_file.write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "unknown-case-cap",
                        "title": "Unknown case",
                        "description": "Points to deleted or unknown case",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": ["dummy-scenario/nonexistent-case"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match="unknown case"):
        load_coverage(tmp_path, entries=entries)


def test_refuse_documented_only_required_case(tmp_path: Path) -> None:
    """A documented-only case cannot meet a required capability obligation."""
    scenario = _make_dummy_scenario()
    doc_case = _make_dummy_case(case_id="doc-case", implementation="documented", entrypoint=None)
    entries = [(scenario, [(doc_case, "a" * 64)])]

    cov_file = tmp_path / "coverage.yaml"
    cov_file.write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "doc-cap",
                        "title": "Doc case",
                        "description": "Documented-only case cannot satisfy required coverage",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": ["dummy-scenario/doc-case"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match="documented-only"):
        load_coverage(tmp_path, entries=entries)


def test_refuse_probation_quarantine_retirement_without_replacement(tmp_path: Path) -> None:
    """A required case that is probation, quarantined or retired without replacement is refused."""
    scenario = _make_dummy_scenario()
    prob_case = _make_dummy_case(case_id="prob-case", status="probation")
    entries = [(scenario, [(prob_case, "a" * 64)])]

    cov_file = tmp_path / "coverage.yaml"
    cov_file.write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "prob-cap",
                        "title": "Probation case",
                        "description": "Probation case without replacement",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": ["dummy-scenario/prob-case"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match="without a reviewed replacement"):
        load_coverage(tmp_path, entries=entries, require_active=True)


def test_probation_with_valid_reviewed_replacement_accepted(tmp_path: Path) -> None:
    """A probation case with an active replacement passes validation."""
    scenario = _make_dummy_scenario()
    prob_case = _make_dummy_case(case_id="prob-case", status="probation")
    active_case = _make_dummy_case(case_id="active-case", status="active")
    entries = [(scenario, [(prob_case, "a" * 64), (active_case, "b" * 64)])]

    cov_file = tmp_path / "coverage.yaml"
    cov_file.write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "prob-cap",
                        "title": "Probation case",
                        "description": "Probation case with active replacement",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": [
                            {
                                "case": "dummy-scenario/prob-case",
                                "hash": "a" * 64,
                                "replacement": "dummy-scenario/active-case",
                                "replacement_hash": "b" * 64,
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    manifest, digest = load_coverage(tmp_path, entries=entries)
    assert len(manifest.capabilities) == 1
    assert digest


def test_refuse_stale_or_changed_case_hash(tmp_path: Path) -> None:
    """A manifest specifying a case hash that does not match the actual case hash is refused."""
    scenario = _make_dummy_scenario()
    case = _make_dummy_case(case_id="hash-case")
    entries = [(scenario, [(case, "a" * 64)])]

    cov_file = tmp_path / "coverage.yaml"
    cov_file.write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "stale-hash-cap",
                        "title": "Stale hash",
                        "description": "Stale hash in binding",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": [
                            {
                                "case": "dummy-scenario/hash-case",
                                "hash": "b" * 64,
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match="stale hash"):
        load_coverage(tmp_path, entries=entries)


def test_refuse_unsupported_required_row(tmp_path: Path) -> None:
    """A capability requiring a row not supported by its bound case is refused."""
    scenario = _make_dummy_scenario()
    linux_fake_case = _make_dummy_case(case_id="fake-case", platforms=["linux"], backends=["fake"])
    entries = [(scenario, [(linux_fake_case, "a" * 64)])]

    cov_file = tmp_path / "coverage.yaml"
    cov_file.write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "unsupported-row-cap",
                        "title": "Unsupported row",
                        "description": "Case does not run on required row",
                        "cadence": "nightly",
                        "proof_kind": ["L"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": ["dummy-scenario/fake-case"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match="unsupported row"):
        load_coverage(tmp_path, entries=entries)


def test_refuse_duplicate_or_ambiguous_selectors(tmp_path: Path) -> None:
    """Duplicate capability IDs or duplicate case selectors are rejected."""
    scenario = _make_dummy_scenario()
    case = _make_dummy_case(case_id="case-1")
    entries = [(scenario, [(case, "a" * 64)])]

    cov_file = tmp_path / "coverage.yaml"
    cov_file.write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "duplicate-selector-cap",
                        "title": "Duplicate selector",
                        "description": "Case listed twice",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": ["dummy-scenario/case-1", "dummy-scenario/case-1"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match=r"duplicate.*selector"):
        load_coverage(tmp_path, entries=entries)


def test_performance_pack_validation_and_repeats() -> None:
    """Performance pack cases must be nightly, main row, repeats: 3, with metrics, not retired."""
    scenario = _make_dummy_scenario()

    # Valid pack case
    valid_pack_case = _make_dummy_case(
        case_id="valid-pack-case",
        tier="nightly",
        platforms=["linux"],
        backends=["openai-compat"],
        repeats=3,
        metrics=["wall_seconds", "cost_usd"],
        status="active",
    )

    # Invalid pack case: repeats != 3
    invalid_repeats_case = _make_dummy_case(
        case_id="invalid-repeats",
        tier="nightly",
        platforms=["linux"],
        backends=["openai-compat"],
        repeats=1,
        metrics=["wall_seconds"],
        status="active",
    )

    # Invalid pack case: no metrics
    invalid_no_metrics_case = _make_dummy_case(
        case_id="invalid-no-metrics",
        tier="nightly",
        platforms=["linux"],
        backends=["openai-compat"],
        repeats=3,
        metrics=[],
        status="active",
    )

    # Invalid pack case: retired
    invalid_retired_case = _make_dummy_case(
        case_id="invalid-retired",
        tier="nightly",
        platforms=["linux"],
        backends=["openai-compat"],
        repeats=3,
        metrics=["wall_seconds"],
        status="retired",
    )

    entries = [
        (
            scenario,
            [
                (valid_pack_case, "1" * 64),
                (invalid_repeats_case, "2" * 64),
                (invalid_no_metrics_case, "3" * 64),
                (invalid_retired_case, "4" * 64),
            ],
        )
    ]

    # Valid pack
    manifest_valid = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="short-task-performance-pack",
                title="Short task performance pack",
                description="Valid pack",
                cadence="nightly",
                proof_kind=["F", "L"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="dummy-scenario/valid-pack-case")],
            )
        ],
    )
    is_valid, pack_cases = validate_performance_pack(manifest_valid, entries)
    assert is_valid is True
    assert "dummy-scenario/valid-pack-case" in pack_cases

    # Invalid: empty binding
    manifest_empty = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="short-task-performance-pack",
                title="Short task performance pack",
                description="Empty pack",
                cadence="nightly",
                proof_kind=["F", "L"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[],
            )
        ],
    )
    is_valid_empty, pack_empty = validate_performance_pack(manifest_empty, entries)
    assert is_valid_empty is False
    assert pack_empty == set()

    # Invalid: bound case has repeats != 3
    manifest_invalid_repeats = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="short-task-performance-pack",
                title="Short task performance pack",
                description="Invalid repeats",
                cadence="nightly",
                proof_kind=["F", "L"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="dummy-scenario/invalid-repeats")],
            )
        ],
    )
    is_valid_ir, _ = validate_performance_pack(manifest_invalid_repeats, entries)
    assert is_valid_ir is False

    # Invalid: bound case has no metrics
    manifest_invalid_nm = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="short-task-performance-pack",
                title="Short task performance pack",
                description="No metrics",
                cadence="nightly",
                proof_kind=["F", "L"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="dummy-scenario/invalid-no-metrics")],
            )
        ],
    )
    is_valid_nm, _ = validate_performance_pack(manifest_invalid_nm, entries)
    assert is_valid_nm is False


def test_evaluate_coverage_refuses_deselected_required_case() -> None:
    """A required capability whose bound case was not selected or executed is BLOCKED."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="core-cap",
                title="Core Capability",
                description="Core",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="scenario-a/case-1")],
            )
        ],
    )
    # No attempts executed for scenario-a/case-1
    result = evaluate_coverage(
        manifest,
        tier="nightly",
        case_verdicts={},
        attempts=[],
        candidate_sha="a" * 40,
    )
    assert result.state == "BLOCKED"
    assert result.reason is not None
    assert "scenario-a/case-1" in result.reason or "core-cap" in result.reason


def test_evaluate_coverage_refuses_unrelated_case_substituted() -> None:
    """An unrelated passing case cannot satisfy a required capability."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="core-cap",
                title="Core Capability",
                description="Core",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="scenario-a/required-case")],
            )
        ],
    )
    # An unrelated case passed, but required-case was not run
    case_verdicts = {
        "scenario-b/unrelated-case": {
            "scenario_id": "scenario-b",
            "case_id": "unrelated-case",
            "state": "PASS",
            "hard_invariant_failed": False,
        }
    }
    attempts = [
        {
            "scenario_id": "scenario-b",
            "case_id": "unrelated-case",
            "state": "OBSERVED_PASS",
            "hard_invariant_failed": False,
            "hard_invariants": {inv: True for inv in DEFAULT_HARD_INVARIANTS},
            "sha": "a" * 40,
        }
    ]
    result = evaluate_coverage(
        manifest,
        tier="nightly",
        case_verdicts=case_verdicts,
        attempts=attempts,
        candidate_sha="a" * 40,
    )
    assert result.state == "BLOCKED"


def test_evaluate_coverage_deterministic_failure() -> None:
    """If a required deterministic case fails, coverage verdict is FAIL."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="core-cap",
                title="Core Capability",
                description="Core",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="scenario-a/case-1")],
            )
        ],
    )
    case_verdicts = {
        "scenario-a/case-1": {
            "scenario_id": "scenario-a",
            "case_id": "case-1",
            "state": "FAIL",
            "hard_invariant_failed": False,
        }
    }
    attempts = [
        {
            "scenario_id": "scenario-a",
            "case_id": "case-1",
            "state": "FAIL",
            "hard_invariant_failed": False,
            "hard_invariants": {inv: True for inv in DEFAULT_HARD_INVARIANTS},
            "sha": "a" * 40,
        }
    ]
    result = evaluate_coverage(
        manifest,
        tier="nightly",
        case_verdicts=case_verdicts,
        attempts=attempts,
        candidate_sha="a" * 40,
    )
    assert result.state == "FAIL"


def test_evaluate_coverage_refuses_missing_invariant() -> None:
    """Missing required invariant evidence blocks coverage assurance."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="core-cap",
                title="Core Capability",
                description="Core",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="scenario-a/case-1")],
                required_invariants=["custom_invariant"],
            )
        ],
    )
    case_verdicts = {
        "scenario-a/case-1": {
            "scenario_id": "scenario-a",
            "case_id": "case-1",
            "state": "PASS",
            "hard_invariant_failed": False,
        }
    }
    # Attempt has default invariants but lacks "custom_invariant"
    attempts = [
        {
            "scenario_id": "scenario-a",
            "case_id": "case-1",
            "state": "OBSERVED_PASS",
            "hard_invariant_failed": False,
            "hard_invariants": {inv: True for inv in DEFAULT_HARD_INVARIANTS},
            "sha": "a" * 40,
        }
    ]
    result = evaluate_coverage(
        manifest,
        tier="nightly",
        case_verdicts=case_verdicts,
        attempts=attempts,
        candidate_sha="a" * 40,
    )
    assert result.state == "BLOCKED"
    assert result.reason is not None
    assert "invariant" in result.reason


def test_evaluate_coverage_distinct_behaviors_cannot_aggregate_two_thirds() -> None:
    """Distinct required behaviors cannot pass through aggregate 2/3 voting."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="cap-1",
                title="Capability 1",
                description="First behavior",
                cadence="weekly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="scenario-a/case-1")],
            ),
            Capability(
                id="cap-2",
                title="Capability 2",
                description="Second behavior",
                cadence="weekly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="scenario-a/case-2")],
            ),
            Capability(
                id="cap-3",
                title="Capability 3",
                description="Third behavior",
                cadence="weekly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="scenario-a/case-3")],
            ),
        ],
    )
    # Two pass, one fails. Under legacy aggregate 2/3 this might pass,
    # but under required capability coverage, cap-2 failing means coverage FAIL!
    good_invs = {inv: True for inv in DEFAULT_HARD_INVARIANTS}
    case_verdicts = {
        "scenario-a/case-1": {
            "scenario_id": "scenario-a",
            "case_id": "case-1",
            "state": "PASS",
            "hard_invariant_failed": False,
        },
        "scenario-a/case-2": {
            "scenario_id": "scenario-a",
            "case_id": "case-2",
            "state": "FAIL",
            "hard_invariant_failed": False,
        },
        "scenario-a/case-3": {
            "scenario_id": "scenario-a",
            "case_id": "case-3",
            "state": "PASS",
            "hard_invariant_failed": False,
        },
    }
    attempts = [
        {
            "scenario_id": "scenario-a",
            "case_id": "case-1",
            "repeat": 1,
            "state": "OBSERVED_PASS",
            "hard_invariant_failed": False,
            "hard_invariants": good_invs,
            "sha": "a" * 40,
        },
        {
            "scenario_id": "scenario-a",
            "case_id": "case-2",
            "repeat": 1,
            "state": "FAIL",
            "hard_invariant_failed": False,
            "hard_invariants": good_invs,
            "sha": "a" * 40,
        },
        {
            "scenario_id": "scenario-a",
            "case_id": "case-3",
            "repeat": 1,
            "state": "OBSERVED_PASS",
            "hard_invariant_failed": False,
            "hard_invariants": good_invs,
            "sha": "a" * 40,
        },
    ]
    result = evaluate_coverage(
        manifest,
        tier="weekly",
        case_verdicts=case_verdicts,
        attempts=attempts,
        candidate_sha="a" * 40,
    )
    assert result.state == "FAIL"


def test_evaluate_coverage_stochastic_variants_permitted_two_thirds() -> None:
    """Stochastic 2/3 is permitted within equivalent repetitions/variants of one behavior."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="stochastic-cap",
                title="Stochastic Capability",
                description="Single stochastic behavior",
                cadence="weekly",
                proof_kind=["L"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="scenario-stoch/case-1")],
            ),
        ],
    )
    # Case with 3 repeats: 2 passes and 1 fail -> case verdict is PASS (2/3)
    good_invs = {inv: True for inv in DEFAULT_HARD_INVARIANTS}
    case_verdicts = {
        "scenario-stoch/case-1": {
            "scenario_id": "scenario-stoch",
            "case_id": "case-1",
            "state": "PASS",
            "passes": 2,
            "attempts": 3,
            "hard_invariant_failed": False,
        }
    }
    attempts = [
        {
            "scenario_id": "scenario-stoch",
            "case_id": "case-1",
            "repeat": 1,
            "state": "OBSERVED_PASS",
            "hard_invariant_failed": False,
            "hard_invariants": good_invs,
            "sha": "a" * 40,
        },
        {
            "scenario_id": "scenario-stoch",
            "case_id": "case-1",
            "repeat": 2,
            "state": "FAIL",
            "hard_invariant_failed": False,
            "hard_invariants": good_invs,
            "sha": "a" * 40,
        },
        {
            "scenario_id": "scenario-stoch",
            "case_id": "case-1",
            "repeat": 3,
            "state": "OBSERVED_PASS",
            "hard_invariant_failed": False,
            "hard_invariants": good_invs,
            "sha": "a" * 40,
        },
    ]
    result = evaluate_coverage(
        manifest,
        tier="weekly",
        case_verdicts=case_verdicts,
        attempts=attempts,
        candidate_sha="a" * 40,
    )
    assert result.state == "PASS"


def test_in_suite_selector_without_passing_evidence_blocks() -> None:
    """F11: Capabilities bound via in_suite selectors must have passing evidence."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="in-suite-cap",
                title="In Suite Capability",
                description="Testing in_suite selector",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="fake")],
                in_suite=["tests/api/test_app.py::test_app"],
            )
        ],
    )
    result = evaluate_coverage(
        manifest,
        tier="nightly",
        case_verdicts={},
        attempts=[],
        candidate_sha="a" * 40,
    )
    assert result.state == "BLOCKED"
    assert result.reason is not None
    assert "in_suite selector" in result.reason

    # Passing in_suite evidence passes
    result_pass = evaluate_coverage(
        manifest,
        tier="nightly",
        case_verdicts={"tests/api/test_app.py::test_app": {"state": "PASS"}},
        attempts=[],
        candidate_sha="a" * 40,
    )
    assert result_pass.state == "PASS"


def test_probation_case_without_replacement_blocks_coverage() -> None:
    """F5: A probation or quarantined case without replacement blocks coverage."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="probation-cap",
                title="Probation Capability",
                description="Testing probation case",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="fake")],
                cases=[CaseBinding(case="sc/case-probation")],
            )
        ],
    )
    case_verdicts = {
        "sc/case-probation": {
            "scenario_id": "sc",
            "case_id": "case-probation",
            "state": "PASS",
            "counts": False,
            "status": "probation",
        }
    }
    attempts = [
        {
            "scenario_id": "sc",
            "case_id": "case-probation",
            "state": "OBSERVED_PASS",
            "sha": "a" * 40,
        }
    ]
    result = evaluate_coverage(
        manifest,
        tier="nightly",
        case_verdicts=case_verdicts,
        attempts=attempts,
        candidate_sha="a" * 40,
    )
    assert result.state == "BLOCKED"
    assert result.reason is not None
    assert "not active" in result.reason


def test_replacement_with_replacement_hash_passes() -> None:
    """F10: Replacement with replacement_hash validates against replacement hash."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="repl-cap",
                title="Replacement Capability",
                description="Testing replacement hash",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="fake")],
                cases=[
                    CaseBinding(
                        case="sc/case-old",
                        hash="1" * 64,
                        replacement="sc/case-new",
                        replacement_hash="2" * 64,
                    )
                ],
            )
        ],
    )
    case_verdicts = {
        "sc/case-new": {
            "scenario_id": "sc",
            "case_id": "case-new",
            "state": "PASS",
            "counts": True,
            "status": "active",
        }
    }
    attempts = [
        {
            "scenario_id": "sc",
            "case_id": "case-new",
            "state": "OBSERVED_PASS",
            "case_sha256": "2" * 64,
            "sha": "a" * 40,
        }
    ]
    result = evaluate_coverage(
        manifest,
        tier="nightly",
        case_verdicts=case_verdicts,
        attempts=attempts,
        candidate_sha="a" * 40,
    )
    assert result.state == "PASS"


def test_validate_performance_pack_rejects_probation_or_quarantined_case() -> None:
    """F15: validate_performance_pack rejects cases in probation or quarantine."""
    case_probation = _make_dummy_case(
        case_id="case-perf",
        tier="nightly",
        repeats=3,
        metrics=["wall_seconds"],
        status="probation",
        backends=["fake"],
    )
    scenario = _make_dummy_scenario(scenario_id="scenario-perf", floor="nightly")
    entries = [(scenario, [(case_probation, "0" * 64)])]
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="short-task-performance-pack",
                title="Short Task Performance Pack",
                description="Testing perf pack",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="fake")],
                cases=[CaseBinding(case="scenario-perf/case-perf")],
            )
        ],
    )
    valid, pack_cases = validate_performance_pack(manifest, entries)
    assert valid is False
    assert pack_cases == set()


def test_evaluate_coverage_filters_capabilities_by_lane() -> None:
    """F16: a lane's receipt only evaluates the capabilities its own row can prove."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="live-cap",
                title="Live Capability",
                description="Proven only on the live backend",
                cadence="nightly",
                proof_kind=["L"],
                rows=[RequiredRow(platform="linux", backend="openai-compat")],
                cases=[CaseBinding(case="sc/case-live")],
            ),
            Capability(
                id="fake-cap",
                title="Fake Capability",
                description="Proven only on the fake backend",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="fake")],
                cases=[CaseBinding(case="sc/case-fake")],
            ),
            Capability(
                id="any-cap",
                title="Any Capability",
                description="Proven on any backend row",
                cadence="weekly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="any")],
                cases=[CaseBinding(case="sc/case-any")],
            ),
        ],
    )
    case_verdicts = {
        "sc/case-live": {
            "scenario_id": "sc",
            "case_id": "case-live",
            "state": "PASS",
            "counts": True,
            "status": "active",
        },
        "sc/case-any": {
            "scenario_id": "sc",
            "case_id": "case-any",
            "state": "PASS",
            "counts": True,
            "status": "active",
        },
    }
    attempts = [
        {
            "scenario_id": "sc",
            "case_id": case_id,
            "state": "OBSERVED_PASS",
            "sha": "a" * 40,
        }
        for case_id in ("case-live", "case-any")
    ]
    # The live lane sees no fake-cap evidence: without lane filtering this is BLOCKED.
    live = evaluate_coverage(
        manifest,
        tier="weekly",
        case_verdicts=case_verdicts,
        attempts=attempts,
        candidate_sha="a" * 40,
        platform="linux",
        backend="openai-compat",
    )
    assert live.state == "PASS"
    assert set(live.capabilities) == {"live-cap", "any-cap"}

    # The fake lane evaluates fake-cap only: `any`-backend rows are live-only
    # (schema.backend_applies never selects an any-backend case for the fake lane, F26).
    fake_case_verdicts = {
        **case_verdicts,
        "sc/case-fake": {
            "scenario_id": "sc",
            "case_id": "case-fake",
            "state": "PASS",
            "counts": True,
            "status": "active",
        },
    }
    fake_attempts = [
        *attempts,
        {"scenario_id": "sc", "case_id": "case-fake", "state": "OBSERVED_PASS", "sha": "a" * 40},
    ]
    fake = evaluate_coverage(
        manifest,
        tier="weekly",
        case_verdicts=fake_case_verdicts,
        attempts=fake_attempts,
        candidate_sha="a" * 40,
        platform="linux",
        backend="fake",
    )
    assert fake.state == "PASS"
    assert set(fake.capabilities) == {"fake-cap"}

    # Without a lane, every capability is this receipt's obligation (legacy behavior).
    everything = evaluate_coverage(
        manifest,
        tier="weekly",
        case_verdicts=fake_case_verdicts,
        attempts=fake_attempts,
        candidate_sha="a" * 40,
    )
    assert everything.state == "PASS"
    assert set(everything.capabilities) == {"live-cap", "fake-cap", "any-cap"}


def test_evaluate_coverage_prefers_active_replacement_over_inactive_original() -> None:
    """F19: a reviewed active replacement supplies the evidence when the original ran uncounted."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="repl-cap",
                title="Replacement Capability",
                description="Original on probation, replacement active",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="fake")],
                cases=[
                    CaseBinding(
                        case="sc/case-old",
                        hash="1" * 64,
                        replacement="sc/case-new",
                        replacement_hash="2" * 64,
                    )
                ],
            )
        ],
    )
    case_verdicts = {
        # The probation original was selected and executed, but does not count.
        "sc/case-old": {
            "scenario_id": "sc",
            "case_id": "case-old",
            "state": "PASS",
            "counts": False,
            "status": "probation",
        },
        "sc/case-new": {
            "scenario_id": "sc",
            "case_id": "case-new",
            "state": "PASS",
            "counts": True,
            "status": "active",
        },
    }
    attempts = [
        {
            "scenario_id": "sc",
            "case_id": "case-old",
            "state": "OBSERVED_PASS",
            "case_sha256": "1" * 64,
            "sha": "a" * 40,
        },
        {
            "scenario_id": "sc",
            "case_id": "case-new",
            "state": "OBSERVED_PASS",
            "case_sha256": "2" * 64,
            "sha": "a" * 40,
        },
    ]
    result = evaluate_coverage(
        manifest,
        tier="nightly",
        case_verdicts=case_verdicts,
        attempts=attempts,
        candidate_sha="a" * 40,
    )
    assert result.state == "PASS"


def test_evaluate_coverage_honors_expected_outcome() -> None:
    """F22: a capability declaring a non-PASS expected outcome is held to it."""
    manifest = CoverageManifest(
        version=1,
        capabilities=[
            Capability(
                id="refusal-cap",
                title="Refusal Capability",
                description="The case must refuse the request",
                cadence="nightly",
                proof_kind=["F"],
                rows=[RequiredRow(platform="linux", backend="fake")],
                cases=[CaseBinding(case="sc/case-refuse")],
                expected_outcome="REFUSED",
            )
        ],
    )
    case_verdicts = {
        "sc/case-refuse": {
            "scenario_id": "sc",
            "case_id": "case-refuse",
            "state": "PASS",
            "counts": True,
            "status": "active",
        }
    }
    attempts = [
        {
            "scenario_id": "sc",
            "case_id": "case-refuse",
            "state": "OBSERVED_PASS",
            "sha": "a" * 40,
        }
    ]
    result = evaluate_coverage(
        manifest,
        tier="nightly",
        case_verdicts=case_verdicts,
        attempts=attempts,
        candidate_sha="a" * 40,
    )
    assert result.state == "BLOCKED"
    assert result.reason is not None
    assert "REFUSED" in result.reason


def test_load_coverage_rejects_missing_case_hash(tmp_path: Path) -> None:
    """F24: a required binding without a pinned hash is refused offline."""
    scenario = _make_dummy_scenario()
    case = _make_dummy_case(case_id="hashless-case")
    entries = [(scenario, [(case, "a" * 64)])]
    (tmp_path / "coverage.yaml").write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "hashless-cap",
                        "title": "Hashless",
                        "description": "Binding without a pinned case hash",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": ["dummy-scenario/hashless-case"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match="must pin the case hash"):
        load_coverage(tmp_path, entries=entries)


def test_load_coverage_rejects_unpinned_replacement_hash(tmp_path: Path) -> None:
    """F24: a reviewed replacement without a pinned replacement hash is refused offline."""
    scenario = _make_dummy_scenario()
    prob_case = _make_dummy_case(case_id="prob-case", status="probation")
    active_case = _make_dummy_case(case_id="active-case")
    entries = [(scenario, [(prob_case, "a" * 64), (active_case, "b" * 64)])]
    (tmp_path / "coverage.yaml").write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "unpinned-repl-cap",
                        "title": "Unpinned replacement",
                        "description": "Replacement without a pinned hash",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": [
                            {
                                "case": "dummy-scenario/prob-case",
                                "hash": "a" * 64,
                                "replacement": "dummy-scenario/active-case",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match="must pin the replacement hash"):
        load_coverage(tmp_path, entries=entries)


def test_load_coverage_rejects_replacement_on_an_active_case(tmp_path: Path) -> None:
    """F36: a replacement is only for lifecycle transitions, never an active case."""
    scenario = _make_dummy_scenario()
    active_case = _make_dummy_case(case_id="active-case")
    entries = [(scenario, [(active_case, "a" * 64)])]
    (tmp_path / "coverage.yaml").write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "active-repl-cap",
                        "title": "Active case with replacement",
                        "description": "An active case must not declare a replacement",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": [
                            {
                                "case": "dummy-scenario/active-case",
                                "hash": "a" * 64,
                                "replacement": "dummy-scenario/active-case",
                                "replacement_hash": "a" * 64,
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match="only for probation, quarantine or retirement"):
        load_coverage(tmp_path, entries=entries)


def test_load_coverage_rejects_invalid_performance_pack_declaration(tmp_path: Path) -> None:
    """F23: a populated performance pack that violates the pack rules is refused offline."""
    scenario = _make_dummy_scenario(scenario_id="scenario-perf", floor="nightly")
    # repeats=1 violates the pack's three-repeat rule.
    bad_case = _make_dummy_case(
        case_id="case-perf", tier="nightly", repeats=1, metrics=["wall_seconds"]
    )
    entries = [(scenario, [(bad_case, "0" * 64)])]
    (tmp_path / "coverage.yaml").write_text(
        yaml.dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "short-task-performance-pack",
                        "title": "Short Task Performance Pack",
                        "description": "Pack binding with an invalid case",
                        "cadence": "nightly",
                        "proof_kind": ["F"],
                        "rows": [{"platform": "linux", "backend": "openai-compat"}],
                        "cases": ["scenario-perf/case-perf"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationProblem, match="invalid performance pack declaration"):
        load_coverage(tmp_path, entries=entries)
