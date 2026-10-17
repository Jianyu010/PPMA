"""The merger: land PRs with a green ``merge-gate`` in tested batches (ADR-0021 Amendment 4).

Runs as the ``merge`` job of ``.github/workflows/gate-queue.yml`` (main's code, a ``ppma-gate``
runner) after every gate event, after a CI run on ``main`` or on the staging branch, on the
15-minute sweep and on a dispatch, from the sparse checkout's root:
``python3 -m scripts.ci_merge [--dry-run]``. Standard library only; the rules that decide which
PRs a person must pass come from ``scripts/ci_gate.py``.

``merge-gate`` judges a PR's own change, so ``main`` moving does not make it stale and the merger
never updates a PR branch. What lands is tested as it lands, on the branch ``merge-queue/staging``:

- a PR is **eligible** when it is not a draft, has no ``hold`` label, does not conflict with its
  base, did not fail alone in the queue on its current head (commit status ``merge-queue``), and,
  when it changes CI-sensitive files, ADRs or the invariants, carries ``ready`` (only a person may
  pass those; ``person_reason``, the rule of ``ci_gate.auto_problems``). A green ``merge-gate``
  counts only while every tier-1 check (``REQUIRED_CHECKS``) still passes on the head (#500);
- **build**: the staging branch is reset to the current ``main`` and the eligible green PRs are
  merged into it, oldest first, at most ``MAX_BATCH``, through the merges API (a PR that conflicts
  with an earlier one of the batch is left out). Each merge commit ends with
  ``merge-queue: #N <head>``, so the batch is read back from the branch. Then ``ci.yml`` is
  dispatched on it (``check`` on the ``ppma-ci`` pool) and the batch's PRs get the label
  ``merge-queue``;
- **land**: when that run passed and the branch still sits on the current ``main`` with every PR of
  the batch unchanged and eligible, ``main`` is fast-forwarded to the tested commit. GitHub marks
  each PR merged, because its head is now in ``main``. The next batch is built in the same run;
- **bisect / reject**: a failed batch of several PRs is rebuilt with its first half. A PR that fails
  alone gets the commit status ``merge-queue`` = failure on its head (and one comment) and stays out
  until it is pushed again;
- **rebuild**: a batch that ``main`` moved under (a person merged), or whose PRs changed or stopped
  being eligible, is built again; ``ci.yml``'s concurrency group cancels the stale run. A batch
  whose run is missing or was cancelled is dispatched again;
- **conflict**: a PR (not a draft, no ``hold``) that conflicts with ``main`` runs no tier 1 at all
  (GitHub starts no ``pull_request`` workflow for it), so it gets one comment per head asking for
  ``main`` to be merged in;
- **by hand**: the workflow's token may not write a commit that changes ``.github/workflows/``, so
  without a merge token (``MERGE_CAN_PUSH_WORKFLOWS`` unset) such a PR is left out of batches and is
  told once per head that a person merges it.

After landing with the workflow's token it dispatches ``release-contracts.yml`` when a landed PR
touched ``contracts/``, because such a push starts no push workflow (#443); a push with the merge
token starts the release's own push trigger.

``--dry-run`` reads everything and prints the steps it would take, writing nothing. ``plan`` is a
pure function of the PRs' and the staging branch's facts, so the queue's rules are tested without
GitHub.
"""

from __future__ import annotations

import argparse
import os
import re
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
"""The label on the PRs of the batch under test, and the commit status of a PR that failed alone."""
BASE = "main"
STAGING = "merge-queue/staging"
MAX_BATCH = 6
CI_WORKFLOW = "ci.yml"
RELEASE_WORKFLOW = "release-contracts.yml"
RELEASE_PATHS = ("contracts/",)
WORKFLOW_PATHS = (".github/workflows/",)
BATCH_MARK = re.compile(r"^merge-queue: #(\d+) ([0-9a-f]{40})$", re.M)
CONFLICT_MARK = "<!-- ci-merge:conflict sha={sha} -->"
REJECT_MARK = "<!-- ci-merge:rejected sha={sha} -->"
BY_HAND_MARK = "<!-- ci-merge:by-hand sha={sha} -->"
REFUSED_MARK = "<!-- ci-merge:refused-{action} sha={sha} -->"

