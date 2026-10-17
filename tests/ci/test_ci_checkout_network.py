"""Checkout connectivity fail-fast and redundant Gate dispatch regressions."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def _assert_checkout_network_preflight(name: str, job: str) -> None:
    source = (WORKFLOWS / name).read_text(encoding="utf-8")
    marker = "- name: GitHub connectivity preflight"
    checkout = "- uses: actions/checkout@v7"
    assert source.index(marker) < source.index(checkout)
    preflight = source[source.index(marker) : source.index(checkout)]
    assert "runner.environment == 'self-hosted'" in preflight
    assert "timeout-minutes: 1" in preflight
    assert "--connect-timeout 3" in preflight
    assert "--max-time 6" in preflight
    assert "for attempt" not in preflight
    assert "::warning::" in preflight
    assert "https://github.com/" in preflight
    assert "exit 1" not in preflight
    assert f"  {job}:\n" in source
    assert "fetch-depth: 0" in source


def test_ci_checkout_network_preflight() -> None:
    _assert_checkout_network_preflight("ci.yml", "check")


def test_hygiene_checkout_network_preflight() -> None:
    _assert_checkout_network_preflight("hygiene.yml", "hygiene")


def test_gate_merger_wakes_only_for_pr_success_and_existing_explicit_paths() -> None:
    gate = (WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    section = gate[gate.index("\n  merge:\n") :]
    assert "github.event.workflow_run.conclusion == 'success'" in section
    assert "github.event.workflow_run.name == 'OpenCode Review'" in section
    assert "github.event.action == 'completed'" in section
    assert "'pull_request_target'" in section
    assert "'workflow_dispatch'" in section
    assert "github.event_name == 'schedule'" in section
    assert "github.event.workflow_run.event" in section
    assert "github.event.action" in section
    assert 'fromJSON(\'["pull_request","pull_request_target"]\')' in section
    assert "cancel-in-progress: false" in section
    assert "scripts.ci_merge" in section


def test_gate_remains_fail_closed_and_privileged_checkout_uses_main() -> None:
    gate = (WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    assert "github.event_name == 'pull_request_target'" in gate
    assert "persist-credentials: false" in gate
    assert "path: .ci-sparse" in gate
    assert "scripts/ci_gate.py" in gate
    assert "scripts/ci_merge.py" in gate
    assert "REQUIRED_CHECKS: check,hygiene" in gate


def test_hygiene_never_scans_stale_workspace_after_failed_checkout() -> None:
    hygiene = (WORKFLOWS / "hygiene.yml").read_text(encoding="utf-8")
    assert "- uses: actions/checkout@v7\n        id: checkout" in hygiene
    assert "steps.checkout.outcome == 'success'" in hygiene
    scan = hygiene[hygiene.index("- name: Secrets in the PR's commits (gitleaks)") :]
    assert "steps.checkout.outcome == 'success'" in scan
    assert "gitleaks git" in scan
