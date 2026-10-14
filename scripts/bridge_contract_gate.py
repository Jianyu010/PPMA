"""PPMA bridge contract anti-corruption gate.

Fails when a bridge contract breaking change is introduced without an explicit
semantic version bump.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

VERSION = Path("bridge/contract/VERSION")


def read_version(ref: str | None = None) -> tuple[int, int, int]:
    path = VERSION if ref is None else None
    if ref:
        value = subprocess.check_output(
            ["git", "show", f"{ref}:{VERSION}"], text=True
        ).strip()
    else:
        value = path.read_text().strip()
    major, minor, patch = value.split(".")
    return int(major), int(minor), int(patch)


def changed_contract() -> bool:
    out = subprocess.check_output(
        ["git", "diff", "--name-only", "origin/main...HEAD"], text=True
    )
    return any(line.startswith("bridge/contract/") for line in out.splitlines())


def main() -> int:
    old = read_version("origin/main")
    new = read_version()

    if not changed_contract():
        return 0

    # First implementation: contract touching PRs must move at least patch.
    # Future schema diff can classify true breaking changes.
    if new <= old:
        raise SystemExit(
            f"bridge contract changed but VERSION stayed {old[0]}.{old[1]}.{old[2]}"
        )

    print(f"bridge contract version {old} -> {new}")
    return 0


if __name__ == "__main__":
    main()
