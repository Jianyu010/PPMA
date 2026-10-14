"""Security checks used by the PPMA anti-corruption gate."""

from __future__ import annotations

import shutil
import subprocess
import sys


def main() -> int:
    bandit = shutil.which("bandit")
    if bandit is None:
        print("bandit is not installed; install dev security tooling")
        return 1

    result = subprocess.run(
        [bandit, "-r", "src", "-c", ".bandit.yaml"],
        check=False,
        text=True,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
