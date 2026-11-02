"""Nightly report (CI tier 5, ADR-0021): one `nightly-failure` issue, opened, updated or closed.

PPMA's own since the health suite retired (#1028).
Runs last in ``.github/workflows/nightly.yml`` with the results of the other jobs:

- something failed and no nightly report issue (``source/nightly``, titled ``Nightly failed (…``)
  is open: open one with the failed jobs, the run link, the commit range since the last green
  nightly, and the scenario summaries;
- something failed and the issue is open: comment the same on it (one issue, not one per night);
- everything passed: close the open issue with a link to the green run.

It also maintains the red-streak state (#2067): one open issue titled
``Nightly red streak (<n>)`` with label ``nightly/red``. A red *scheduled* night raises ``n``; a
green full night (check, soak and live ran and passed) closes it. That issue is the only state
``scripts/ci_merge.py`` reads to throttle feature merges, and a dedicated state issue means
closing a red-night failure issue for an unrelated reason cannot lift the throttle. A hand-run
green night lifts it only after a person comments ``<!-- ppma-nightly:verified -->`` on the state
or on the open red-night issue.

Standard library only; the GitHub REST API with the workflow's ``GITHUB_TOKEN``.

    python3 scripts/ci_nightly.py --needs '<toJSON(needs)>' --summaries <dir>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

LABEL = "source/nightly"
TITLE_PREFIX = "Nightly failed ("
RED_MARK = "<!-- nightly-red: sha={sha} run={run} -->"
"""#2063: how ``scripts/ci_bisect.py`` finds the issue of this red night (and its run id)."""
REPORT_LABELS = ["type/ci", LABEL, "priority/high"]
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
SUMMARY_LIMIT = 6000

# #2067: the red-streak state issue. The marker is the machine-readable record; the title is for
# people. ``scripts/ci_gate.py`` holds the reader's copies (THROTTLE_LABEL, THROTTLE_TITLE).
STATE_LABEL = "nightly/red"
STATE_TITLE = "Nightly red streak ("
STATE_LABELS = ["type/ci", STATE_LABEL, "priority/high"]
STATE_MARK = re.compile(r"<!-- ppma-nightly-state: run=(\d+) streak=(\d+) hard=([01]) -->")
STATE_STREAK = re.compile(r"^Nightly red streak \((\d+)\)$")
VERIFIED = "<!-- ppma-nightly:verified -->"
HARD_JOBS = ("soak", "live")
"""A red night in the real-model lanes is a hard-invariant failure: it throttles at once (#2067)."""
SECONDARY_JOBS = frozenset(("secondary-plan", "secondary-run", "secondary-row", "secondary"))
"""Secondary platform rows rotate across nights; failures do not throttle merges (#2102)."""


def secondary_failure(needs: dict[str, Any]) -> tuple[str, str] | None:
    """If a secondary platform row ran and failed or was blocked, return (row_name, reason)."""
    for name in ("secondary-run", "secondary-plan", "secondary-row", "secondary"):
        job = needs.get(name)
        if not job or not isinstance(job, dict):
            continue
        outputs = job.get("outputs", {})
        row = outputs.get("row") or outputs.get("platform")
        if not row:
            plan = needs.get("secondary-plan", {})
            if isinstance(plan, dict):
                plan_outs = plan.get("outputs", {})
                row = plan_outs.get("row") or plan_outs.get("platform")
        row = row or "secondary"
        state = outputs.get("state")
        reason = outputs.get("reason", "")
        res = job.get("result")
        if res in ("failure", "timed_out") or state in ("FAIL", "BLOCKED"):
            return str(row), str(reason or state or res or "failure")
    return None


