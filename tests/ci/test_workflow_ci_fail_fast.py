"""The required CI job must stop after the first failed check (#805).

GitHub Actions normally implies success() for an if without a status function.
!cancelled() is itself a status function, so the old guards bypassed that
implicit success check and ran expensive steps after lint/type failures.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / ".github/workflows/ci.yml"

STATIC = (
    "Lint (make lint)",
    "Types (make types)",
    "Architecture boundaries (make arch)",
)
EXPENSIVE = (
    "Tests (make test)",
    "Conformance vs fake backend (make conformance-fake)",
    "Conformance vs the default path (make conformance-default)",
    "Contract drift (make contracts-check)",
    "Contract tags (API, no git)",
    "Contract breaking change (make contracts-breaking)",
)
SYNC_GUARD = "success() && steps.sync.outcome == 'success'"


def _step(source: str, name: str) -> str:
    header = f"      - name: {name}\n"
    assert source.count(header) == 1, name
    return source.split(header, 1)[1].split("\n      - ", 1)[0]


@pytest.mark.parametrize("name", STATIC + EXPENSIVE)
def test_all_checks_stop_when_an_earlier_step_fails(name: str) -> None:
    step = _step(CI.read_text(encoding="utf-8"), name)
    assert SYNC_GUARD in step
    assert "!cancelled()" not in step
    assert "always()" not in step
    assert "continue-on-error:" not in step


def test_static_gates_precede_every_expensive_check() -> None:
    source = CI.read_text(encoding="utf-8")
    positions = [source.index(f"      - name: {name}\n") for name in STATIC + EXPENSIVE]
    assert positions == sorted(positions)
    assert "id: sync" in _step(source, "Install (Python from .python-version, packages from uv.lock)")
    # The tooling errors are blocking too; no scanner is allowed to mask failure.
    make = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "lint: security-suppressions" in make
    assert "$(RUN) ruff check ." in make
    assert "$(RUN) ruff format --check ." in make
    assert "$(RUN) mypy" in make
    assert "$(RUN) lint-imports" in make


def test_contract_tag_dependency_remains_fail_closed() -> None:
    source = CI.read_text(encoding="utf-8")
    tags = _step(source, "Contract tags (API, no git)")
    assert "id: tags" in tags
    breaking = _step(source, "Contract breaking change (make contracts-breaking)")
    assert SYNC_GUARD in breaking
    assert "steps.tags.outcome == 'success'" in breaking


def test_required_check_and_all_entrypoints_are_preserved() -> None:
    source = CI.read_text(encoding="utf-8")
    assert "\n  check:\n" in source
    assert "pull_request:\n" in source
    assert "push:\n    branches: [main]" in source
    assert "workflow_call:" in source
    assert "!github.event.pull_request.draft" in source
    assert "cancel-in-progress: true" in source
    assert "continue-on-error: true" not in source

    # Early failure must still revoke the merge gate; hygiene stays a required check.
    gate = (ROOT / ".github/workflows/gate-queue.yml").read_text(encoding="utf-8")
    assert 'github.event.workflow_run.name != \'OpenCode Review\'' in gate
    assert '!contains(fromJSON(\'["success","skipped"]\'), github.event.workflow_run.conclusion)' in gate
    assert "REQUIRED_CHECKS: check,hygiene" in gate


@pytest.mark.parametrize(
    ("step", "replacement"),
    (
        ("Types (make types)", "!cancelled() && steps.sync.outcome == 'success'"),
        ("Tests (make test)", "always() && steps.sync.outcome == 'success'"),
    ),
)
def test_old_fail_open_guards_are_recognized(step: str, replacement: str) -> None:
    source = CI.read_text(encoding="utf-8")
    guard = _step(source, step).split("if: ", 1)[1].split("\n", 1)[0]
    assert SYNC_GUARD in guard
    assert SYNC_GUARD not in guard.replace(SYNC_GUARD, replacement)
