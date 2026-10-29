"""Backports of a merged fix onto a stable release branch (ADR-0021 Amendment 4 point 5, #527).

A fix always merges to `main` first, so its Issue closes there. A person then adds the label
`backport-X.Y` to that merged PR, and this job cherry-picks it onto `release/X.Y` — created from
the newest `ppma-vX.Y.Z` the first time that line needs a patch — and opens a backport PR whose
second commit bumps the patch version. A cherry-pick that conflicts opens **no** PR: the original
PR gets one comment naming the paths, and a person resolves it by hand.

Nothing here merges. `scripts/ci_gate.py` refuses a non-`main` base ("targets a non-default
branch; tier 1 only"), so the backport PR takes tier 1 from `ci.yml` and a person merges it. The
tag follows from `main`, not from that push: a push to `release/X.Y` starts no workflow that
`main`'s code can run (GitHub runs the workflow file of the pushed commit, and the runner hook
admits `refs/heads/main` only), so `publish` runs on a schedule from `main`, finds each
`release/X.Y` whose head is the merge commit of a merged backport PR, tags `ppma-vX.Y.(Z+1)` there
and publishes the GitHub Release. A head no merged PR produced is never tagged.

The ADR also asks for the live tests on the backport head. They cannot run there: `nightly.yml`'s
`live` job checks out `main`'s code only and spends model calls behind the gateway secrets, so the
backport PR carries tier 1 and the upgrade test from `ppma-vX.Y.Z`, and the gap is stated in the
PR body (#527).

GitHub has no cherry-pick API, so the three-way merge is done here: one region merge per file over
the trees the API returns, and the commits are written through the Git Data API. No git checkout
and no network git — git to github.com stalls on hp-laptop (#518).

Standard library only. The merge and the naming are pure functions, tested without GitHub.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import os
import re
import sys
import urllib.error
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from scripts import ci_upgrade
from scripts.ci_gate import API, GitHub
from scripts.ci_release import (
    LOCAL,
    TAG_PREFIX,
    Release,
    add_section,
    project_version,
    set_lock_version,
    set_version,
)

ISSUE = "#527"
LABEL = "backport-"
PATTERN = re.compile(r"^backport-(\d+)\.(\d+)$")
TAG = re.compile(r"^ppma-v(\d+)\.(\d+)\.(\d+)$")
BRANCH = re.compile(r"^release/(\d+)\.(\d+)$")
RELEASE_BRANCH = "release/{line}"
BACKPORT_BRANCH = "backport/{line}/pr-{number}"
CONFLICT_MARK = "<!-- ci-backport:conflict -->"
PREFIX = "chore(backport): "

Upgrade = Callable[[str | None, str, str], ci_upgrade.Result]


def line_of(labels: list[str] | set[str]) -> str | None:
    """The release line a merged PR is labelled for (`"1.2"`), or `None`.

    The smallest numbered label wins when a PR carries more than one, so the answer never
    depends on the order GitHub lists labels in.
    """
    found = sorted(
        (int(m.group(1)), int(m.group(2))) for m in map(PATTERN.match, labels) if m is not None
    )
    return f"{found[0][0]}.{found[0][1]}" if found else None


def newest_on_line(tags: dict[str, str], line: str) -> tuple[str, str] | None:
    """The newest `ppma-vX.Y.Z` on `line`, and the commit it names."""
    best: tuple[tuple[int, int, int], str, str] | None = None
    for name, sha in tags.items():
        match = TAG.match(name)
        if match is None or f"{match.group(1)}.{match.group(2)}" != line:
            continue
        version = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if best is None or version > best[0]:
            best = (version, name, sha)
    return None if best is None else (best[1], best[2])


def next_patch(tag: str) -> str:
    """`ppma-vX.Y.Z` → `X.Y.(Z+1)`: the version a backport releases."""
    match = TAG.match(tag)
    if match is None:
        raise ValueError(f"{tag} is not a ppma-vX.Y.Z tag")
    return f"{match.group(1)}.{match.group(2)}.{int(match.group(3)) + 1}"


def release_branch(line: str) -> str:
    return RELEASE_BRANCH.format(line=line)


def backport_branch(line: str, number: int) -> str:
    return BACKPORT_BRANCH.format(line=line, number=number)


# ---------------------------------------------------------------- the merge


def _regions(base: list[str], side: list[str]) -> list[tuple[int, int, list[str]]]:
    """What `side` changes in `base`: (start, end, replacement lines), base indices."""
    matcher = difflib.SequenceMatcher(None, base, side, autojunk=False)
    return [
        (i1, i2, side[j1:j2]) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal"
    ]


def merge_regions(base: list[str], ours: list[str], theirs: list[str]) -> list[str] | None:
    """`theirs` applied to `ours`, over `base`: the three-way line merge.

    A region changed on one side only takes that side; changed on both sides to the same lines
    takes them once; changed on both sides differently is a conflict (`None`) — the ADR's "no PR,
    comment on the original". Conservative on purpose: missing a merge git would make is a person
    resolving it by hand, and a wrong one is a stable release with the wrong code in it.
    """
    mine, yours = _regions(base, ours), _regions(base, theirs)
    if not mine:
        return list(theirs)
    if not yours:
        return list(ours)
    merged: list[str] = []
    index = 0  # the next base line still to copy
    a = b = 0
    while a < len(mine) or b < len(yours):
        if a < len(mine) and b < len(yours):
            here, there = mine[a], yours[b]
            if here[0] < there[1] and there[0] < here[1]:
                if here != there:
                    return None  # both sides changed the same lines, differently
                start, end, lines = here
                a += 1
                b += 1
            elif here[1] <= there[0]:
                start, end, lines = here
                a += 1
            else:
                start, end, lines = there
                b += 1
        elif a < len(mine):
            start, end, lines = mine[a]
            a += 1
        else:
            start, end, lines = yours[b]
            b += 1
        if start < index:  # a region behind one already taken: the order broke, so refuse
            return None
        merged.extend(base[index:start])
        merged.extend(lines)
        index = end
    merged.extend(base[index:])
    return merged


def merge_text(ours: bytes, base: bytes, theirs: bytes) -> bytes | None:
    """One path's three-way merge over its lines; `None` is a conflict."""
    try:
        decoded = [part.decode("utf-8") for part in (ours, base, theirs)]
    except UnicodeDecodeError:
        return None  # binary: only the fast paths `merge_file` tries first can decide it
    parts = [text.splitlines(keepends=True) for text in decoded]
    merged = merge_regions(*parts)
    return None if merged is None else "".join(merged).encode("utf-8")