Batch = tuple[tuple[int, str], ...]
"""PR numbers and the heads merged into the staging branch, in merge order."""


@dataclass(frozen=True)
class Pull:
    """The facts about one open PR that the queue decides on."""

    number: int
    sha: str
    labels: frozenset[str]
    draft: bool
    gate: str
    """``merge-gate`` on the head: success, pending, failure, error, missing or skipped."""
    conflicts: bool = False
    person: str | None = None
    """Why only a person's ``ready`` may pass it (``None`` when the automatic route may)."""
    failed: bool = False
    """The head failed alone in the queue (commit status ``merge-queue`` = failure)."""
    landed: bool = False
    """The head is already in ``main`` (GitHub has not marked the PR merged yet)."""
    workflows: bool = False
    """It changes ``.github/workflows/``, which only the merge token may write."""
    title: str = ""
    branch: str = ""

    @property
    def needs_person(self) -> bool:
        """Whether only a person may pass it."""
        return self.person is not None

    def blocked(self) -> str | None:
        """Why the merger leaves this PR alone, or ``None`` when it is eligible."""
        if self.landed:
            return "already in main"
        if self.draft:
            return "draft"
        if HOLD in self.labels:
            return f"`{HOLD}`"
        if self.conflicts:
            return "conflicts with main"
        if self.needs_person and LABEL not in self.labels:
            return f"needs a person's `{LABEL}`: {self.person}"
        if self.failed:
            return "failed in the merge queue on this head"
        return None


@dataclass(frozen=True)
class Staging:
    """The staging branch as the merger finds it."""

    sha: str
    current: bool
    """It contains the current ``main`` (it was built on it, or main has not moved since)."""
    batch: Batch
    run: str
    """``ci.yml`` on its head: success, pending, failure, or missing (none, or cancelled)."""
    run_url: str = ""


@dataclass(frozen=True)
class Step:
    """One thing the merger does.

    ``build`` (``batch``), ``land`` (``sha`` is the staging head, ``batch`` what lands),
    ``dispatch`` (run ``ci.yml`` on the staging branch again), ``reject``, ``conflict``,
    ``by_hand`` or ``unqueue``.
    """

    action: str
    number: int
    sha: str
    reason: str
    batch: Batch = ()


