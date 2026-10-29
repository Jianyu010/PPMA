"""#1284: the Tuesday cadence runs Weekly, except in a release week's biweekly slot."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from scripts import ci_cadence_week


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def test_the_release_tuesday_is_biweekly_and_names_its_friday() -> None:
    result = ci_cadence_week.week(_utc("2026-11-03T15:00:00Z"))
    assert result["tier"] == "biweekly"
    assert result["week"] == "2026-11-03"
    assert result["release_friday"] == "2026-11-06"
    assert result["reason"] == "release week"


@pytest.mark.parametrize(
    "created",
    [
        "2026-11-03T15:04:00Z",  # on time
        "2026-11-03T19:58:00Z",  # the 4h58m delay #1284 measured on 2026-10-27
        "2026-11-04T04:00:00Z",  # 13h late, already Wednesday in Beijing
        "2026-11-04T02:59:00Z",  # just inside the 36-hour window
    ],
)
def test_a_late_start_is_still_that_tuesdays_run(created: str) -> None:
    result = ci_cadence_week.week(_utc(created))
    assert result["tier"] == "biweekly"
    assert result["week"] == "2026-11-03"


def test_the_interval_tuesdays_stay_weekly() -> None:
    for created in ("2026-10-27T15:00:00Z", "2026-11-10T15:00:00Z", "2026-11-24T15:20:00Z"):
        result = ci_cadence_week.week(_utc(created))
        assert result["tier"] == "weekly"
        assert result["release_friday"] is None
        assert result["reason"] == "interval week"
        assert result["week"] == created[:10]


def test_the_first_tuesday_after_the_anchor_is_weekly_only() -> None:
    # AGENTS.md §6: the first Tuesday after 2026-10-23 is weekly-only; the next is the cycle.
    assert ci_cadence_week.week(_utc("2026-10-20T15:00:00Z"))["tier"] == "weekly"
    assert ci_cadence_week.week(_utc("2026-11-03T15:00:00Z"))["tier"] == "biweekly"
    assert ci_cadence_week.week(_utc("2026-11-17T15:00:00Z"))["tier"] == "biweekly"


@pytest.mark.parametrize(
    "created",
    [
        "2026-11-05T09:00:00Z",  # a Thursday dispatch
        "2026-11-08T15:00:00Z",  # Sunday, long after any Tuesday boundary
        "2026-11-03T14:00:00Z",  # before the lane's own cron time
    ],
)
def test_a_manual_dispatch_outside_the_window_is_weekly_without_a_week(created: str) -> None:
    result = ci_cadence_week.week(_utc(created))
    assert result["tier"] == "weekly"
    assert result["week"] is None
    assert result["release_friday"] is None
    assert result["reason"] == "not a scheduled Tuesday run"


def test_a_dispatch_inside_the_window_stays_weekly() -> None:
    """#1284 F1: no release week was anchored to a dispatch, so it pays the weekly tier."""
    dispatch = _utc("2026-11-03T16:00:00Z")
    assert ci_cadence_week.week(dispatch)["tier"] == "biweekly"
    result = ci_cadence_week.week(dispatch, scheduled=False)
    assert result["tier"] == "weekly"
    assert result["week"] is None
    assert result["release_friday"] is None
    assert result["reason"] == "not a scheduled run"


def test_the_cli_treats_a_non_scheduled_event_as_weekly(tmp_path: Path) -> None:
    output = tmp_path / "github-output"
    assert (
        ci_cadence_week.main(
            [
                "--at",
                "2026-11-03T16:00:00Z",
                "--event",
                "workflow_dispatch",
                "--github-output",
                str(output),
            ]
        )
        == 0
    )
    assert output.read_text(encoding="utf-8").splitlines() == ["tier=weekly", "week="]


def test_a_naive_time_or_an_empty_period_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        ci_cadence_week.week(datetime(2026, 11, 3, 15, 0))
    with pytest.raises(ValueError, match="positive number of days"):
        ci_cadence_week.week(_utc("2026-11-03T15:00:00Z"), period_days=0)


def test_a_narrow_window_sends_a_delayed_run_back_to_weekly() -> None:
    delayed = _utc("2026-11-03T19:58:00Z")
    assert ci_cadence_week.week(delayed)["tier"] == "biweekly"
    assert ci_cadence_week.week(delayed, window=timedelta(hours=1))["tier"] == "weekly"


def test_the_cli_prints_the_tier_and_appends_github_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "github-output"
    assert (
        ci_cadence_week.main(["--at", "2026-11-03T15:00:00Z", "--github-output", str(output)]) == 0
    )
    printed = capsys.readouterr().out
    assert "tier=biweekly" in printed
    assert "release_friday=2026-11-06" in printed
    assert output.read_text(encoding="utf-8").splitlines() == ["tier=biweekly", "week=2026-11-03"]


def test_the_cli_reports_a_manual_dispatch_with_an_empty_week(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "github-output"
    assert (
        ci_cadence_week.main(
            ["--at", "2026-11-05T09:00:00Z", "--github-output", str(output), "--json"]
        )
        == 0
    )
    printed = json.loads(capsys.readouterr().out)
    assert printed["tier"] == "weekly"
    assert printed["week"] is None
    assert output.read_text(encoding="utf-8").splitlines() == ["tier=weekly", "week="]


def test_the_cli_refuses_a_bare_time_without_an_offset() -> None:
    with pytest.raises(SystemExit):
        ci_cadence_week.main(["--at", "2026-11-03T15:00:00"])


def test_the_checkpoint_skip_reason_fits_the_receipt_shape() -> None:
    reason = ci_cadence_week.NO_WEEKLY_CHECKPOINT
    assert reason.isascii()
    assert reason.isprintable()
    assert 0 < len(reason) <= 256  # weekly-checkpoint.yml's trustworthy_shape bound
    assert reason.startswith("biweekly week")
    assert "weekly-2" not in reason  # never reads like a tag that exists