class _Conflict:
    """The three-way merge disagreed (distinct from a deletion, which is `None`)."""

    def __repr__(self) -> str:  # pragma: no cover - a debugging aid
        return "CONFLICT"


_CONFLICT = _Conflict()


def merge_file(
    ours: bytes | None, base: bytes | None, theirs: bytes | None
) -> bytes | _Conflict | None:
    """What a path that is `ours` becomes when `base → theirs` is replayed onto it.

    `None` is a deletion, `_CONFLICT` is a conflict, bytes is the merged content.
    """
    if theirs is None:  # the PR deletes the path
        return None if ours in (None, base) else _CONFLICT
    if base is None:  # the PR adds the path
        return theirs if ours in (None, theirs) else _CONFLICT
    if ours is None:  # the release branch already deleted it
        return _CONFLICT
    if ours == base:
        return theirs
    if ours == theirs:
        return ours
    merged = merge_text(ours, base, theirs)
    return _CONFLICT if merged is None else merged  # `None` from the merge is a conflict


class Tree:
    """One commit's paths: `path -> (mode, blob sha)`, from a recursive tree listing."""

    def __init__(self, paths: dict[str, tuple[str, str]]) -> None:
        self.paths = paths

    def entry(self, path: str) -> tuple[str, str] | None:
        return self.paths.get(path)

    def changed(self, other: Tree) -> dict[str, tuple[str, str] | None]:
        """`path -> its entry here`, for every path whose blob or mode differs from `other`."""
        return {
            path: self.paths.get(path)
            for path in set(self.paths) | set(other.paths)
            if self.paths.get(path) != other.paths.get(path)
        }


