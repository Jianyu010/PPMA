"""Validate the checked-in GitHub main-branch protection policy.

This checks file semantics, not GitHub's live administrative settings. For the
latter, run the separate read-only make ci-audit with an admin-capable token.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CANONICAL_RULESET = Path("ci/main-ruleset.json")
MIRROR_RULESET = Path(".github/rulesets/ppma-main.json")
REQUIRED_CHECKS = {"check", "hygiene", "anti-corruption-gate", "merge-gate"}


def validate_required_checks(configured: set[str]) -> list[str]:
    """List checks missing from the configured policy."""
    return sorted(REQUIRED_CHECKS - configured)


def validate_ruleset(policy: dict[str, Any]) -> list[str]:
    """Verify branch target, main scope, PR reviews, CI and no-bypass semantics."""
    errors: list[str] = []
    if policy.get("target") != "branch" or policy.get("enforcement") != "active":
        errors.append("ruleset must be an active branch ruleset")
    if policy.get("bypass_actors") != []:
        errors.append("ruleset bypass_actors must be empty")

    refs = (policy.get("conditions") or {}).get("ref_name") or {}
    if "~DEFAULT_BRANCH" not in refs.get("include", []):
        errors.append("ruleset must include the default branch")
    if refs.get("exclude"):
        errors.append("ruleset must not exclude protected branches")

    rules = policy.get("rules")
    if not isinstance(rules, list):
        return errors + ["ruleset rules must be a GitHub API list"]
    by_type = {
        rule.get("type"): rule.get("parameters") or {}
        for rule in rules
        if isinstance(rule, dict)
    }
    for rule_type in ("non_fast_forward", "deletion", "pull_request", "required_status_checks"):
        if rule_type not in by_type:
            errors.append(f"missing rule {rule_type}")

    pr = by_type.get("pull_request", {})
    if pr:
        if pr.get("required_approving_review_count", 0) < 1:
            errors.append("at least one PR approval is required")
        if pr.get("dismiss_stale_reviews_on_push") is not True:
            errors.append("stale approvals must be dismissed")
        if pr.get("required_review_thread_resolution") is not True:
            errors.append("review threads must be resolved")
    elif "pull_request" in by_type:
        errors.append("pull_request rule must declare review parameters")

    status = by_type.get("required_status_checks", {})
    if status:
        if status.get("strict_required_status_checks_policy") is not True:
            errors.append("required status checks must be strict/up-to-date")
        if status.get("do_not_enforce_on_create") is not False:
            errors.append("required status checks must not be exempted at creation")
        configured = {
            entry.get("context")
            for entry in status.get("required_status_checks", [])
            if isinstance(entry, dict)
        }
        errors.extend(
            f"missing required check {name}"
            for name in validate_required_checks(configured)
        )
    elif "required_status_checks" in by_type:
        errors.append("required_status_checks rule must declare check parameters")

    return errors


def validate_files(canonical: Path = CANONICAL_RULESET, mirror: Path = MIRROR_RULESET) -> list[str]:
    """Fail closed on bad JSON or a stale second ruleset copy."""
    try:
        expected = json.loads(canonical.read_text(encoding="utf-8"))
        mirrored = json.loads(mirror.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"could not read ruleset files: {exc}"]
    if not isinstance(expected, dict) or not isinstance(mirrored, dict):
        return ["ruleset must be a JSON object"]
    errors = validate_ruleset(expected)
    if expected != mirrored:
        errors.append("ruleset mirror differs from canonical ci/main-ruleset.json")
    return errors


def main() -> int:
    errors = validate_files()
    for issue in errors:
        print(f"MERGE_POLICY_FAILED: {issue}")
    if errors:
        return 1
    print("MERGE_POLICY_FILE_PASS (live GitHub enforcement still requires make ci-audit)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
