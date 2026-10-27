"""Breaking-change gate for the north contract (ADR-0003; docs/contract.md "v0, unstable").

Usage:
    uv run python contracts/scripts/breaking.py          # `make contracts-breaking`
    uv run python contracts/scripts/breaking.py --tags-dir DIR   # tier 1 CI, no git (#518)

Compares ``contracts/generated/openapi.json`` against the previous ``contracts-v*`` release (the
highest-version tag reachable from HEAD that does not point at HEAD itself) using
``oasdiff breaking --fail-on ERR`` with the rule levels in ``contracts/oasdiff-levels.txt`` (an
added response enum value is additive, ADR-0024). Exits 0 when there is no previous release to
compare against, when there are no breaking changes, or when a breaking change is accompanied by a
MINOR version bump and a ``CHANGELOG.md`` section (0.x rule, AGENTS.md §6).

``--tags-dir DIR`` reads the tags from files instead of git, for a tree fetched without git
history (``scripts/ci_api.py contract-tags`` writes them): ``merged.txt`` and ``points_at.txt``
(one tag per line, as ``git tag --merged HEAD`` / ``--points-at HEAD`` print them) and
``<tag>.openapi.json`` for the base tag.
"""

from __future__ import annotations

import argparse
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
# oasdiff rule levels that encode the contract's compatibility policy (ADR-0024).
SEVERITY_LEVELS = CONTRACTS / "oasdiff-levels.txt"

TAG_PREFIX = "contracts-v"

OASDIFF_INSTALL = (
    "oasdiff is required to check for contract breaking changes (ADR-0003). Download the\n"
    "release binary for your platform from https://github.com/oasdiff/oasdiff/releases ,\n"
    "unpack it and put `oasdiff` on PATH (on macOS, `brew install oasdiff` also works).\n"
    "This is a missing tool, not a contract break."
)
# No Go package path on purpose: `go install .../cmd/oasdiff@latest` stopped resolving when
# oasdiff moved its main package (#1340), and a module path can move again.

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")

_TAG_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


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


def changelog_section_error(changelog_text: str, version: str) -> str | None:
    """Return a message when the changelog has no ``## <version>`` section, else ``None``.

    An "unreleased" heading is accepted here: the breaking gate only needs the bumped version to
    have a section. Requiring a date is release verification's task (``verify_release.py``).
    """
    if changelog_heading(changelog_text, version) is None:
        return (
            f"contracts/CHANGELOG.md has no section for {version}. Add a "
            f"`## {version}` heading to the changelog."
        )
    return None


def evaluate_breaking_change(
    tag_version: str, new_version: str, changelog_text: str
) -> tuple[bool, str]:
    """Decide whether a detected breaking change is properly released.

    Returns ``(ok, message)``: a breaking change passes only when the version bumps MINOR and the
    changelog has a section for the new version.
    """
    if not minor_bumped(tag_version, new_version):
        return (
            False,
            f"breaking change detected, but version {new_version!r} does not bump MINOR above "
            f"tag {tag_version!r} (0.x rule, AGENTS.md §6). Bump the MINOR version in "
            "contracts/pyproject.toml, or make the change additive so it is non-breaking.",
        )
    error = changelog_section_error(changelog_text, new_version)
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


def _parsed_tag_version(tag: str) -> tuple[int, int, int] | None:
    """Numeric version of a ``contracts-v*`` tag, or ``None`` when not ``MAJOR.MINOR.PATCH``.

    A release tag is strictly ``contracts-vMAJOR.MINOR.PATCH`` (AGENTS.md §6); anything else —
    e.g. a mistyped ``contracts-v0.2`` — is ignored by :func:`select_previous_tag` rather than
    crashing the sort, so a stray tag never blocks the breaking-change gate.
    """
    match = _TAG_VERSION_RE.match(tag[len(TAG_PREFIX) :])
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def select_previous_tag(merged: list[str], points_at: list[str]) -> str | None:
    """Choose the base tag for the breaking-change diff.

    The base is the highest-version ``contracts-v*`` tag reachable from HEAD that does not point
    at HEAD itself. In the release workflow HEAD is the tag being released, so comparing against
    HEAD's own tag would produce an empty diff and let a breaking change ship as a patch;
    excluding it makes the gate compare against the previous release. A ``contracts-v*`` tag whose
    version is not ``MAJOR.MINOR.PATCH`` is skipped with a warning on stderr. Returns ``None`` when
    there is no previous release tag to compare against.
    """
    at_head = set(points_at)
    candidates: list[tuple[tuple[int, int, int], str]] = []
    for tag in merged:
        if not tag.startswith(TAG_PREFIX) or tag in at_head:
            continue
        version = _parsed_tag_version(tag)
        if version is None:
            print(
                f"ignoring malformed {TAG_PREFIX}* tag {tag!r}: expected "
                f"{TAG_PREFIX}MAJOR.MINOR.PATCH",
                file=sys.stderr,
            )
            continue
        candidates.append((version, tag))
    if not candidates:
        return None
    return max(candidates)[1]


