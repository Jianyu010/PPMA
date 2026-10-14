"""Validate PPMA bridge contract references remain synchronized with partner repos.

The gate is intentionally lightweight: it validates explicit pins instead of
silently cloning another repository during CI.
"""

from __future__ import annotations

import os
from pathlib import Path


PIN = Path("ci/bridge-sync.ref")


def main() -> int:
    expected = os.environ.get("PPMA_HEALTH_SUITE_REF")
    if not expected:
        print("PPMA_HEALTH_SUITE_REF not configured; explicit sync check skipped")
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
