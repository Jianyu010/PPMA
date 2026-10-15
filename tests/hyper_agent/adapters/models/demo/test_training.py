"""Pre-training watch fixtures react at the timer's own due time, on upcoming training only."""

from datetime import datetime
from typing import Any

from ppma.hyper_agent.adapters.models.demo.training import training_actions

RUN = {
    "event_id": "run",
    "title": "Morning run",
    "owner": "ppma",
    "start": "2026-09-01T07:00:00+00:00",
    "end": "2026-09-01T08:00:00+00:00",
    "rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR,SA",
    "tags": [],
}
HUB = {"hub_id": "h1", "i0": 1.0, "t0": "2026-10-22T10:00:00+00:00"}
TIMER = "watch:a1:training:2026-10-23T07:00:00+00:00"


def run(clock: str, records: list[dict[str, Any]], blocks: list[dict[str, Any]]) -> list[Any]:
    rows: list[Any] = []
    added = [{"occurred_at": "2026-09-01T00:00:00Z", "payload": block} for block in blocks]
    training_actions(
        {"clock": clock, "state_records": records},
        lambda *args, **kwargs: rows.append(args),
        lambda kind: added if kind == "calendar.event_added" else [],
        "watch:a1",
        datetime.fromisoformat("2026-10-22T02:14:00+00:00"),
        datetime.fromisoformat("2026-10-27T10:00:00+00:00"),
        HUB,
    )
    return rows


def fired(at: str) -> dict[str, Any]:
    return {
        "key": "scheduler/timers/" + TIMER,
        "value": {"timer_id": TIMER, "status": "completed", "fired_at": at},
    }


def test_a_timer_processed_after_the_run_started_still_warns_at_its_due_time() -> None:
    rows = run("2026-10-23T07:05:00+00:00", [fired("2026-10-23T06:30:00+00:00")], [RUN])
    notes = [row for row in rows if row[2] == "ui.notify"]
    assert [row[0] for row in notes] == [TIMER]
    assert notes[0][3]["title"] == "Training watch"
    assert notes[0][3]["severity"] == "warning"
    assert "easy run" in notes[0][3]["body"]


def test_a_pass_hours_after_the_timer_does_not_warn_about_a_run_long_gone() -> None:
    # Sat 06:30 fired inside a clock jump; the next review (10:00, 13:30) must not resend it.
    rows = run("2026-10-23T10:00:00+00:00", [fired("2026-10-23T06:30:00+00:00")], [RUN])
    assert not [row for row in rows if row[2] == "ui.notify"]


def test_no_warning_without_a_fired_timer() -> None:
    rows = run("2026-10-22T07:00:00+00:00", [], [RUN])
    assert not [row for row in rows if row[2] == "ui.notify"]


def fired_for(start: str, at: str) -> dict[str, Any]:
    timer = "watch:a1:training:" + start
    return {
        "key": "scheduler/timers/" + timer,
        "value": {"timer_id": timer, "status": "completed", "fired_at": at},
    }


def test_severity_and_copy_decay_with_quiet_days_and_always_offer_a_doctor() -> None:
    tennis = {
        **RUN,
        "event_id": "tennis",
        "title": "Tennis",
        "start": "2026-10-24T14:00:00+00:00",
        "end": "2026-10-24T15:30:00+00:00",
        "rrule": None,
    }
    friday = run(
        "2026-10-23T07:05:00+00:00",
        [fired_for("2026-10-23T07:00:00+00:00", "2026-10-23T06:30:00+00:00")],
        [RUN],
    )
    saturday = run(
        "2026-10-24T13:30:00+00:00",
        [fired_for("2026-10-24T14:00:00+00:00", "2026-10-24T13:30:00+00:00")],
        [tennis],
    )
    monday = run(
        "2026-10-26T06:30:00+00:00",
        [fired_for("2026-10-26T07:00:00+00:00", "2026-10-26T06:30:00+00:00")],
        [RUN],
    )
    notes = [
        next(row[3] for row in rows if row[2] == "ui.notify") for rows in (friday, saturday, monday)
    ]
    assert [note["severity"] for note in notes] == ["warning", "info", "info"]
    assert {note["title"] for note in notes} == {"Training watch"}
    assert "rally pace" in notes[1]["body"]
    assert "Rhythm normal" not in notes[1]["body"]
    assert notes[2]["body"].startswith("Rhythm normal 4 days, watching quietly.")
    assert all("talk to a doctor" in note["body"] for note in notes)


def test_only_upcoming_training_is_tagged_watch() -> None:
    def single(event_id: str, title: str, start: str, end: str) -> dict[str, Any]:
        return {
            **RUN,
            "event_id": event_id,
            "title": title,
            "start": start,
            "end": end,
            "rrule": None,
        }

    blocks = [
        RUN,
        single("rec", "Recovery run", "2026-10-13T19:00:00+00:00", "2026-10-13T20:00:00+00:00"),
        single("sat", "Tennis singles", "2026-10-17T14:00:00+00:00", "2026-10-17T15:30:00+00:00"),
        single("next", "Tennis", "2026-10-24T14:00:00+00:00", "2026-10-24T15:30:00+00:00"),
    ]
    rows = run("2026-10-22T07:00:00+00:00", [], blocks)
    tagged = [row[3]["event_id"] for row in rows if row[2] == "calendar.update_block"]
    assert tagged == ["run", "next"]
