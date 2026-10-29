#!/usr/bin/env python3
"""Alarm when a workflow fails where no pull request can show it (#2027).

A failed Actions run is visible only when a pull request carries it as a red check, or through
``nightly-watch.yml``, which watches the nightly alone. A run triggered by an issue, a schedule or
a hand dispatch carries no pull request, so its failure is visible nowhere: ``Issue triage``
breaking means human-filed issues stop getting ``agent/human-only`` (§16 rule 3 depends on that
label), and a report-only job such as ``Cadence evidence`` stopping says nothing at all.

``check`` reads the completed runs of the last 26 hours — a daily sweep with a day of slack, so a
failure is seen at least once — and treats a run as a **silent failure** when it failed and no
pull request is attached to it:

- ``pull_request``/``pull_request_target``/``merge_group`` runs are skipped: their failure already
  sits on the pull request as a red check (the merge queue shows its own).
- ``workflow_call`` children are skipped: the caller that invoked them carries the failure.
- cancelled, skipped and stale runs are normal concurrency outcomes: they are neither a failure
  nor proof of a green run, so they can neither raise an alarm nor close one.
- this workflow is skipped: an alarmer that alarms about itself could report nothing else.

A workflow with a run still going after its newest completed run is left alone for that check: a
rerun in flight decides itself within a day, and a run stuck in the queue ages out of ``WINDOW``.

One open issue per workflow, titled ``Workflow failed outside a PR: <workflow>``, is kept while
that workflow's newest completed run outside a pull request is a failure; each further failing run
comments on it once, keyed by a hidden marker, so a rerun is idempotent. When the workflow's
newest run outside a pull request succeeds, the issue is commented and closed. An earlier failure
that a later green run superseded is therefore left alone — the alarm is "this workflow is red
now", not a failure log.

Standard library only (the script is fetched by its workflow as a single file, so it cannot import
its siblings); the GitHub REST API, with the GET-retry/write-once discipline of
``scripts/ci_nightly_watchdog.py`` (#1312). The token is ``GITHUB_TOKEN`` or ``GH_TOKEN``, else
``gh auth token``.

    python3 scripts/ci_workflow_health.py check [--repo OWNER/REPO] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

WINDOW = timedelta(hours=26)  # a daily sweep with a day of slack: every failure is seen once
FAILED = frozenset({"failure", "timed_out", "startup_failure"})
RUNNING = frozenset({"queued", "in_progress", "waiting", "pending", "requested"})
# A completed run that decided nothing: it neither fails nor proves the workflow green, so it can
# neither raise an alarm nor close one (#2027 review F1).
INCONCLUSIVE = frozenset({"cancelled", "skipped", "stale", "neutral", "action_required"})
PR_EVENTS = frozenset({"pull_request", "pull_request_target", "merge_group"})
OWN_WORKFLOW = "Workflow health"
LABELS = ["source/routine", "type/ci", "priority/high"]
TITLE_PREFIX = "Workflow failed outside a PR: "
PAGE_SIZE = 100
MAX_PAGES = 10  # 1 000 runs a day is far above this repository's busiest stretch
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
ATTEMPTS = 4


def parse(stamp: str) -> datetime:
    """A GitHub timestamp (``2026-10-22T21:06:12Z``) as an aware UTC datetime."""
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(UTC)


def workflow_name(run: dict[str, Any]) -> str:
    """The run's workflow name, falling back to its file when GitHub could not read the name."""
    name = str(run.get("name") or "").strip()
    return name or str(run.get("path") or "").rsplit("/", 1)[-1] or "unknown workflow"


def finished_at(run: dict[str, Any]) -> datetime:
    """When the run ended (a completed run always carries ``updated_at``)."""
    return parse(str(run.get("updated_at") or run["created_at"]))


def silent_failure(run: dict[str, Any]) -> bool:
    """Whether this run failed where no pull request shows it (#2027)."""
    return (
        run.get("status") == "completed"
        and run.get("conclusion") in FAILED
        and run.get("event") not in PR_EVENTS
        and run.get("event") != "workflow_call"
        and workflow_name(run) != OWN_WORKFLOW
    )