class Backport:
    """The API calls of both commands, on one repository."""

    def __init__(self, gh: GitHub) -> None:
        self.gh = gh
        self.rel = Release(gh)

    def tree(self, ref: str) -> Tree:
        data = self.gh.call("GET", f"/git/trees/{ref}?recursive=1") or {}
        if data.get("truncated"):
            raise ValueError(f"the tree of {ref[:12]} is truncated; refusing to merge blind")
        return Tree(
            {
                str(entry["path"]): (str(entry.get("mode") or "100644"), str(entry["sha"]))
                for entry in data.get("tree") or []
                if entry.get("type") == "blob"
            }
        )

    def content(self, sha: str) -> bytes:
        data = self.gh.call("GET", f"/git/blobs/{sha}") or {}
        if data.get("encoding") != "base64":
            raise ValueError(f"blob {sha[:12]} is not base64")
        return base64.b64decode(str(data.get("content") or ""))

    def merged(
        self, target: Tree, base: Tree, head: Tree, changes: dict[str, tuple[str, str] | None]
    ) -> tuple[dict[str, tuple[bytes | None, str]], list[str]]:
        """`base → head` replayed onto `target`: (path -> (content or None, mode), conflicts)."""
        files: dict[str, tuple[bytes | None, str]] = {}
        conflicts: list[str] = []
        for path, entry in sorted(changes.items()):
            theirs = self.content(entry[1]) if entry is not None else None
            here = target.entry(path)
            ours = self.content(here[1]) if here is not None else None
            reference = base.entry(path)
            over = self.content(reference[1]) if reference is not None else None
            result = merge_file(ours, over, theirs)
            if isinstance(result, _Conflict):
                conflicts.append(path)
            elif result != ours:
                files[path] = (result, (here or entry or ("100644", ""))[0])
        return files, conflicts

    def commit(self, parent: str, files: dict[str, tuple[bytes | None, str]], message: str) -> str:
        """A commit on `parent` that sets `files` (a `None` content deletes the path).

        `Release.commit` writes utf-8 text only; a cherry-pick also deletes paths and carries
        binary ones, so the blob upload is spelled out here.
        """
        tree = self.gh.call("GET", f"/git/commits/{parent}")["tree"]["sha"]
        entries = []
        for path, (content, mode) in sorted(files.items()):
            if content is None:
                entries.append({"path": path, "mode": mode, "type": "blob", "sha": None})
                continue
            try:
                body = {"content": content.decode("utf-8"), "encoding": "utf-8"}
            except UnicodeDecodeError:
                body = {"content": base64.b64encode(content).decode("ascii"), "encoding": "base64"}
            blob = self.gh.call("POST", "/git/blobs", body)
            entries.append({"path": path, "mode": mode, "type": "blob", "sha": blob["sha"]})
        made_tree = self.gh.call("POST", "/git/trees", {"base_tree": tree, "tree": entries})
        made = self.gh.call(
            "POST",
            "/git/commits",
            {"message": message, "tree": made_tree["sha"], "parents": [parent]},
        )
        return str(made["sha"])

    def branch(self, name: str) -> str | None:
        """The commit `name` points at (`None` when the branch does not exist)."""
        refs = self.gh.call("GET", f"/git/matching-refs/heads/{name}") or []
        for ref in refs:
            if str(ref.get("ref")) == f"refs/heads/{name}":
                return str((ref.get("object") or {}).get("sha") or "") or None
        return None

    def point(self, name: str, sha: str) -> None:
        """Create `name` at `sha`, or move an existing one there."""
        if self.branch(name) is None:
            self.gh.call("POST", "/git/refs", {"ref": f"refs/heads/{name}", "sha": sha})
            return
        self.gh.call("PATCH", f"/git/refs/heads/{name}", {"sha": sha, "force": True})

    def open_backport(self, line: str, number: int) -> dict[str, Any] | None:
        """The backport PR for `number` on `line`, if one is already open."""
        name = backport_branch(line, number)
        for pull in self.gh.pages(f"/pulls?state=open&head={self.gh.repo}:{name}"):
            return pull
        return None

    def claimed(self, branch: str) -> list[int]:
        """The PRs already open against `branch` from a backport branch."""
        return [
            int(pull["number"])
            for pull in self.gh.pages(f"/pulls?state=open&base={branch}")
            if str((pull.get("head") or {}).get("ref") or "").startswith("backport/")
        ]

    def release_branches(self) -> dict[str, str]:
        """Every `release/X.Y` branch and the head a merge left on it."""
        refs = self.gh.call("GET", "/git/matching-refs/heads/release/") or []
        found: dict[str, str] = {}
        for ref in refs:
            name = str(ref.get("ref") or "").removeprefix("refs/heads/")
            sha = str((ref.get("object") or {}).get("sha") or "")
            if BRANCH.fullmatch(name) and sha:
                found[name] = sha
        return found

    def merged_into(self, branch: str, tip: str) -> dict[str, Any] | None:
        """The merged backport PR whose merge advanced `branch` to `tip`, or `None`.

        A person merges the backport PR and GitHub moves `branch` to that PR's merge commit, so a
        head that no merged PR produced is not a release: nothing tags it.
        """
        for pull in self.gh.pages(f"/pulls?state=closed&base={branch}"):
            if pull.get("merged_at") and str(pull.get("merge_commit_sha") or "") == tip:
                return pull
        return None

    def note(self, number: int, text: str) -> None:
        """Tell the original PR why no backport PR was opened, once per reason."""
        try:
            bodies = [str(c.get("body") or "") for c in self.gh.pages(f"/issues/{number}/comments")]
            if any(CONFLICT_MARK in body for body in bodies):
                return
            self.gh.comment(number, f"{CONFLICT_MARK}\n{text}")
        except (urllib.error.URLError, ValueError, KeyError, TypeError) as exc:
            print(f"backport: the comment on #{number} failed: {exc}")


