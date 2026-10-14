"""Unified Python quality gate entrypoint for PPMA CI.

This is the first lightweight implementation. Heavy checks remain delegated to
project tooling while architecture boundaries are enforced locally.
"""

from __future__ import annotations

import subprocess
import sys


CHECKS = [
    ["uv", "run", "ruff", "check", "src", "tests"],
    ["uv", "run", "python", "scripts/architecture_gate.py"],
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
