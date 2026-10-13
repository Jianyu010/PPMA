"""The `ready` label and the merge gate (CI tiers 2 and 4, ADR-0021).

Byte-identical in PPMA and ppma-health-suite (the suite's plan-sync check compares the copies).
Runs from ``.github/workflows/gate.yml`` on ``pull_request_target``, so it always comes from
``main``: a PR cannot edit the rules that judge it. Standard library only; it talks to the GitHub
REST API with the workflow's ``GITHUB_TOKEN``.

``guard`` (every gate event) decides whether the scenario gate (tier 3) may run:

- **PR opened**: ``merge-gate`` goes pending on the head, so a green status the commit got in
  another PR does not carry over;
- **new commits** (``synchronize``/``reopened``): a ``ready`` label is removed with a comment (the
  approval must match the code that runs tier 3), and ``merge-gate`` goes pending on the new head;
- **title, body or base edited**: hygiene re-checks them and the squash commit takes its message
  from them, so ``ready`` is removed the same way and ``merge-gate`` goes pending;
- **``ready`` added**: accepted only when the person who added it is a maintainer (repository role
  ``admin`` or ``maintain``), the PR is not a draft, GitHub has computed that it merges into its
  base without conflicts, and every tier-1 check (``REQUIRED_CHECKS``) passed on the head commit.
  Otherwise the label is removed, the reason is commented and ``merge-gate`` fails. Accepted:
  ``merge-gate`` goes pending and the scenario gate starts;
- **``ready`` removed**: ``merge-gate`` fails.

``finish --result success|failure`` (after the scenario gate) posts ``merge-gate`` on the commit
that ran, and only success when ``ready`` is still on, that commit is still the PR's head, every
tier-1 check still passes on it (a re-run may have failed meanwhile), and no other open PR has the
same head.

``revoke`` (``workflow_run``: a tier-1 workflow run on a PR started, or finished without success)
sets ``merge-gate`` on that commit to pending or failure, so a re-run after ``ready`` never leaves
the gate green while it runs, fails or is cancelled.

``merge-gate`` is a commit status. Because a status belongs to one commit, a new push leaves the
new head without a green ``merge-gate``, which is what makes it safe to require. For the same
reason two open PRs with one head would share it, so the gate never passes such a commit.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

LABEL = "ready"
CONTEXT = "merge-gate"
MAINTAINER_ROLES = frozenset({"admin", "maintain"})
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")


class GitHub:
    """The few REST calls the gate needs."""

    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """One REST call; returns parsed JSON (None for an empty body)."""
        url = path if path.startswith("http") else f"{API}/repos/{self.repo}{path}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def role(self, user: str) -> str:
        """The user's repository role name (``admin``, ``maintain``, ``write``, ...)."""
        quoted = urllib.parse.quote(user)
        data = self.call("GET", f"/collaborators/{quoted}/permission")
        return str(data.get("role_name") or data.get("permission") or "none")

    def pull(self, number: int) -> dict[str, Any]:
        """The PR, waiting briefly for GitHub to compute ``mergeable``."""
        data: dict[str, Any] = {}
        for _ in range(6):
            data = self.call("GET", f"/pulls/{number}")
            if data.get("mergeable") is not None:
                break
            time.sleep(5)
        return data

    def open_pulls_with_head(self, sha: str) -> list[int]:
        """Numbers of the open PRs whose head commit is ``sha``."""
        data = self.call("GET", f"/commits/{sha}/pulls?per_page=100") or []
        return sorted(
            int(pr["number"])
            for pr in data
            if pr.get("state") == "open" and pr.get("head", {}).get("sha") == sha
        )

    def check_runs(self, sha: str) -> list[dict[str, Any]]:
        """Every check run on ``sha``."""
        data = self.call("GET", f"/commits/{sha}/check-runs?per_page=100&filter=latest")
        return list(data.get("check_runs", []))

    def remove_label(self, number: int) -> None:
        """Remove ``ready`` from the PR (absent is fine)."""
        try:
            self.call("DELETE", f"/issues/{number}/labels/{LABEL}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise

    def comment(self, number: int, text: str) -> None:
        """Comment on the PR."""
        self.call("POST", f"/issues/{number}/comments", {"body": text})

    def status(self, sha: str, state: str, description: str, url: str | None = None) -> None:
        """Set the ``merge-gate`` commit status on ``sha``."""
        body: dict[str, str] = {
            "state": state,
            "context": CONTEXT,
            "description": description[:140],
        }
        if url:
            body["target_url"] = url
        self.call("POST", f"/statuses/{sha}", body)


def tier1_problems(runs: list[dict[str, Any]], required: list[str]) -> list[str]:
    """Which required tier-1 checks have not passed (missing, running, or not successful)."""
    latest: dict[str, dict[str, Any]] = {}
    for run in runs:
        name = run.get("name", "")
        if name not in latest or run.get("started_at", "") > latest[name].get("started_at", ""):
            latest[name] = run
    problems = []
    for name in required:
        found = latest.get(name)
        if found is None:
            problems.append(f"`{name}` has not run on this commit")
        elif found.get("status") != "completed":
            problems.append(f"`{name}` is still {found.get('status')}")
        elif found.get("conclusion") != "success":
            problems.append(f"`{name}` concluded {found.get('conclusion')}")
    return problems


def ready_problems(
    role: str, pull: dict[str, Any], runs: list[dict[str, Any]], required: list[str]
) -> list[str]:
    """Why ``ready`` may not stand, or an empty list when the scenario gate may run."""
    problems = []
    if role not in MAINTAINER_ROLES:
        problems.append(
            f"only a maintainer (role admin or maintain) may add `{LABEL}`; this role is {role}"
        )
    if pull.get("draft"):
        problems.append("the PR is a draft; mark it ready for review first")
    if pull.get("mergeable") is False:
        problems.append("the PR conflicts with its base; merge or rebase `main` first")
    elif pull.get("mergeable") is None:
        problems.append(
            "GitHub has not finished checking whether the PR merges cleanly; add it again shortly"
        )
    problems += tier1_problems(runs, required)
    return problems


def _output(name: str, value: str) -> None:
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")
    print(f"{name}={value}")


def guard(gh: GitHub, event: dict[str, Any], required: list[str], run_url: str) -> bool:
    """Handle one gate event; True when the scenario gate should run on the head commit."""
    action = event.get("action")
    pr = event["pull_request"]
    number, sha = int(pr["number"]), pr["head"]["sha"]
    labels = {label["name"] for label in pr.get("labels", [])}
    if action == "opened":
        gh.status(sha, "pending", f"waiting for a maintainer's `{LABEL}` on this commit")
        return False
    if action == "edited" and LABEL not in labels:
        return False  # without `ready` the gate is not green, so there is nothing to undo
    if action in ("synchronize", "reopened", "edited"):
        gh.status(sha, "pending", f"waiting for a maintainer's `{LABEL}` on this commit")
        if LABEL in labels:
            gh.remove_label(number)
            what = (
                "The title, body or base changed"
                if action == "edited"
                else f"New commits (head `{sha[:7]}`)"
            )
            gh.comment(
                number,
                f"{what} since `{LABEL}`, so the label was removed. "
                f"A maintainer re-adds `{LABEL}` after a look; that re-runs the scenario gate.",
            )
        return False
    label = (event.get("label") or {}).get("name")
    if label != LABEL:
        return False
    if action == "unlabeled":
        gh.status(sha, "failure", f"`{LABEL}` removed", run_url)
        return False
    if action != "labeled":
        return False
    sender = event["sender"]["login"]
    problems = ready_problems(gh.role(sender), gh.pull(number), gh.check_runs(sha), required)
    if problems:
        gh.remove_label(number)
        gh.comment(
            number,
            f"`{LABEL}` was removed (added by @{sender}):\n"
            + "\n".join(f"- {p}" for p in problems)
            + f"\n\nFix that, then a maintainer adds `{LABEL}` again. [Gate run]({run_url})",
        )
        gh.status(sha, "failure", f"`{LABEL}` rejected: {problems[0]}", run_url)
        return False
    gh.status(sha, "pending", "scenario gate running", run_url)
    return True


def finish(
    gh: GitHub, number: int, sha: str, result: str, run_url: str, required: list[str]
) -> None:
    """Post ``merge-gate`` for the commit the scenario gate ran on."""
    pr = gh.call("GET", f"/pulls/{number}")
    still_ready = LABEL in {label["name"] for label in pr.get("labels", [])}
    if pr["head"]["sha"] != sha:
        print(f"finish: the head moved past {sha[:7]}; no status posted")
        return
    if result != "success":
        gh.status(sha, "failure", "scenario gate failed", run_url)
        return
    others = [n for n in gh.open_pulls_with_head(sha) if n != number]
    tier1 = tier1_problems(gh.check_runs(sha), required)
    if others:
        shared = ", ".join(f"#{n}" for n in others)
        gh.status(sha, "failure", f"head is also the head of open PR {shared}; close one", run_url)
    elif tier1:
        gh.status(sha, "failure", f"tier 1 is no longer green: {tier1[0]}", run_url)
    elif still_ready:
        gh.status(sha, "success", "reviewed, tier 1 and scenario gate passed", run_url)
    else:
        gh.status(sha, "failure", f"scenario gate passed but `{LABEL}` was removed", run_url)


def revoke(gh: GitHub, sha: str, workflow: str, conclusion: str, run_url: str) -> None:
    """Reset ``merge-gate`` on ``sha`` while a tier-1 run there runs or after it failed."""
    if conclusion == "success":
        return
    if conclusion == "in_progress":
        gh.status(
            sha, "pending", f"{workflow} is running again; then a maintainer re-adds `{LABEL}`"
        )
        return
    gh.status(
        sha,
        "failure",
        f"{workflow} concluded {conclusion}; fix it, then a maintainer re-adds `{LABEL}`",
        run_url,
    )


def main(argv: list[str] | None = None) -> int:
    """Entry point for the gate workflow."""
    parser = argparse.ArgumentParser(prog="ci_gate", description="ready label and merge gate")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("guard", help="handle a pull_request_target event")
    fin = sub.add_parser("finish", help="post merge-gate after the scenario gate")
    fin.add_argument("--pr", type=int, required=True)
    fin.add_argument("--sha", required=True)
    fin.add_argument("--result", choices=("success", "failure"), required=True)
    rev = sub.add_parser("revoke", help="fail merge-gate after a failed tier-1 run")
    rev.add_argument("--sha", required=True)
    rev.add_argument("--workflow", required=True)
    rev.add_argument("--conclusion", required=True)
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{gh.repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    required = [c for c in os.environ.get("REQUIRED_CHECKS", "check").split(",") if c]
    if args.command == "guard":
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
            event = json.load(fh)
        proceed = guard(gh, event, required, run_url)
        _output("proceed", "true" if proceed else "false")
        _output("sha", event["pull_request"]["head"]["sha"])
        return 0
    if args.command == "revoke":
        revoke(gh, args.sha, args.workflow, args.conclusion, run_url)
        return 0
    finish(gh, args.pr, args.sha, args.result, run_url, required)
    return 0


if __name__ == "__main__":
    sys.exit(main())
