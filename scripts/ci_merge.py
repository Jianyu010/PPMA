"""The merger: merge every PR with a green ``merge-gate``, oldest first (ADR-0021 Amendment 5).

Runs as the ``merge`` job of ``.github/workflows/gate-queue.yml`` (main's code, a ``ppma-gate``
runner) after every gate event, on the 15-minute sweep and on a dispatch, from the sparse checkout's
root: ``python3 -m scripts.ci_merge [--dry-run]``. Standard library only; the rules that decide
which PRs a person must pass come from ``scripts/ci_gate.py``.

``merge-gate`` judges a PR's own change, so ``main`` moving does not make it stale: a PR does not
have to be up to date with ``main`` to merge, and the merger never updates a branch. A textual
conflict blocks itself (GitHub refuses the merge); a semantic one (each PR passes alone, the two
together do not) can break ``main``, which the nightly's tier 1 on ``main`` reports and which keeps
a broken ``main`` from being released (``release-contracts.yml`` runs ``make check`` first).

One run looks at every open PR into ``main``; the job's concurrency group keeps runs one at a time:

- a PR is **eligible** when it is not a draft, has no ``hold`` label, does not conflict with its
  base, and, when it changes CI-sensitive files, ADRs or the invariants, carries ``ready`` (only a
  person may pass those; ``person_reason``, the rule of ``ci_gate.auto_problems``);
- **merge**: every eligible PR whose head has a green ``merge-gate`` is merged with a merge commit,
  oldest first, each pinned to its head (a push in between fails that merge). A green gate counts
  only while every tier-1 check (``REQUIRED_CHECKS``) still passes on the head: a tier-1 run that
  starts again on a green head (a re-run, a hygiene re-check after an edit) no longer sets the gate
  pending (#500), so the merger reads the checks itself. A PR that an earlier merge of the same run
  put in conflict is refused by GitHub and skipped; the next run reports the conflict;
- **conflict**: a PR (not a draft, no ``hold``) that conflicts with ``main`` runs no tier 1 at
  all (GitHub starts no ``pull_request`` workflow for it), so it gets one comment per head asking
  for ``main`` to be merged in, whatever its gate says;
- **unqueue**: the label ``merge-queue`` of the old one-at-a-time queue (#441) is removed.

A merge with the workflow's token cannot change ``.github/workflows/`` (GitHub refuses it; the
refusal is commented once per head and a person merges), and starts no push workflow, so after
such a merge the merger dispatches ``release-contracts.yml`` when the PR touched ``contracts/``
(#443) and ``release-ppma.yml`` when it touched ``CHANGELOG.md`` (a stable release PR, #527); a merge with the merge token (``PPMA_MERGE_TOKEN``, ``MERGE_WITH_TOKEN``) does both itself.

``--dry-run`` reads everything and prints the steps it would take, writing nothing. ``plan`` is a
pure function of the PRs' facts, so the rules are tested without GitHub.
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
    """One thing the merger does: ``merge``, ``conflict`` or ``unqueue``."""

    action: str
    number: int
    sha: str
    reason: str
    needs_ready: bool = False
    """A merge only a person's ``ready`` may pass: re-checked before merging."""


def plan(pulls: list[Pull]) -> list[Step]:
    """The steps of one run, in order; see the module docstring."""
    ordered = sorted(pulls, key=lambda p: p.number)
    steps = [
        Step("unqueue", p.number, p.sha, "the one-at-a-time queue is gone")
        for p in ordered
        if QUEUE in p.labels
    ]
    for pull in ordered:
        if pull.conflicts and not pull.draft and HOLD not in pull.labels:
            steps.append(Step("conflict", pull.number, pull.sha, "conflicts with main"))
    for pull in ordered:
        if pull.blocked() is None and pull.gate == "success":
            steps.append(
                Step("merge", pull.number, pull.sha, f"`{CONTEXT}` green", pull.needs_person)
            )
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
    """``merge-gate``'s newest state on ``sha`` (``missing`` when it has none).

    The combined status lists one status per context, but the newest is picked by time anyway, so
    a stale ``success`` can never outrank a later ``pending`` or ``failure``.
    """
    data = gh.call("GET", f"/commits/{sha}/status?per_page=100") or {}
    found = [s for s in data.get("statuses") or [] if s.get("context") == CONTEXT]
    if not found:
        return "missing"
    newest = max(found, key=lambda s: str(s.get("updated_at") or s.get("created_at") or ""))
    return str(newest.get("state") or "missing")


