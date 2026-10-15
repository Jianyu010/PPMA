"""Adversarial checks for state-dependent demo fixtures, independent of director beats."""

from typing import Any

from ppma.hyper_agent.adapters.models.demo.attention import attention_actions
from ppma.hyper_agent.adapters.models.demo.intake import interpret
from ppma.hyper_agent.adapters.models.demo.mail import invitation_dispatch
from ppma.hyper_agent.adapters.models.demo.replies import reply_actions


def test_reply_needs_authorized_recipient_and_replacement_reuses_exact_half_slot() -> None:
    import json

    scope: dict[str, Any] = {
        "recipients": ["alex@example.com", "jordan@example.com"],
        "slot": {"start": "2026-10-17T14:00:00+00:00", "end": "2026-10-17T17:00:00+00:00"},
    }
    context = {
        "state_records": [
            {
                "key": "dispatches/d1",
                "value": {"context": [{"ref": "authorized_scope", "content": json.dumps(scope)}]},
            }
        ]
    }
    emitted: list[tuple[Any, ...]] = []
    replies = [
        {
            "event_id": name,
            "occurred_at": "2026-10-16T10:00:00Z",
            "payload": {
                "from": name + "@friends.example",
                "subject": "Re: tennis Saturday",
                "body": body,
                "thread_id": "tennis-sat",
            },
        }
        for name, body in [
            ("alex", "2pm works!"),
            ("jordan", "Sorry — can't"),
            ("stranger", "Yes, see you"),
        ]
    ]
    invites = [
        {
            "occurred_at": "2026-10-16T09:55:00Z",
            "payload": {"to": [name + "@example.com"], "thread_id": "tennis-sat"},
        }
        for name in ["alex", "jordan", "stranger"]
    ]
    reply_actions(
        context,
        lambda *args, **kwargs: emitted.append(args),
        lambda kind: {"mail.received": replies, "mail.sent": invites}.get(kind, []),
    )
    assert len(emitted) == 3
    confirm = next(row for row in emitted if row[2] == "calendar.add_block")
    assert confirm[3]["start"] == scope["slot"]["start"]
    assert confirm[3]["end"] == "2026-10-17T15:30:00+00:00"
    ask = next(row for row in emitted if row[2] == "ui.ask")
    assert ask[3]["question"].startswith("Jordan can't make 15:30.")
    assert "T15:" not in ask[3]["question"]
    issued: list[dict[str, Any]] = [
        {"command_id": "ask1", "type": "ui.ask", "effect_key": ask[0], "args": ask[3]}
    ]
    sent: dict[str, Any] = {"payload": {"to": ["sam@example.com"], "body": "Hey, fancy tennis?"}}
    answer: dict[str, Any] = {
        "event_id": "answer",
        "causation_id": "ask1",
        "payload": {"status": "executed", "path": "asked", "result": {"answer": "Sam"}},
    }
    result = invitation_dispatch(
        context,
        lambda kind: {"mail.sent": [sent], "command.outcome": [answer]}.get(kind, []),
        issued,
        {},
    )
    assert result is not None
    replacement = json.loads(result["context"][0]["content"])
    assert replacement["recipients"] == ["sam@example.com"]
    assert replacement["slot"] == {
        "start": "2026-10-17T15:30:00+00:00",
        "end": "2026-10-17T17:00:00+00:00",
    }


def test_short_quiet_report_cannot_resolve_five_day_watch() -> None:
    anomaly: dict[str, Any] = {
        "event_id": "a1",
        "occurred_at": "2026-10-15T02:14:00Z",
        "payload": {"kind": "irregular_rhythm"},
    }
    quiet: dict[str, Any] = {
        "event_id": "q1",
        "payload": {
            "episodes": 0,
            "kind": "irregular_rhythm",
            "from": "2026-10-15T10:00:00Z",
            "to": "2026-10-15T11:00:00Z",
        },
    }
    context: dict[str, Any] = {
        "clock": "2026-10-15T11:00:00Z",
        "memory": [],
        "hubs": [],
        "state_records": [],
    }
    emitted: list[tuple[Any, ...]] = []
    attention_actions(
        context,
        lambda *args, **kwargs: emitted.append(args),
        lambda kind: {
            "health.anomaly_detected": [anomaly],
            "health.monitoring_completed": [quiet],
        }.get(kind, []),
        lambda *args: None,
    )
    assert not any(row[3].get("level") == "normal" for row in emitted)
    context["memory"] = [
        {
            "item_id": "item1",
            "lifecycle": "active",
            "category": "fact",
            "claim": {"data": {**anomaly, "type": "health.anomaly_detected"}},
        }
    ]
    context["event"] = {
        "source": {"app": "health"},
        "type": "health.monitoring_completed",
        "occurred_at": "2026-10-15T11:00:00Z",
        "id": "q1",
        "payload": quiet["payload"],
    }
    assert not any(op["op"] == "resolve" for op in interpret(context)["operations"])


