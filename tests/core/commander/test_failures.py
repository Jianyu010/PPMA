"""``failures``: what PPMA tried lately and how it ended, as the Commander sees it (#1046)."""

from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core.commander.failures import (
    FAILURES_LIMIT,
    overcome,
    past_outcomes,
    recent,
    recent_failures,
)
from ppma.core.commander.work import WorkRecord
from ppma_contracts.standard import UI_ASK, UI_NOTIFY

NOW = datetime(2026, 10, 21, 12, tzinfo=UTC)


def _record(
    work_id: str,
    *,
    kind: str = "command",
    status: str = "answered",
    answer: Any = None,
    about: tuple[str, ...] = (),
    at: datetime | None = None,
    **fields: Any,
) -> WorkRecord:
    return WorkRecord(
        kind=kind,
        id=work_id,
        about=about,
        issued_at=(at or NOW - timedelta(hours=2)),
        status=status,
        answer=answer,
        answered_at=at if answer is not None else None,
        **fields,
    )


def _command(
    work_id: str,
    status: str,
    *,
    about: tuple[str, ...] = (),
    type_: str = "code.assign_issue",
    result: Any = None,
    **kwargs: Any,
) -> WorkRecord:
    return _record(
        work_id,
        answer={"status": status, "result": result},
        about=about,
        target="code",
        type=type_,
        title="Assign",
        **kwargs,
    )


def _dispatch(
    work_id: str,
    outcome: str,
    *,
    about: tuple[str, ...] = (),
    report: str = "",
    **kwargs: Any,
) -> WorkRecord:
    return _record(
        work_id,
        kind="dispatch",
        answer={"outcome": outcome, "report": report},
        about=about,
        goal="Take the review forward",
        title="Take the review forward",
        **kwargs,
    )


def test_finished_commands_and_dispatches_are_read_how_they_ended() -> None:
    outcomes = past_outcomes(
        [
            _command("ok", "executed", about=("e1",), at=NOW - timedelta(minutes=1)),
            _command(
                "changed",
                "modified",
                about=("e1",),
                at=NOW - timedelta(minutes=2),
                result={"args": {"who": "Lin"}},
            ),
            _command(
                "failed",
                "failed",
                about=("e1",),
                at=NOW - timedelta(minutes=3),
                result={"error": "no access to the repo"},
            ),
            _command(
                "refused",
                "rejected",
                about=("e1",),
                at=NOW - timedelta(minutes=4),
                result="the app said no",
            ),
            _dispatch(
                "mission",
                "failed",
                about=("e1",),
                at=NOW - timedelta(minutes=5),
                report="the sandbox never started",
            ),
            _dispatch("done", "completed", about=("e1",), at=NOW - timedelta(minutes=6)),
            _dispatch("stopped", "stopped", about=("e1",), at=NOW - timedelta(minutes=7)),
            _dispatch("timed_out", "timed_out", about=("e1",), at=NOW - timedelta(minutes=8)),
            _dispatch("cancelled", "cancelled", about=("e1",), at=NOW - timedelta(minutes=9)),
        ]
    )
    assert [(o.id, o.outcome, o.ok) for o in outcomes] == [
        ("ok", "executed", True),
        ("changed", "modified", True),
        ("failed", "failed", False),
        ("refused", "rejected", False),
        ("mission", "failed", False),
        ("done", "completed", True),
        ("stopped", "stopped", False),
        ("timed_out", "timed_out", False),
        ("cancelled", "cancelled", False),
    ]
    assert outcomes[2].what == "code.assign_issue"
    assert outcomes[2].reason == "no access to the repo"
    assert outcomes[2].app == "code"
    assert outcomes[4].what == "Take the review forward"
    assert outcomes[4].reason == "the sandbox never started"
    assert outcomes[4].app is None


def test_asks_silence_and_expiry_are_not_outcomes() -> None:
    assert (
        past_outcomes(
            [
                _command("ask", "executed", type_=UI_ASK, question="Who takes it?"),
                _record("silent", status="silent"),
                _record("open", status="open"),
                _record("settled-none", status="settled"),
                _record("expired", status="answered", answer={"status": "expired"}),
                _record("dismissed", status="answered", answer={"status": "dismissed"}),
                _record("unfinished", kind="dispatch", status="open"),
            ]
        )
        == ()
    )


