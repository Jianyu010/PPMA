"""Weekend tennis re-plan fixtures: scoped to the week at hand, open until the offered slot."""

from typing import Any

from ppma.hyper_agent.adapters.models.demo.mail import mail_actions

Row = tuple[tuple[Any, ...], dict[str, Any]]


def block(event_id: str, title: str, start: str, end: str, owner: str = "ppma") -> dict[str, Any]:
    payload = {"event_id": event_id, "title": title, "start": start, "end": end, "owner": owner}
    return {"event_id": "added-" + event_id, "occurred_at": start, "payload": payload}


def invite(event_id: str, title: str, start: str, end: str, at: str) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "occurred_at": at,
        "payload": {
            "subject": title,
            "body": "Can you make it?",
            "thread_id": event_id,
            "invite": {"title": title, "start": start, "end": end},
        },
    }


PREFERENCE = {
    "item_id": "pref",
    "category": "preference",
    "pinned": True,
    "claim": {"data": {"dimension": "meetings_outrank_workouts"}},
}
HISTORY: dict[str, list[dict[str, Any]]] = {
    "calendar.event_added": [
        block("wed", "Recovery run", "2026-10-14T19:00:00+00:00", "2026-10-14T20:00:00+00:00"),
        block("thu", "Recovery run", "2026-10-15T19:00:00+00:00", "2026-10-15T20:00:00+00:00"),
    ],
    "calendar.event_removed": [
        {"event_id": "r1", "occurred_at": "2026-10-13T15:10:00Z", "payload": {"event_id": "wed"}},
        {"event_id": "r2", "occurred_at": "2026-10-13T15:10:00Z", "payload": {"event_id": "thu"}},
    ],
    "mail.received": [
        invite(
            "q4",
            "Q4 planning",
            "2026-10-14T18:30:00+00:00",
            "2026-10-14T20:00:00+00:00",
            "2026-10-13T15:10:00+00:00",
        ),
        invite(
            "dinner",
            "Client dinner",
            "2026-10-15T19:00:00+00:00",
            "2026-10-15T21:00:00+00:00",
            "2026-10-13T15:10:00+00:00",
        ),
    ],
}
ISSUED = [
    {"command_id": "m1", "type": "calendar.delete_block", "effect_key": "move:wed"},
    {"command_id": "m2", "type": "calendar.delete_block", "effect_key": "move:thu"},
]
SLOTS = {
    "slots": [
        {"start": "2026-10-17T08:00:00+00:00", "end": "2026-10-19T00:00:00+00:00"},
    ]
}


def run(clock: str) -> list[Row]:
    rows: list[Row] = []
    context: dict[str, Any] = {
        "clock": clock,
        "memory": [PREFERENCE],
        "state_records": [],
        "hubs": [],
    }
    mail_actions(
        context,
        lambda *args, **kwargs: rows.append((args, kwargs)),
        lambda kind: HISTORY.get(kind, []),
        lambda type_, effect=None: SLOTS if type_ == "calendar.find_free_slots" else None,
        ISSUED,
    )
    return rows


def test_tennis_ask_stays_open_until_the_earliest_offered_slot_starts() -> None:
    rows = run("2026-10-13T15:10:00+00:00")
    ask = next((args, kwargs) for args, kwargs in rows if args[2] == "ui.ask")
    assert ask[0][3]["options"] == ["Sat 14:00", "Sun 15:00"]
    expires = ask[1]["expires"]
    assert expires is not None
    assert expires.isoformat() == "2026-10-17T14:00:00+00:00"


def test_a_later_week_without_displaced_runs_proposes_no_tennis() -> None:
    for clock in ["2026-10-22T02:14:00+00:00", "2026-10-26T06:30:00+00:00"]:
        rows = run(clock)
        assert not [args for args, _ in rows if args[0].startswith(("tennis", "tennis-slots"))]
        assert not [args for args, _ in rows if args[2] in {"ui.ask", "calendar.find_free_slots"}]


def test_delayed_processing_offers_only_slots_that_have_not_started() -> None:
    rows = run("2026-10-17T15:00:00+00:00")
    ask = next((args, kwargs) for args, kwargs in rows if args[2] == "ui.ask")
    assert ask[0][3]["options"] == ["Sun 15:00"]
    assert ask[1]["expires"].isoformat() == "2026-10-18T15:00:00+00:00"
    blocks = [args[3]["start"] for args, _ in rows if args[2] == "calendar.add_block"]
    assert "2026-10-17T14:00:00+00:00" not in blocks


def test_no_ask_when_every_offered_slot_has_already_started() -> None:
    for clock in ["2026-10-18T15:00:00+00:00", "2026-10-18T16:00:00+00:00"]:
        rows = run(clock)
        assert not [args for args, _ in rows if args[2] == "ui.ask"]
        assert not [args for args, _ in rows if args[0].startswith("tennis:")]