def body(number: int, line: str, tag: str, version: str, evidence: str) -> str:
    """The backport PR's description."""
    return (
        f"Part of {ISSUE}\n\n"
        f"Backports #{number} onto `{release_branch(line)}` (ADR-0021 Amendment 4 point 5) and "
        f"bumps the patch to `{version}`: the cherry-picked commit, then one commit that sets "
        "the version and dates its CHANGELOG section.\n\n"
        "Nothing merges this automatically — `ci_gate.py` gives a PR against a non-`main` base "
        "tier 1 only. A person merges it, and the half-hourly scheduled run tags "
        f"`{TAG_PREFIX}{version}` at the merge head and publishes the Release.\n\n"
        "The live tests are **not** part of this evidence: `nightly.yml`'s `live` job checks out "
        "`main`'s code only and spends model calls behind the gateway secrets, so there is no lane "
        "that can run them on a release branch (#527).\n\n"
        f"### Evidence\n\n{evidence}\n"
    )


def prepare(rel: Backport, number: int, *, dry_run: bool, upgrade: Upgrade) -> str:
    """Cherry-pick a merged PR onto its release line and open the backport PR."""
    pull = rel.gh.call("GET", f"/pulls/{number}") or {}
    if not pull.get("merged_at"):
        return f"prepare: #{number} is not merged; a backport follows a merged fix"
    line = line_of({str(label.get("name")) for label in pull.get("labels") or []})
    if line is None:
        return f"prepare: #{number} has no `{LABEL}X.Y` label"
    merge = str(pull.get("merge_commit_sha") or "")
    if not merge:
        return f"prepare: #{number} has no merge commit"
    already = rel.open_backport(line, number)
    if already is not None:
        return f"prepare: #{number} already has backport PR #{already.get('number')} open"
    tags = rel.rel.tags()
    newest = newest_on_line(tags, line)
    if newest is None:
        rel.note(
            number,
            f"No `{TAG_PREFIX}{line}.Z` tag exists, so there is no release branch to backport "
            "onto. The fix reaches the next stable release through `main`.",
        )
        return f"prepare: no `{TAG_PREFIX}{line}.*` tag to backport onto"
    tag, tag_sha = newest
    version = next_patch(tag)
    branch = release_branch(line)
    if f"{TAG_PREFIX}{version}" in tags:
        return f"prepare: {TAG_PREFIX}{version} already exists; the line is ahead of `{tag}`"
    waiting = rel.claimed(branch)
    if waiting:
        rel.note(
            number,
            f"Backport #{waiting[0]} onto `{branch}` is still open and takes `{version}`. Add "
            "`backport-X.Y` again once it has merged, so each patch gets its own version.",
        )
        return f"prepare: backport PR #{waiting[0]} is still open on {branch}"

    parents = [
        str(p.get("sha")) for p in rel.gh.call("GET", f"/git/commits/{merge}").get("parents") or []
    ]
    if not parents:
        return f"prepare: {merge[:12]} has no parent"
    # Both merge styles give one change: a merge commit's first parent is the old base tip, and a
    # squash commit's only parent is too, so `parents[0] → merge` is the PR's net change.
    base_sha = parents[0]
    base, head = rel.tree(base_sha), rel.tree(merge)
    changes = head.changed(base)
    missing = sorted(set(rel.gh.files(number)) - set(changes))
    if missing or not changes:
        rel.note(
            number,
            f"The change of #{number} could not be reconstructed from `{merge[:12]}` (a rebase "
            "merge leaves one commit per PR commit, and this job sees one). Paths unaccounted "
            f"for: {', '.join(f'`{path}`' for path in missing) or 'none'}. Resolve it by hand.",
        )
        return f"prepare: #{number} has no single change to cherry-pick"

    tip = rel.branch(branch) or tag_sha  # the branch starts from the release it patches
    files, conflicts = rel.merged(rel.tree(tip), base, head, changes)
    if conflicts:
        rel.note(
            number,
            f"The backport onto `{branch}` does not apply cleanly. Conflicting path(s): "
            + ", ".join(f"`{path}`" for path in conflicts)
            + ". A person resolves it by hand; no backport PR was opened.",
        )
        return f"prepare: #{number} conflicts on {len(conflicts)} path(s); no PR"
    if dry_run:
        msg = f"prepare: would backport #{number} onto {branch} as {version} ({len(files)} path(s))"
        return msg

    cherry = rel.commit(
        tip,
        files,
        f"{str(pull.get('title') or '').strip()} (#{number})\n\n"
        f"Backport of #{number} onto {branch} (ADR-0021 Amendment 4 point 5).\n\n"
        "Co-Authored-By: Claude Code <noreply@anthropic.com>",
    )
    bumped = _bump(rel, cherry, version)
    if bumped is None:
        return f"prepare: {branch} has no pyproject.toml at {cherry[:7]}"
    tested = upgrade(tag, bumped, version)
    print(tested.evidence())
    if not tested.ok:
        rel.note(
            number,
            f"The cherry-pick of #{number} onto `{branch}` does not pass the upgrade test from "
            f"`{tag}`, so no backport PR was opened.\n\n{tested.evidence()}",
        )
        return f"prepare: #{number} fails the upgrade test from {tag}; no PR"

    name = backport_branch(line, number)
    rel.point(branch, tip)
    rel.point(name, bumped)
    made = rel.gh.call(
        "POST",
        "/pulls",
        {
            "title": f"{PREFIX}{TAG_PREFIX}{version}",
            "head": name,
            "base": branch,
            "body": body(number, line, tag, version, tested.evidence()),
        },
    )
    return f"prepare: #{made.get('number')} backports #{number} as {TAG_PREFIX}{version}"


