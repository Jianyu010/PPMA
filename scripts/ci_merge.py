"""The merger: merge PRs with a green ``merge-gate``, one at a time (ADR-0021 Amendment 3 point 2).

Runs as the ``merge`` job of ``.github/workflows/gate-queue.yml`` (main's code, a ``ppma-gate``
runner) after every gate event, on the 15-minute sweep and on a dispatch, from the sparse checkout's
root: ``python3 -m scripts.ci_merge [--dry-run]``. Standard library only; the rules that decide
which PRs a person must pass come from ``scripts/ci_gate.py``.

One run looks at every open PR into ``main`` and takes at most one step of a small merge queue:

- a PR is **eligible** when it is not a draft, has no ``hold`` label, does not conflict with its
  base, and, when it changes CI-sensitive files, ADRs or the invariants, carries ``ready`` (only a
  person may pass those; ``person_reason``, the rule of ``ci_gate.auto_problems``);
- **merge**: the oldest eligible PR whose head has a green ``merge-gate`` and contains the current
  ``main`` is merged with a merge commit, pinned to that head (a push in between fails the merge).
  A green gate counts only while every tier-1 check (``REQUIRED_CHECKS``) still passes on the head:
  a tier-1 run that starts again on a green head (a re-run, a hygiene re-check after an edit) no
  longer sets the gate pending (#500), so the merger reads the checks itself;
- **update**: then (or when nothing could merge) the oldest eligible PR with a green
  ``merge-gate`` that is behind ``main`` gets the label ``merge-queue`` (first, so an updated
  branch is never unmarked, #521), then ``update-branch``, and is the front of the queue: its
  new head is judged again by tier 1 and the review (or a person's ``ready``), and no other PR
  is updated while the front is waiting. Merges do not wait for the front: a PR that is already
  green and up to date merges at once (the front is then updated again), so a front that is
  never judged cannot hold green PRs back. A front that is no longer eligible, or whose gate
  failed, leaves the queue;
- **conflict**: a PR (not a draft, no ``hold``) that conflicts with ``main`` runs no tier 1 at
  all (GitHub starts no ``pull_request`` workflow for it), so it gets one comment per head asking
  for ``main`` to be merged in, whatever its gate says;
- **notify**: an update made with the workflow's own token starts no workflows, so without a
  merge token (``MERGE_CAN_UPDATE`` unset) a behind PR is not updated: it gets one comment per head
  asking its author to update the branch. A PR that needs a person's ``ready`` is never updated by
  the merger (an update drops ``ready``); it gets the same comment.

After a merge with the workflow's token it dispatches ``release-contracts.yml`` when the PR touched
``contracts/``, and ``release-ppma.yml`` when it touched ``CHANGELOG.md``, because such a merge
starts no push workflow (#443); a merge with the merge token pushes to ``main`` and starts the
release's own push trigger.

A stable release PR (``release_only``: a ``release-pr/`` branch that changes only the version and
the CHANGELOG, ADR-0021 Amendment 4, #527) is never behind: it merges with its ``ready`` while
``main`` moves on, so the tag stays on the proved candidate plus the bump (``ci_release``).

``--dry-run`` reads everything and prints the steps it would take, writing nothing. ``plan`` is a
pure function of the PRs' facts, so the queue's rules are tested without GitHub.
"""

from __future__ import annotations

import argparse
import os
import sys
import urllib.error
from dataclasses import dataclass
from typing import Any

from scripts.ci_gate import (
    CONTEXT,
    HOLD,
    INVARIANTS_FILE,
    INVARIANTS_HEADING,
    LABEL,
    GitHub,
    closed_paths,
    section,
    tier1_problems,
)

QUEUE = "merge-queue"
BASE = "main"
RELEASES = (("contracts/", "release-contracts.yml"), ("CHANGELOG.md", "release-ppma.yml"))
RELEASE_BRANCH = "release-pr/"
RELEASE_FILES = frozenset({"pyproject.toml", "CHANGELOG.md"})
BEHIND_MARK = "<!-- ci-merge:behind sha={sha} -->"
CONFLICT_MARK = "<!-- ci-merge:conflict sha={sha} -->"
REFUSED_MARK = "<!-- ci-merge:refused-{action} sha={sha} -->"


