"""Next week's tennis comes from the user's tennis pattern and this week's reported session."""

from typing import Any

from ppma.hyper_agent.adapters.models.demo.intake import interpret
from ppma.hyper_agent.adapters.models.demo.tennis import partners, played_line, weekly_tennis


def session(event_id: str, start: str, end: str, partner: str) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "occurred_at": start,
        "type": "workout.session_recorded",
        "payload": {"kind": "tennis", "start": start, "end": end, "partner": partner},
    }


def test_a_tennis_session_is_remembered_as_a_weekly_slot() -> None:
    plan = interpret(
        {
            "event": {
                "source": {"app": "workout"},
                "type": "workout.session_recorded",
                "occurred_at": "2026-09-12T14:00:00Z",
                "id": "s1",
                "payload": session("s1", "2026-09-12T14:00:00Z", "2026-09-12T15:30:00Z", "Alex")[
                    "payload"
                ],
            },
            "memory": [],
            "hubs": [],
        }
    )
    patterns = [
        op["observation"]["claim"]
        for op in plan["operations"]
        if op["observation"]["category"] == "pattern"
    ]
    assert patterns == [
        {
            "text": "Plays tennis on Saturdays at 14:00",
            "data": {
                "subject": "user",
                "behaviour": "tennis",
                "context": "Sat 14:00",
                "weekday": 5,
                "hour": 14,
                "minute": 0,
                "minutes": 90,
            },
        }
    ]


PATTERN = {
    "item_id": "p",
    "category": "pattern",
    "claim": {
        "data": {
            "behaviour": "tennis",
            "context": "Sat 14:00",
            "weekday": 5,
            "hour": 14,
            "minute": 0,
            "minutes": 90,
        }
    },
    "replicas": [{}] * 6,
}
PLAYED = [
    session("a", "2026-10-17T14:00:00+00:00", "2026-10-17T15:30:00+00:00", "Alex"),
    session("b", "2026-10-17T15:30:00+00:00", "2026-10-17T17:00:00+00:00", "Sam"),
]
OLD = [session("o", "2026-10-10T14:00:00+00:00", "2026-10-10T15:30:00+00:00", "Priya")]


SESSION_CAUSE = {"type": "workout.session_recorded", "source_app": "workout", "event_id": "b"}


def proposals(
    clock: str,
    played: list[dict[str, Any]],
    blocks: list[dict[str, Any]],
    cause: dict[str, Any] = SESSION_CAUSE,
) -> list[Any]:
    rows: list[Any] = []
    history = {"workout.session_recorded": played, "calendar.event_added": blocks}
    weekly_tennis(
        {"clock": clock, "memory": [PATTERN], "trigger": cause},
        lambda *args, **kwargs: rows.append(args),
        lambda kind: history.get(kind, []),
    )
    return rows


def test_this_weeks_saturday_tennis_pencils_in_next_saturday_without_asking() -> None:
    rows = proposals("2026-10-17T17:00:00+00:00", PLAYED, [])
    assert [row[2] for row in rows] == ["calendar.add_block", "ui.notify"]
    args = rows[0][3]
    assert args["title"] == "Tennis"
    assert args["start"] == "2026-10-24T14:00:00+00:00"
    assert args["end"] == "2026-10-24T15:30:00+00:00"
    assert args["status"] == "tentative"
    assert args["owner"] == "ppma"
    assert args["reminders"] == ["2026-10-24T13:30:00+00:00"]
    assert args["tags"] == []
    assert rows[1][3]["title"] == "Saturday's tennis pencilled in"
    assert rows[1][3]["severity"] == "info"


def test_no_proposal_for_last_weeks_or_a_future_session_or_a_booked_saturday() -> None:
    assert proposals("2026-10-13T06:00:00+00:00", OLD, []) == []
    upcoming = [session("f", "2026-10-24T14:00:00+00:00", "2026-10-24T15:30:00+00:00", "Alex")]
    assert proposals("2026-10-24T13:30:00+00:00", upcoming, []) == []
    booked = {
        "occurred_at": "2026-10-17T17:00:00+00:00",
        "payload": {
            "event_id": "t",
            "title": "Tennis",
            "start": "2026-10-24T14:00:00+00:00",
            "end": "2026-10-24T15:30:00+00:00",
            "owner": "ppma",
        },
    }
    assert proposals("2026-10-17T17:00:00+00:00", PLAYED, [booked]) == []


def test_only_a_reported_session_proposes_never_a_later_timer_review() -> None:
    timer = {"kind": "timer", "timer_id": "watch:training", "hub_id": "h"}
    assert proposals("2026-10-17T22:00:00+00:00", PLAYED, [], timer) == []
    assert proposals("2026-10-17T22:00:00+00:00", PLAYED, [], {"kind": "surface"}) == []


def test_no_proposal_for_a_week_already_past_at_decision_time() -> None:
    # A review running a week late (history replay, a long clock jump) must not book the past.
    assert proposals("2026-10-24T15:00:00+00:00", PLAYED, []) == []


HISTORY = [
    session("h1", "2026-09-12T14:00:00+00:00", "2026-09-12T15:30:00+00:00", "Alex"),
    session("h2", "2026-09-19T14:00:00+00:00", "2026-09-19T15:30:00+00:00", "Alex"),
    session("h3", "2026-09-26T14:00:00+00:00", "2026-09-26T15:30:00+00:00", "Alex"),
    session("h4", "2026-10-03T14:00:00+00:00", "2026-10-03T15:30:00+00:00", "Sam"),
    session("h5", "2026-10-10T14:00:00+00:00", "2026-10-10T15:30:00+00:00", "Priya"),
]


def test_partners_rank_by_games_then_by_how_long_they_have_played_the_user() -> None:
    from datetime import datetime

    def events(kind: str) -> list[dict[str, Any]]:
        return HISTORY if kind == "workout.session_recorded" else []

    now = datetime.fromisoformat("2026-10-13T15:10:00+00:00")
    assert [name for name, _ in partners(events, now)] == ["Alex", "Sam", "Priya"]
    rest = partners(events, now, exclude=("alex", "Jordan"))
    assert [name for name, _ in rest] == ["Sam", "Priya"]
    assert played_line([last for _, last in rest], now) == "both played you this autumn"
    assert played_line([last for _, last in rest[:1]], now) == "played you this autumn"
    spring = datetime.fromisoformat("2026-04-01T00:00:00+00:00")
    assert played_line([spring], now) == "played you before"
    # A session reported for later than now is not yet a game played.
    early = datetime.fromisoformat("2026-09-12T14:00:00+00:00")
    assert [name for name, _ in partners(events, early)] == ["Alex"]
