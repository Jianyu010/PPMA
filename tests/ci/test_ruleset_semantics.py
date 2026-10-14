"""Negative cases for the canonical GitHub merge-protection Ruleset."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

from scripts.validate_merge_policy import validate_files, validate_ruleset

ROOT = Path(__file__).parents[2]


def _policy() -> dict[str, Any]:
    return cast(
        dict[str, Any],
        json.loads((ROOT / "ci/main-ruleset.json").read_text(encoding="utf-8")),
    )


def test_ruleset_files_are_equivalent_and_strict() -> None:
    canonical = ROOT / "ci/main-ruleset.json"
    mirror = ROOT / ".github/rulesets/ppma-main.json"
    assert validate_files(canonical, mirror) == []


def test_ruleset_rejects_bypass_and_inactive_policy() -> None:
    policy = _policy()
    policy["bypass_actors"] = [{"actor_id": 123, "actor_type": "OrganizationAdmin"}]
    assert any("bypass" in error for error in validate_ruleset(policy))
    policy = _policy()
    policy["enforcement"] = "evaluate"
    assert any("active" in error for error in validate_ruleset(policy))


def test_ruleset_rejects_missing_or_non_strict_checks() -> None:
    policy = _policy()
    checks = next(x for x in policy["rules"] if x["type"] == "required_status_checks")
    checks["parameters"]["required_status_checks"] = [{"context": "check"}]
    assert any("anti-corruption-gate" in error for error in validate_ruleset(policy))
    policy = _policy()
    checks = next(x for x in policy["rules"] if x["type"] == "required_status_checks")
    checks["parameters"]["strict_required_status_checks_policy"] = False
    assert any("strict" in error for error in validate_ruleset(policy))


def test_ruleset_rejects_disabled_review_and_missing_force_push_block() -> None:
    policy = _policy()
    review = next(x for x in policy["rules"] if x["type"] == "pull_request")
    review["parameters"]["required_approving_review_count"] = 0
    assert any("approval" in error for error in validate_ruleset(policy))
    policy = _policy()
    policy["rules"] = [x for x in policy["rules"] if x["type"] != "non_fast_forward"]
    assert any("non_fast_forward" in error for error in validate_ruleset(policy))


def test_ruleset_rejects_non_api_rules_format() -> None:
    policy = _policy()
    policy["rules"] = {"required_status_checks": {"strict": True}}
    assert any("list" in error for error in validate_ruleset(policy))


def test_ruleset_rejects_mirror_drift(tmp_path: Path) -> None:
    canonical = tmp_path / "canonical.json"
    mirror = tmp_path / "mirror.json"
    canonical.write_text(json.dumps(_policy()), encoding="utf-8")
    changed = deepcopy(_policy())
    changed["name"] = "weakened"
    mirror.write_text(json.dumps(changed), encoding="utf-8")
    assert any("mirror differs" in e for e in validate_files(canonical, mirror))