def visible(run: dict[str, Any]) -> bool:
    """A run of a workflow whose failures a pull request would not show."""
    return (
        run.get("event") not in PR_EVENTS
        and run.get("event") != "workflow_call"
        and workflow_name(run) != OWN_WORKFLOW
    )


@dataclass(frozen=True)
class Verdict:
    """One workflow's standing: its newest visible run, the failures, and what is in flight."""

    name: str
    newest: dict[str, Any]
    failing: tuple[dict[str, Any], ...]
    running: dict[str, Any] | None = None

    @property
    def red(self) -> bool:
        """Whether the newest decisive run outside a pull request is still a failure."""
        return silent_failure(self.newest)


def judge(runs: list[dict[str, Any]], now: datetime) -> list[Verdict]:
    """The verdict of every workflow with a decisive run in ``WINDOW``, red ones first.

    A run that decided nothing — cancelled, skipped, stale, neutral, action_required — is not the
    workflow's newest run: it neither raises an alarm nor closes one (#2027 review F1), so a
    failure behind it stays reported.
    """
    since = now - WINDOW
    completed: dict[str, list[dict[str, Any]]] = {}
    running: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        if not visible(run):
            continue
        name = workflow_name(run)
        if run.get("status") == "completed":
            if finished_at(run) >= since and run.get("conclusion") not in INCONCLUSIVE:
                completed.setdefault(name, []).append(run)
        elif run.get("status") in RUNNING and parse(str(run["created_at"])) >= since:
            running.setdefault(name, []).append(run)
    verdicts = []
    for name, found in completed.items():
        ordered = sorted(found, key=finished_at, reverse=True)
        newest = ordered[0]
        in_flight = [
            run
            for run in running.get(name, [])
            if parse(str(run["created_at"])) >= finished_at(newest)
        ]
        verdicts.append(
            Verdict(
                name=name,
                newest=newest,
                failing=tuple(run for run in ordered if silent_failure(run)),
                running=max(in_flight, key=lambda run: parse(str(run["created_at"])))
                if in_flight
                else None,
            )
        )
    return sorted(verdicts, key=lambda verdict: (not verdict.red, verdict.name))


def slug(name: str) -> str:
    """A stable, case-folded form of a workflow name for a hidden marker."""
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or "workflow"


def marker(name: str) -> str:
    """The hidden line that keeps one issue per workflow."""
    return f"<!-- workflow-health:{slug(name)} -->"


def run_marker(run: dict[str, Any]) -> str:
    """The hidden line that keeps one comment per failing run."""
    return f"<!-- workflow-health-run:{run['id']} -->"


def title(name: str) -> str:
    """The alarm issue's title for one workflow."""
    return f"{TITLE_PREFIX}{name}"


def run_row(run: dict[str, Any]) -> str:
    """One failing run as a Markdown table row."""
    branch = str(run.get("head_branch") or "-")
    return (
        f"| [{run['id']}]({run.get('html_url')}) | {run.get('event')} | `{branch}` "
        f"| {run.get('conclusion')} | {run.get('updated_at')} |"
    )


def body(verdict: Verdict) -> str:
    """The issue body for a workflow whose newest visible run is a failure."""
    count = len(verdict.failing)
    rows = "\n".join(run_row(run) for run in verdict.failing)
    return "\n".join(
        [
            marker(verdict.name),
            f"`{verdict.name}` failed outside a pull request, so no red check sits on any PR.",
            "",
            "| run | event | branch | conclusion | finished |",
            "| --- | --- | --- | --- | --- |",
            rows,
            "",
            f"{count} failing run{'s' if count != 1 else ''} in the last "
            f"{int(WINDOW.total_seconds() // 3600)} hours; the newest one is still the workflow's "
            "latest run outside a pull request.",
            "",
            "A failure a pull request carries already shows as a red check on it, a cancelled or "
            "skipped run is concurrency rather than failure, and a `workflow_call` child is "
            "carried by its caller — those are not reported here. This issue closes itself once "
            f"`{verdict.name}` completes a run outside a pull request green (#2027).",
            "",
            # The runs above are reported: a later check must not comment them again (#2027 F2).
            *(run_marker(run) for run in verdict.failing),
        ]
    )


