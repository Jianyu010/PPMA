"""Nightly report (CI tier 5, ADR-0021): one `nightly-failure` issue, opened, updated or closed.

Byte-identical in PPMA and ppma-health-suite (the suite's plan-sync check compares the copies).
Runs last in ``.github/workflows/nightly.yml`` with the results of the other jobs:

- something failed and no nightly report issue (``source/nightly``, titled ``Nightly failed (…``)
  is open: open one with the failed jobs, the run link, the commit range since the last green
  nightly, and the scenario summaries;
- something failed and the issue is open: comment the same on it (one issue, not one per night);
- everything passed: close the open issue with a link to the green run.

Standard library only; the GitHub REST API with the workflow's ``GITHUB_TOKEN``.

    python3 scripts/ci_nightly.py --needs '<toJSON(needs)>' --summaries <dir>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

LABEL = "source/nightly"
TITLE_PREFIX = "Nightly failed ("
REPORT_LABELS = ["type/ci", LABEL, "priority/high"]
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
SUMMARY_LIMIT = 6000


def failed_jobs(needs: dict[str, Any]) -> list[str]:
    """Jobs whose result is not success (failure, cancelled, skipped by a failure)."""
    return sorted(name for name, job in needs.items() if job.get("result") != "success")


def collect_summaries(directory: Path | None) -> str:
    """Every ``summary.md`` under ``directory`` (downloaded artifacts), trimmed for an issue."""
    if directory is None or not directory.is_dir():
        return ""
    parts = [
        f"<details><summary>{path.parent.name}</summary>\n\n{path.read_text(encoding='utf-8')}\n"
        "</details>"
        for path in sorted(directory.rglob("summary.md"))
    ]
    text = "\n\n".join(parts)
    return text if len(text) <= SUMMARY_LIMIT else text[:SUMMARY_LIMIT] + "\n\n… (trimmed)"


def report_body(
    failed: list[str], run_url: str, compare_url: str | None, summaries: str, sha: str
) -> str:
    """The issue body (or comment) for a failed night."""
    lines = [
        f"The nightly run on `{sha[:7]}` failed: [run]({run_url}).",
        "",
        "Failed jobs: " + ", ".join(f"`{name}`" for name in failed),
        "",
        f"Commits since the last green nightly: {compare_url}"
        if compare_url
        else "No earlier green nightly to compare with.",
    ]
    if summaries:
        lines += ["", "### Scenario summaries", "", summaries]
    lines += [
        "",
        "The next green nightly closes this issue. Reproduce locally with `make nightly`.",
    ]
    return "\n".join(lines)


class GitHub:
    """The REST calls the report needs."""

    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """One REST call; returns parsed JSON (None for an empty body)."""
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"{API}/repos/{self.repo}{path}", data, method=method)
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def open_issue(self) -> dict[str, Any] | None:
        """The open nightly report issue (``source/nightly``, titled ``Nightly failed (…``)."""
        issues = self.call("GET", f"/issues?state=open&labels={quote(LABEL)}&per_page=100")
        for issue in issues or []:
            if "pull_request" not in issue and str(issue.get("title", "")).startswith(TITLE_PREFIX):
                return dict(issue)
        return None

    def last_green_sha(self, workflow: str) -> str | None:
        """The head commit of the last successful run of ``workflow`` on main."""
        runs = self.call(
            "GET", f"/actions/workflows/{workflow}/runs?branch=main&status=success&per_page=1"
        )
        found = (runs or {}).get("workflow_runs") or []
        return str(found[0]["head_sha"]) if found else None


def run(gh: GitHub, needs: dict[str, Any], summaries: str, env: dict[str, str]) -> str:
    """Open, update or close the issue; returns what it did."""
    server = env.get("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{gh.repo}/actions/runs/{env.get('GITHUB_RUN_ID', '')}"
    sha = env.get("GITHUB_SHA", "")
    issue = gh.open_issue()
    failed = failed_jobs(needs)
    if not failed:
        if issue is None:
            return "green; no open issue"
        number = issue["number"]
        gh.call("POST", f"/issues/{number}/comments", {"body": f"Green again: [run]({run_url})."})
        gh.call("PATCH", f"/issues/{number}", {"state": "closed", "state_reason": "completed"})
        return f"green; closed #{number}"
    green = gh.last_green_sha(env.get("NIGHTLY_WORKFLOW", "nightly.yml"))
    compare = f"{server}/{gh.repo}/compare/{green}...{sha}" if green and green != sha else None
    body = report_body(failed, run_url, compare, summaries, sha)
    if issue is not None:
        gh.call("POST", f"/issues/{issue['number']}/comments", {"body": body})
        return f"failed; commented on #{issue['number']}"
    today = datetime.now(UTC).date().isoformat()
    created = gh.call(
        "POST",
        "/issues",
        {
            "title": f"{TITLE_PREFIX}{today}): {', '.join(failed)}",
            "body": body,
            "labels": REPORT_LABELS,
        },
    )
    return f"failed; opened #{created['number']}"


def main(argv: list[str] | None = None) -> int:
    """Entry point for the nightly workflow's report job."""
    parser = argparse.ArgumentParser(prog="ci_nightly", description="nightly failure issue")
    parser.add_argument("--needs", required=True, help="toJSON(needs) of the report job")
    parser.add_argument("--summaries", type=Path, default=None)
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    print(run(gh, json.loads(args.needs), collect_summaries(args.summaries), dict(os.environ)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