def test_a_completed_quiet_window_clears_the_watch_with_an_info_notice() -> None:
    anomaly: dict[str, Any] = {
        "event_id": "a1",
        "occurred_at": "2026-10-15T02:14:00Z",
        "payload": {"kind": "irregular_rhythm"},
    }
    until = "2026-10-20T10:00:00+00:00"
    quiet: dict[str, Any] = {
        "event_id": "q1",
        "payload": {
            "episodes": 0,
            "kind": "irregular_rhythm",
            "from": "2026-10-15T02:14:00Z",
            "to": "2026-10-20T11:00:00Z",
        },
    }
    context: dict[str, Any] = {
        "clock": "2026-10-20T11:00:00Z",
        "memory": [],
        "hubs": [],
        "state_records": [
            {
                "key": "commands/watch:a1:high",
                "value": {"effect_key": "watch:a1:high", "args": {"until": until}},
            }
        ],
    }
    emitted: list[tuple[Any, ...]] = []
    attention_actions(
        context,
        lambda *args, **kwargs: emitted.append(args),
        lambda kind: {
            "health.anomaly_detected": [anomaly],
            "health.monitoring_completed": [quiet],
        }.get(kind, []),
        lambda *args: None,
    )
    notice = next(row[3] for row in emitted if row[2] == "ui.notify")
    assert notice["title"] == "All clear"
    assert notice["severity"] == "info"


def test_named_contact_order_survives_history_order() -> None:
    import json

    issued = [
        {
            "command_id": "ask",
            "type": "ui.ask",
            "effect_key": "tennis-ask:week",
            "args": {"question": "Pick a slot"},
        }
    ]
    context: dict[str, Any] = {"state_records": []}
    history: dict[str, list[dict[str, Any]]] = {
        "mail.sent": [
            {"payload": {"to": [name + "@example.com"], "body": "test"}}
            for name in ["jordan", "alex"]
        ],
        "command.outcome": [
            {
                "event_id": "answer",
                "causation_id": "ask",
                "payload": {
                    "status": "executed",
                    "path": "asked",
                    "result": {"answer": "Saturday, Alex and Jordan"},
                },
            }
        ],
    }
    blocks = {
        "b": {
            "owner": "ppma",
            "title": "Tennis singles",
            "start": "2026-10-17T14:00:00Z",
            "end": "2026-10-17T17:00:00Z",
        }
    }
    plan = invitation_dispatch(context, lambda kind: history.get(kind, []), issued, blocks)
    assert plan is not None
    assert json.loads(plan["context"][0]["content"])["recipients"] == [
        "alex@example.com",
        "jordan@example.com",
    ]


def test_morning_reminder_spread_excludes_evening_runs() -> None:
    from ppma.hyper_agent.adapters.models.demo.actions import propose

    memory: list[dict[str, Any]] = [
        {
            "category": "pattern",
            "claim": {"data": {"behaviour": "morning run", "hour": 7}},
            "replicas": [{}, {}, {}],
        },
        {
            "category": "goal",
            "claim": {
                "data": {
                    "type": "workout.plan_set",
                    "payload": {
                        "sessions": [{"kind": "run", "minutes": 50, "weekdays": ["mon", "wed"]}]
                    },
                }
            },
        },
    ]
    starts = ["2026-09-30T06:55:00Z", "2026-10-01T07:05:00Z", "2026-10-02T07:00:00Z"]
    for start in [*starts, "2026-10-05T07:00:00Z", "2026-10-03T19:00:00Z"]:
        memory.append(
            {
                "category": "episode",
                "claim": {
                    "data": {
                        "type": "workout.session_recorded",
                        "payload": {"kind": "run", "start": start},
                    }
                },
            }
        )
    for index, item in enumerate(memory):
        item["item_id"] = str(index)
    plan = propose(
        {
            "clock": "2026-10-13T06:00:00Z",
            "memory": memory,
            "state_records": [],
            "hubs": [],
            "manifests": [{"app": "calendar"}],
        }
    )
    block = plan["commands"][0]["args"]
    assert block["reminders"] == ["2026-10-13T06:45:00+00:00"]
    assert block["end"] == "2026-10-13T08:00:00+00:00"
    assert block["rrule"] == "FREQ=WEEKLY;BYDAY=MO,WE"


