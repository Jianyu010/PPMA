"""Offline negative tests for the non-authoritative admission proposal."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.ci_admission_policy import evaluate


def snapshot() -> dict[str, Any]:
    sha = "a" * 40
    return {
        "head_sha": sha,
        "reviewed_sha": sha,
        "checks": {"check": "success", "hygiene": "success", "ci-integrity": "success"},
        "draft": False,
        "mergeable": True,
        "shared_head": False,
        "changed_paths": ["src/ppma/example.py"],
        "ai_review": {
            "sha": sha, "coverage": "complete", "omitted_findings": 0, "findings": [],
        },
        "pinned_suite_sha": "b" * 40,
    }


def test_clean_head_qualifies_for_scenario_take_but_not_merge() -> None:
    assert evaluate(snapshot())["verdict"] == "RUN_SCENARIOS"


def test_passed_verified_scenarios_are_still_not_an_approval() -> None:
    data = snapshot()
    data["scenarios"] = {
        "ppma_sha": "a" * 40, "suite_sha": "b" * 40,
        "s1": "success", "s2": "success", "evidence_verified": True,
    }
    result = evaluate(data)
    assert result["verdict"] == "ELIGIBLE_FOR_POLICY_APPROVAL"
    assert "ready is still required" in result["reason"]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("reviewed_sha", "b" * 40),
        ("head_sha", "bad"),
        ("draft", True),
        ("mergeable", None),
        ("shared_head", True),
        ("changed_paths", []),
        ("checks", {"check": "success", "hygiene": "failure", "ci-integrity": "success"}),
    ],
)
def test_bad_required_facts_fail_closed(key: str, value: Any) -> None:
    data = snapshot()
    data[key] = value
    assert evaluate(data)["verdict"] == "BLOCKED"


@pytest.mark.parametrize(
    "path", [".github/workflows/gate.yml", "ci/suite.ref", "contracts/x", "Makefile"]
)
def test_sensitive_path_needs_human_review(path: str) -> None:
    data = snapshot()
    data["changed_paths"] = [path]
    assert evaluate(data)["verdict"] == "ESCALATE"


def test_unavailable_or_unresolved_model_review_escalates() -> None:
    data = snapshot()
    data["ai_review"] = {"coverage": "incomplete", "sha": "a" * 40}
    assert evaluate(data)["verdict"] == "ESCALATE"
    data["ai_review"] = {
        "coverage": "complete", "sha": "a" * 40,
        "omitted_findings": 0, "findings": [{"severity": "high"}],
    }
    assert evaluate(data)["verdict"] == "ESCALATE"


def test_unverified_scenarios_never_pass() -> None:
    data = snapshot()
    data["scenarios"] = {
        "ppma_sha": "a" * 40, "suite_sha": "b" * 40,
        "s1": "success", "s2": "success", "evidence_verified": False,
    }
    assert evaluate(data)["verdict"] == "BLOCKED"


def test_machine_readable_ai_receipt_matches_admission_schema() -> None:
    from scripts.ci_ai_review import build_receipt

    data = snapshot()
    data["ai_review"] = build_receipt(data["head_sha"], [
        {"file": "src/ppma/example.py", "patch": "@@ -0,0 +1 @@\n+pass"}
    ], [], batches=1)
    assert evaluate(data)["verdict"] == "RUN_SCENARIOS"
    data["ai_review"] = build_receipt(data["head_sha"], [], [], skip="provider unavailable")
    assert evaluate(data)["verdict"] == "ESCALATE"
