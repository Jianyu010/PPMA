"""Tennis replies count only on the invite's thread, after the invite was sent, once each."""

import json
from typing import Any

import pytest

from ppma.adapters.models._demo_mail import invitation_dispatch
from ppma.adapters.models._demo_replies import reply_actions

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
    assert {"path": "commands.*.args.body", "contains": [scope["label"]]} in scope["rules"]


@pytest.mark.anyio
async def test_invite_drafts_name_the_slot_in_human_time() -> None:
    from datetime import UTC, datetime
    from pathlib import Path

    from ppma.adapters.harnesses.demo import DemoHarness
    from ppma.gateway import Budget, ContextItem, DispatchEnvelope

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
