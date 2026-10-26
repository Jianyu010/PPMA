#!/usr/bin/env python3
"""Start tonight's nightly once, and raise an alarm when no nightly completed (CI tier 5, #1304).

GitHub runs ``schedule`` best-effort: the nightly's 18:00 UTC cron started about three hours late
and on 2026-10-22 never ran, which looked exactly like a quiet night. A green nightly tags the next
patch version (#1303), so a missing one stalls the version silently. hp-laptop's own timers
(``tools/ci/nightly-start.timer`` and ``tools/ci/nightly-watchdog.timer``, ADR-0021 Amendment 8 as
amended) run ``start`` and ``check``; ``nightly.yml``'s own ``schedule`` stays as the fallback
starter, and ``.github/workflows/nightly-watch.yml`` as the fallback ``check``:

- ``start``: dispatch ``nightly.yml`` from ``main`` with ``night=true``, unless tonight's night run
  already exists (created since tonight's 18:00 UTC slot, less an hour of slack).
- ``guard``: the first job of a *scheduled* ``nightly.yml`` run. When another night run exists for
  tonight, it cancels its own run (every job then skips, and a cancelled run is no completed
  night); otherwise this run is the night. Whichever starter comes first runs the night, once. It
  fails open: an API error lets the run go ahead, as a double night beats none.
- ``check``: when no night run has *completed* on ``main`` in the last 26 hours (a cancelled or
  skipped run does not count) and none created in the last 12 hours is still queued or running,
  open one ``Nightly missing (YYYY-MM-DD)`` issue (``source/nightly``, ``type/ci``,
  ``priority/high``), or comment once per missed night on the one already open. When a night has
  completed again, close it; a night that merely started does not.

A night run is a scheduled one or a dispatch titled ``Nightly`` (the workflow's ``run-name`` for
``night=true``); a hand run of the workflow without it is not a night.

A write is sent once (#1312): a POST whose response was lost may already have taken effect, so
``GitHub.call`` retries only GETs and every write re-reads the state instead of repeating itself —
a dispatch that timed out is not dispatched again, an opened issue or posted comment is not
repeated, and a night has one alarm even when the timer and the fallback check race.

Standard library only; the GitHub REST API (hp-laptop fetches no git from github.com, #518). The
token is ``GITHUB_TOKEN`` or ``GH_TOKEN``, else ``gh auth token`` (the host's own login).

    python3 scripts/ci_nightly_watchdog.py start|check|guard [--repo OWNER/REPO] [--dry-run]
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
# A night's longest plausible run: the soak and live jobs' default caps (300 + 156 min), the report,
# and time in the queue. A run unfinished after this is stuck, not in progress.
RUN_GRACE = timedelta(hours=12)
UNFINISHED = {"cancelled", "skipped", "stale"}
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
    """The night run created for tonight's slot that may still run the night, if one exists."""
    since = tonight(now) - SLACK
    # A cancelled or skipped run never ran the night: e.g. the `nightly` concurrency group cancels
    # a pending run when the other starter's run queues behind it. Counting it would make `guard`
    # cancel the only run left and `start` dispatch none (#1306 review F9).
    found = [
        r
        for r in runs
        if is_night(r) and r.get("conclusion") not in UNFINISHED and parse(r["created_at"]) >= since
    ]
    return max(found, key=lambda r: parse(r["created_at"])) if found else None


@dataclass(frozen=True)
class Verdict:
    """What ``check`` concluded: ``missing`` names the night, ``last`` the last completed run."""

    missing: bool
    completed: bool  # a night ran to the end inside the window
    night: date
    last: dict[str, Any] | None
    running: dict[str, Any] | None


