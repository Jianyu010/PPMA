"""Classify changed paths into required PPMA CI gates."""

from __future__ import annotations


PATH_GATES = {
    "contracts/": "contracts-check",
    "scripts/bridge": "anti-corruption-gate",
    "src/": "python-quality-gate",
    ".github/workflows/": "ci-policy-gate",
}


def required_gates(paths: list[str]) -> set[str]:
    result: set[str] = set()
    for path in paths:
        for prefix, gate in PATH_GATES.items():
            if path.startswith(prefix):
                result.add(gate)
    return result


if __name__ == "__main__":
    print(sorted(required_gates([])))
