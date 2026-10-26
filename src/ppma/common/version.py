"""PPMA's build version for every ``main`` commit (ADR-0021 Amendments 14 and 15, #1303, #1337).

The patch number belongs to the nightly. A stable release is ``X.Y.0``; each ``main`` commit that
passes the full nightly is tagged ``ppma-vX.Y.(Z+1)`` by the nightly itself; a commit between
tags is a dev build of the next nightly, ``X.Y.(Z+1).devN``. ``X.Y.Z`` comes from the newest
``ppma-vX.Y.Z`` tag (stable or nightly) that is an ancestor of the commit (none before the first,
read as ``0.0.0``, so ``0.0.1.devN``), and ``N`` is the number of merges into ``main`` since that
tag (``git rev-list --first-parent --count ppma-vX.Y.Z..<sha>``: a PR's own commits do not count,
and a stable tag on its release PR's branch counts from the candidate it was cut from); the
tagged commit itself is ``X.Y.Z``. Nobody writes it: no PR names its version,
and computing it twice for one commit gives the same answer (until the nightly tags it). A dev
checkout with local edits is ``…+dirty``; a source with no history PPMA can read is
``<floor>+unknown``, the floor being ``pyproject.toml``'s version. ``compose`` is the one place
the format lives.

Three ways in, one rule:

- ``from_git(root)``: a checkout with its history (a dev checkout, ``PPMA_SOURCE=.``);
- ``from_github(repo, sha, get)``: a commit without its history (the installer's shallow clone,
  CI that fetches no git, #518), walking the compare API's commits, given a ``get`` for its
  responses;
- ``build_version()``: what the running PPMA reports. It reads what the installer recorded
  (``<tool env>/share/ppma/install.json``), then its own checkout's git, then the floor.

Standard library only, so ``scripts/install.sh`` runs this file before PPMA is installed:
``python -I src/ppma/common/version.py --source DIR [--repo R --commit SHA --ref REF]``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from functools import cache
from importlib import metadata
from pathlib import Path
from typing import Any

TAG_PREFIX = "ppma-v"
TAG = re.compile(r"^ppma-v(\d+)\.(\d+)\.(\d+)$")
RELEASE_TAG = re.compile(r"^ppma-v(\d+\.\d+\.\d+)$")
RECORD = Path(sys.prefix) / "share" / "ppma" / "install.json"
"""What ``scripts/install.sh`` installed (channel, ref, version, commit), in the tool env."""
API = "https://api.github.com"
TIMEOUT_S = 10.0

Get = Callable[[str], tuple[Any, dict[str, str]]]
"""A GitHub REST GET: path (``/repos/...``) → (decoded JSON, lower-cased headers); raises on
failure."""


def tag_of(tag: str) -> tuple[int, int, int] | None:
    """``(X, Y, Z)`` of a version tag ``ppma-vX.Y.Z`` (stable or nightly), else ``None``."""
    match = TAG.match(tag)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) if match else None


def compose(base: tuple[int, int, int] | None, count: int, *, dirty: bool = False) -> str:
    """The one place the format lives: ``count`` commits after the tag ``X.Y.Z`` (``base``;
    none before the first tag, read as ``0.0.0``) are a dev build of the next nightly,
    ``X.Y.(Z+1).dev<count>``; the tagged commit itself is ``X.Y.Z``. ``+dirty`` marks a tree
    with local edits. PEP 440 sorts ``0.1.0 < 0.1.1.dev1 < 0.1.1.dev123 < 0.1.1 < 0.1.2.dev1``."""
    major, minor, patch = base or (0, 0, 0)
    tagged = base is not None and count == 0
    built = f"{major}.{minor}.{patch}" if tagged else f"{major}.{minor}.{patch + 1}.dev{count}"
    return built + ("+dirty" if dirty else "")


def next_nightly(base: tuple[int, int, int] | None) -> str:
    """The version a green nightly tags on a commit whose newest ancestor tag is ``base``."""
    major, minor, patch = base or (0, 0, 0)
    return f"{major}.{minor}.{patch + 1}"


def unknown(floor: str | None) -> str:
    """The version of a source whose history is out of reach: the floor, marked ``+unknown``."""
    return f"{(floor or '0.0.0').split('+')[0]}+unknown"


def newest_first(tags: Iterable[str]) -> list[str]:
    """The version tags among ``tags`` (stable and nightly), highest ``X.Y.Z`` first."""
    found = [(base, tag) for tag in tags if (base := tag_of(tag)) is not None]
    return [tag for _, tag in sorted(found, reverse=True)]


def _git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def from_git(root: Path) -> str | None:
    """The build version of ``root``'s checked-out commit, or ``None`` when ``root`` is no git
    checkout of its own (or a shallow one, whose count would be wrong)."""
    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None or Path(top).resolve() != root.resolve():
        return None
    if _git(root, "rev-parse", "--is-shallow-repository") != "false":
        return None
    merged = _git(root, "tag", "--merged", "HEAD", "--list", f"{TAG_PREFIX}*")
    if merged is None:
        return None
    tags = newest_first(merged.split())
    span = f"{tags[0]}..HEAD" if tags else "HEAD"
    count = _git(root, "rev-list", "--first-parent", "--count", span)
    status = _git(root, "status", "--porcelain", "--untracked-files=no")
    if count is None or not count.isdigit() or status is None:
        return None
    return compose(tag_of(tags[0]) if tags else None, int(count), dirty=bool(status))


PAGE = 100
MAX_PAGES = 100
"""At most ``MAX_PAGES`` pages of ``PAGE`` commits are walked: 10,000 commits since a tag."""


def first_parent_count(commits: Iterable[dict[str, Any]], head: str) -> int:
    """How many of ``commits`` (REST commit objects with ``sha`` and ``parents``) lie on
    ``head``'s first-parent chain: ``git rev-list --first-parent --count`` over the same range,
    one per merge into ``main``. The chain ends at the first commit outside ``commits``."""
    first: dict[str, str | None] = {}
    for commit in commits:
        parents = commit.get("parents") or [{}]
        parent = parents[0].get("sha")
        first[str(commit.get("sha"))] = str(parent) if parent else None
    count, at = 0, head
    while count < len(first) and at in first:
        count += 1
        parent = first[at]
        if parent is None:
            break
        at = parent
    return count


def _paged(get: Get, path: str, key: str | None) -> list[dict[str, Any]] | None:
    """Every commit of a paginated list (``key`` when it sits inside an object), or ``None``
    when it runs past ``MAX_PAGES`` full pages (one more page tells a list of exactly that many
    apart from a longer one)."""
    items: list[dict[str, Any]] = []
    sep = "&" if "?" in path else "?"
    for page in range(1, MAX_PAGES + 2):
        data, _ = get(f"{path}{sep}per_page={PAGE}&page={page}")
        batch = list(data.get(key) or [] if key else data or [])
        if page > MAX_PAGES:
            return None if batch else items
        items += batch
        if len(batch) < PAGE:
            return items
    return None


def _head(commits: list[dict[str, Any]], sha: str) -> str | None:
    """The full sha of ``sha`` (full or abbreviated) among ``commits``, else ``None``."""
    return next((str(c["sha"]) for c in commits if str(c.get("sha") or "").startswith(sha)), None)


def from_github(repo: str, sha: str, get: Get, tags: Iterable[str] | None = None) -> str | None:
    """The build version of commit ``sha`` of ``repo`` through the REST API, or ``None``.

    ``N`` walks the first parents of ``sha`` through the compare API's commits from the newest
    version tag that is an ancestor (status ``ahead`` or ``identical``); before any tag, through
    every commit ``sha`` reaches. A list that is not complete (fewer commits than the compare's
    ``total_commits``, or without ``sha``) gives ``None``, never a short count. ``tags``
    defaults to the repository's ``ppma-v*`` tags.
    """
    try:
        if tags is None:
            refs, _ = get(f"/repos/{repo}/git/matching-refs/tags/{TAG_PREFIX}")
            tags = [str(ref["ref"]).removeprefix("refs/tags/") for ref in refs or []]
        for tag in newest_first(tags):
            compared, _ = get(f"/repos/{repo}/compare/{tag}...{sha}?per_page=1")
            if compared.get("status") == "identical":
                return compose(tag_of(tag), 0)
            if compared.get("status") == "ahead":
                commits = _paged(get, f"/repos/{repo}/compare/{tag}...{sha}", "commits")
                total = compared.get("total_commits", compared.get("ahead_by"))
                if commits is None or total is None or len(commits) != int(total):
                    return None
                head = _head(commits, sha)
                return (
                    None
                    if head is None
                    else compose(tag_of(tag), first_parent_count(commits, head))
                )
        listed = _paged(get, f"/repos/{repo}/commits?sha={sha}", None)
        head = _head(listed or [], sha)
        if listed is None or head is None:
            return None
        return compose(None, first_parent_count(listed, head))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return None


def floor_of(pyproject: Path) -> str | None:
    """``[project] version`` of a ``pyproject.toml`` (the stable floor), or ``None``.

    Parsed as TOML, not searched: another table's ``version`` (a tool's, a lock's) is never the
    project's, and a dynamic version has no floor to read (#1269 F4).
    """
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return None
    project = data.get("project")
    version = project.get("version") if isinstance(project, dict) else None
    return version if isinstance(version, str) and version else None


def _installed() -> str | None:
    try:
        return metadata.version("ppma")
    except metadata.PackageNotFoundError:
        return None


def _recorded(record: Path) -> str | None:
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) and version else None


def install_record(record: Path | None = None) -> dict[str, str | None] | None:
    """What ``scripts/install.sh`` recorded (``channel``, ``ref``, ``version``, ``commit``), or
    ``None`` for a PPMA it did not install (a dev checkout, a CI run) or a record naming none."""
    try:
        data = json.loads((record or RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    recorded = {
        key: value if isinstance(value := data.get(key), str) and value else None
        for key in ("channel", "ref", "version", "commit")
    }
    return recorded if any(recorded.values()) else None


def _checkout() -> Path | None:
    """The checkout this module runs from (``src/ppma/common/`` → the repository), if any."""
    root = Path(__file__).resolve().parents[3]
    return root if (root / "pyproject.toml").is_file() and (root / ".git").exists() else None


@cache
def build_version() -> str:
    """The running PPMA's build version: the installer's record, else its checkout's git, else
    the installed floor ``+unknown``. Computed once per process."""
    recorded = _recorded(RECORD)
    if recorded is not None:
        return recorded
    root = _checkout()
    from_checkout = from_git(root) if root is not None else None
    if from_checkout is not None:
        return from_checkout
    floor = _installed() or (floor_of(root / "pyproject.toml") if root is not None else None)
    return unknown(floor)


@cache
def build_commit() -> str | None:
    """The running PPMA's full commit: the installer's record, else its checkout's ``HEAD``,
    else ``None``. Computed once per process."""
    recorded = install_record()
    if recorded is not None and recorded["commit"]:
        return recorded["commit"]
    root = _checkout()
    return _git(root, "rev-parse", "HEAD") if root is not None else None


def _token() -> str | None:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        return token
    try:
        done = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, timeout=TIMEOUT_S, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip() or None


def github_get(token: str | None) -> Get:  # pragma: no cover - network, used by the CLI only
    """A ``Get`` over ``urllib`` (the system proxy from the environment), ``token`` optional."""

    def get(path: str) -> tuple[Any, dict[str, str]]:
        request = urllib.request.Request(API + path)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                headers = {key.lower(): value for key, value in response.headers.items()}
                return json.loads(response.read().decode("utf-8")), headers
        except urllib.error.URLError as error:
            raise OSError(str(error)) from error

    return get


def resolve(
    source: Path | None,
    *,
    repo: str | None = None,
    commit: str | None = None,
    ref: str | None = None,
    get: Get | None = None,
) -> str:
    """The build version of an install source: a release tag's own version, else git, else the
    API for ``commit``, else the floor ``+unknown``."""
    release = RELEASE_TAG.match(ref or "")
    if release:
        return release.group(1)
    found = from_git(source) if source is not None else None
    if found is None and repo and commit:
        found = from_github(repo, commit, get or github_get(_token()))
    if found is not None:
        return found
    return unknown(floor_of(source / "pyproject.toml") if source is not None else None)


def main(argv: list[str] | None = None) -> int:
    """Print the build version of an install source (``scripts/install.sh``) or of this PPMA."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--source", type=Path, help="A PPMA source tree (default: this PPMA).")
    parser.add_argument("--repo", help="owner/name on GitHub, for a source without history.")
    parser.add_argument("--commit", help="The source's commit, for the compare API.")
    parser.add_argument("--ref", help="The ref installed (a ppma-vX.Y.Z tag is its own version).")
    args = parser.parse_args(argv)
    if args.source is None and not (args.repo and args.commit):
        print(build_version())
    else:
        print(resolve(args.source, repo=args.repo, commit=args.commit, ref=args.ref))
    return 0


if __name__ == "__main__":
    sys.exit(main())
