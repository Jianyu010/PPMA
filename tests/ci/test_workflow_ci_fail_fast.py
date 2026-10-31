"""The required CI job must stop after the first failed check (#805).

GitHub Actions normally implies success() for an if without a status function.
!cancelled() is itself a status function, so the old guards bypassed that
implicit success check and ran expensive steps after lint/type failures.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / ".github/workflows/ci.yml"

STATIC = (
    "Lint (make lint)",
    "Types (make types)",
    "Architecture boundaries (make arch)",
)
EXPENSIVE = (
    "Tests (make test)",
    "Conformance profiles (make conformance-profiles)",
    "Contract drift (make contracts-check)",
    "Contract tags (API, no git)",
    "Contract breaking change (make contracts-breaking)",
)
SYNC_GUARD = "success() && steps.sync.outcome == 'success'"


def _step(source: str, name: str) -> str:
    header = f"      - name: {name}\n"
    assert source.count(header) == 1, name
    return source.split(header, 1)[1].split("\n      - ", 1)[0]


def _check_source() -> str:
    """The required job's text alone.

    `scenarios-fake` (#2202) is an advisory job of its own and repeats two step names ("Install
    ...", an `always()` upload): the fail-closed rules below qualify `check` and `check` only.
    """
    source = CI.read_text(encoding="utf-8")
    start = source.index("\n  check:\n")
    end = source.index("\n  scenarios-fake:\n")
    assert start < end
    return source[start:end]


@pytest.mark.parametrize("name", STATIC + EXPENSIVE)
def test_all_checks_stop_when_an_earlier_step_fails(name: str) -> None:
    step = _step(_check_source(), name)
    assert SYNC_GUARD in step
    assert "!cancelled()" not in step
    assert "always()" not in step
    assert "continue-on-error:" not in step


def test_static_gates_precede_every_expensive_check() -> None:
    source = _check_source()
    positions = [source.index(f"      - name: {name}\n") for name in STATIC + EXPENSIVE]
    assert positions == sorted(positions)
    install = _step(source, "Install (Python from .python-version, packages from uv.lock)")
    assert "id: sync" in install
    # The tooling errors are blocking too; no scanner is allowed to mask failure.
    make = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "lint: security-suppressions" in make
    assert "$(RUN) ruff check ." in make
    assert "$(RUN) ruff format --check ." in make
    assert "$(RUN) mypy" in make
    assert "$(RUN) lint-imports" in make


def test_contract_tag_dependency_remains_fail_closed() -> None:
    source = _check_source()
    tags = _step(source, "Contract tags (API, no git)")
    assert "id: tags" in tags
    breaking = _step(source, "Contract breaking change (make contracts-breaking)")
    assert SYNC_GUARD in breaking
    assert "steps.tags.outcome == 'success'" in breaking


def test_only_the_evidence_upload_may_fail_without_failing_the_check() -> None:
    """Tier-1 stays fail-closed: exactly one step, the non-gate evidence upload, may fail (#1837).

    It runs after every gate and a tolerated step failure skips nothing, so it can neither turn a
    green test run red nor hide a red one. Anything else in the required job must fail the check.
    """
    parsed = yaml.safe_load(CI.read_text(encoding="utf-8"))
    # `check` is the required job; `scenarios-fake` (#2202) is advisory and not a required check,
    # so its own tolerated upload neither weakens nor strengthens this rule. A further job must be
    # added here deliberately.
    assert set(parsed["jobs"]) == {"check", "scenarios-fake"}
    steps = parsed["jobs"]["check"]["steps"]
    tolerated = [step.get("name") for step in steps if step.get("continue-on-error") is True]
    assert tolerated == ["Upload pytest JUnit report"]
    upload = next(step for step in steps if step.get("name") == "Upload pytest JUnit report")
    assert upload["if"] == "${{ always() }}"
    assert not any("run" in step for step in steps if step.get("continue-on-error") is True)


def test_required_check_and_all_entrypoints_are_preserved() -> None:
    source = CI.read_text(encoding="utf-8")
    assert "\n  check:\n" in source
    assert "pull_request:\n" in source
    assert "push:\n    branches: [main]" in source
    assert "workflow_call:" in source
    assert "!github.event.pull_request.draft" in source
    assert "cancel-in-progress: true" in source

    # Early failure must still revoke the merge gate; hygiene stays a required check.
    gate = (ROOT / ".github/workflows/gate-queue.yml").read_text(encoding="utf-8")
    assert "github.event.workflow_run.name != 'OpenCode Review'" in gate
    early_failure = (
        """!contains(fromJSON('["success","skipped"]'), """
        "github.event.workflow_run.conclusion)"
    )
    assert early_failure in gate
    assert "REQUIRED_CHECKS: check,hygiene" in gate


@pytest.mark.parametrize("failed_gate", STATIC)
def test_a_static_failure_blocks_all_later_expensive_steps(failed_gate: str) -> None:
    source = _check_source()
    static_order = [source.index(f"      - name: {name}\n") for name in STATIC]
    first_failure = source.index(f"      - name: {failed_gate}\n")
    assert first_failure in static_order
    for name in STATIC + EXPENSIVE:
        if source.index(f"      - name: {name}\n") > first_failure:
            assert SYNC_GUARD in _step(source, name)