def _bump(rel: Backport, parent: str, version: str) -> str | None:
    """A commit on `parent` that sets `version` and dates its CHANGELOG section."""
    pyproject = rel.rel.file("pyproject.toml", parent)
    if pyproject is None:
        return None
    files: dict[str, tuple[bytes | None, str]] = {
        "pyproject.toml": (set_version(pyproject, version).encode("utf-8"), "100644"),
    }
    changelog = rel.rel.file("CHANGELOG.md", parent)
    if changelog is not None:
        today = datetime.now(UTC).astimezone(LOCAL).date()
        files["CHANGELOG.md"] = (
            add_section(changelog, version, today, "").encode("utf-8"),
            "100644",
        )
    lock = rel.rel.file("uv.lock", parent)
    if lock is not None:
        files["uv.lock"] = (set_lock_version(lock, version).encode("utf-8"), "100644")
    message = (
        f"chore(release): {TAG_PREFIX}{version}\n\nBackport patch.\n\n"
        "Co-Authored-By: Claude Code <noreply@anthropic.com>"
    )
    return rel.commit(parent, files, message)


def publish_all(rel: Backport, *, dry_run: bool) -> str:
    """Publish every release line whose merged patch carries no tag yet (the scheduled run)."""
    branches = rel.release_branches()
    if not branches:
        return "publish: no release/ branch yet"
    said = []
    for branch in sorted(branches):
        try:
            said.append(publish(rel, branch, dry_run=dry_run))
        except (ValueError, urllib.error.HTTPError) as exc:
            said.append(f"publish: {branch}: {exc}")
    return "\n".join(said)


