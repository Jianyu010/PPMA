"""Check CI control-plane structure, not just the presence of words.

This offline gate inspects executable step commands, required workflow jobs,
minimal PR permissions, CODEOWNERS and the JSON Ruleset contract. GitHub's
*effective* administrative policy is audited separately with make ci-audit.
"""

from __future__ import annotations

import re
from pathlib import Path

if __package__:
    from scripts.validate_merge_policy import validate_files
else:
    # Allow the documented "python scripts/ci_integrity_gate.py" invocation.
    from validate_merge_policy import validate_files

REQUIRED_STEPS: dict[str, tuple[str, ...]] = {
    "Contract ownership and generated drift": (
        "uv run --locked python contracts/scripts/export.py --check",
        "uv run --locked python contracts/scripts/breaking.py",
    ),
    "Bridge contract compatibility": (
        "uv run --locked python scripts/bridge_contract_gate.py",
    ),
    "Cross repository bridge contract sync": (
        "uv run --locked python scripts/bridge_contract_sync_gate.py",
    ),
    "Python static architecture gate": (
        "uv run --locked python scripts/quality_gate.py",
    ),
    "Merge policy validation": (
        "uv run --locked python scripts/validate_merge_policy.py",
    ),
    "CI integrity validation": (
        "uv run --locked python scripts/ci_integrity_gate.py",
    ),
    "Cross app boundary tests": (
        "uv run --locked pytest -q tests -m 'not slow'",
    ),
}

OWNED_PATHS = (
    "/contracts/", "/bridge/", "/ci/", "/scripts/",
    "/.github/workflows/", "/.github/rulesets/",
)


def workflow_steps(source: str) -> dict[str, str]:
    """Extract executable named job step bodies at the known Actions indentation."""
    sections = re.findall(
        r"(?ms)^      - name: ([^\n]+)\n(.*?)(?=^      - (?:name|uses):|\Z)",
        source,
    )
    return dict(sections)


def validate(root: Path) -> list[str]:
    """Return violations of check wiring, review and workflow invariants."""
    problems = validate_files(
        root / "ci/main-ruleset.json", root / ".github/rulesets/ppma-main.json"
    )
    workflows = root / ".github/workflows"
    expected_jobs = {
        "ci.yml": "check",
        "hygiene.yml": "hygiene",
        "anti-corruption-gate.yml": "anti-corruption-gate",
    }
    for filename, job in expected_jobs.items():
        try:
            body = (workflows / filename).read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(f"{filename}: missing workflow: {exc}")
            continue
        if re.search(rf"(?m)^  {re.escape(job)}:\s*$", body) is None:
            problems.append(f"{filename}: required job {job} not defined")
        if filename == "anti-corruption-gate.yml":
            if re.search(r"(?m)^  pull_request:\s*$", body) is None:
                problems.append(f"{filename}: pull_request trigger missing")
            if re.search(r"(?m)^permissions:\s*\n  contents: read\s*$", body) is None:
                problems.append(f"{filename}: require read-only contents permissions")
            draft_guard = r"(?m)^    if: \$\{\{ !github\.event\.pull_request\.draft \}\}\s*$"
            if re.search(draft_guard, body) is None:
                problems.append(f"{filename}: unexpected job admission predicate")
            step_map = workflow_steps(body)
            for name, commands in REQUIRED_STEPS.items():
                step = step_map.get(name)
                if step is None:
                    problems.append(f"{filename}: missing executable step {name}")
                    continue
                if re.search(r"(?m)^        if:", step) is not None:
                    problems.append(f"{filename}: conditional/disabled step {name}")
                if re.search(r"(?m)^        run: \|\s*$", step) is None:
                    problems.append(f"{filename}: step {name} is not a shell command block")
                    continue
                executed = {
                    line.strip()
                    for line in step.splitlines()
                    if line.startswith("          ") and not line.strip().startswith("#")
                }
                for command in commands:
                    if command not in executed:
                        problems.append(f"{filename}: missing executed command {command}")
            if re.search(r"(?m)^\s+python scripts/ci_enforcement\.py\s*$", body):
                problems.append("admin-only ci_enforcement.py must not execute in PR workflow")

    try:
        owners = (root / ".github/CODEOWNERS").read_text(encoding="utf-8")
    except OSError:
        owners = ""
    for path in OWNED_PATHS:
        if re.search(rf"(?m)^{re.escape(path)}\s+@\S+", owners) is None:
            problems.append(f"CODEOWNERS missing owned path {path}")

    return problems


def main() -> int:
    issues = validate(Path.cwd())
    for issue in issues:
        print(f"CI_INTEGRITY_FAILED: {issue}")
    if issues:
        return 1
    print("CI_INTEGRITY_FILE_PASS (live admin Ruleset audit still required)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