def comment_body(verdict: Verdict, run: dict[str, Any]) -> str:
    """The comment for one more failing run on an alarm that is already open."""
    return "\n".join(
        [
            run_marker(run),
            f"Another failing run: [{run['id']}]({run.get('html_url')}) — "
            f"`{run.get('event')}` on `{run.get('head_branch') or '-'}`, "
            f"{run.get('conclusion')}, finished {run.get('updated_at')}.",
            "",
            f"`{verdict.name}` still has {len(verdict.failing)} failing run"
            f"{'s' if len(verdict.failing) != 1 else ''} in the window.",
        ]
    )


def closed_body(name: str, run: dict[str, Any]) -> str:
    """The comment closing an alarm: the workflow's newest run outside a pull request is green."""
    return (
        f"`{name}` is green again: [{run['id']}]({run.get('html_url')}) — "
        f"`{run.get('event')}` on `{run.get('head_branch') or '-'}`, {run.get('conclusion')}, "
        f"finished {run.get('updated_at')}."
    )


class GitHub:
    """The REST calls the alarm needs, with bounded retries."""

    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """One REST call; returns parsed JSON (None for an empty body).

        Retried only for a GET (#1312): a POST whose response was lost may already have taken
        effect — a second comment is a second alarm — so the callers re-read the state instead of
        repeating the write.
        """
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"{API}/repos/{self.repo}{path}", data, method=method)
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        for attempt in range(1, ATTEMPTS + 1):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    raw = response.read()
                return json.loads(raw) if raw else None
            except urllib.error.HTTPError as error:
                if error.code < 500 or attempt == ATTEMPTS or method != "GET":
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == ATTEMPTS or method != "GET":
                    raise
            time.sleep(5 * 2**attempt)
        raise AssertionError("unreachable")

    def runs(self, now: datetime) -> list[dict[str, Any]]:
        """The completed runs of every workflow that ended inside ``WINDOW``."""
        since = now - WINDOW
        found: dict[int, dict[str, Any]] = {}
        for page in range(1, MAX_PAGES + 1):
            reply = self.call("GET", f"/actions/runs?per_page={PAGE_SIZE}&page={page}")
            batch = [dict(run) for run in (reply or {}).get("workflow_runs") or []]
            if not batch:
                break
            for run in batch:
                found[int(run["id"])] = run
            # Newest first: once a page reaches older than the window, the next one cannot help.
            if min(parse(str(run["created_at"])) for run in batch) < since:
                break
        return [run for run in found.values() if finished_at(run) >= since]

    def open_alarms(self) -> list[dict[str, Any]]:
        """Open ``Workflow failed outside a PR: …`` issues, lowest number first."""
        issues = self.call("GET", f"/issues?state=open&labels={quote(LABELS[0])}&per_page=100")
        found = [
            dict(issue)
            for issue in issues or []
            if "pull_request" not in issue and str(issue.get("title", "")).startswith(TITLE_PREFIX)
        ]
        return sorted(found, key=lambda issue: int(issue["number"]))

    def comments(self, number: int) -> list[dict[str, Any]]:
        """Every comment on one issue."""
        return list(self.call("GET", f"/issues/{number}/comments?per_page=100") or [])


TRANSIENT = (urllib.error.URLError, TimeoutError)  # HTTPError is a URLError


def once(gh: GitHub, method: str, path: str, body: Any = None) -> tuple[bool, Any]:
    """A write made exactly once: ``(True, reply)``, or ``(False, None)`` when it is ambiguous."""
    try:
        return True, gh.call(method, path, body)
    except urllib.error.HTTPError as error:
        if error.code < 500:  # a 4xx is a definite refusal, not an ambiguity
            raise
        return False, None
    except TRANSIENT:
        return False, None


def reported(issue: dict[str, Any], comments: list[dict[str, Any]]) -> str:
    """The issue's body and every comment, as one text to look for a marker in."""
    bodies = [str(issue.get("body") or ""), *(str(c.get("body") or "") for c in comments)]
    return "\n".join(bodies)


