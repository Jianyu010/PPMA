"""Verify a release tag before publishing the north contract (AGENTS.md §6).

Usage (from release-contracts.yml, tag-triggered):
    python3 contracts/scripts/verify_release.py

Reads the tag from ``GITHUB_REF_NAME`` (expected ``contracts-vX.Y.Z``), checks it against
``contracts/pyproject.toml`` ``project.version``, and requires a *dated* ``## <version>`` section
in ``contracts/CHANGELOG.md`` — a section still marked "unreleased" is rejected. On success it
writes ``release-notes.md`` from that section's body for ``gh release create``.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = ROOT / "contracts" / "pyproject.toml"
CHANGELOG = ROOT / "contracts" / "CHANGELOG.md"
RELEASE_NOTES = ROOT / "release-notes.md"

TAG_PREFIX = "contracts-v"


def read_pyproject_version(path: Path = PYPROJECT) -> str:
    """Read ``project.version`` from the contracts ``pyproject.toml``."""
    with path.open("rb") as fh:
        data: dict[str, Any] = tomllib.load(fh)
    project = data.get("project")
    if not isinstance(project, dict):
        raise ValueError(f"{path} has no [project] table")
    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"{path} has no project.version")
    return version.strip()


def changelog_release_notes(changelog_text: str, version: str) -> str:
    """Return the body of the dated ``## <version>`` section, raising ``ValueError`` otherwise."""
    lines = changelog_text.splitlines()
    start: int | None = None
    for i, line in enumerate(lines):
        if line == f"## {version}" or line.startswith(f"## {version} "):
            start = i
            break
    if start is None:
        raise ValueError(
            f"contracts/CHANGELOG.md has no section for {version}. Add a `## {version}` heading."
        )
    if "unreleased" in lines[start].lower():
        raise ValueError(
            f"contracts/CHANGELOG.md section for {version} is still marked 'unreleased' "
            f"(`{lines[start].strip()}`). Date it before releasing."
        )
    body: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        body.append(line)
    return "\n".join(body).strip() + "\n"


def verify(
    tag: str,
    *,
    pyproject: Path = PYPROJECT,
    changelog: Path = CHANGELOG,
) -> tuple[str, str]:
    """Validate ``tag``; return ``(version, release_notes)`` or raise ``ValueError``."""
    if not tag.startswith(TAG_PREFIX):
        raise ValueError(f"unexpected tag {tag!r}; expected a {TAG_PREFIX}* tag")
    version = tag[len(TAG_PREFIX) :]
    package = read_pyproject_version(pyproject)
    if version != package:
        raise ValueError(f"tag version {version!r} != contracts/pyproject.toml {package!r}")
    return version, changelog_release_notes(changelog.read_text(), version)


def main() -> int:
    """CLI entry point: verify ``GITHUB_REF_NAME`` and write ``release-notes.md``."""
    tag = os.environ.get("GITHUB_REF_NAME", "")
    if not tag:
        print("GITHUB_REF_NAME is not set", file=sys.stderr)
        return 1
    try:
        version, notes = verify(tag)
    except (ValueError, OSError) as exc:
        print(f"release verification failed: {exc}", file=sys.stderr)
        return 1
    RELEASE_NOTES.write_text(notes)
    print(f"releasing {tag} ({version})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
