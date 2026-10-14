"""Offline tests of the read-only main enforcement audit."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from scripts.ci_enforcement import covers_main, evaluate

WORKFLOWS = [
    {"path": f".github/workflows/{name}", "state": "active"}
    for name in ("ci.yml", "hygiene.yml", "gate.yml", "nightly.yml", "anti-corruption-gate.yml")
]
RULE: dict[str, Any] = {
    "target": "branch",
    "enforcement": "active",
    "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
    "bypass_actors": [],
    "rules": [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        {"type": "pull_request"},
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [
                    {"context": c} for c in ("check", "hygiene", "anti-corruption-gate", "merge-gate")
                ],
            },
        },
    ],
}


def audit(rules: list[dict[str, Any]] | None = None) -> list[str]:
    return evaluate({"enabled": True}, WORKFLOWS, [RULE] if rules is None else rules, True)


def test_full_settings_pass() -> None:
    assert audit() == []


def test_disabled_actions_and_missing_deploy_key_fail() -> None:
    result = evaluate({"enabled": False}, WORKFLOWS, [RULE], False)
    assert any("disabled" in m for m in result)
    assert any("SUITE_DEPLOY_KEY" in m for m in result)


def test_missing_gate_workflow_fails() -> None:
    result = evaluate({"enabled": True}, WORKFLOWS[:2], [RULE], True)
    assert any("gate.yml" in m for m in result)


def test_missing_merge_gate_fails() -> None:
    altered = deepcopy(RULE)
    altered["rules"][-1]["parameters"]["required_status_checks"].pop()
    assert any("merge-gate" in m for m in audit([altered]))


def test_non_strict_required_checks_fail() -> None:
    altered = deepcopy(RULE)
    altered["rules"][-1]["parameters"]["strict_required_status_checks_policy"] = False
    assert any("up-to-date" in m for m in audit([altered]))


def test_missing_pr_rule_fails() -> None:
    altered = deepcopy(RULE)
    altered["rules"] = [r for r in altered["rules"] if r["type"] != "pull_request"]
    assert any("pull_request" in m for m in audit([altered]))


def test_two_rulesets_can_combine() -> None:
    protective, gate = deepcopy(RULE), deepcopy(RULE)
    protective["rules"], gate["rules"] = protective["rules"][:2], gate["rules"][2:]
    assert audit([protective, gate]) == []


def test_excluded_inactive_or_bypassed_rule_fails() -> None:
    inactive = deepcopy(RULE)
    inactive["enforcement"] = "evaluate"
    excluded = deepcopy(RULE)
    excluded["conditions"]["ref_name"]["exclude"] = ["~DEFAULT_BRANCH"]
    assert not covers_main(inactive)
    assert not covers_main(excluded)
    assert any("no active" in m for m in audit([inactive, excluded]))
    bypassed = deepcopy(RULE)
    bypassed["bypass_actors"] = [{"actor_id": 1}]
    assert any("bypass" in m for m in audit([bypassed]))


def test_missing_anti_corruption_check_is_detected() -> None:
    altered = deepcopy(RULE)
    checks = altered["rules"][-1]["parameters"]["required_status_checks"]
    altered["rules"][-1]["parameters"]["required_status_checks"] = [
        check for check in checks if check["context"] != "anti-corruption-gate"
    ]
    assert any("anti-corruption-gate" in message for message in audit([altered]))