@dataclass(frozen=True)
class Pull:
    """The facts about one open PR that the queue decides on."""

    number: int
    sha: str
    labels: frozenset[str]
    draft: bool
    gate: str
    """``merge-gate`` on the head: success, pending, failure, error, or missing."""
    behind: bool
    """The head does not contain the current ``main``."""
    conflicts: bool = False
    person: str | None = None
    """Why only a person's ``ready`` may pass it (``None`` when the automatic route may)."""

    @property
    def needs_person(self) -> bool:
        """Whether only a person may pass it."""
        return self.person is not None

    def blocked(self) -> str | None:
        """Why the merger leaves this PR alone, or ``None`` when it is eligible."""
        if self.draft:
            return "draft"
        if HOLD in self.labels:
            return f"`{HOLD}`"
        if self.conflicts:
            return "conflicts with main"
        if self.needs_person and LABEL not in self.labels:
            return f"needs a person's `{LABEL}`: {self.person}"
        return None


@dataclass(frozen=True)
class Step:
    """One thing the merger does: ``merge``, ``update``, ``notify``, ``conflict`` or ``unqueue``."""

    action: str
    number: int
    sha: str
    reason: str


def plan(pulls: list[Pull], *, can_update: bool) -> list[Step]:
    """The steps of one run, in order; see the module docstring."""
    steps: list[Step] = []
    ordered = sorted(pulls, key=lambda p: p.number)
    eligible = [p for p in ordered if p.blocked() is None]
    for pull in ordered:
        if QUEUE in pull.labels and (
            pull.blocked() is not None or pull.gate in ("failure", "error")
        ):
            why = pull.blocked() or f"`{CONTEXT}` is {pull.gate}"
            steps.append(Step("unqueue", pull.number, pull.sha, why))
    for pull in ordered:
        if pull.conflicts and not pull.draft and HOLD not in pull.labels:
            steps.append(Step("conflict", pull.number, pull.sha, "conflicts with main"))
    ready = [p for p in eligible if p.gate == "success" and not p.behind]
    merged = ready[0] if ready else None
    if merged:
        steps.append(Step("merge", merged.number, merged.sha, f"`{CONTEXT}` green, up to date"))
    waiting = [
        p
        for p in eligible
        if QUEUE in p.labels and p is not merged and p.gate not in ("failure", "error", "success")
    ]
    if waiting:
        return steps  # the front of the queue is being judged again; nothing else moves
    # The front of the queue first (its branch was updated before and main moved again), then
    # the oldest; after a merge every other PR is behind the new main.
    green_behind = sorted(
        (
            p
            for p in eligible
            if p is not merged and p.gate == "success" and (p.behind or merged is not None)
        ),
        key=lambda p: (QUEUE not in p.labels, p.number),
    )
    for pull in green_behind:
        if can_update and not pull.needs_person:
            steps.append(Step("update", pull.number, pull.sha, f"`{CONTEXT}` green, behind main"))
            break
        steps.append(Step("notify", pull.number, pull.sha, "behind main"))
    return steps


def person_reason(gh: GitHub, pull: dict[str, Any]) -> str | None:
    """Why only a person's ``ready`` may pass the PR: the automatic route's closed paths and an
    AGENTS.md §4 change (``ci_gate.auto_problems``; kept here so the shared script stays as is)."""
    number, sha = int(pull["number"]), pull["head"]["sha"]
    files = gh.files(number)
    closed = closed_paths(files)
    if closed:
        return f"CI-sensitive or ADR files changed ({', '.join(closed[:3])})"
    if INVARIANTS_FILE in files:
        base = gh.merge_base(pull["base"]["sha"], sha)
        if section(gh.text(INVARIANTS_FILE, base), INVARIANTS_HEADING) != section(
            gh.text(INVARIANTS_FILE, sha), INVARIANTS_HEADING
        ):
            return f"the invariants ({INVARIANTS_FILE} §4) changed"
    return None


