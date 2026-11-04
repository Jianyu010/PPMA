"""``ppma attention``: the north-star report from PPMA's own records (#181).

The command reads the running server's owner-only attention report and prints the four numbers
the issue names — explicit inputs, the autonomous share of executed actions, questions and how
many of them were unwanted, and the outcome-proxy Brier score — with the issue's targets beside
them.
Every number here is a proxy from durable records, never a user rating.
"""

import json
from pathlib import Path
from typing import Any

import pytest

import ppma.cli as cli
from ppma.bootstrap import build
from tests.api import delivery_kit, helpers

_TOKEN = "t" * 32


@pytest.fixture(autouse=True)
def _owner_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner token in the environment: never this machine's setup-token file."""
    monkeypatch.setenv("PPMA_OWNER_TOKEN", _TOKEN)


def _day(
    date: str,
    *,
    inputs: int = 0,
    executed: int = 0,
    auto: int = 0,
    questions: int = 0,
    dismissed: int = 0,
    expired: int = 0,
    brier: float | None = None,
) -> dict[str, Any]:
    return {
        "date": date,
        "explicit_inputs": inputs,
        "actions_executed": executed,
        "actions_auto": auto,
        "actions_asked": executed - auto,
        "questions": questions,
        "questions_dismissed": dismissed,
        "questions_unanswered_expired": expired,
        "calibration_samples": executed,
        "autonomous_share": auto / executed if executed else None,
        "outcome_proxy_brier": brier,
    }


def _report(
    daily: list[dict[str, Any]], *, timezone: str = "UTC", truncated: bool = False, **totals: Any
) -> dict[str, Any]:
    return {
        "space": "me",
        "as_of": "2026-11-04T05:50:27+00:00",
        "from": "2026-11-02T00:00:00+00:00",
        "timezone": timezone,
        "truncated": truncated,
        "limitations": ["Executed/rejected/modified are correctness proxies, not user ratings."],
        "totals": {
            "explicit_inputs": sum(day["explicit_inputs"] for day in daily),
            "actions_executed": sum(day["actions_executed"] for day in daily),
            "actions_auto": sum(day["actions_auto"] for day in daily),
            "questions": sum(day["questions"] for day in daily),
            "questions_dismissed": sum(day["questions_dismissed"] for day in daily),
            "questions_unanswered_expired": sum(
                day["questions_unanswered_expired"] for day in daily
            ),
            "autonomous_share": None,
            "outcome_proxy_brier": None,
            **totals,
        },
        "daily": daily,
    }


def test_the_report_prints_the_four_numbers_and_the_targets() -> None:
    report = _report(
        [
            _day(
                "2026-11-02",
                inputs=5,
                executed=4,
                auto=1,
                questions=2,
                dismissed=1,
                expired=1,
                brier=0.2,
            ),
            _day("2026-11-03", inputs=1),
            _day("2026-11-04", inputs=9, executed=2, auto=0, questions=3, dismissed=3, brier=0.5),
        ],
        outcome_proxy_brier=0.3,
    )

    lines = cli._attention_report(report).splitlines()

    assert lines[0] == (
        "North-star attention, space 'me', 3 days in UTC through 2026-11-04 (today is partial)"
    )
    assert lines[1].split() == ["DATE", "INPUTS", "AUTO/EXEC", "QUESTIONS", "UNWANTED", "BRIER"]
    assert lines[2].split() == ["2026-11-02", "5", "1/4", "2", "2", "0.200"]
    assert lines[3].split() == ["2026-11-03", "1", "-/-", "0", "0", "-"]
    assert lines[4].split() == ["2026-11-04", "9", "0/2", "3", "3", "0.500"]
    assert lines[5].split() == ["TOTAL", "15", "1/6", "5", "5", "0.300"]
    assert lines[6] == (
        "Targets (#181): at most 3 explicit inputs a day, at most 1 unwanted interruption a day"
    )
    # Today is partial, so the targets are counted over the two whole days only.
    assert lines[7] == "- explicit inputs over target: 1 of 2 whole days (2026-11-02: 5)"
    assert lines[8] == "- unwanted interruptions over target: 1 of 2 whole days (2026-11-02: 2)"
    assert lines[9] == (
        "Unwanted counts dismissed or expired-unanswered questions: a proxy, not a user rating."
    )


def test_targets_count_whole_days_only_and_name_those_over_them() -> None:
    report = _report(
        [
            _day("2026-11-02", inputs=3),
            _day("2026-11-03", inputs=4, questions=2, expired=2),
            _day("2026-11-04", inputs=99, questions=99, dismissed=99),
        ]
    )

    lines = cli._attention_report(report).splitlines()

    assert lines[7] == "- explicit inputs over target: 1 of 2 whole days (2026-11-03: 4)"
    assert lines[8] == "- unwanted interruptions over target: 1 of 2 whole days (2026-11-03: 2)"