def judge(runs: list[dict[str, Any]], now: datetime) -> Verdict:
    """Whether a night is missing: none ran to the end in ``WINDOW`` and none is plausibly going."""
    nights = [r for r in runs if is_night(r)]
    # A run cancelled or skipped (e.g. a pending run replaced in the `nightly` concurrency group)
    # is `completed` with a fresh `updated_at`, but no night ran: only a run that ended counts.
    done = [
        r
        for r in nights
        if r.get("status") == "completed" and r.get("conclusion") not in UNFINISHED
    ]
    last = max(done, key=lambda r: parse(r["updated_at"])) if done else None
    # Only a run younger than a night's longest plausible run keeps the alarm quiet: `start`
    # dispatches a new run every night, so a stuck nightly always has some young unfinished run,
    # and a 26-hour bound would hide it forever (#1306 review F1).
    going = [
        r
        for r in nights
        if r.get("status") != "completed" and now - parse(r["created_at"]) <= RUN_GRACE
    ]
    running = max(going, key=lambda r: parse(r["created_at"])) if going else None
    recent = last is not None and now - parse(last["updated_at"]) <= WINDOW
    return Verdict(not recent and running is None, recent, tonight(now).date(), last, running)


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
            f"{SLOT_HOUR:02d}:00 UTC by hp-laptop's `nightly-start.timer` (the nightly's own "
            "`schedule` is the fallback).",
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
        """One REST call; returns parsed JSON (None for an empty body).

        Retried only for a GET (#1312): a POST whose response was lost may already have taken
        effect — a second dispatch runs a second night, a second ``POST /issues`` opens a second
        alarm — so the callers re-read the state (``once``) instead of repeating the write.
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


TRANSIENT = (urllib.error.URLError, TimeoutError)  # HTTPError is a URLError


def once(gh: GitHub, method: str, path: str, body: Any = None) -> tuple[bool, Any]:
    """A write made exactly once: ``(True, reply)``, or ``(False, None)`` when it is ambiguous.

    ``GitHub.call`` retries only GETs, so a write that timed out or met a 5xx may or may not
    have taken effect. Each caller re-reads the state instead of repeating it (#1312).
    """
    try:
        return True, gh.call(method, path, body)
    except urllib.error.HTTPError as error:
        if error.code < 500:  # a 4xx is a definite refusal, not an ambiguity
            raise
        return False, None
    except TRANSIENT:
        return False, None


def alarms_titled(alarms: list[dict[str, Any]], title: str) -> list[dict[str, Any]]:
    """The open alarms of one night, lowest number first."""
    return sorted((a for a in alarms if a.get("title") == title), key=lambda a: int(a["number"]))


def close_duplicates(gh: GitHub, same: list[dict[str, Any]]) -> list[int]:
    """Close every alarm of one night but the lowest-numbered; returns the numbers it closed.

    The hourly host timer and ``nightly-watch.yml``'s 23:30 fallback share no lock, so both can
    open an issue for the same night within seconds of each other; #1304 promises exactly one.
    The lowest number is the one the nightly's own close path and people already know.
    """
    if len(same) < 2:
        return []
    kept, closed = int(same[0]["number"]), [int(a["number"]) for a in same[1:]]
    for number in closed:
        once(gh, "POST", f"/issues/{number}/comments", {"body": f"Duplicate of #{kept}; closed."})
        once(
            gh,
            "PATCH",
            f"/issues/{number}",
            {"state": "closed", "state_reason": "not planned"},
        )
    return closed


def check(gh: GitHub, now: datetime, dry_run: bool = False) -> str:
    """Open, comment on or close the alarm; returns what it did."""
    verdict = judge(gh.runs(), now)
    alarms = gh.open_alarms()
    if not verdict.missing:
        if not verdict.completed or not alarms:
            # Only a night that ran to the end closes the alarm; one that merely started may still
            # stall (#1306 review F2).
            run = verdict.last if verdict.completed else verdict.running
            state = "completed" if verdict.completed else "running"
            return f"ok: a nightly {state} recently (run {run['id'] if run else '?'})"
        last = verdict.last
        assert last is not None  # completed: a night ran to the end inside the window
        numbers = ", ".join(f"#{a['number']}" for a in alarms)
        if dry_run:
            return f"ok; would close {numbers}"
        for alarm in alarms:
            body = f"A nightly completed again: [run {last['id']}]({last['html_url']})."
            once(gh, "POST", f"/issues/{alarm['number']}/comments", {"body": body})
            once(
                gh,
                "PATCH",
                f"/issues/{alarm['number']}",
                {"state": "closed", "state_reason": "completed"},
            )
        still = {int(a["number"]) for a in gh.open_alarms()}
        left = [a["number"] for a in alarms if int(a["number"]) in still]
        if left:
            return f"ok; closed {numbers} but {', '.join(f'#{n}' for n in left)} is still open"
        return f"ok; closed {numbers}"
    title = f"{TITLE_PREFIX}{verdict.night.isoformat()})"
    same = alarms_titled(alarms, title)
    merged = [] if dry_run else close_duplicates(gh, same)
    note = f"; closed duplicate {', '.join(f'#{n}' for n in merged)}" if merged else ""
    if same:
        return f"missing; already reported in an open {title!r}{note}"
    body = missing_body(verdict, gh.repo)
    if alarms:
        number = int(alarms[0]["number"])
        comments = gh.call("GET", f"/issues/{number}/comments?per_page=100") or []
        if any(marker(verdict.night) in str(c.get("body", "")) for c in comments):
            return f"missing; already commented on #{number}"
        if dry_run:
            return f"missing; would comment on #{number}"
        if not once(gh, "POST", f"/issues/{number}/comments", {"body": body})[0]:
            # A lost response may still have posted it; the marker is the proof (#1312).
            comments = gh.call("GET", f"/issues/{number}/comments?per_page=100") or []
            if not any(marker(verdict.night) in str(c.get("body", "")) for c in comments):
                raise RuntimeError(f"could not comment on #{number}: the comment is not there")
        return f"missing; commented on #{number}"
    if dry_run:
        return f"missing; would open {title!r}"
    sent, created = once(gh, "POST", "/issues", {"title": title, "body": body, "labels": LABELS})
    if not sent:
        # A lost response may still have opened it: the same-title list is the proof (#1312).
        opened = alarms_titled(gh.open_alarms(), title)
        if not opened:
            raise RuntimeError(f"could not open {title!r}: no issue was created")
        return f"missing; opened #{opened[0]['number']} (the response was lost)"
    # Two checks can open one within seconds of each other: keep the lowest number (#1312).
    merged = close_duplicates(gh, alarms_titled(gh.open_alarms(), title))
    note = f"; closed duplicate {', '.join(f'#{n}' for n in merged)}" if merged else ""
    return f"missing; opened #{created['number']}{note}"


def start(gh: GitHub, now: datetime, dry_run: bool = False) -> str:
    """Dispatch tonight's nightly unless it already exists; returns what it did."""
    run = tonights_run(gh.runs(), now)
    if run is not None:
        return f"tonight's nightly already exists: run {run['id']} ({run.get('status')})"
    if dry_run:
        return f"would dispatch {WORKFLOW} from main with night=true"
    sent, _ = once(
        gh,
        "POST",
        f"/actions/workflows/{WORKFLOW}/dispatches",
        {"ref": "main", "inputs": {"night": "true"}},
    )
    if not sent:
        # A lost response may still have queued the night: dispatching again would run two (#1312).
        run = tonights_run(gh.runs(), now)
        if run is None:
            raise RuntimeError("the dispatch failed and no night run appeared")
        return (
            f"dispatched {WORKFLOW} from main with night=true "
            f"(the response was lost: run {run['id']})"
        )
    return f"dispatched {WORKFLOW} from main with night=true"


def guard(gh: GitHub, now: datetime, own: int, dry_run: bool = False) -> tuple[bool, str]:
    """Whether scheduled run ``own`` is tonight's night; cancels it when another one is."""
    run = tonights_run([r for r in gh.runs() if r.get("id") != own], now)
    if run is None:
        return True, "no other night run tonight: this run is the night"
    if not dry_run:
        gh.call("POST", f"/actions/runs/{own}/cancel")
    return False, f"tonight's night is run {run['id']}: cancelling this duplicate run {own}"


def token() -> str:
    """The workflow's token, else the host's ``gh`` login."""
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    done = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def run_guard(dry_run: bool, repo: str) -> int:
    """The ``guard`` step: write ``run=true|false`` to ``GITHUB_OUTPUT``, failing open."""
    try:
        go, said = guard(
            GitHub(repo, token()), datetime.now(UTC), int(os.environ["GITHUB_RUN_ID"]), dry_run
        )
    except Exception as error:  # a double night beats none
        go, said = True, f"::warning::could not check for tonight's other run ({error}); running"
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"run={'true' if go else 'false'}\n")
    print(f"nightly-watchdog guard: {said}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point for the host timers and the workflows."""
    parser = argparse.ArgumentParser(prog="ci_nightly_watchdog", description=__doc__.split("\n")[0])
    parser.add_argument("mode", choices=["start", "check", "guard"])
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "Jianyu010/PPMA"))
    parser.add_argument(
        "--dry-run", action="store_true", help="say what it would do, write nothing"
    )
    args = parser.parse_args(argv)
    if args.mode == "guard":
        return run_guard(args.dry_run, args.repo)
    gh = GitHub(args.repo, token())
    act = start if args.mode == "start" else check
    print(f"nightly-watchdog {args.mode}: {act(gh, datetime.now(UTC), args.dry_run)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
