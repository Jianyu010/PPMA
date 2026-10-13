"""Tennis replies count only on the invite's thread, after the invite was sent, once each."""

import json
from typing import Any

import pytest

from ppma.hyper_agent.adapters.models.demo.mail import invitation_dispatch
from ppma.hyper_agent.adapters.models.demo.replies import reply_actions

SCOPE: dict[str, Any] = {
    "recipients": ["alex@example.com", "jordan@example.com"],
    "slot": {"start": "2026-10-17T14:00:00+00:00", "end": "2026-10-17T17:00:00+00:00"},
    "thread_id": "tennis-sat",
}


def context(*scopes: dict[str, Any]) -> dict[str, Any]:
    return {
        "memory": [],
        "state_records": [
            {
                "key": f"dispatches/d{index}",
                "value": {"context": [{"ref": "authorized_scope", "content": json.dumps(scope)}]},
            }
            for index, scope in enumerate(scopes)
        ],
    }


def mail(event_id: str, sender: str, body: str, thread: str, at: str) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "occurred_at": at,
        "payload": {
            "from": sender,
            "subject": "Re: Tennis Saturday?",
            "body": body,
            "thread_id": thread,
        },
    }


def sent(to: str, thread: str, at: str) -> dict[str, Any]:
    return {"occurred_at": at, "payload": {"to": [to], "thread_id": thread, "body": "Tennis?"}}


def replies(received: list[dict[str, Any]], *scopes: dict[str, Any]) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    history = {
        "mail.received": received,
        "mail.sent": [
            sent("alex@example.com", "tennis-sat", "2026-10-16T09:55:00+00:00"),
            sent("jordan@example.com", "tennis-sat", "2026-10-16T09:55:00+00:00"),
        ],
    }
    reply_actions(
        context(*(scopes or (SCOPE,))),
        lambda *args, **kwargs: rows.append(args),
        lambda kind: history.get(kind, []),
    )
    return rows


def test_an_old_history_reply_is_not_a_reply_to_the_new_invite() -> None:
    old = mail(
        "h1",
        "alex@example.com",
        "Sounds good - early afternoon works for me.",
        "thread_in_1",
        "2026-10-10T09:11:00+00:00",
    )
    early = mail("h2", "alex@example.com", "Yes, works", "tennis-sat", "2026-10-16T09:00:00+00:00")
    assert replies([old, early]) == []


def test_a_reply_on_the_thread_after_sending_confirms_once() -> None:
    first = mail(
        "a1", "alex@friends.example", "2pm works!", "tennis-sat", "2026-10-16T10:00:00+00:00"
    )
    again = mail(
        "a2", "alex@friends.example", "Yes, see you!", "tennis-sat", "2026-10-16T10:05:00+00:00"
    )
    rows = replies([first, again])
    confirms = [row for row in rows if row[0].endswith(":confirm")]
    assert len({row[0] for row in confirms}) == 1
    assert len({row[0] for row in rows if row[0].endswith(":notify")}) == 1


