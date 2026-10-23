#!/usr/bin/env python3
"""Start tonight's nightly, and raise an alarm when no nightly completed (CI tier 5, #1304).

GitHub runs ``schedule`` best-effort: the nightly's 18:00 UTC cron started about three hours late
and on 2026-10-22 never ran, which looked exactly like a quiet night. A green nightly tags the next
patch version (#1303), so a missing one stalls the version silently. Two subcommands, run by
hp-laptop's own timers (``tools/ci/nightly-start.timer`` and ``tools/ci/nightly-watchdog.timer``,
ADR-0021 Amendment 8 as amended) and, as the fallback, by ``.github/workflows/nightly-watch.yml``:

- ``start``: dispatch ``nightly.yml`` from ``main`` with ``night=true``, unless tonight's night run
  already exists (created since tonight's 18:00 UTC slot, less an hour of slack). Whichever of the
  host timer and the fallback schedule comes first starts the night; the other finds it and stops,
  so a night runs once.
- ``check``: when no night run has *completed* on ``main`` in the last 26 hours and none started in
  that window is still queued or running, open one ``Nightly missing (YYYY-MM-DD)`` issue
  (``source/nightly``, ``type/ci``, ``priority/high``), or comment once per missed night on the one
  already open. When a night has completed again, close it.

A night run is one the schedule started (before #1304) or a dispatch titled ``Nightly`` (the
workflow's ``run-name`` for ``night=true``); a hand run of the workflow without it is not a night.

Standard library only; the GitHub REST API (hp-laptop fetches no git from github.com, #518). The
token is ``GITHUB_TOKEN`` or ``GH_TOKEN``, else ``gh auth token`` (the host's own login).

    python3 scripts/ci_nightly_watchdog.py start|check [--repo OWNER/REPO] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote

WORKFLOW = "nightly.yml"
NIGHT_TITLE = "Nightly"  # nightly.yml's run-name for a night run
SLOT_HOUR = 18  # tonight's nightly starts at 18:00 UTC (02:00 Asia/Shanghai)
SLACK = timedelta(hours=1)  # a run created a little before the slot still counts as tonight's
WINDOW = timedelta(hours=26)
LABEL = "source/nightly"
TITLE_PREFIX = "Nightly missing ("
LABELS = [LABEL, "type/ci", "priority/high"]
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
SERVER = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
ATTEMPTS = 4


def parse(stamp: str) -> datetime:
    """A GitHub timestamp (``2026-10-22T21:06:12Z``) as an aware UTC datetime."""
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(UTC)


def is_night(run: dict[str, Any]) -> bool:
    """A run that is a night: the old schedule, or a dispatch with ``night=true``."""
    event = run.get("event")
    return event == "schedule" or (
        event == "workflow_dispatch" and run.get("display_title") == NIGHT_TITLE
    )


def tonight(now: datetime) -> datetime:
    """The latest 18:00 UTC slot at or before ``now``."""
    slot = now.astimezone(UTC).replace(hour=SLOT_HOUR, minute=0, second=0, microsecond=0)
    return slot if slot <= now else slot - timedelta(days=1)


def tonights_run(runs: list[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
    """The night run created for tonight's slot, if one exists."""
    since = tonight(now) - SLACK
    found = [r for r in runs if is_night(r) and parse(r["created_at"]) >= since]
    return max(found, key=lambda r: parse(r["created_at"])) if found else None


@dataclass(frozen=True)
class Verdict:
    """What ``check`` concluded: ``missing`` names the night, ``last`` the last completed run."""

    missing: bool
    night: date
    last: dict[str, Any] | None
    running: dict[str, Any] | None


def judge(runs: list[dict[str, Any]], now: datetime) -> Verdict:
    """Whether a night is missing: none completed in ``WINDOW`` and none in it is still going."""
    nights = [r for r in runs if is_night(r)]
    done = [r for r in nights if r.get("status") == "completed"]
    last = max(done, key=lambda r: parse(r["updated_at"])) if done else None
    # A queued run from long ago is a stalled runner, not a night in progress: only a run created
    # inside the window keeps the alarm quiet.
    going = [
        r
        for r in nights
        if r.get("status") != "completed" and now - parse(r["created_at"]) <= WINDOW
    ]
    running = max(going, key=lambda r: parse(r["created_at"])) if going else None
    recent = last is not None and now - parse(last["updated_at"]) <= WINDOW
    return Verdict(not recent and running is None, tonight(now).date(), last, running)


def marker(night: date) -> str:
    """The hidden line that keeps one alarm per missed night."""
    return f"<!-- nightly-missing:{night.isoformat()} -->"