def gate_state(gh: GitHub, sha: str) -> str:
    """``merge-gate``'s state on ``sha`` (``missing`` when it has none)."""
    data = gh.call("GET", f"/commits/{sha}/status") or {}
    for status in data.get("statuses") or []:
        if status.get("context") == CONTEXT:
            return str(status.get("state") or "missing")
    return "missing"


def release_only(pull: dict[str, Any], files: list[str]) -> bool:
    """Whether the PR is a stable release PR: a ``release-pr/`` branch changing only the version
    and the CHANGELOG (``ci_release``), which may merge behind ``main``."""
    branch = str((pull.get("head") or {}).get("ref") or "")
    return branch.startswith(RELEASE_BRANCH) and bool(files) and set(files) <= RELEASE_FILES


def is_behind(gh: GitHub, sha: str) -> bool:
    """Whether ``sha`` lacks a commit of the current ``main``."""
    data = gh.call("GET", f"/compare/{BASE}...{sha}") or {}
    return int(data.get("behind_by") or 0) > 0


def facts(gh: GitHub, required: list[str], checks: GitHub | None = None) -> list[Pull]:
    """The open PRs into ``main``, with what ``plan`` needs (drafts and ``hold`` read cheaply).

    A green ``merge-gate`` reads as ``pending`` while a ``required`` tier-1 check on the head is
    running again or did not pass: ``revoke`` only reacts to a run that ended without success.
    ``checks`` reads the check runs (the workflow's token, which has ``checks: read``; the merge
    token is not granted the Checks permission); ``gh`` when not given.
    """
    checks = checks or gh
    pulls: list[Pull] = []
    for item in gh.pages(f"/pulls?state=open&base={BASE}"):
        number, sha = int(item["number"]), str(item["head"]["sha"])
        labels = frozenset(label["name"] for label in item.get("labels", []))
        if item.get("draft") or HOLD in labels:
            pulls.append(Pull(number, sha, labels, bool(item.get("draft")), "skipped", False))
            continue
        gate = gate_state(gh, sha)
        if gate == "success" and tier1_problems(checks.check_runs(sha), required):
            gate = "pending"
        if gate != "success" and QUEUE not in labels:
            # One read, no wait: a conflict stops tier 1 itself, so it is reported either way.
            detail = gh.call("GET", f"/pulls/{number}") or {}
            conflicts = detail.get("mergeable") is False
            pulls.append(Pull(number, sha, labels, False, gate, False, conflicts=conflicts))
            continue
        pull = gh.pull(number)
        behind = not release_only(pull, gh.files(number)) and is_behind(gh, sha)
        pulls.append(
            Pull(
                number,
                sha,
                labels,
                False,
                gate,
                behind,
                conflicts=pull.get("mergeable") is False,
                person=person_reason(gh, pull),
            )
        )
    return pulls


def _commented(gh: GitHub, number: int, mark: str) -> bool:
    return any(mark in str(c.get("body") or "") for c in gh.pages(f"/issues/{number}/comments"))


def _comment_once(gh: GitHub, number: int, mark: str, text: str) -> None:
    """Comment ``text`` with ``mark`` unless a comment with ``mark`` is already there."""
    if not _commented(gh, number, mark):
        gh.comment(number, f"{text}\n\n{mark}")


