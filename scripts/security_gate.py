"""Fail-closed Bandit security scan for the PPMA Python sources.

Bandit is currently run as a version-pinned uv tool because the repository
uv.lock does not yet contain a Bandit development dependency. This pins the
scanner version but not its entire dependency graph; moving it into uv.lock
remains the preferred reproducibility follow-up.
"""

from __future__ import annotations

import subprocess

BANDIT_VERSION = "bandit==1.8.6"


def main() -> int:
    """Run the pinned scanner and propagate any execution or audit failure."""
    try:
        result = subprocess.run(
            ["uvx", "--from", BANDIT_VERSION, "bandit", "-r", "src", "-c", ".bandit.yaml"],
            check=False,
        )
    except OSError as exc:
        print(f"SECURITY_GATE_FAILED: cannot execute pinned Bandit ({exc})")
        return 1
    if result.returncode != 0:
        print(f"SECURITY_GATE_FAILED: Bandit exited {result.returncode}")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
