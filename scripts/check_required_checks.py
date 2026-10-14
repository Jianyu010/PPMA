"""Validate required CI checks are present in repository policy files.

This is a lightweight anti-corruption guard. It prevents accidental removal
of critical merge gates from checked-in CI policy definitions.
"""

from __future__ import annotations

from pathlib import Path


REQUIRED_CHECKS = {
    "anti-corruption-gate",
    "check",
    "hygiene",
    "merge-gate",
}


def main() -> int:
    workflow_dir = Path(".github/workflows")
    if not workflow_dir.exists():
        print("missing workflow directory")
        return 1

    content = "\n".join(
        p.read_text(encoding="utf-8")
        for p in workflow_dir.glob("*.yml")
    )

    missing = [name for name in REQUIRED_CHECKS if name not in content]
    if missing:
        print("missing required checks:", ", ".join(sorted(missing)))
        return 1

    print("required check policy PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
