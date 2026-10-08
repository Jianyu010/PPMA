"""Breaking-change gate for the north contract (ADR-0003; docs/contract.md "v0, unstable").

Usage:
    uv run python contracts/scripts/breaking.py          # `make contracts-breaking`

Compares ``contracts/generated/openapi.json`` against the last ``contracts-v*`` tag reachable from
HEAD using ``oasdiff breaking --fail-on ERR``. Exits 0 when there is no tag yet (nothing to compare
against), when there are no breaking changes, or when a breaking change is accompanied by a MINOR
version bump and a ``CHANGELOG.md`` section (0.x rule, AGENTS.md §6).
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
OPENAPI = CONTRACTS / "generated" / "openapi.json"
PYPROJECT = CONTRACTS / "pyproject.toml"
CHANGELOG = CONTRACTS / "CHANGELOG.md"

TAG_PREFIX = "contracts-v"

OASDIFF_INSTALL = (
    "oasdiff is required to check for contract breaking changes (ADR-0003). Install it with:\n"
    "  go install github.com/oasdiff/oasdiff/cmd/oasdiff@latest\n"
    "or download a release binary from https://github.com/oasdiff/oasdiff/releases ."
)

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")


def parse_version(version: str) -> tuple[int, int, int]:
    """Parse a ``major.minor.patch`` version, ignoring any pre-release/build suffix."""
    match = _VERSION_RE.match(version.strip())
    if match is None:
        raise ValueError(f"not a semver: {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def minor_bumped(tag_version: str, new_version: str) -> bool:
    """True when ``new_version`` has a higher MINOR than ``tag_version`` (0.x rule)."""
    return parse_version(new_version)[1] > parse_version(tag_version)[1]


def changelog_heading(changelog_text: str, version: str) -> str | None:
    """Return the ``## <version>`` heading line, or ``None`` when the section is absent."""
    pattern = re.compile(rf"^##\s+{re.escape(version)}(?=\s|$)")
    for line in changelog_text.splitlines():
        if pattern.match(line):
            return line
    return None


def changelog_release_error(changelog_text: str, version: str) -> str | None:
    """Return a message when the changelog has no *dated* section for ``version``, else ``None``.

    A ``## <version>`` heading still marked "unreleased" is rejected: the releaser must date it.
    """
    heading = changelog_heading(changelog_text, version)
    if heading is None:
        return (
            f"contracts/CHANGELOG.md has no section for {version}. Add a "
            f"`## {version}` heading to the changelog."
        )
    if "unreleased" in heading.lower():
        return (
            f"contracts/CHANGELOG.md section for {version} is still marked 'unreleased' "
            f"(`{heading.strip()}`). Date it before releasing."
        )
    return None


def evaluate_breaking_change(
    tag_version: str, new_version: str, changelog_text: str
) -> tuple[bool, str]:
    """Decide whether a detected breaking change is properly released.

    Returns ``(ok, message)``: a breaking change passes only when the version bumps MINOR and the
    changelog has a dated section for the new version.
    """
    if not minor_bumped(tag_version, new_version):
        return (
            False,
            f"breaking change detected, but version {new_version!r} does not bump MINOR above "
            f"tag {tag_version!r} (0.x rule, AGENTS.md §6). Bump the MINOR version in "
            "contracts/pyproject.toml, or make the change additive so it is non-breaking.",
        )
    error = changelog_release_error(changelog_text, new_version)
    if error is not None:
        return (False, error)
    return (
        True,
        f"breaking change accepted: MINOR bumped {tag_version} -> {new_version} with a "
        "CHANGELOG section.",
    )


def read_pyproject_version(path: Path = PYPROJECT) -> str:
    """Read ``project.version`` from ``contracts/pyproject.toml``."""
    with path.open("rb") as fh:
        data: dict[str, Any] = tomllib.load(fh)
    project = data.get("project")
    if not isinstance(project, dict):
        raise ValueError(f"{path} has no [project] table")
    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"{path} has no project.version")
    return version.strip()


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=False)


def main() -> int:
    describe = _run(["git", "describe", "--tags", "--match", "contracts-v*", "--abbrev=0"])
    if describe.returncode != 0:
        print("no contracts-v* tag yet; skipping breaking-change check")
        return 0

    tag = describe.stdout.strip()
    if not tag.startswith(TAG_PREFIX):
        print(f"unexpected tag {tag!r}; expected a {TAG_PREFIX}* tag", file=sys.stderr)
        return 1
    tag_version = tag[len(TAG_PREFIX) :]

    show = _run(["git", "show", f"{tag}:contracts/generated/openapi.json"])
    if show.returncode != 0:
        print(f"could not read {tag}:contracts/generated/openapi.json", file=sys.stderr)
        return 1

    if shutil.which("oasdiff") is None:
        print(OASDIFF_INSTALL, file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "base-openapi.json"
        base.write_text(show.stdout)
        # `--fail-on ERR` exits non-zero only when ERR-level (breaking) changes exist.
        result = subprocess.run(
            ["oasdiff", "breaking", str(base), str(OPENAPI), "--fail-on", "ERR"],
            capture_output=True,
            text=True,
            check=False,
        )
    if result.returncode == 0:
        print(f"no breaking changes vs {tag}")
        return 0

    output = (result.stdout + result.stderr).strip()
    if output:
        print(output, file=sys.stderr)

    version = read_pyproject_version()
    changelog = CHANGELOG.read_text()
    ok, message = evaluate_breaking_change(tag_version, version, changelog)
    if ok:
        print(message)
        return 0
    print(message, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
