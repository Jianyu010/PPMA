"""Keep the required CI check in lockstep with local ``make check`` (#163).

These offline structural probes deliberately fail when a required Makefile gate
is omitted, rendered non-blocking, or run after dependent contract checks.
The expensive steps retain the existing fail-fast success guard (#805).
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/ci.yml"
MAKEFILE = ROOT / "Makefile"
GUARD = "if: ${{ success() && steps.sync.outcome == 'success' }}"
REQUIRED = (
    ("lint", "Lint (make lint)"),
    ("types", "Types (make types)"),
    ("arch", "Architecture boundaries (make arch)"),
    ("test", "Tests (make test)"),
    ("review-tool-test", "Reviewer tool tests (make review-tool-test)"),
    ("dashboard-test", "Dashboard tests (make dashboard-test)"),
    ("conformance-profiles", "Conformance profiles (make conformance-profiles)"),
    ("conformance-linking", "Connector linking (make conformance-linking)"),
    ("conformance-connectors", "Connector upstreams (make conformance-connectors)"),
    ("contracts-check", "Contract drift (make contracts-check)"),
    ("contracts-breaking", "Contract breaking change (make contracts-breaking)"),
)


def _step(workflow: str, name: str) -> str:
    header = f"      - name: {name}\n"
    # Read only the required job. A later advisory reporter job must not be
    # interpreted as part of its final contract-breaking step (#1837).
    check = workflow.split("\n  check:\n", 1)[1].split("\n  pytest-report:\n", 1)[0]
    assert check.count(header) == 1, f"missing or duplicate CI gate: {name}"
    return check.split(header, 1)[1].split("\n      - ", 1)[0]


def _assert_required_parity(workflow: str, makefile: str) -> None:
    """Assert every direct local gate is present, ordered and blocking in CI."""
    assert "\n  check:\n" in workflow, "keep the required check job name"
    line = next(line for line in makefile.splitlines() if line.startswith("check:"))
    targets = line.split("##", 1)[0].split(":", 1)[1].split()
    expected = {target for target, _ in REQUIRED} | {"security-suppressions"}
    assert set(targets) == expected, "make check targets changed without CI parity review"
    assert [t for t in targets if t != "security-suppressions"] == [
        target for target, _ in REQUIRED
    ], "CI gates must follow Makefile prerequisite order"
    assert "lint: security-suppressions" in makefile
    assert "run: make lint" in workflow, "suppression scan must run through lint"
    positions: list[int] = []
    for target, name in REQUIRED:
        step = _step(workflow, name)
        if target == "contracts-breaking":
            assert "success() && steps.sync.outcome == 'success'" in step
        else:
            assert GUARD in step, f"{name}: a previous failure must stop this gate"
        command = f"make {target}"
        if target == "contracts-breaking":
            command += ' BREAKING_ARGS="--tags-dir $RUNNER_TEMP/contract-tags"'
        run_lines = [line.strip() for line in step.splitlines() if line.lstrip().startswith("run:")]
        assert run_lines == [f"run: {command}"], f"{name}: gate omitted, changed or masked"
        assert "continue-on-error" not in step, f"{name}: fail-open gate"
        if target in {
            "review-tool-test",
            "dashboard-test",
            "conformance-linking",
            "conformance-connectors",
        }:
            timeout_lines = [
                line.strip()
                for line in step.splitlines()
                if line.startswith("        timeout-minutes:")
            ]
            assert timeout_lines == ["timeout-minutes: 5"], (
                f"{name}: invalid five-minute step watchdog"
            )
        positions.append(workflow.index(f"      - name: {name}\n"))
    assert positions == sorted(positions), "CI gates differ from local make check order"
    assert "steps.tags.outcome == 'success'" in _step(
        workflow, "Contract breaking change (make contracts-breaking)"
    ), "breaking checks must fail closed if the tags lookup fails"


def test_required_ci_matches_full_local_check() -> None:
    """The GitHub check job must execute everything in ``make check``."""
    _assert_required_parity(
        WORKFLOW.read_text(encoding="utf-8"),
        MAKEFILE.read_text(encoding="utf-8"),
    )


@pytest.mark.parametrize(
    ("original", "mutated"),
    [
        ("run: make review-tool-test", "run: echo skipped-review-tests"),
        ("run: make conformance-linking", "run: echo skipped-linking"),
        ("run: make conformance-connectors", "run: echo skipped-upstreams"),
        ("run: make conformance-linking", "run: make conformance-linking || exit 0"),
        ("run: make conformance-linking", "run: make conformance-linking-disabled"),
        ("run: make conformance-connectors", "run: make conformance-connectors; exit 0"),
        (
            "if: ${{ success() && steps.sync.outcome == 'success' }}\n"
            "        run: make conformance-linking",
            "if: ${{ !cancelled() }}\n        run: make conformance-linking",
        ),
        (
            "run: make conformance-connectors",
            "continue-on-error: true\n        run: make conformance-connectors",
        ),
        (
            "      - name: Connector linking (make conformance-linking)\n"
            "        timeout-minutes: 5",
            "      - name: Connector linking (make conformance-linking)\n"
            "        timeout-minutes: 30",
        ),
        (
            "      - name: Connector linking (make conformance-linking)\n"
            "        timeout-minutes: 5",
            "      - name: Connector linking (make conformance-linking)\n"
            "        timeout-minutes: 50",
        ),
        (
            "      - name: Connector linking (make conformance-linking)\n"
            "        timeout-minutes: 5",
            "      - name: Connector linking (make conformance-linking)\n"
            "        # timeout-minutes: 5",
        ),
        (
            "      - name: Connector linking (make conformance-linking)\n"
            "        timeout-minutes: 5",
            "      - name: Connector linking (make conformance-linking)\n"
            "        # timeout-minutes: 5\n        timeout-minutes: 50",
        ),
    ],
)
def test_missing_or_nonblocking_ci_gates_fail_closed(original: str, mutated: str) -> None:
    """Each deliberately weakened workflow is rejected by the same parity guard."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert original in workflow
    broken = workflow.replace(original, mutated, 1)
    with pytest.raises(AssertionError):
        _assert_required_parity(broken, MAKEFILE.read_text(encoding="utf-8"))


def test_makefile_prerequisite_reorder_fails_parity() -> None:
    """The CI step order must track Makefile ordering, not only its target set."""
    makefile = MAKEFILE.read_text(encoding="utf-8")
    check_line = next(line for line in makefile.splitlines() if line.startswith("check:"))
    original = "dashboard-test conformance-profiles"
    assert original in check_line
    swapped = check_line.replace(original, "conformance-profiles dashboard-test", 1)
    reordered = makefile.replace(check_line, swapped, 1)
    with pytest.raises(AssertionError):
        _assert_required_parity(WORKFLOW.read_text(encoding="utf-8"), reordered)
