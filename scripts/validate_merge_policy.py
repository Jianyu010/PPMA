"""Validate PPMA merge policy invariants.

This guard keeps required CI checks and merge controls from silently
weakening during repository evolution.
"""

from __future__ import annotations

import sys


REQUIRED_CHECKS = {
    "check",
    "hygiene",
    "anti-corruption-gate",
    "merge-gate",
}


def validate_required_checks(configured: set[str]) -> list[str]:
    return sorted(REQUIRED_CHECKS - configured)


def main() -> int:
    # Ruleset APIs are environment-specific.  The first version supports
    # validating a supplied comma-separated list for CI usage.
    raw = __import__("os").environ.get("PPMA_REQUIRED_CHECKS", "")
    configured = {item.strip() for item in raw.split(",") if item.strip()}
    missing = validate_required_checks(configured)
    if missing:
        print("MERGE_POLICY_FAILED")
        print("missing required checks:", ", ".join(missing))
        return 1
    print("MERGE_POLICY_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