def keep_alarm(gh: GitHub, verdict: Verdict, issue: dict[str, Any], dry_run: bool) -> int:
    """Comment once per failing run the open alarm has not reported yet; returns the count.

    The body reports the runs the alarm opened with, so it counts as reported too (#2027 F2).
    """
    number = int(issue["number"])
    seen = reported(issue, gh.comments(number))
    added = 0
    for run in verdict.failing:
        if run_marker(run) in seen:
            continue
        if dry_run:
            added += 1
            continue
        once(gh, "POST", f"/issues/{number}/comments", {"body": comment_body(verdict, run)})
        # Whether or not the response arrived, the marker is the proof (#1312).
        seen = reported(issue, gh.comments(number))
        if run_marker(run) not in seen:
            raise RuntimeError(f"could not comment on #{number}: the comment is not there")
        added += 1
    return added


def open_alarm(gh: GitHub, verdict: Verdict, dry_run: bool) -> str:
    """Open the alarm for a red workflow; returns what it did."""
    if dry_run:
        return f"{verdict.name}: would open {title(verdict.name)!r}"
    sent, created = once(
        gh,
        "POST",
        "/issues",
        {"title": title(verdict.name), "body": body(verdict), "labels": LABELS},
    )
    if not sent:
        # A lost response may still have opened it: the issue list is the proof (#1312).
        opened = [a for a in gh.open_alarms() if a.get("title") == title(verdict.name)]
        if not opened:
            raise RuntimeError(f"could not open {title(verdict.name)!r}: no issue was created")
        return f"{verdict.name}: opened #{opened[0]['number']} (the response was lost)"
    return f"{verdict.name}: opened #{created['number']}"


def close_alarm(gh: GitHub, verdict: Verdict, issue: dict[str, Any], dry_run: bool) -> str:
    """Comment the green run and close the alarm."""
    number = int(issue["number"])
    if dry_run:
        return f"{verdict.name}: would close #{number}"
    sent, _ = once(
        gh,
        "POST",
        f"/issues/{number}/comments",
        {"body": closed_body(verdict.name, verdict.newest)},
    )
    if sent:
        once(gh, "PATCH", f"/issues/{number}", {"state": "closed", "state_reason": "completed"})
        return f"{verdict.name}: closed #{number}"
    # The comment was not proven; closing on an unrecorded reason is worse than leaving it open.
    return f"{verdict.name}: could not comment on #{number}; left open"


def check(gh: GitHub, now: datetime, dry_run: bool = False) -> str:
    """Alarm every workflow whose newest visible run failed; returns what it did."""
    verdicts = judge(gh.runs(now), now)
    alarms = gh.open_alarms()
    said: list[str] = []
    waiting: list[str] = []
    for verdict in verdicts:
        existing = [alarm for alarm in alarms if alarm.get("title") == title(verdict.name)]
        if verdict.running:
            # A run started after the newest completed one decides for itself within a day.
            waiting.append(verdict.name)
        elif verdict.red:
            if existing:
                added = keep_alarm(gh, verdict, existing[0], dry_run)
                said.append(
                    f"{verdict.name}: already reported in #{existing[0]['number']}"
                    + (f", {added} new run(s)" if added else "")
                )
            else:
                said.append(open_alarm(gh, verdict, dry_run))
        elif existing and verdict.newest.get("conclusion") == "success":
            # Only a green run closes the alarm: nothing else proves the workflow works again.
            said.append(close_alarm(gh, verdict, existing[0], dry_run))
    red = [verdict.name for verdict in verdicts if verdict.red and not verdict.running]
    if not said:
        if waiting:
            return f"ok: a run of {', '.join(waiting)} is still going"
        return f"ok: no workflow failed outside a pull request in the last {WINDOW}"
    return f"{len(red)} red workflow(s); " + "; ".join(said)


def token() -> str:
    """The workflow's token, else the host's ``gh`` login."""
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    done = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    """Entry point for the workflow and for a hand run."""
    parser = argparse.ArgumentParser(prog="ci_workflow_health", description=__doc__.split("\n")[0])
    parser.add_argument("mode", choices=["check"], default="check", nargs="?")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "Jianyu010/PPMA"))
    parser.add_argument(
        "--dry-run", action="store_true", help="say what it would do, write nothing"
    )
    args = parser.parse_args(argv)
    gh = GitHub(args.repo, token())
    print(f"workflow-health {args.mode}: {check(gh, datetime.now(UTC), args.dry_run)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
