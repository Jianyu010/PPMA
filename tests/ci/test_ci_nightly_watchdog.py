"""The nightly's starter and missing-night alarm (scripts/ci_nightly_watchdog.py, #1304)."""

from __future__ import annotations

import email.message
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_nightly_watchdog import (
    ATTEMPTS,
    LABELS,
    TITLE_PREFIX,
    GitHub,
    check,
    guard,
    judge,
    marker,
    parse,
    start,
    tonight,
)

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / "tools/ci"
WORKFLOWS = ROOT / ".github/workflows"
# 2026-10-23 08:00 Asia/Shanghai: the morning after the night of 2026-10-22.
NOW = datetime(2026, 10, 23, 0, 0, tzinfo=UTC)


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def night(
    created: datetime,
    *,
    status: str = "completed",
    done: datetime | None = None,
    event: str = "workflow_dispatch",
    title: str = "Nightly",
    run_id: int = 7,
) -> dict[str, Any]:
    return {
        "id": run_id,
        "html_url": f"https://gh/o/r/actions/runs/{run_id}",
        "event": event,
        "display_title": title,
        "status": status,
        "conclusion": "success" if status == "completed" else None,
        "created_at": stamp(created),
        "updated_at": stamp(done or created + timedelta(hours=2)),
    }


class FakeGitHub(GitHub):
    """Records calls; serves ``runs``, open ``alarms`` and their ``comments``."""

    def __init__(
        self,
        runs: list[dict[str, Any]],
        alarms: list[dict[str, Any]] | None = None,
        comments: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__("o/r", "t")
        self.served_runs, self.alarms, self.comments = runs, alarms or [], comments or []
        self.calls: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        if method == "GET" and "/runs" in path:
            return {"workflow_runs": self.served_runs}
        if method == "GET" and path.startswith("/issues?"):
            return self.alarms
        if method == "GET" and path.endswith("/comments?per_page=100"):
            return self.comments
        if method == "POST" and path == "/issues":
            self.alarms.append({"number": 42, "title": body["title"]})
            return {"number": 42}
        if method == "PATCH" and path.startswith("/issues/"):
            number = int(path.rsplit("/", 1)[1])
            # GitHub accepts only these three, and rejects anything else with a 422 (#1312 F1).
            if (body or {}).get("state_reason") not in ("completed", "not_planned", "reopened"):
                raise urllib.error.HTTPError(
                    path, 422, "invalid state_reason", email.message.Message(), None
                )
            self.alarms = [a for a in self.alarms if int(a["number"]) != number]
            return {}
        return None

    def writes(self) -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if c[0] != "GET"]


def alarm(number: int, day: str) -> dict[str, Any]:
    return {"number": number, "title": f"{TITLE_PREFIX}{day})"}


# --- check: the decisions the issue names


def test_a_night_completed_inside_the_window_raises_nothing() -> None:
    gh = FakeGitHub([night(NOW - timedelta(hours=6))])
    assert check(gh, NOW).startswith("ok")
    assert gh.writes() == []


def test_no_completed_night_opens_one_issue() -> None:
    last = night(
        datetime(2026, 10, 21, 18, 0, tzinfo=UTC), done=datetime(2026, 10, 21, 21, 6, tzinfo=UTC)
    )
    gh = FakeGitHub([last])
    assert check(gh, datetime(2026, 10, 22, 23, 30, tzinfo=UTC)) == "missing; opened #42"
    [(method, path, body)] = gh.writes()
    assert (method, path) == ("POST", "/issues")
    assert body["title"] == "Nightly missing (2026-10-22)"
    assert body["labels"] == LABELS == ["source/nightly", "type/ci", "priority/high"]
    # It names the last run and what was expected, and how to start the night by hand.
    assert "https://gh/o/r/actions/runs/7" in body["body"]
    assert "2026-10-21T21:06:00Z" in body["body"]
    assert "the night of 2026-10-22" in body["body"]
    assert "gh workflow run nightly.yml --repo o/r --ref main -f night=true" in body["body"]
    assert marker(datetime(2026, 10, 22).date()) in body["body"]


