"""PPMA bridge contract anti-corruption gate.

Prevents bridge boundary drift. Any bridge contract change must carry an
explicit version movement; destructive changes require a minor bump while
0.x contracts follow semver's minor-as-breaking convention.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

VERSION = Path("bridge/contract/VERSION")


def read_version(ref: str | None = None) -> tuple[int, int, int]:
    if ref:
        value = subprocess.check_output(["git", "show", f"{ref}:{VERSION}"], text=True).strip()
    else:
        value = VERSION.read_text().strip()
    major, minor, patch = value.split(".")
    return int(major), int(minor), int(patch)


def changed_contract() -> bool:
    out = subprocess.check_output(
        ["git", "diff", "--name-only", "origin/main...HEAD"], text=True
    )
    return any(line.startswith("bridge/contract/") for line in out.splitlines())


def changed_breaking_surface() -> bool:
    out = subprocess.check_output(
        ["git", "diff", "--name-only", "origin/main...HEAD"], text=True
    )
    return any(
        line.startswith(("bridge/contract/schema", "bridge/contract/openapi"))
        or line.endswith("bridge.py")
        for line in out.splitlines()
    )


def main() -> int:
    old = read_version("origin/main")
    new = read_version()

    if not changed_contract():
        return 0

    if new <= old:
        raise SystemExit(
            f"bridge contract changed but VERSION stayed {old[0]}.{old[1]}.{old[2]}"
        )

    if changed_breaking_surface() and (new[0], new[1]) <= (old[0], old[1]):
        raise SystemExit(
            "bridge breaking surface changed without major/minor version bump "
            f"({old} -> {new})"
        )

    print(f"bridge contract version {old} -> {new}")
    return 0


if __name__ == "__main__":
    main()