def test_recent_keeps_the_window_newest_first() -> None:
    old = _command("old", "executed", at=NOW - timedelta(days=15))
    many = [_command(f"n{i:02d}", "executed", at=NOW - timedelta(minutes=i)) for i in range(40)]
    kept = recent(past_outcomes([old, *many]), NOW)
    assert [o.id for o in kept] == [f"n{i:02d}" for i in range(40)]


def test_newer_successes_never_crowd_a_failure_out() -> None:
    """#1067 review F1: the window first, then the cap on failures only."""
    failed = _command("failed", "failed", at=NOW - timedelta(days=3))
    many = [_command(f"n{i:02d}", "executed", at=NOW - timedelta(hours=i)) for i in range(40)]
    outcomes = past_outcomes([failed, *many])
    assert [o.id for o in recent_failures(outcomes, NOW)] == ["failed"]
    assert "failed" in [o.id for o in recent(outcomes, NOW)]


def test_a_failed_notice_is_listed_an_ask_is_not() -> None:
    """#1067 review F4: a failed ``ui.notify`` means the user was not told."""
    found = past_outcomes(
        [
            _command("notice", "failed", type_=UI_NOTIFY, result={"error": "no window"}),
            _command("ask", "failed", type_=UI_ASK, question="Who takes it?"),
        ]
    )
    assert [(o.id, o.tool, o.ok) for o in found] == [("notice", UI_NOTIFY, False)]


def test_recent_failures_lists_only_failures_bounded() -> None:
    records = [_command(f"ok{i}", "executed", at=NOW - timedelta(minutes=i)) for i in range(3)] + [
        _command(f"bad{i:02d}", "failed", at=NOW - timedelta(minutes=10 + i)) for i in range(12)
    ]
    listed = recent_failures(past_outcomes(records), NOW)
    assert [o.id for o in listed] == [f"bad{i:02d}" for i in range(FAILURES_LIMIT)]
    assert all(not o.ok for o in listed)


def test_a_failure_is_overcome_only_by_a_newer_success_of_the_same_tool() -> None:
    def outcomes(*records: WorkRecord) -> tuple[Any, ...]:
        return past_outcomes(
            (
                _command("f1", "failed", about=("e1",), at=NOW - timedelta(hours=3)),
                *records,
            )
        )

    failed = outcomes()[0]
    assert not overcome(failed, outcomes()), "nothing succeeded since"
    assert not overcome(
        failed,
        outcomes(_command("older", "executed", about=("e1",), at=NOW - timedelta(hours=4))),
    ), "the success is older than the failure"
    assert not overcome(
        failed,
        outcomes(_command("elsewhere", "executed", about=("e9",), at=NOW - timedelta(hours=2))),
    ), "the success served another entry"
    assert not overcome(
        failed,
        outcomes(
            _command(
                "other",
                "executed",
                about=("e1",),
                at=NOW - timedelta(hours=2),
                type_="code.comment_issue",
            )
        ),
    ), "another tool is not the same tool"
    assert overcome(
        failed,
        outcomes(_command("ok", "executed", about=("e1",), at=NOW - timedelta(hours=2))),
    ), "a newer executed outcome of the same tool on the same entry overcomes it"

    mission_failed = past_outcomes(
        [_dispatch("m1", "failed", about=("e1",), at=NOW - timedelta(hours=3))]
    )[0]
    assert overcome(
        mission_failed,
        past_outcomes(
            [
                _dispatch("m1", "failed", about=("e1",), at=NOW - timedelta(hours=3)),
                _dispatch("m2", "completed", about=("e1",), at=NOW - timedelta(hours=1)),
            ]
        ),
    ), "a completed mission overcomes a failed one on the same entry"
    assert not overcome(
        mission_failed,
        past_outcomes(
            [
                _dispatch("m1", "failed", about=("e1",), at=NOW - timedelta(hours=3)),
                _command("c1", "executed", about=("e1",), at=NOW - timedelta(hours=1)),
            ]
        ),
    ), "a command is not a mission"


def test_the_block_line_is_compact() -> None:
    (failed,) = past_outcomes(
        [
            _command(
                "f1",
                "failed",
                about=("e1",),
                at=NOW - timedelta(hours=3),
                result={"error": "no access   to the repo " + "x" * 200},
            )
        ]
    )
    line = failed.rendered()
    assert line["kind"] == "command"
    assert line["what"] == "code.assign_issue"
    assert line["outcome"] == "failed"
    assert line["at"] == (NOW - timedelta(hours=3)).isoformat()
    assert line["about"] == ["e1"]
    assert len(line["reason"]) <= 140
    assert line["reason"].startswith("no access to the repo")
    assert line["reason"].endswith("...")