def publish(rel: Backport, branch: str, *, dry_run: bool) -> str:
    """Tag `ppma-vX.Y.(Z+1)` at the head of `branch` and publish its GitHub Release."""
    match = BRANCH.match(branch)
    if match is None:
        return f"publish: {branch} is not a release branch"
    line = f"{match.group(1)}.{match.group(2)}"
    tip = rel.branch(branch)
    if tip is None:
        raise ValueError(f"no branch {branch}")
    pyproject = rel.rel.file("pyproject.toml", tip)
    if pyproject is None:
        raise ValueError(f"no pyproject.toml at {tip[:12]}")
    # The branch names the version to release: the backport's own bump commit set it, so it is
    # the number the person read in the PR, not one this job derives again.
    version = project_version(pyproject)
    if not version.startswith(f"{line}."):
        raise ValueError(f"{branch} names {version} at {tip[:12]}, which is not a {line} patch")
    tag = TAG_PREFIX + version
    if tag in rel.rel.tags():
        return f"publish: {tag} already exists"
    if rel.merged_into(branch, tip) is None:
        return f"publish: {branch} at {tip[:7]} is not the merge of a backport PR"
    if dry_run:
        return f"publish: would tag {tag} at {tip[:7]}"
    changelog = rel.rel.file("CHANGELOG.md", tip) or ""
    section = re.search(
        rf"^## {re.escape(version)} — \d{{4}}-\d{{2}}-\d{{2}}\s*$(.*?)(?=^## |\Z)",
        changelog,
        re.MULTILINE | re.DOTALL,
    )
    rel.gh.call(
        "POST",
        "/releases",
        {
            "tag_name": tag,
            "target_commitish": tip,
            "name": tag,
            "body": section.group(1).strip() if section else "",
        },
    )
    return f"publish: released {tag} at {tip[:7]}"


def main(argv: list[str] | None = None) -> int:
    """Entry point for `.github/workflows/release-backport.yml`."""
    parser = argparse.ArgumentParser(prog="ci_backport", description="stable release backports")
    parser.add_argument("command", choices=("prepare", "publish"))
    parser.add_argument("--pr", type=int, help="prepare: the merged PR carrying the label")
    parser.add_argument(
        "--branch", help="publish: one release branch (default: every release line)"
    )
    parser.add_argument("--dry-run", action="store_true", help="read only, write nothing")
    args = parser.parse_args(argv)
    if args.command == "prepare" and not args.pr:
        parser.error("prepare needs --pr")
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    rel = Backport(gh)

    def upgrade(previous: str | None, sha: str, version: str) -> ci_upgrade.Result:
        return ci_upgrade.run(gh.repo, gh.token, previous, sha, version, api=API)

    try:
        if args.command == "publish":
            if args.branch:
                print(publish(rel, str(args.branch), dry_run=args.dry_run))
            else:
                print(publish_all(rel, dry_run=args.dry_run))
        else:
            print(prepare(rel, int(args.pr), dry_run=args.dry_run, upgrade=upgrade))
    except (ValueError, urllib.error.HTTPError) as exc:
        print(f"::error::{args.command}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