def test_an_answered_option_index_selects_the_offered_slot_not_report_order() -> None:
    import json

    def block(start: str, end: str) -> dict[str, Any]:
        return {"owner": "ppma", "title": "Tennis singles", "start": start, "end": end}

    # The calendar reported Sunday's block before Saturday's; the ask offered Saturday first.
    blocks = {
        "sun": block("2026-10-18T15:00:00+00:00", "2026-10-18T18:00:00+00:00"),
        "sat": block("2026-10-17T14:00:00+00:00", "2026-10-17T17:00:00+00:00"),
    }
    issued = [
        {
            "command_id": "c1",
            "type": "ui.ask",
            "effect_key": "tennis-ask:2026-10-17",
            "args": {"question": "Pick a tennis slot", "options": ["Sat 14:00", "Sun 15:00"]},
        }
    ]
    recorded: dict[str, list[dict[str, Any]]] = {
        "mail.sent": [{"payload": {"to": "alex@friends.example", "body": "hi"}}],
        "command.outcome": [
            {
                "event_id": "o1",
                "causation_id": "c1",
                "payload": {
                    "status": "executed",
                    "path": "asked",
                    "result": {"answer": "Invite Alex", "option_index": 0},
                },
            }
        ],
    }
    dispatch = invitation_dispatch(
        {"state_records": []}, lambda type_: recorded.get(type_, []), issued, blocks
    )
    assert dispatch is not None
    scope = json.loads(dispatch["context"][0]["content"])
    assert scope["slot"]["start"] == "2026-10-17T14:00:00+00:00"


def test_each_invitee_must_name_their_own_match() -> None:
    import json

    from ppma.core.pipeline.dispatch_scope import check_scope

    blocks = {
        "sat": {
            "owner": "ppma",
            "title": "Tennis singles",
            "start": "2026-10-17T14:00:00+00:00",
            "end": "2026-10-17T17:00:00+00:00",
        }
    }
    issued = [
        {
            "command_id": "c1",
            "type": "ui.ask",
            "effect_key": "tennis-ask:2026-10-17",
            "args": {"question": "Pick a tennis slot", "options": ["Sat 14:00"]},
        }
    ]
    recorded: dict[str, list[dict[str, Any]]] = {
        "mail.sent": [
            {"payload": {"to": ["alex@example.com", "jordan@example.com"], "body": "hi"}}
        ],
        "command.outcome": [
            {
                "event_id": "o1",
                "causation_id": "c1",
                "payload": {
                    "status": "executed",
                    "path": "asked",
                    "result": {"answer": "Invite Alex and Jordan", "option_index": 0},
                },
            }
        ],
    }
    dispatch = invitation_dispatch(
        {"state_records": []}, lambda type_: recorded.get(type_, []), issued, blocks
    )
    assert dispatch is not None
    scope = json.loads(dispatch["context"][0]["content"])
    alex, jordan = scope["recipients"]
    alex_label = scope["matches"][0]["label"]
    jordan_label = scope["matches"][1]["label"]

    def proposal(first: str, second: str) -> dict[str, Any]:
        base = {
            "target": "mail",
            "type": "mail.send",
            "slot": scope["slot"],
            "args": {"subject": scope["subject"], "thread_id": scope["thread_id"]},
        }
        return {
            "commands": [
                {**base, "args": {**base["args"], "to": alex, "body": f"Tennis {first}"}},
                {**base, "args": {**base["args"], "to": jordan, "body": f"Tennis {second}"}},
            ]
        }

    assert check_scope(proposal(alex_label, jordan_label), scope) == []
    assert check_scope(proposal(jordan_label, alex_label), scope)
    assert check_scope(proposal("", ""), scope)