def still_mergeable(
    gh: GitHub,
    number: int,
    sha: str,
    *,
    needs_ready: bool = False,
    required: list[str] | None = None,
    checks: GitHub | None = None,
) -> str | None:
    """Why a PR planned for merging may no longer merge (``None`` when it still may).

    One run merges several PRs, so the snapshot ``facts`` read can be old by the time a later
    PR's turn comes. Any of these since then stops that merge: a ``hold`` or a draft conversion, a
    base other than ``main``, a new push, a ``ready`` removed from a PR only a person may pass
    (``needs_ready``), a gate that is no longer green, or a ``required`` tier-1 check on the head
    that is running again or failed (read with ``checks``, as ``facts`` does).
    """
    pull = gh.call("GET", f"/pulls/{number}") or {}
    labels = {label.get("name") for label in pull.get("labels") or []}
    if pull.get("state", "open") != "open":
        return "no longer open"
    if (pull.get("base") or {}).get("ref", BASE) != BASE:
        return f"its base is no longer `{BASE}`"
    if pull.get("draft"):
        return "a draft now"
    if HOLD in labels:
        return f"`{HOLD}` added"
    if needs_ready and LABEL not in labels:
        return f"`{LABEL}` removed"
    if (pull.get("head") or {}).get("sha", sha) != sha:
        return "pushed since"
    gate = gate_state(gh, sha)
    if gate != "success":
        return f"`{CONTEXT}` is {gate} now"
    problems = tier1_problems((checks or gh).check_runs(sha), required) if required else []
    if problems:
        return problems[0]
    return None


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
            pulls.append(Pull(number, sha, labels, bool(item.get("draft")), "skipped"))
            continue
        gate = gate_state(gh, sha)
        if gate == "success" and tier1_problems(checks.check_runs(sha), required):
            gate = "pending"
        if gate != "success":
            # One read, no wait: a conflict stops tier 1 itself, so it is reported either way.
            detail = gh.call("GET", f"/pulls/{number}") or {}
            conflicts = detail.get("mergeable") is False
            pulls.append(Pull(number, sha, labels, False, gate, conflicts=conflicts))
            continue
        pull = gh.pull(number)
        pulls.append(
            Pull(
                number,
                sha,
                labels,
                False,
                gate,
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


def apply(
    gh: GitHub,
    steps: list[Step],
    run_url: str,
    *,
    dispatch_release: bool = True,
    required: list[str] | None = None,
    checks: GitHub | None = None,
) -> None:
    """Take the planned steps; a refused merge is commented once per head, not raised.

    A merge that an earlier merge of the run put in conflict (GitHub: not mergeable) or whose head
    moved (409) is skipped quietly: the next run sees the conflict, or the new head is judged again.

    Each merge first re-reads its PR (``still_mergeable``), so a ``hold`` added while the run merges
    earlier PRs still stops it.

    ``dispatch_release``: dispatch each release workflow once, after the run's merges, when one of
    them touched its path (``RELEASES``). Only a merge made with the workflow's token needs it; a merge with
    the merge token pushes to ``main`` and so starts the release's own push trigger (#443).
    """
    release: set[str] = set()
    for step in steps:
        n = step.number
        if step.action == "unqueue":
            try:
                gh.call("DELETE", f"/issues/{n}/labels/{QUEUE}")
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
        elif step.action == "merge":
            why = still_mergeable(
                gh, n, step.sha, needs_ready=step.needs_ready, required=required, checks=checks
            )
            if why:
                print(f"merge: #{n} skipped ({why})")
                continue
            try:
                gh.call("PUT", f"/pulls/{n}/merge", {"merge_method": "merge", "sha": step.sha})
            except urllib.error.HTTPError as exc:
                reason = _reason(exc)
                if exc.code == 409 or "not mergeable" in reason.lower():
                    print(f"merge: #{n} skipped ({exc.code}: {reason})")
                    continue
                _comment_once(
                    gh,
                    n,
                    REFUSED_MARK.format(action="merge", sha=step.sha),
                    f"The merger could not merge `{step.sha[:7]}` ({exc.code}: {reason}). "
                    f"A person merges it by hand while `{CONTEXT}` is green. [Run]({run_url})",
                )
                continue
            if dispatch_release and len(release) < len(RELEASES):
                changed = gh.files(n)
                release |= {
                    workflow
                    for prefix, workflow in RELEASES
                    if any(path.startswith(prefix) for path in changed)
                }
        elif step.action == "conflict":
            _comment_once(
                gh,
                n,
                CONFLICT_MARK.format(sha=step.sha),
                f"This PR conflicts with `{BASE}`, so GitHub runs none of its `pull_request` "
                f"checks (tier 1) and nothing can pass it. Merge `{BASE}` into the branch and "
                f"resolve the conflict. [Run]({run_url})",
            )
    for _, workflow in RELEASES:
        if workflow not in release:
            continue
        try:
            gh.call("POST", f"/actions/workflows/{workflow}/dispatches", {"ref": BASE})
        except urllib.error.HTTPError as exc:  # the daily schedule releases it anyway
            print(f"merge: could not dispatch {workflow} ({exc.code})")


def _reason(exc: urllib.error.HTTPError) -> str:
    try:
        return str(exc.read().decode("utf-8", "replace"))[:200]
    except Exception:  # the reason is only for the comment
        return str(exc.reason)


def main(argv: list[str] | None = None) -> int:
    """Entry point for the gate workflow's ``merge`` job."""
    parser = argparse.ArgumentParser(prog="ci_merge", description="merge green PRs, oldest first")
    parser.add_argument("--dry-run", action="store_true", help="print the steps, write nothing")
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{gh.repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    merge_token = os.environ.get("MERGE_WITH_TOKEN") == "true"
    required = [c for c in os.environ.get("REQUIRED_CHECKS", "check").split(",") if c]
    reader = os.environ.get("CHECKS_TOKEN")
    checks = GitHub(gh.repo, reader) if reader else gh
    steps = plan(facts(gh, required, checks))
    for step in steps:
        print(
            f"{'would ' if args.dry_run else ''}{step.action} #{step.number} "
            f"({step.sha[:7]}): {step.reason}"
        )
    if not steps:
        print("merge: nothing to do")
    if not args.dry_run:
        apply(
            gh,
            steps,
            run_url,
            dispatch_release=not merge_token,
            required=required,
            checks=checks,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