def apply(gh: GitHub, steps: list[Step], run_url: str, *, dispatch_release: bool = True) -> None:
    """Take the planned steps; a refused merge or update is commented once per head, not raised.

    ``dispatch_release``: dispatch a release workflow after a merge that touched its path
    (``RELEASES``). Only a merge made with the workflow's token needs it; a merge with the merge
    token pushes to ``main`` and so starts the release's own push trigger (#443).
    """
    for step in steps:
        n = step.number
        if step.action == "unqueue":
            try:
                gh.call("DELETE", f"/issues/{n}/labels/{QUEUE}")
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
        elif step.action == "merge":
            try:
                gh.call("PUT", f"/pulls/{n}/merge", {"merge_method": "merge", "sha": step.sha})
            except urllib.error.HTTPError as exc:
                _comment_once(
                    gh,
                    n,
                    REFUSED_MARK.format(action="merge", sha=step.sha),
                    f"The merger could not merge `{step.sha[:7]}` ({exc.code}: {_reason(exc)}). "
                    f"A person merges it by hand while `{CONTEXT}` is green. [Run]({run_url})",
                )
                continue
            changed = gh.files(n) if dispatch_release else []
            for prefix, workflow in RELEASES:
                if not any(path.startswith(prefix) for path in changed):
                    continue
                try:
                    gh.call("POST", f"/actions/workflows/{workflow}/dispatches", {"ref": BASE})
                except urllib.error.HTTPError as exc:  # the daily schedule releases it anyway
                    print(f"merge: could not dispatch {workflow} ({exc.code})")
        elif step.action == "update":
            # Mark the front before moving it: an updated branch without the marker would let
            # the next run update a second PR while this one is judged again (#521).
            try:
                gh.call("POST", f"/issues/{n}/labels", {"labels": [QUEUE]})
            except urllib.error.HTTPError as exc:  # nothing moved; the next run tries again
                print(f"update: could not label #{n} {QUEUE} ({exc.code}); not updated")
                continue
            try:
                gh.call("PUT", f"/pulls/{n}/update-branch", {"expected_head_sha": step.sha})
            except urllib.error.HTTPError as exc:
                _comment_once(
                    gh,
                    n,
                    REFUSED_MARK.format(action="update", sha=step.sha),
                    f"The merger could not update the branch ({exc.code}). [Run]({run_url})",
                )
                try:
                    gh.call("DELETE", f"/issues/{n}/labels/{QUEUE}")
                except urllib.error.HTTPError as unqueue:
                    print(f"update: could not remove {QUEUE} from #{n} ({unqueue.code})")
        elif step.action == "conflict":
            _comment_once(
                gh,
                n,
                CONFLICT_MARK.format(sha=step.sha),
                f"This PR conflicts with `{BASE}`, so GitHub runs none of its `pull_request` "
                f"checks (tier 1) and nothing can pass it. Merge `{BASE}` into the branch and "
                f"resolve the conflict. [Run]({run_url})",
            )
        elif step.action == "notify":
            _comment_once(
                gh,
                n,
                BEHIND_MARK.format(sha=step.sha),
                f"`{CONTEXT}` is green but the branch is behind `{BASE}`, so the merger waits. "
                f"Update the branch (merge `{BASE}` into it); the new head is judged again "
                f"(a PR that needs `{LABEL}` needs it again). [Run]({run_url})",
            )


def _reason(exc: urllib.error.HTTPError) -> str:
    try:
        return str(exc.read().decode("utf-8", "replace"))[:200]
    except Exception:  # the reason is only for the comment
        return str(exc.reason)


def main(argv: list[str] | None = None) -> int:
    """Entry point for the gate workflow's ``merge`` job."""
    parser = argparse.ArgumentParser(prog="ci_merge", description="merge green PRs in order")
    parser.add_argument("--dry-run", action="store_true", help="print the steps, write nothing")
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{gh.repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    can_update = os.environ.get("MERGE_CAN_UPDATE") == "true"
    required = [c for c in os.environ.get("REQUIRED_CHECKS", "check").split(",") if c]
    reader = os.environ.get("CHECKS_TOKEN")
    checks = GitHub(gh.repo, reader) if reader else gh
    steps = plan(facts(gh, required, checks), can_update=can_update)
    for step in steps:
        print(
            f"{'would ' if args.dry_run else ''}{step.action} #{step.number} "
            f"({step.sha[:7]}): {step.reason}"
        )
    if not steps:
        print("merge: nothing to do")
    if not args.dry_run:
        apply(gh, steps, run_url, dispatch_release=not can_update)
    return 0


if __name__ == "__main__":
    sys.exit(main())