def test_an_install_with_no_records_reports_zeroes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with helpers.served(build("fake")) as base:
        code = cli.main(["attention", "--days", "2", "--server", base])

    out = capsys.readouterr()
    assert code == 0
    assert out.err == ""
    lines = out.out.splitlines()
    assert len(lines) == 9
    assert lines[1].split() == ["DATE", "INPUTS", "AUTO/EXEC", "QUESTIONS", "UNWANTED", "BRIER"]
    assert lines[2].split() == [lines[2].split()[0], "0", "-/-", "0", "0", "-"]
    assert lines[4].split() == ["TOTAL", "0", "-/-", "0", "0", "-"]
    assert lines[6] == "- explicit inputs over target: 0 of 1 whole day"
    assert lines[7] == "- unwanted interruptions over target: 0 of 1 whole day"


def test_json_prints_the_servers_own_report(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with helpers.served(build("fake")) as base:
        assert cli.main(["attention", "--days", "1", "--json", "--server", base]) == 0

    out = capsys.readouterr()
    assert out.err == ""
    report = json.loads(out.out)
    assert report["space"] == "me"
    assert len(report["daily"]) == 1
    assert report["timezone"] == "UTC"


def test_a_server_without_the_report_names_the_gap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The owner routes exist, but this app wired no attention metrics: the endpoint's 404.
    with delivery_kit.serving(tmp_path) as (base, _state, _target):
        code = cli.main(["attention", "--server", base])

    out = capsys.readouterr()
    assert code == 1
    assert out.out == ""
    assert out.err == (
        "ppma attention: this server does not serve the attention report (a version mismatch?)\n"
    )


@pytest.mark.parametrize("days", ["0", "367", "seven"])
def test_a_window_outside_one_to_366_days_is_refused(
    days: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["attention", "--days", days])

    assert exit_info.value.code == 2
    assert "days" in capsys.readouterr().err


def test_a_truncated_scan_says_its_counts_are_incomplete() -> None:
    report = _report([_day("2026-11-02", inputs=1), _day("2026-11-03", inputs=1)], truncated=True)

    lines = cli._attention_report(report).splitlines()

    assert lines[4].split()[0] == "TOTAL"
    assert lines[5] == (
        "WARNING: the server's scan was truncated, so these counts and the targets may be "
        "incomplete."
    )
    assert lines[6] == (
        "Targets (#181): at most 3 explicit inputs a day, at most 1 unwanted interruption a day"
    )


def test_a_complete_scan_prints_no_warning() -> None:
    report = _report([_day("2026-11-02")])

    assert "truncated" not in cli._attention_report(report)


def test_the_header_names_the_servers_own_zone() -> None:
    # A server that cohorts days in another zone must not be labeled UTC by the printer.
    report = _report([_day("2026-11-02")], timezone="Asia/Shanghai")

    assert cli._attention_report(report).splitlines()[0] == (
        "North-star attention, space 'me', 1 day in Asia/Shanghai through 2026-11-02 "
        "(today is partial)"
    )


def test_a_server_written_date_cannot_drive_the_terminal() -> None:
    # Dates are the server's text: an escape sequence in one must not reach the owner's screen.
    report = _report(
        [_day("2026-11-02\x1b[2J", inputs=9), _day("2026-11-03\x1b[1A")],
        timezone="UTC\x1b]0;owned",
    )

    out = cli._attention_report(report)

    assert "\x1b" not in out
    assert "2026-11-02 [2J" in out
    assert "days in UTC ]0;owned through" in out


def test_a_busy_server_is_not_described_as_a_delivery_target(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from fastapi import FastAPI, HTTPException

    app = FastAPI()

    @app.get("/_local/metrics/attention")
    def attention() -> dict[str, object]:
        raise HTTPException(status_code=503, detail="the ledger is busy")

    with helpers.served(app) as base:
        code = cli.main(["attention", "--server", base])

    out = capsys.readouterr()
    assert code == 1
    assert out.out == ""
    assert "the ledger is busy" in out.err
    assert "delivery" not in out.err


def test_a_silent_server_sends_the_owner_back_to_the_report(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import asyncio

    from fastapi import FastAPI

    app = FastAPI()

    @app.get("/_local/metrics/attention")
    async def attention() -> dict[str, object]:
        await asyncio.sleep(5)
        return {}

    with helpers.served(app) as base:
        code = cli.main(["attention", "--server", base, "--timeout", "0.2"])

    out = capsys.readouterr()
    assert code == 1
    assert "did not answer" in out.err
    assert "narrow --days" in out.err
    assert "ppma deliveries" not in out.err