def test_a_replacement_invite_gets_its_own_thread() -> None:
    issued = [
        {
            "command_id": "ask",
            "type": "ui.ask",
            "effect_key": "reply:tennis-sat:jordan:replace:"
            "2026-10-17T15:30:00+00:00/2026-10-17T17:00:00+00:00",
            "args": {"question": "Jordan can't make it at 15:30. Try Priya or Sam?"},
        }
    ]
    history: dict[str, list[dict[str, Any]]] = {
        "mail.sent": [sent("sam@example.com", "thread_out_1", "2026-10-04T20:16:00+00:00")],
        "command.outcome": [
            {
                "event_id": "o1",
                "causation_id": "ask",
                "payload": {"status": "executed", "path": "asked", "result": {"answer": "Sam"}},
            }
        ],
    }
    dispatch = invitation_dispatch(
        {"state_records": []}, lambda kind: history.get(kind, []), issued, {}
    )
    assert dispatch is not None
    scope = json.loads(dispatch["context"][0]["content"])
    assert scope["thread_id"] == "tennis-sat-sam"
    assert {"path": "commands.*.args.thread_id", "equals": "tennis-sat-sam"} in scope["rules"]
    assert scope["slot"] == {
        "start": "2026-10-17T15:30:00+00:00",
        "end": "2026-10-17T17:00:00+00:00",
    }
    assert scope["label"] == "Sat 15:30" + chr(0x2013) + "17:00"
    assert scope["matches"] == [
        {
            "start": "2026-10-17T15:30:00+00:00",
            "end": "2026-10-17T17:00:00+00:00",
            "label": "Sat 15:30" + chr(0x2013) + "17:00",
        }
    ]
    assert {
        "path": "commands.*",
        "by": "args.to",
        "text": "args.body",
        "contains": {"sam@example.com": ["Sat 15:30" + chr(0x2013) + "17:00"]},
    } in scope["rules"]


@pytest.mark.anyio
async def test_invite_drafts_name_each_players_own_match() -> None:
    from datetime import UTC, datetime
    from pathlib import Path

    from ppma.hyper_agent.adapters.harnesses.demo import DemoHarness
    from ppma.hyper_agent.ports import Budget, ContextItem, DispatchEnvelope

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
            "args": {"question": "Pick a slot", "options": ["Sat 14:00"]},
        }
    ]
    history: dict[str, list[dict[str, Any]]] = {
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
                    "result": {"answer": "Sat, with Alex and Jordan"},
                },
            }
        ],
    }
    dispatch = invitation_dispatch(
        {"state_records": []}, lambda kind: history.get(kind, []), issued, blocks
    )
    assert dispatch is not None
    scope = json.loads(dispatch["context"][0]["content"])
    assert [match["label"] for match in scope["matches"]] == [
        "Sat 14:00" + chr(0x2013) + "15:30",
        "Sat 15:30" + chr(0x2013) + "17:00",
    ]
    envelope = DispatchEnvelope(
        dispatch_id="d1",
        goal=dispatch["goal"],
        completion_criteria=(),
        context=tuple(ContextItem(item["ref"], item["content"]) for item in dispatch["context"]),
        tool_scope=("mail.send",),
        budget=Budget(60),
        deadline=None,
        stop_conditions=(),
        workspace=Path("."),
    )
    result = await DemoHarness(clock=lambda: datetime(2026, 10, 16, tzinfo=UTC)).run(envelope)
    assert result.proposed_delta is not None
    bodies = {
        command["args"]["to"]: command["args"]["body"]
        for command in result.proposed_delta["commands"]
    }
    assert bodies["alex@example.com"] == (
        "Hey Alex - up for tennis on Sat 14:00" + chr(0x2013) + "15:30? Let me know!"
    )
    assert bodies["jordan@example.com"] == (
        "Hey Jordan - up for tennis on Sat 15:30" + chr(0x2013) + "17:00? Let me know!"
    )


@pytest.mark.anyio
async def test_invite_drafts_name_the_slot_in_human_time() -> None:
    from datetime import UTC, datetime
    from pathlib import Path

    from ppma.hyper_agent.adapters.harnesses.demo import DemoHarness
    from ppma.hyper_agent.ports import Budget, ContextItem, DispatchEnvelope

    scope = {**SCOPE, "label": "Sat 14:00" + chr(0x2013) + "17:00", "subject": "Tennis Saturday"}
    envelope = DispatchEnvelope(
        dispatch_id="d1",
        goal="Draft invites",
        completion_criteria=(),
        context=(ContextItem("authorized_scope", json.dumps(scope)),),
        tool_scope=("mail.send",),
        budget=Budget(60),
        deadline=None,
        stop_conditions=(),
        workspace=Path("."),
    )
    result = await DemoHarness(clock=lambda: datetime(2026, 10, 16, tzinfo=UTC)).run(envelope)
    assert result.proposed_delta is not None
    bodies = [command["args"]["body"] for command in result.proposed_delta["commands"]]
    assert (
        bodies[0] == "Hey Alex - up for tennis on Sat 14:00" + chr(0x2013) + "17:00? Let me know!"
    )
    assert all("T14:" not in body for body in bodies)


