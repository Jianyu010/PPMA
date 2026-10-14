"""Map changed paths to required PPMA validation domains."""

from __future__ import annotations


PATH_POLICIES = {
    "contracts/": {"contracts-check", "contracts-breaking"},
    "scripts/bridge": {"anti-corruption-gate"},
    ".github/workflows/": {"ci-policy-gate"},
    "src/": {"python-quality-gate"},
}


def required_checks_for_paths(paths: list[str]) -> set[str]:
    checks: set[str] = set()
    for path in paths:
        for prefix, required in PATH_POLICIES.items():
            if path.startswith(prefix):
                checks.update(required)
    return checks


if __name__ == "__main__":
    import sys

    print("\n".join(sorted(required_checks_for_paths(sys.argv[1:]))))
