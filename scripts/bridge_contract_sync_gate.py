"""Validate PPMA bridge contract references remain synchronized with partner repos.

The gate requires an explicit synchronization reference in CI. Missing partner
configuration is a configuration error, not a successful compatibility check.
"""

from __future__ import annotations

import os
from pathlib import Path

PIN = Path("ci/bridge-sync.ref")


def main() -> int:
    expected = os.environ.get("PPMA_HEALTH_SUITE_REF")
    if not expected:
        if os.environ.get("CI") == "true":
            raise SystemExit(
                "PPMA_HEALTH_SUITE_REF is required in CI for bridge contract sync gate"
            )
        print("PPMA_HEALTH_SUITE_REF not configured; local run skipped")
        return 0

    if not PIN.exists():
        raise SystemExit("missing ci/bridge-sync.ref")

    actual = PIN.read_text().strip()
    if actual != expected:
        raise SystemExit(
            f"bridge contract sync mismatch: PPMA={actual}, health-suite={expected}"
        )

    print(f"bridge contract sync ok: {actual}")
    return 0


if __name__ == "__main__":
    main()