def _git_tags() -> tuple[list[str], list[str]] | None:
    """``(merged, points_at)`` from git, or ``None`` (reported) when git cannot list them."""
    merged_run = _run(["git", "tag", "--merged", "HEAD", "--list", "contracts-v*"])
    if merged_run.returncode != 0:
        print("could not list merged contracts-v* tags", file=sys.stderr)
        return None
    merged = merged_run.stdout.split()
    if not merged:
        return [], []
    points_run = _run(["git", "tag", "--points-at", "HEAD"])
    if points_run.returncode != 0:
        print("could not list tags pointing at HEAD", file=sys.stderr)
        return None
    return merged, points_run.stdout.split()


def _git_openapi(tag: str) -> str | None:
    show = _run(["git", "show", f"{tag}:contracts/generated/openapi.json"])
    return show.stdout if show.returncode == 0 else None


def _dir_tags(tags_dir: Path) -> tuple[list[str], list[str]] | None:
    try:
        merged = (tags_dir / "merged.txt").read_text(encoding="utf-8").split()
        points_at = (tags_dir / "points_at.txt").read_text(encoding="utf-8").split()
    except OSError as exc:
        print(f"could not read the tag lists in {tags_dir}: {exc}", file=sys.stderr)
        return None
    return merged, points_at


def _dir_openapi(tags_dir: Path, tag: str) -> str | None:
    try:
        return (tags_dir / f"{tag}.openapi.json").read_text(encoding="utf-8")
    except OSError:
        return None


def main(argv: list[str] | None = None) -> int:
    """Run the gate; ``argv`` are the options (none when called from code)."""
    parser = argparse.ArgumentParser(prog="breaking", description="contract breaking-change gate")
    parser.add_argument("--tags-dir", type=Path, help="read the tags from files, not git")
    args = parser.parse_args([] if argv is None else argv)
    tags_dir: Path | None = args.tags_dir

    tags = _git_tags() if tags_dir is None else _dir_tags(tags_dir)
    if tags is None:
        return 1
    merged, points_at = tags
    if not merged:
        print("no contracts-v* tag yet; skipping breaking-change check")
        return 0

    tag = select_previous_tag(merged, points_at)
    if tag is None:
        print("no previous contracts-v* tag; skipping breaking-change check")
        return 0

    tag_version = tag[len(TAG_PREFIX) :]

    base_openapi = _git_openapi(tag) if tags_dir is None else _dir_openapi(tags_dir, tag)
    if base_openapi is None:
        print(f"could not read {tag}:contracts/generated/openapi.json", file=sys.stderr)
        return 1

    if shutil.which("oasdiff") is None:
        print(OASDIFF_INSTALL, file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "base-openapi.json"
        base.write_text(base_openapi)
        # `--fail-on ERR` exits non-zero only when ERR-level (breaking) changes exist.
        result = subprocess.run(
            [
                "oasdiff",
                "breaking",
                str(base),
                str(OPENAPI),
                "--fail-on",
                "ERR",
                "--severity-levels",
                str(SEVERITY_LEVELS),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    if result.returncode == 0:
        print(f"no breaking changes vs {tag}")
        return 0

    output = (result.stdout + result.stderr).strip()
    # oasdiff uses 1 for detected breaking changes, but 101/102/103 for
    # invalid flags/specs/input globs. A tool failure must not be treated as
    # permission to bump and release a contract.
    if result.returncode != 1:
        print(
            f"oasdiff failed with exit code {result.returncode}; "
            "contract compatibility was not checked",
            file=sys.stderr,
        )
        if output:
            print(output, file=sys.stderr)
        return 1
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
    sys.exit(main(sys.argv[1:]))