def missing_body(verdict: Verdict, repo: str) -> str:
    """The issue body (or comment) for a missed night."""
    last = verdict.last
    if last is None:
        seen = "No nightly run on `main` has completed in the last 50 runs of the workflow."
    else:
        seen = (
            f"The last completed nightly on `main`: [run {last['id']}]({last['html_url']}), "
            f"{last.get('conclusion') or 'no conclusion'}, finished {last['updated_at']}."
        )
    hours = int(WINDOW.total_seconds() // 3600)
    return "\n".join(
        [
            marker(verdict.night),
            f"No nightly completed on `main` in the last {hours} hours, and none is running.",
            "",
            seen,
            f"Expected: the night of {verdict.night.isoformat()}, started at "
            f"{SLOT_HOUR:02d}:00 UTC by hp-laptop's `nightly-start.timer` (the `nightly-watch.yml` "
            "schedule is the fallback).",
            "",
            "A green nightly tags the next patch version (#1303), so the version is stalled until "
            "one completes. Check the timer (`systemctl --user status nightly-start.timer` on "
            "hp-laptop) and the `ppma-gate` runner, then start the night by hand:",
            "",
            "```bash",
            f"gh workflow run {WORKFLOW} --repo {repo} --ref main -f night=true",
            "```",
            "",
            "The next completed nightly closes this issue (#1304).",
        ]
    )


class GitHub:
    """The REST calls the watchdog needs, with bounded retries."""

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
        for attempt in range(1, ATTEMPTS + 1):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    raw = response.read()
                return json.loads(raw) if raw else None
            except urllib.error.HTTPError as error:
                if error.code < 500 or attempt == ATTEMPTS:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == ATTEMPTS:
                    raise
            time.sleep(5 * 2**attempt)
        raise AssertionError("unreachable")

    def runs(self) -> list[dict[str, Any]]:
        """The newest runs of the nightly workflow on ``main``."""
        found = self.call("GET", f"/actions/workflows/{WORKFLOW}/runs?branch=main&per_page=50")
        return list((found or {}).get("workflow_runs") or [])

    def open_alarms(self) -> list[dict[str, Any]]:
        """Open ``Nightly missing (…`` issues, oldest first."""
        issues = self.call("GET", f"/issues?state=open&labels={quote(LABEL)}&per_page=100")
        found = [
            dict(i)
            for i in issues or []
            if "pull_request" not in i and str(i.get("title", "")).startswith(TITLE_PREFIX)
        ]
        return sorted(found, key=lambda i: int(i["number"]))


def check(gh: GitHub, now: datetime, dry_run: bool = False) -> str:
    """Open, comment on or close the alarm; returns what it did."""
    verdict = judge(gh.runs(), now)
    alarms = gh.open_alarms()
    if not verdict.missing:
        run = verdict.running or verdict.last
        state = "running" if verdict.running else "completed"
        if not alarms:
            return f"ok: a nightly {state} recently (run {run['id'] if run else '?'})"
        numbers = ", ".join(f"#{a['number']}" for a in alarms)
        if dry_run:
            return f"ok; would close {numbers}"
        for alarm in alarms:
            link = f"[run {run['id']}]({run['html_url']})" if run else "a run"
            gh.call(
                "POST",
                f"/issues/{alarm['number']}/comments",
                {"body": f"A nightly is {state} again: {link}."},
            )
            gh.call(
                "PATCH",
                f"/issues/{alarm['number']}",
                {"state": "closed", "state_reason": "completed"},
            )
        return f"ok; closed {numbers}"
    title = f"{TITLE_PREFIX}{verdict.night.isoformat()})"
    if any(a["title"] == title for a in alarms):
        return f"missing; already reported in an open {title!r}"
    body = missing_body(verdict, gh.repo)
    if alarms:
        number = alarms[0]["number"]
        comments = gh.call("GET", f"/issues/{number}/comments?per_page=100") or []
        if any(marker(verdict.night) in str(c.get("body", "")) for c in comments):
            return f"missing; already commented on #{number}"
        if dry_run:
            return f"missing; would comment on #{number}"
        gh.call("POST", f"/issues/{number}/comments", {"body": body})
        return f"missing; commented on #{number}"
    if dry_run:
        return f"missing; would open {title!r}"
    created = gh.call("POST", "/issues", {"title": title, "body": body, "labels": LABELS})
    return f"missing; opened #{created['number']}"


def start(gh: GitHub, now: datetime, dry_run: bool = False) -> str:
    """Dispatch tonight's nightly unless it already exists; returns what it did."""
    run = tonights_run(gh.runs(), now)
    if run is not None:
        return f"tonight's nightly already exists: run {run['id']} ({run.get('status')})"
    if dry_run:
        return f"would dispatch {WORKFLOW} from main with night=true"
    gh.call(
        "POST",
        f"/actions/workflows/{WORKFLOW}/dispatches",
        {"ref": "main", "inputs": {"night": "true"}},
    )
    return f"dispatched {WORKFLOW} from main with night=true"


def token() -> str:
    """The workflow's token, else the host's ``gh`` login."""
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    done = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    """Entry point for the host timers and the fallback workflow."""
    parser = argparse.ArgumentParser(prog="ci_nightly_watchdog", description=__doc__.split("\n")[0])
    parser.add_argument("mode", choices=["start", "check"])
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "Jianyu010/PPMA"))
    parser.add_argument(
        "--dry-run", action="store_true", help="say what it would do, write nothing"
    )
    args = parser.parse_args(argv)
    gh = GitHub(args.repo, token())
    act = start if args.mode == "start" else check
    print(f"nightly-watchdog {args.mode}: {act(gh, datetime.now(UTC), args.dry_run)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