def test_a_confirmed_saturday_withdraws_sunday_and_a_full_set_is_announced_once() -> None:
    replacement = {
        "recipients": ["sam@example.com"],
        "slot": {"start": "2026-10-17T15:30:00+00:00", "end": "2026-10-17T17:00:00+00:00"},
        "thread_id": "tennis-sat-sam",
    }

    def tentative(event_id: str, start: str, end: str) -> dict[str, Any]:
        return {
            "occurred_at": "2026-10-13T15:10:00+00:00",
            "payload": {
                "event_id": event_id,
                "title": "Tennis singles",
                "owner": "ppma",
                "status": "tentative",
                "start": start,
                "end": end,
            },
        }

    history: dict[str, list[dict[str, Any]]] = {
        "calendar.event_added": [
            tentative("sat", "2026-10-17T14:00:00+00:00", "2026-10-17T17:00:00+00:00"),
            tentative("sun", "2026-10-18T15:00:00+00:00", "2026-10-18T18:00:00+00:00"),
        ],
        "mail.sent": [
            sent("alex@example.com", "tennis-sat", "2026-10-16T09:55:00+00:00"),
            sent("jordan@example.com", "tennis-sat", "2026-10-16T09:55:00+00:00"),
            sent("sam@example.com", "tennis-sat-sam", "2026-10-16T10:20:00+00:00"),
        ],
        "mail.received": [
            mail("a", "alex@friends.example", "2pm works!", "tennis-sat", "2026-10-16T10:00:00Z"),
            mail("j", "jordan@friends.example", "Sorry, can't", "tennis-sat", "2026-10-16T10:00Z"),
            mail(
                "s",
                "sam@friends.example",
                "15:30 is perfect",
                "tennis-sat-sam",
                "2026-10-16T10:30Z",
            ),
        ],
    }
    rows: list[tuple[Any, ...]] = []
    reply_actions(
        context(SCOPE, replacement),
        lambda *args, **kwargs: rows.append(args),
        lambda kind: history.get(kind, []),
    )
    deletes = [row[3]["event_id"] for row in rows if row[2] == "calendar.delete_block"]
    assert deletes == ["sun"]
    notes = [row[3]["body"] for row in rows if row[2] == "ui.notify"]
    assert notes == ["Saturday's set: Alex 14:00, Sam 15:30."]
    assert all(row[3]["severity"] == "info" for row in rows if row[2] == "ui.notify")


def test_a_decline_suggests_remembered_partners_in_the_plans_words() -> None:
    from tests.hyper_agent.adapters.models.demo.test_tennis import HISTORY

    rows: list[tuple[Any, ...]] = []
    history = {
        "mail.received": [
            mail(
                "j1",
                "jordan@example.com",
                "Sorry, can't this weekend",
                "tennis-sat",
                "2026-10-16T10:00:00+00:00",
            )
        ],
        "mail.sent": [
            sent("alex@example.com", "tennis-sat", "2026-10-16T09:55:00+00:00"),
            sent("jordan@example.com", "tennis-sat", "2026-10-16T09:55:00+00:00"),
        ],
        "workout.session_recorded": HISTORY,
    }
    reply_actions(context(SCOPE), lambda *a, **k: rows.append(a), lambda k: history.get(k, []))
    ask = next(row for row in rows if row[2] == "ui.ask")
    assert ask[3]["question"] == (
        "Jordan can't make 15:30. Try Sam or Priya? (both played you this autumn)"
    )
    assert ask[3]["options"] == ["Sam", "Priya"]
