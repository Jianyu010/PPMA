"""Verify Bridge CI and scenarios share an immutable health-suite pin.

The trusted scenario gate checks out ci/suite.ref and runs the actual suite.
This fast PR gate protects pin consistency; it is not cross-repo conformance.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

BRIDGE_PIN = Path("ci/bridge-sync.ref")
SCENARIO_PIN = Path("ci/suite.ref")
COMMIT_SHA = re.compile(r"[0-9a-f]{40}\Z")


def validate_pins(bridge_pin: str, scenario_pin: str, expected: str | None = None) -> list[str]:
    """Reject placeholders, mutable refs, diverging pins and env mismatches."""
    errors: list[str] = []
    if COMMIT_SHA.fullmatch(bridge_pin) is None:
        errors.append("ci/bridge-sync.ref must contain an immutable 40-hex commit SHA")
    if COMMIT_SHA.fullmatch(scenario_pin) is None:
        errors.append("ci/suite.ref must contain an immutable 40-hex commit SHA")
    if bridge_pin != scenario_pin:
        errors.append("bridge-sync ref differs from the scenario suite ref")
    if expected is not None and expected != bridge_pin:
        errors.append("configured PPMA_HEALTH_SUITE_REF differs from pinned suite ref")
    return errors


def main() -> int:
    try:
        bridge_pin = BRIDGE_PIN.read_text(encoding="utf-8").strip()
        scenario_pin = SCENARIO_PIN.read_text(encoding="utf-8").strip()
    except OSError as exc:
        print(f"BRIDGE_SYNC_FAILED: missing pinned reference ({exc})")
        return 1

    errors = validate_pins(
        bridge_pin,
        scenario_pin,
        expected=os.environ.get("PPMA_HEALTH_SUITE_REF"),
    )
    if errors:
        for error in errors:
            print(f"BRIDGE_SYNC_FAILED: {error}")
        return 1

    print(f"BRIDGE_SYNC_PIN_OK: {bridge_pin}")
    print("Cross-repository conformance still requires the trusted scenario gate.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