def plan(pulls: list[Pull], staging: Staging | None, *, can_push_workflows: bool) -> list[Step]:
    """The steps of one run, in order; see the module docstring."""
    steps: list[Step] = []
    ordered = sorted(pulls, key=lambda p: p.number)
    for pull in ordered:
        if pull.conflicts and not pull.draft and not pull.landed and HOLD not in pull.labels:
            steps.append(Step("conflict", pull.number, pull.sha, "conflicts with main"))
    green = [p for p in ordered if p.blocked() is None and p.gate == "success"]
    for pull in green:
        if pull.workflows and not can_push_workflows:
            steps.append(Step("by_hand", pull.number, pull.sha, "changes .github/workflows/"))
    candidates = [p for p in green if can_push_workflows or not p.workflows]
    heads = {p.number: p.sha for p in candidates}

    queued: Batch = ()
    build: Batch | None = None
    valid = (
        staging is not None
        and staging.current
        and bool(staging.batch)
        and all(heads.get(n) == sha for n, sha in staging.batch)
    )
    if staging is not None and valid:
        batch = staging.batch
        if staging.run == "pending":
            queued = batch
        elif staging.run == "missing":
            steps.append(Step("dispatch", 0, staging.sha, "no run on the staging head", batch))
            queued = batch
        elif staging.run == "success":
            steps.append(Step("land", 0, staging.sha, "check passed on the staging head", batch))
            build = _first(candidates, exclude={n for n, _ in batch})
        elif len(batch) == 1:
            number, sha = batch[0]
            steps.append(Step("reject", number, sha, f"failed alone: {staging.run_url}"))
            build = _first(candidates, exclude={number})
        else:
            build = batch[: (len(batch) + 1) // 2]
    else:
        build = _first(candidates, exclude=set())
    if build:
        steps.append(Step("build", 0, "", f"{len(build)} PR(s) on {BASE}", build))
        queued = build
    in_queue = {n for n, _ in queued}
    unqueue = [
        Step("unqueue", p.number, p.sha, "not in the batch under test")
        for p in ordered
        if QUEUE in p.labels and p.number not in in_queue
    ]
    return unqueue + steps


def _first(candidates: list[Pull], *, exclude: set[int]) -> Batch:
    return tuple((p.number, p.sha) for p in candidates if p.number not in exclude)[:MAX_BATCH]


def person_reason(gh: GitHub, pull: dict[str, Any], files: list[str]) -> str | None:
    """Why only a person's ``ready`` may pass the PR: the automatic route's closed paths and an
    AGENTS.md §4 change (``ci_gate.auto_problems``; kept here so the shared script stays as is)."""
    sha = pull["head"]["sha"]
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


def statuses(gh: GitHub, sha: str) -> dict[str, str]:
    """The latest state of each commit-status context on ``sha``."""
    data = gh.call("GET", f"/commits/{sha}/status?per_page=100") or {}
    return {
        str(s.get("context")): str(s.get("state") or "missing") for s in data.get("statuses") or []
    }


def is_landed(gh: GitHub, sha: str) -> bool:
    """Whether ``sha`` is already in ``main``."""
    data = gh.call("GET", f"/compare/{BASE}...{sha}") or {}
    return int(data.get("ahead_by") or 0) == 0


def facts(gh: GitHub, required: list[str], checks: GitHub | None = None) -> list[Pull]:
    """The open PRs into ``main``, with what ``plan`` needs (drafts and ``hold`` read cheaply).

    A green ``merge-gate`` reads as ``pending`` while a ``required`` tier-1 check on the head is
    running again or did not pass. ``checks`` reads the check runs (the workflow's token, which has
    ``checks: read``; the merge token is not granted the Checks permission); ``gh`` when not given.
    """
    checks = checks or gh
    pulls: list[Pull] = []
    for item in gh.pages(f"/pulls?state=open&base={BASE}"):
        number, sha = int(item["number"]), str(item["head"]["sha"])
        labels = frozenset(label["name"] for label in item.get("labels", []))
        if item.get("draft") or HOLD in labels:
            pulls.append(Pull(number, sha, labels, bool(item.get("draft")), "skipped"))
            continue
        states = statuses(gh, sha)
        gate = states.get(CONTEXT, "missing")
        if gate == "success" and tier1_problems(checks.check_runs(sha), required):
            gate = "pending"
        if gate != "success":
            # One read, no wait: a conflict stops tier 1 itself, so it is reported either way.
            detail = gh.call("GET", f"/pulls/{number}") or {}
            conflicts = detail.get("mergeable") is False
            pulls.append(Pull(number, sha, labels, False, gate, conflicts=conflicts))
            continue
        pull = gh.pull(number)
        files = gh.files(number)
        pulls.append(
            Pull(
                number,
                sha,
                labels,
                False,
                gate,
                conflicts=pull.get("mergeable") is False,
                person=person_reason(gh, pull, files),
                failed=states.get(QUEUE) == "failure",
                landed=is_landed(gh, sha),
                workflows=any(path.startswith(WORKFLOW_PATHS) for path in files),
                title=str(pull.get("title") or ""),
                branch=str((pull.get("head") or {}).get("ref") or ""),
            )
        )
    return pulls


def staging_facts(gh: GitHub, runs: GitHub | None = None) -> Staging | None:
    """The staging branch, its batch and its ``ci.yml`` run (``None`` when there is no branch).

    ``runs`` reads the workflow runs (the workflow's token); ``gh`` when not given.
    """
    runs = runs or gh
    try:
        branch = gh.call("GET", f"/branches/{STAGING}") or {}
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    sha = str((branch.get("commit") or {}).get("sha") or "")
    compare = gh.call("GET", f"/compare/{BASE}...{sha}") or {}
    batch: list[tuple[int, str]] = []
    for commit in compare.get("commits") or []:
        message = str((commit.get("commit") or {}).get("message") or "")
        batch += [(int(n), head) for n, head in BATCH_MARK.findall(message)]
    state, url = "missing", ""
    path = f"/actions/workflows/{CI_WORKFLOW}/runs?event=workflow_dispatch&head_sha={sha}"
    found = runs.pages(path, key="workflow_runs", limit=1)
    if found:
        latest = max(found, key=lambda r: str(r.get("created_at") or ""))
        url = str(latest.get("html_url") or "")
        if latest.get("status") != "completed":
            state = "pending"
        elif latest.get("conclusion") == "success":
            state = "success"
        elif latest.get("conclusion") not in ("cancelled", "skipped"):
            state = "failure"
    return Staging(
        sha,
        int(compare.get("behind_by") or 0) == 0,
        tuple(batch),
        state,
        url,
    )


def _commented(gh: GitHub, number: int, mark: str) -> bool:
    return any(mark in str(c.get("body") or "") for c in gh.pages(f"/issues/{number}/comments"))


def _comment_once(gh: GitHub, number: int, mark: str, text: str) -> None:
    """Comment ``text`` with ``mark`` unless a comment with ``mark`` is already there."""
    if not _commented(gh, number, mark):
        gh.comment(number, f"{text}\n\n{mark}")


def apply(
    gh: GitHub,
    steps: list[Step],
    pulls: list[Pull],
    run_url: str,
    *,
    ops: GitHub | None = None,
    dispatch_release: bool = True,
) -> None:
    """Take the planned steps; a refused write is printed or commented, not raised.

    ``gh`` writes refs, merges, comments and labels (the merge token when there is one); ``ops``
    sets commit statuses and dispatches workflows (the workflow's token; ``gh`` when not given).
    ``dispatch_release``: dispatch the contracts release after landing a PR that touched
    ``contracts/``; only a push with the workflow's token needs it (#443).
    """
    ops = ops or gh
    by_number = {p.number: p for p in pulls}
    for step in steps:
        n = step.number
        if step.action == "unqueue":
            _unlabel(gh, n)
        elif step.action == "land":
            try:
                gh.call("PATCH", f"/git/refs/heads/{BASE}", {"sha": step.sha, "force": False})
            except urllib.error.HTTPError as exc:  # main moved: the next run rebuilds
                print(f"land: {BASE} not moved to {step.sha[:7]} ({exc.code}: {_reason(exc)})")
                return
            for number, _ in step.batch:
                _unlabel(gh, number)
            touched = {path for number, _ in step.batch for path in gh.files(number)}
            if dispatch_release and any(path.startswith(RELEASE_PATHS) for path in touched):
                _dispatch(ops, RELEASE_WORKFLOW, BASE)
        elif step.action == "build":
            _build(gh, ops, step.batch, by_number, run_url)
        elif step.action == "dispatch":
            _dispatch(ops, CI_WORKFLOW, STAGING)
        elif step.action == "reject":
            ops.call(
                "POST",
                f"/statuses/{step.sha}",
                {
                    "state": "failure",
                    "context": QUEUE,
                    "description": "check failed on main + this PR; push to retry",
                    "target_url": step.reason.removeprefix("failed alone: ") or run_url,
                },
            )
            _unlabel(gh, n)
            _comment_once(
                gh,
                n,
                REJECT_MARK.format(sha=step.sha),
                f"`check` failed on `{BASE}` with this PR merged in, so the merge queue leaves it "
                f"out until the branch is pushed again ({step.reason}). [Run]({run_url})",
            )
        elif step.action == "conflict":
            _comment_once(
                gh,
                n,
                CONFLICT_MARK.format(sha=step.sha),
                f"This PR conflicts with `{BASE}`, so GitHub runs none of its `pull_request` "
                f"checks (tier 1) and nothing can pass it. Merge `{BASE}` into the branch and "
                f"resolve the conflict. [Run]({run_url})",
            )
        elif step.action == "by_hand":
            _comment_once(
                gh,
                n,
                BY_HAND_MARK.format(sha=step.sha),
                f"`{CONTEXT}` is green, but this PR changes `.github/workflows/`, which the "
                f"merger's token may not write. A person merges it by hand while `{CONTEXT}` is "
                f"green. [Run]({run_url})",
            )


def _build(gh: GitHub, ops: GitHub, batch: Batch, by_number: dict[int, Pull], run_url: str) -> None:
    """Reset the staging branch to ``main``, merge the batch in, and dispatch ``ci.yml`` on it."""
    main = gh.call("GET", f"/git/ref/heads/{BASE}") or {}
    base = str((main.get("object") or {}).get("sha") or "")
    try:
        gh.call("PATCH", f"/git/refs/heads/{STAGING}", {"sha": base, "force": True})
    except urllib.error.HTTPError as exc:
        if exc.code not in (404, 422):
            raise
        gh.call("POST", "/git/refs", {"ref": f"refs/heads/{STAGING}", "sha": base})
    merged: list[int] = []
    for number, sha in batch:
        pull = by_number.get(number)
        title = pull.title if pull else ""
        head = f" from {pull.branch}" if pull and pull.branch else ""
        message = f"Merge pull request #{number}{head}\n\n{title}\n\nmerge-queue: #{number} {sha}"
        try:
            gh.call("POST", "/merges", {"base": STAGING, "head": sha, "commit_message": message})
        except urllib.error.HTTPError as exc:
            if exc.code != 409:
                raise
            print(f"build: #{number} conflicts with an earlier PR of the batch; left out")
            continue
        merged.append(number)
    if not merged:
        return
    _dispatch(ops, CI_WORKFLOW, STAGING)
    for number in merged:
        gh.call("POST", f"/issues/{number}/labels", {"labels": [QUEUE]})
    print(f"build: {STAGING} = {BASE} + {', '.join(f'#{n}' for n in merged)} ({run_url})")


def _dispatch(ops: GitHub, workflow: str, ref: str) -> None:
    try:
        ops.call("POST", f"/actions/workflows/{workflow}/dispatches", {"ref": ref})
    except urllib.error.HTTPError as exc:  # the sweep dispatches a missing run again
        print(f"could not dispatch {workflow} on {ref} ({exc.code})")


def _unlabel(gh: GitHub, number: int) -> None:
    try:
        gh.call("DELETE", f"/issues/{number}/labels/{QUEUE}")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise


def _reason(exc: urllib.error.HTTPError) -> str:
    try:
        return str(exc.read().decode("utf-8", "replace"))[:200]
    except Exception:  # the reason is only for the log
        return str(exc.reason)


def main(argv: list[str] | None = None) -> int:
    """Entry point for the gate queue's ``merge`` job."""
    parser = argparse.ArgumentParser(prog="ci_merge", description="land green PRs in batches")
    parser.add_argument("--dry-run", action="store_true", help="print the steps, write nothing")
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{gh.repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    merge_token = os.environ.get("MERGE_CAN_PUSH_WORKFLOWS") == "true"
    required = [c for c in os.environ.get("REQUIRED_CHECKS", "check").split(",") if c]
    workflow_token = os.environ.get("CHECKS_TOKEN")
    ops = GitHub(gh.repo, workflow_token) if workflow_token else gh
    pulls = facts(gh, required, ops)
    staging = staging_facts(gh, ops)
    steps = plan(pulls, staging, can_push_workflows=merge_token)
    for step in steps:
        target = f"#{step.number}" if step.number else ", ".join(f"#{n}" for n, _ in step.batch)
        print(f"{'would ' if args.dry_run else ''}{step.action} {target}: {step.reason}")
    if not steps:
        print("merge: nothing to do")
    if not args.dry_run:
        apply(gh, steps, pulls, run_url, ops=ops, dispatch_release=not merge_token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