def test_no_night_at_all_still_opens_one_issue() -> None:
    gh = FakeGitHub([])
    assert check(gh, NOW) == "missing; opened #42"
    assert "No nightly run on `main` has completed" in gh.writes()[0][2]["body"]


def test_an_open_issue_gets_a_comment_not_a_second_issue() -> None:
    gh = FakeGitHub([], alarms=[alarm(5, "2026-10-21")])
    assert check(gh, NOW) == "missing; commented on #5"
    [(method, path, body)] = gh.writes()
    assert (method, path) == ("POST", "/issues/5/comments")
    assert marker(datetime(2026, 10, 22).date()) in body["body"]


def test_a_lost_issue_response_is_not_opened_twice() -> None:
    """#1312 F3: the issue was created and the response lost; the same-title list is the proof, so
    the next hourly check does not open a second one either."""

    class Lost(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            found = super().call(method, path, body)
            if method == "POST" and path == "/issues":
                raise urllib.error.URLError("timed out")
            return found

    gh = Lost([night(datetime(2026, 10, 21, 18, tzinfo=UTC))])
    assert check(gh, NOW) == "missing; opened #42 (the response was lost)"
    assert [path for _, path, _ in gh.writes()] == ["/issues"]  # one attempt, no second issue
    assert check(gh, NOW).startswith("missing; already reported")


def test_a_lost_issue_response_with_nothing_created_fails() -> None:
    """A lost ``POST /issues`` that opened nothing is an error, not a quiet success."""

    class Broken(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            if method == "POST":
                self.calls.append((method, path, body))
                raise urllib.error.URLError("offline")
            return super().call(method, path, body)

    with pytest.raises(RuntimeError):
        check(Broken([night(datetime(2026, 10, 21, 18, tzinfo=UTC))]), NOW)


def test_two_alarms_for_one_night_become_one() -> None:
    """#1312 F4: the hourly host timer and ``nightly-watch.yml``'s 23:30 fallback share no lock,
    so both can open an issue for the same night; the lowest number is kept."""
    gh = FakeGitHub([], alarms=[alarm(9, "2026-10-22"), alarm(5, "2026-10-22")])
    said = check(gh, NOW)
    assert said.endswith("; closed duplicate #9")
    assert gh.writes() == [
        ("POST", "/issues/9/comments", {"body": "Duplicate of #5; closed."}),
        ("PATCH", "/issues/9", {"state": "closed", "state_reason": "not_planned"}),
    ]
    assert [a["number"] for a in gh.alarms] == [5]


def test_a_duplicate_opened_behind_us_is_closed_in_the_same_run() -> None:
    """The race itself: the other check's issue lands between our create and our re-read."""

    class Racing(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            found = super().call(method, path, body)
            if method == "POST" and path == "/issues":
                self.alarms.append({"number": 43, "title": body["title"]})
            return found

    gh = Racing([night(datetime(2026, 10, 21, 18, tzinfo=UTC))])
    assert check(gh, NOW) == "missing; opened #42; closed duplicate #43"


def test_a_night_already_reported_is_not_repeated_every_hour() -> None:
    same_title = FakeGitHub([], alarms=[alarm(5, "2026-10-22")])
    assert check(same_title, NOW).startswith("missing; already reported")
    assert same_title.writes() == []
    commented = FakeGitHub(
        [],
        alarms=[alarm(5, "2026-10-21")],
        comments=[{"body": marker(datetime(2026, 10, 22).date()) + "\nNo nightly completed"}],
    )
    assert check(commented, NOW) == "missing; already commented on #5"
    assert commented.writes() == []


def test_a_run_in_progress_is_not_missing() -> None:
    old = night(NOW - timedelta(hours=30))
    for status in ("queued", "in_progress", "waiting"):
        gh = FakeGitHub([old, night(NOW - timedelta(hours=5), status=status, run_id=8)])
        assert check(gh, NOW).startswith("ok: a nightly running")
        assert gh.writes() == []


def test_a_run_stuck_in_the_queue_for_days_is_missing() -> None:
    # A queued run older than a night's longest run is a stopped runner, not a night in progress.
    gh = FakeGitHub([night(NOW - timedelta(days=3), status="queued")])
    assert check(gh, NOW) == "missing; opened #42"


def test_a_stuck_nightly_alarms_although_start_adds_a_run_every_night() -> None:
    """#1306 review F1: each night's dispatch leaves a young unfinished run behind a stuck one."""
    last = night(datetime(2026, 10, 20, 18, tzinfo=UTC))
    stuck = [
        night(datetime(2026, 10, d, 18, tzinfo=UTC), status="queued", run_id=d) for d in (21, 22)
    ]
    # A pending run replaced in the `nightly` group is `completed` but `cancelled`: no night ran.
    replaced = night(
        datetime(2026, 10, 21, 18, tzinfo=UTC),
        done=datetime(2026, 10, 21, 20, tzinfo=UTC),
        run_id=9,
    )
    replaced["conclusion"] = "cancelled"

    def seen(at: datetime) -> list[dict[str, Any]]:
        return [r for r in (last, *stuck, replaced) if parse(r["created_at"]) <= at]

    at = datetime(2026, 10, 22, 6, 1, tzinfo=UTC)  # 12 h after the 21st's run was dispatched
    assert judge(seen(at), at).missing
    at = datetime(2026, 10, 22, 20, tzinfo=UTC)  # the 22nd's run is young: maybe in progress
    assert not judge(seen(at), at).missing
    at = datetime(2026, 10, 23, 6, 1, tzinfo=UTC)
    assert judge(seen(at), at).missing


def test_a_run_that_only_started_does_not_close_the_alarm() -> None:
    """#1306 review F2: only a night that ran to the end closes the alarm."""
    gh = FakeGitHub(
        [night(NOW - timedelta(hours=2), status="in_progress")], alarms=[alarm(5, "2026-10-21")]
    )
    assert check(gh, NOW).startswith("ok: a nightly running")
    assert gh.writes() == []


def test_a_hand_run_is_not_a_night() -> None:
    hand = night(NOW - timedelta(hours=3), title="Nightly (by hand)")
    assert judge([hand], NOW).missing
    # The old schedule's runs still count, so the first night after #1304 is judged right.
    assert not judge(
        [night(NOW - timedelta(hours=3), event="schedule", title="Nightly")], NOW
    ).missing


def test_a_completed_night_closes_the_open_alarm() -> None:
    gh = FakeGitHub([night(NOW - timedelta(hours=4))], alarms=[alarm(5, "2026-10-21")])
    assert check(gh, NOW) == "ok; closed #5"
    assert [(m, p) for m, p, _ in gh.writes()] == [
        ("POST", "/issues/5/comments"),
        ("PATCH", "/issues/5"),
    ]


def test_a_dry_run_writes_nothing() -> None:
    for gh in (
        FakeGitHub([]),
        FakeGitHub([], alarms=[alarm(5, "2026-10-21")]),
        FakeGitHub([night(NOW - timedelta(hours=4))], alarms=[alarm(5, "2026-10-21")]),
    ):
        assert "would" in check(gh, NOW, dry_run=True)
        assert gh.writes() == []


def test_the_window_is_26_hours_from_completion() -> None:
    done = NOW - timedelta(hours=26)
    assert not judge([night(done - timedelta(hours=2), done=done)], NOW).missing
    late = done - timedelta(minutes=1)
    assert judge([night(late - timedelta(hours=2), done=late)], NOW).missing


# --- start: one night per slot


def test_tonight_is_the_latest_1800_utc_slot() -> None:
    assert tonight(datetime(2026, 10, 22, 18, 0, tzinfo=UTC)) == datetime(
        2026, 10, 22, 18, tzinfo=UTC
    )
    assert tonight(datetime(2026, 10, 22, 17, 59, tzinfo=UTC)) == datetime(
        2026, 10, 21, 18, tzinfo=UTC
    )
    assert tonight(NOW) == datetime(2026, 10, 22, 18, tzinfo=UTC)


def test_start_dispatches_the_night_when_none_exists() -> None:
    at = datetime(2026, 10, 22, 18, 0, 30, tzinfo=UTC)
    gh = FakeGitHub([night(at - timedelta(days=1))])
    assert start(gh, at).startswith("dispatched")
    assert gh.writes() == [
        (
            "POST",
            "/actions/workflows/nightly.yml/dispatches",
            {"ref": "main", "inputs": {"night": "true"}},
        )
    ]


def test_start_never_starts_a_second_night() -> None:
    # The host timer started it at 18:00; the fallback schedule fires three hours late.
    started = datetime(2026, 10, 22, 18, 0, 31, tzinfo=UTC)
    for status in ("queued", "in_progress", "completed"):
        gh = FakeGitHub([night(started, status=status)])
        assert start(gh, started + timedelta(hours=3)).startswith(
            "tonight's nightly already exists"
        )
        assert gh.writes() == []
    # Past midnight UTC the slot is still the evening before.
    gh = FakeGitHub([night(started)])
    assert start(gh, datetime(2026, 10, 23, 1, 0, tzinfo=UTC)).startswith("tonight's")


def test_start_ignores_a_hand_run_and_last_nights_run() -> None:
    at = datetime(2026, 10, 22, 18, 1, tzinfo=UTC)
    hand = night(at - timedelta(minutes=30), title="Nightly (by hand)")
    yesterday = night(at - timedelta(hours=24))
    gh = FakeGitHub([hand, yesterday])
    assert start(gh, at).startswith("dispatched")


def test_a_lost_dispatch_response_is_not_sent_twice() -> None:
    """#1312 F3: GitHub queued the night and the response was lost; the re-read finds the run and
    the dispatch is not repeated, which the ``nightly`` group would run as a second night."""
    at = datetime(2026, 10, 22, 18, 0, 30, tzinfo=UTC)

    class Lost(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            found = super().call(method, path, body)
            if method == "POST" and path.endswith("/dispatches"):
                self.served_runs.append(night(at, status="queued", run_id=77))
                raise urllib.error.URLError("timed out")
            return found

    gh = Lost([night(at - timedelta(days=1))])
    assert "run 77" in start(gh, at)
    sent = [c for c in gh.writes() if c[1].endswith("/dispatches")]
    assert len(sent) == 1  # one attempt, not the transport's four


def test_a_dispatch_that_left_no_run_fails_instead_of_claiming_success() -> None:
    at = datetime(2026, 10, 22, 18, 0, 30, tzinfo=UTC)

    class Broken(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            if method == "POST":
                self.calls.append((method, path, body))
                raise urllib.error.URLError("offline")
            return super().call(method, path, body)

    with pytest.raises(RuntimeError):
        start(Broken([night(at - timedelta(days=1))]), at)


def test_a_get_is_retried_and_a_write_is_sent_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1312 F3: the transport retries GETs only, so a write that may have landed is not repeated
    by a retry before the caller has re-read the state."""
    attempts: list[str] = []

    def offline(*args: Any, **kwargs: Any) -> Any:
        attempts.append("attempt")
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", offline)
    monkeypatch.setattr("scripts.ci_nightly_watchdog.time.sleep", lambda seconds: None)
    gh = GitHub("o/r", "t")
    with pytest.raises(urllib.error.URLError):
        gh.call("GET", "/issues")
    assert len(attempts) == ATTEMPTS
    attempts.clear()
    with pytest.raises(urllib.error.URLError):
        gh.call("POST", "/issues", {"title": "t"})
    assert len(attempts) == 1


# --- the host timers, the fallback workflow and the hook


@pytest.mark.skipif(
    os.name == "nt",
    reason="a Windows checkout has no file modes; the mode lives in the git index",
)
def test_the_installed_scripts_are_executable() -> None:
    for path in (ROOT / "scripts/ci_nightly_watchdog.py", CI / "install-nightly-timers"):
        assert os.access(path, os.X_OK), f"git update-index --chmod=+x {path.relative_to(ROOT)}"
    assert (
        (ROOT / "scripts/ci_nightly_watchdog.py").read_text().startswith("#!/usr/bin/env python3\n")
    )


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="a Windows host's `bash` is WSL and cannot read the checkout",
)
def test_the_install_script_parses() -> None:
    subprocess.run(["bash", "-n", str(CI / "install-nightly-timers")], check=True)


def test_the_timers_start_and_check_from_the_host() -> None:
    start_timer = (CI / "nightly-start.timer").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* 18:00:00 UTC" in start_timer  # the host's clock is Asia/Shanghai
    assert "Persistent=true" in start_timer
    assert "Unit=nightly-start.service" in start_timer
    watch_timer = (CI / "nightly-watchdog.timer").read_text(encoding="utf-8")
    assert "OnCalendar=hourly" in watch_timer
    assert "Unit=nightly-watchdog.service" in watch_timer
    for name, mode in (("nightly-start", "start"), ("nightly-watchdog", "check")):
        service = (CI / f"{name}.service").read_text(encoding="utf-8")
        assert "Type=oneshot" in service
        assert f"ExecStart=%h/ppma-ci/nightly-watchdog {mode}" in service
        assert "EnvironmentFile=-%h/.config/ppma-ci/gate-sweep.env" in service
        assert "network-online.target" not in service
    install = (CI / "install-nightly-timers").read_text(encoding="utf-8")
    for unit in (
        "nightly-start.service",
        "nightly-start.timer",
        "nightly-watchdog.service",
        "nightly-watchdog.timer",
    ):
        assert unit in install
    assert "ci_nightly_watchdog.py ~/ppma-ci/nightly-watchdog" in install
    assert "enable --now nightly-start.timer nightly-watchdog.timer" in install
    # The fallback workflow runs on ppma-gate, so the runners' hook must admit it.
    assert "gate-job-started" in install
    assert "home/.ppma-ci/job-started.sh" in install


def _job(source: str, name: str) -> str:
    """One job's block of a workflow, up to the next job."""
    block = source.split(f"\n  {name}:\n", 1)[1]
    return re.split(r"\n  [a-z-]+:\n", block, maxsplit=1)[0]


def test_the_schedule_stays_as_a_guarded_fallback() -> None:
    """#1306 review F5: the nightly keeps running until the host timer is installed."""
    source = (WORKFLOWS / "nightly.yml").read_text(encoding="utf-8")
    on = source.split("\non:\n", 1)[1].split("\nconcurrency:", 1)[0]
    assert 'cron: "0 18 * * *"' in on
    assert re.search(r"(?m)^      night:\n.*\n        type: boolean\n        default: false", on)
    assert (
        "run-name: ${{ (github.event_name == 'schedule' || inputs.night) && 'Nightly'"
        " || 'Nightly (by hand)' }}" in source
    )
    on_night = (
        "${{ ((github.event_name == 'schedule' || inputs.night) && vars.SOAK_NIGHTLY == 'true')"
    )
    # soak, live and the impact-selected scenario lane (#2095) ride the same live switch
    assert source.count(on_night) == 3
    # The guard: only on a schedule, on main's code, and allowed to cancel its own run.
    night = _job(source, "night")
    assert "if: ${{ github.event_name == 'schedule' }}" in night
    assert "ppma-gate" in night
    assert "actions: write" in night
    assert 'python3 "$script" guard' in night
    assert "run: ${{ steps.guard.outputs.run }}" in night
    # Every root job but `caps` (which computes the soak and live caps and needs nothing, #1325)
    # waits for it, starts unless it said `false`, and never after the cancel; a dispatch skips
    # the guard and its unset output lets the run go ahead.
    go = "!cancelled() && needs.night.outputs.run != 'false'"
    for name in ("check", "soak", "status-summary"):
        job = _job(source, name)
        assert re.search(r"needs: \[night[^\]]*\]", job), name
        assert go in job, name
    # `live` follows `soak` and never runs after the cancel: in a cancelled duplicate `soak` is
    # `cancelled`, not `success`, so `always()` ran every live test against the model (#1325).
    # A failed soak stops the chain there, before the live tests spend their calls (#2096).
    # `report` follows `check`, which a cancelled duplicate skips, so a duplicate files no
    # failure issue.
    live = _job(source, "live")
    assert "if: ${{ !cancelled() && github.ref == 'refs/heads/main'" in live
    assert "always() &&" not in live.split("    runs-on:", 1)[0]
    assert "needs.soak.result == 'success'" in live
    assert "needs.soak.result != 'skipped'" not in live
    assert "needs.check.result != 'skipped'" in _job(source, "report")


def test_the_fallback_workflow_checks() -> None:
    source = (WORKFLOWS / "nightly-watch.yml").read_text(encoding="utf-8")
    assert 'cron: "30 23 * * *"' in source
    assert 'cron: "30 18 * * *"' not in source  # the start's fallback is nightly.yml's schedule
    assert (
        "MODE: ${{ github.event_name == 'workflow_dispatch' && inputs.mode || 'check' }}" in source
    )
    assert "uses: actions/checkout" not in source  # no git on hp-laptop (#518)
    assert "/contents/scripts/ci_nightly_watchdog.py" in source
    assert "issues: write" in source


# --- guard: a scheduled run yields to tonight's other night


def test_the_guard_runs_the_night_when_it_is_the_only_one() -> None:
    at = datetime(2026, 10, 22, 21, tzinfo=UTC)
    own = night(at, status="in_progress", event="schedule", run_id=30)
    gh = FakeGitHub([own, night(at - timedelta(days=1))])
    assert guard(gh, at, 30)[0] is True
    assert gh.writes() == []


def test_the_guard_cancels_a_scheduled_duplicate() -> None:
    timer = night(datetime(2026, 10, 22, 18, 0, 31, tzinfo=UTC), status="in_progress", run_id=29)
    at = datetime(2026, 10, 22, 21, 5, tzinfo=UTC)  # GitHub's schedule, three hours late
    own = night(at, status="in_progress", event="schedule", run_id=30)
    gh = FakeGitHub([own, timer])
    go, said = guard(gh, at, 30)
    assert go is False
    assert "run 29" in said
    assert gh.writes() == [("POST", "/actions/runs/30/cancel", None)]
    # A cancelled duplicate is no completed night: the watchdog is not fooled by it.
    own["status"], own["conclusion"] = "completed", "cancelled"
    assert judge([own], at + timedelta(hours=27)).missing


def test_a_cancelled_run_is_not_tonights_night() -> None:
    """#1306 review F9: the concurrency group cancelled the timer's pending run."""
    timer = night(
        datetime(2026, 10, 22, 18, 0, 31, tzinfo=UTC),
        done=datetime(2026, 10, 22, 21, 5, tzinfo=UTC),
        run_id=29,
    )
    timer["conclusion"] = "cancelled"
    at = datetime(2026, 10, 22, 21, 10, tzinfo=UTC)
    own = night(at, status="in_progress", event="schedule", run_id=30)
    gh = FakeGitHub([own, timer])
    assert guard(gh, at, 30)[0] is True
    assert gh.writes() == []
    starter = FakeGitHub([timer])
    assert start(starter, at).startswith("dispatched")


def test_the_guard_ignores_a_hand_run() -> None:
    at = datetime(2026, 10, 22, 19, tzinfo=UTC)
    own = night(at, status="in_progress", event="schedule", run_id=30)
    hand = night(at - timedelta(minutes=30), title="Nightly (by hand)", run_id=31)
    assert guard(FakeGitHub([own, hand]), at, 30)[0] is True
