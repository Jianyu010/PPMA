"""Validate CI owned files do not silently weaken merge protection.

This is a lightweight anti-corruption check for the CI control plane.
It intentionally validates invariants instead of depending on GitHub APIs.
"""

from __future__ import annotations

from pathlib import Path


REQUIRED_WORKFLOW_MARKERS = {
    "anti-corruption-gate.yml": [
        "Contract ownership and generated drift",
        "Bridge contract compatibility",
        "Python static architecture gate",
    ],
}

REQUIRED_POLICY_MARKERS = {
    ".github/rulesets/ppma-main.json": [
        "required_status_checks",
        "bypass_actors",
    ],
}


def _missing_markers(path: Path, markers: list[str]) -> list[str]:
    if not path.exists():
        return markers
    text = path.read_text(encoding="utf-8")
    return [marker for marker in markers if marker not in text]


def validate(root: Path) -> list[str]:
    failures: list[str] = []
    for rel, markers in REQUIRED_WORKFLOW_MARKERS.items():
        failures.extend(
            f"{rel}: missing {item}"
            for item in _missing_markers(root / ".github/workflows" / rel, markers)
        )
    for rel, markers in REQUIRED_POLICY_MARKERS.items():
        failures.extend(
            f"{rel}: missing {item}"
            for item in _missing_markers(root / rel, markers)
        )
    return failures


if __name__ == "__main__":
    errors = validate(Path.cwd())
    if errors:
        print("CI_INTEGRITY_FAILED")
        print("\n".join(errors))
        raise SystemExit(1)
    print("CI_INTEGRITY_PASS")
