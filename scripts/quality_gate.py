"""Unified Python quality gate entrypoint for PPMA CI.

Runs code quality, architecture, type, dependency, and security checks before merge.
"""

from __future__ import annotations

import subprocess


CHECKS = [
    ["uv", "run", "ruff", "check", "src", "tests"],
    ["uv", "run", "python", "scripts/architecture_gate.py"],
    ["uv", "run", "mypy"],
    ["uv", "run", "lint-imports"],
    ["uv", "run", "python", "scripts/security_gate.py"],
]


def main() -> int:
    for command in CHECKS:
        print("+", " ".join(command))
        result = subprocess.run(command, check=False)
        if result.returncode != 0:
            print("QUALITY_GATE_FAILED")
            return result.returncode
    print("QUALITY_GATE_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
