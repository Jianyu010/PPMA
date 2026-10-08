"""Sync the TypeScript SDK package version with the Python package version (AGENTS.md §6).

Usage:
    uv run python contracts/scripts/sync_ts.py

The TS package version mirrors ``contracts/pyproject.toml``'s ``project.version``; ``npm publish``
reads it, so the release workflow runs this before building.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

CONTRACTS = Path(__file__).resolve().parents[1]
PYPROJECT = CONTRACTS / "pyproject.toml"
TS_PACKAGE = CONTRACTS / "ts" / "package.json"


def _pyproject_version() -> str:
    with PYPROJECT.open("rb") as fh:
        data: dict[str, Any] = tomllib.load(fh)
    project = data.get("project")
    if not isinstance(project, dict):
        raise ValueError(f"{PYPROJECT} has no [project] table")
    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"{PYPROJECT} has no project.version")
    return version.strip()


def main() -> int:
    version = _pyproject_version()
    package: dict[str, Any] = json.loads(TS_PACKAGE.read_text())
    if package.get("version") == version:
        print(f"contracts/ts/package.json already at {version}")
        return 0
    package["version"] = version
    TS_PACKAGE.write_text(json.dumps(package, indent=2) + "\n")
    print(f"contracts/ts/package.json -> {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