def failed_jobs(needs: dict[str, Any]) -> list[str]:
    """Jobs whose result is not success (failure, cancelled, skipped by a failure)."""
    sec = secondary_failure(needs)
    result: list[str] = []
    for name, job in sorted(needs.items()):
        if job.get("result") != "success":
            if name in SECONDARY_JOBS:
                state = job.get("outputs", {}).get("state")
                is_fail = job.get("result") in ("failure", "timed_out")
                if not is_fail and state not in ("FAIL", "BLOCKED"):
                    continue
                if sec:
                    result.append(f"{name} ({sec[0]})")
                else:
                    result.append(name)
            else:
                result.append(name)
    return result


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
    failed: list[str],
    run_url: str,
    compare_url: str | None,
    summaries: str,
    sha: str,
    run: str,
    *,
    secondary_info: tuple[str, str] | None = None,
) -> str:
    """The issue body (or comment) for a failed night."""
    lines = [
        f"The nightly run on `{sha[:7]}` failed: [run]({run_url}).",
        "",
        "Failed jobs: " + ", ".join(f"`{name}`" for name in failed),
        "",
    ]
    if secondary_info:
        lines += [
            f"Secondary platform row failure: `{secondary_info[0]}` ({secondary_info[1]}).",
            "",
        ]
    lines += [
        f"Commits since the last green nightly: {compare_url}"
        if compare_url
        else "No earlier green nightly to compare with.",
    ]
    if summaries:
        lines += ["", "### Scenario summaries", "", summaries]
    lines += [
        "",
        "The next green nightly closes this issue. Reproduce locally with `make nightly`.",
        "",
        # #2063: the culprit bisect finds this red night's issue by this marker, and keys its
        # one-comment-per-attempt rule on the run id.
        RED_MARK.format(sha=sha, run=run),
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

    def state_issue(self) -> dict[str, Any] | None:
        """The open red-streak state issue (``nightly/red``, ``Nightly red streak (``)."""
        issues = self.call("GET", f"/issues?state=open&labels={quote(STATE_LABEL)}&per_page=100")
        for issue in issues or []:
            if "pull_request" not in issue and str(issue.get("title", "")).startswith(STATE_TITLE):
                return dict(issue)
        return None

    def verified(self, *numbers: int | None) -> bool:
        """Whether a person left ``VERIFIED`` on one of ``numbers`` (a hand-run green's lift)."""
        for number in numbers:
            if number is None:
                continue
            comments = self.call("GET", f"/issues/{number}/comments?per_page=100") or []
            if any(VERIFIED in str(comment.get("body") or "") for comment in comments):
                return True
        return False


def scheduled(env: dict[str, str]) -> bool:
    """Whether this run is a scheduled night rather than a hand run.

    hp-laptop's timer dispatches the night with ``night=true``; the workflow's own ``schedule`` is
    the fallback starter (#1304). Both are scheduled nights for the streak; ``Nightly (by hand)``
    is not.
    """
    return env.get("GITHUB_EVENT_NAME") == "schedule" or env.get("NIGHT") == "true"


UNJUDGED = frozenset({"cancelled", "skipped", "stale"})
"""A cancelled duplicate-guard run and a skipped night were never judged (#2067)."""
NOT_RED = frozenset({"success"}) | UNJUDGED


def night_ran(needs: dict[str, Any]) -> bool:
    """Whether the night reached its checks at all (a cancelled duplicate did not)."""
    return needs.get("check", {}).get("result") not in UNJUDGED


def red_night(needs: dict[str, Any]) -> bool:
    """Whether any primary job that ran failed; secondary rows do not throttle (#2102)."""
    return any(
        job.get("result") not in NOT_RED
        for name, job in needs.items()
        if name not in SECONDARY_JOBS
    )


def hard_failure(needs: dict[str, Any]) -> bool:
    """Whether the night failed in the real-model lanes (soak/live), not only in tier 1."""
    return any(needs.get(name, {}).get("result") in ("failure", "timed_out") for name in HARD_JOBS)


def full_night(needs: dict[str, Any], summaries: Path | None) -> bool:
    """Whether check, soak and live all ran and passed (a night that proves main again).

    ``needs`` alone cannot tell "ran and passed" from "switched off": a job whose steps were all
    skipped still reports ``success``. The soak and live jobs always write their summary when they
    ran, so a non-empty summary under each is the evidence that the lane was not off.
    """
    if any(needs.get(name, {}).get("result") != "success" for name in ("check", "soak", "live")):
        return False
    if summaries is None or not summaries.is_dir():
        return False
    for name in ("soak", "live"):
        files = [path for path in (summaries / name).glob("summary.md") if path.is_file()]
        if not any(path.read_text(encoding="utf-8").strip() for path in files):
            return False
    return True


def parse_state(issue: dict[str, Any]) -> tuple[int, bool, str] | None:
    """``(streak, hard, run)`` from the state issue, or ``None`` when it cannot be read."""
    body = str(issue.get("body") or "")
    marker = STATE_MARK.search(body)
    if marker:
        return int(marker.group(2)), marker.group(3) == "1", marker.group(1)
    title = STATE_STREAK.match(str(issue.get("title") or ""))
    if title:  # a body edited without its marker still carries the streak in the title
        return int(title.group(1)), False, ""
    return None


def state_body(streak: int, hard: bool, run: str, run_url: str) -> str:
    """The state issue's body: what the streak is and what it changes for merges."""
    kind = " (including a hard-invariant failure in soak/live)" if hard else ""
    lines = [
        f"Main's nightly has been red for **{streak}** consecutive scheduled night(s){kind}.",
        "",
        f"Latest red night: [run]({run_url}).",
        "",
        "While this issue is open the merger holds PRs labelled `type/feature`, "
        "`type/enhancement`, `new feature` and `type/perf` (a soft tree closure, #2067). Bug "
        "fixes, docs, tests, CI and `priority/critical` security fixes still merge. The owner "
        "lifts one merge with `pr/hold-override`.",
        "",
        "A green full night (check, soak and live ran and passed) closes this issue. A hand-run "
        f"green night lifts it only with `{VERIFIED}` on this issue or on the red-night issue.",
        "",
        f"<!-- ppma-nightly-state: run={run} streak={streak} hard={'1' if hard else '0'} -->",
    ]
    return "\n".join(lines)


def update_state(
    gh: GitHub,
    needs: dict[str, Any],
    summaries: Path | None,
    env: dict[str, str],
    *,
    night_issue: dict[str, Any] | None = None,
) -> str:
    """Raise, keep or close the red-streak state; returns what it did (#2067).

    Idempotent per run: the marker records the run that last wrote the state, so re-running the
    report job of the same night neither counts the night twice nor comments twice.
    """
    server = env.get("GITHUB_SERVER_URL", "https://github.com")
    run = env.get("GITHUB_RUN_ID", "")
    run_url = f"{server}/{gh.repo}/actions/runs/{run}"
    issue = gh.state_issue()
    parsed = parse_state(issue) if issue is not None else None
    if issue is not None and parsed is None:
        # A malformed body is healed below on the next red night; it is not a green night.
        print("::warning::the nightly state issue has no readable streak marker")
    streak, hard, seen = parsed if parsed else (0, False, "")
    if run and seen == run:
        return "state unchanged (this run is already recorded)"
    if not night_ran(needs):
        return "state unchanged (the night did not run)"
    red = red_night(needs)
    if not scheduled(env):
        if red or not full_night(needs, summaries):
            return "state unchanged (a hand run is not a night)"
        if issue is None:
            return "state unchanged (a hand-run green cannot lift a state that is not open)"
        failure = night_issue.get("number") if night_issue else None
        if not gh.verified(issue.get("number"), failure):
            return "state unchanged (a hand-run green needs the verified marker)"
        gh.call(
            "POST",
            f"/issues/{issue['number']}/comments",
            {"body": f"Verified hand-run green night: [run]({run_url}). The throttle lifts."},
        )
        gh.call(
            "PATCH", f"/issues/{issue['number']}", {"state": "closed", "state_reason": "completed"}
        )
        return f"green (hand run, verified); state #{issue['number']} closed"
    if red:
        streak += 1
        hard = hard_failure(needs)
        title = f"{STATE_TITLE}{streak})"
        body = state_body(streak, hard, run, run_url)
        if issue is None:
            created = gh.call(
                "POST", "/issues", {"title": title, "body": body, "labels": STATE_LABELS}
            )
            number = int(created["number"])
        else:
            number = int(issue["number"])
            gh.call("PATCH", f"/issues/{number}", {"title": title, "body": body})
            gh.call(
                "POST",
                f"/issues/{number}/comments",
                {
                    "body": f"Nightly red again (streak {streak}): [run]({run_url})."
                    + (
                        " Soak/live failed: the throttle holds feature merges at once."
                        if hard
                        else ""
                    )
                },
            )
        return f"red; streak {streak}; state #{number}"
    if not full_night(needs, summaries):
        return "state unchanged (a green night that did not run soak and live proves nothing)"
    if issue is None:
        return "green; no open state"
    gh.call(
        "POST",
        f"/issues/{issue['number']}/comments",
        {"body": f"Green full night: [run]({run_url}). The throttle lifts."},
    )
    gh.call("PATCH", f"/issues/{issue['number']}", {"state": "closed", "state_reason": "completed"})
    return f"green; state #{issue['number']} closed"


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
    body = report_body(
        failed,
        run_url,
        compare,
        summaries,
        sha,
        env.get("GITHUB_RUN_ID", ""),
        secondary_info=secondary_failure(needs),
    )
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
    needs = json.loads(args.needs)
    env = dict(os.environ)
    # #2067: read the report issue before `run`, which closes it on a green night; a verified
    # marker left on that issue must still lift a hand-run throttle (review F1).
    night_issue = gh.open_issue()
    print(run(gh, needs, collect_summaries(args.summaries), env))
    print(update_state(gh, needs, args.summaries, env, night_issue=night_issue))
    return 0


if __name__ == "__main__":
    sys.exit(main())
