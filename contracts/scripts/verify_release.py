"""Verify a release before publishing the north contract (AGENTS.md §6).

Usage (from release-contracts.yml, on ``main``; ADR-0021 Amendment 3 point 4, #443):
    python3 contracts/scripts/verify_release.py --plan

``--plan`` decides whether ``main``'s head owes a release: the tag is ``contracts-v<version>``
from ``contracts/pyproject.toml``. A version that already has its tag owes nothing; a version
not newer than the newest ``contracts-v*`` tag is an error; otherwise the release is verified as
below. It writes ``release=true|false`` and ``tag=...`` to ``GITHUB_OUTPUT``.

Without ``--plan`` it reads the tag from ``GITHUB_REF_NAME`` (expected ``contracts-vX.Y.Z``).

Either way the tag version must equal ``contracts/pyproject.toml`` ``project.version`` and
``contracts/CHANGELOG.md`` must have a *dated* ``## <version>`` section — a section still marked
"unreleased" is rejected. On success it writes ``release-notes.md`` from that section's body for
``gh release create``.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tomllib
from collections.abc import Iterable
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


def parse_version(version: str) -> tuple[int, int, int]:
    """``X.Y.Z`` as integers, raising ``ValueError`` for anything else."""
    parts = version.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError(f"version {version!r} is not X.Y.Z")
    return int(parts[0]), int(parts[1]), int(parts[2])


def plan(
    tags: Iterable[str],
    *,
    pyproject: Path = PYPROJECT,
    changelog: Path = CHANGELOG,
) -> tuple[str, str] | None:
    """The release ``main``'s head owes: ``(tag, release_notes)``, or ``None`` when its version
    is already tagged. Raises ``ValueError`` when the version is not newer than the newest tag,
    or when the release does not verify."""
    tags = set(tags)
    version = read_pyproject_version(pyproject)
    tag = TAG_PREFIX + version
    if tag in tags:
        return None
    released = []
    for existing in tags:
        try:
            released.append(parse_version(existing.removeprefix(TAG_PREFIX)))
        except ValueError:
            continue  # not a release tag this script made (e.g. a pre-release name)
    if released and parse_version(version) <= max(released):
        newest = ".".join(str(n) for n in max(released))
        raise ValueError(
            f"contracts/pyproject.toml version {version} is not newer than the newest release "
            f"{TAG_PREFIX}{newest}"
        )
    return tag, verify(tag, pyproject=pyproject, changelog=changelog)[1]


def release_tags(root: Path = ROOT) -> list[str]:
    """The ``contracts-v*`` tags of the checkout (needs a checkout with tags fetched)."""
    out = subprocess.run(
        ["git", "tag", "--list", f"{TAG_PREFIX}*"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def _output(name: str, value: str) -> None:
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")
    print(f"{name}={value}")


def main_plan() -> int:
    """``--plan``: decide whether ``main``'s head owes a release; write the notes if it does."""
    try:
        owed = plan(release_tags())
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"release verification failed: {exc}", file=sys.stderr)
        return 1
    if owed is None:
        print(f"{TAG_PREFIX}{read_pyproject_version()} is already released; nothing to do")
        _output("release", "false")
        return 0
    tag, notes = owed
    RELEASE_NOTES.write_text(notes)
    _output("release", "true")
    _output("tag", tag)
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: ``--plan``, or verify ``GITHUB_REF_NAME``; writes ``release-notes.md``."""
    parser = argparse.ArgumentParser(prog="verify_release", description="verify a release")
    parser.add_argument("--plan", action="store_true", help="decide from main's head (#443)")
    if parser.parse_args(argv).plan:
        return main_plan()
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
