"""Tennis reply fixtures bind confirmations and replacement asks to accepted invite scopes."""

import json
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any

from ppma.adapters.models._demo_attention import Emitter, Events


def reply_actions(context: dict[str, Any], emit: Emitter, events: Events) -> None:
    scopes = [
        json.loads(item["content"])
        for record in context["state_records"]
        if record["key"].startswith("dispatches/")
        for item in record["value"].get("context", [])
        if item["ref"] == "authorized_scope"
    ]
    blocks = {}
    for event in sorted(
        events("calendar.event_added") + events("calendar.event_updated"),
        key=lambda entry: entry["occurred_at"],
    ):
        blocks[event["payload"]["event_id"]] = event["payload"]
    for event in events("calendar.event_removed"):
        blocks.pop(event["payload"]["event_id"], None)
    sent: list[tuple[str, str | None, datetime]] = []
    for event in events("mail.sent"):
        to = event["payload"].get("to", [])
        for address in [to] if isinstance(to, str) else to:
            sent.append(
                (
                    address.split("@")[0].lower(),
                    event["payload"].get("thread_id"),
                    datetime.fromisoformat(event["occurred_at"]),
                )
            )
    accepted: list[tuple[datetime, datetime, str, str]] = []
    withdrawn: set[str] = set()
    for event in events("mail.received"):
        payload = event["payload"]
        if "tennis" not in payload.get("subject", "").lower():
            continue
        name = payload.get("from", "").split("@")[0].lower()
        thread = payload.get("thread_id")
        received = datetime.fromisoformat(event["occurred_at"])
        # A reply answers an invite only on that invite's thread, received after it was sent.
        if not any(person == name and on == thread and at <= received for person, on, at in sent):
            continue
        scope = next(
            (
                scope
                for scope in reversed(scopes)
                if scope.get("thread_id", thread) == thread
                and any(address.split("@")[0].lower() == name for address in scope["recipients"])
            ),
            None,
        )
        if scope is None:
            continue
        start, end = map(datetime.fromisoformat, (scope["slot"]["start"], scope["slot"]["end"]))
        midpoint = start + (end - start) / 2
        first = scope["recipients"][0].split("@")[0].lower() == name
        if len(scope["recipients"]) == 1:
            half_start, half_end = start, end
        else:
            half_start, half_end = (start, midpoint) if first else (midpoint, end)
        body = payload.get("body", "").lower()
        key = f"reply:{thread}:{name}"  # one answer per invitee and thread
        if any(word in body for word in ["can't", "cannot", "sorry", "decline"]):
            options = sorted(
                {
                    item["claim"]["data"]["object"]
                    for item in context.get("memory", [])
                    if item["category"] == "relation"
                    and item["claim"]["data"].get("relation") == "tennis partner"
                    and item["claim"]["data"]["object"].lower()
                    not in {address.split("@")[0].lower() for address in scope["recipients"]}
                }
            )
            suggestion = {
                0: "Name a replacement.",
                1: f"Try {' or '.join(options)}? (played you before)",
            }.get(len(options), f"Try {' or '.join(options)}? (all played you before)")
            if len(options) == 2:
                suggestion = suggestion.replace("all played", "both played")
            emit(
                # The remaining half-slot travels in PPMA's own effect key, not in the copy.
                f"{key}:replace:{half_start.isoformat()}/{half_end.isoformat()}",
                "megaentrance",
                "ui.ask",
                {
                    "question": f"{name.title()} can't make it at {half_start:%H:%M}. "
                    + suggestion,
                    "options": options,
                    "allow_free_text": True,
                },
                "Ask before inviting a replacement to the remaining authorized slot",
            )
        elif any(word in body for word in ["works", "perfect", "see you", "yes"]):
            block = next(
                (
                    block
                    for block in blocks.values()
                    if block["owner"] == "ppma"
                    and block["title"] == "Tennis singles"
                    and datetime.fromisoformat(block["start"]) == half_start
                ),
                None,
            )
            args = {
                "title": "Tennis singles",
                "start": half_start.isoformat(),
                "end": half_end.isoformat(),
                "status": "confirmed",
                "owner": "ppma",
                "reminders": [(half_start - timedelta(minutes=30)).isoformat()],
                "tags": [],
            }
            if block:
                emit(
                    key + ":confirm",
                    "calendar",
                    "calendar.update_block",
                    {
                        "event_id": block["event_id"],
                        "end": half_end.isoformat(),
                        "status": "confirmed",
                    },
                    "A scoped invitee accepted this tennis session",
                )
            else:
                emit(
                    key + ":confirm",
                    "calendar",
                    "calendar.add_block",
                    args,
                    "A scoped replacement accepted the remaining tennis session",
                )
            for other in blocks.values():
                start = datetime.fromisoformat(other["start"])
                if (
                    other["owner"] == "ppma"
                    and other["title"] == "Tennis singles"
                    and other.get("status") == "tentative"
                    and start.date() != half_start.date()
                    and abs(start - half_start) < timedelta(days=7)
                    and other["event_id"] not in withdrawn
                ):
                    withdrawn.add(other["event_id"])
                    emit(
                        "tennis-unpicked:" + other["event_id"],
                        "calendar",
                        "calendar.delete_block",
                        {"event_id": other["event_id"]},
                        "Another day is confirmed; withdraw PPMA's unpicked tentative option",
                    )
            accepted.append((half_start, half_end, name.title(), key + ":notify"))
    announce(emit, accepted)


def announce(emit: Emitter, accepted: list[tuple[datetime, datetime, str, str]]) -> None:
    """Confirm each acceptance; once back-to-back sessions fill a day, announce the set."""
    days: dict[Any, list[tuple[datetime, datetime, str, str]]] = {}
    for entry in sorted(accepted):
        days.setdefault(entry[0].date(), []).append(entry)
    for sessions in days.values():
        full = len(sessions) >= 2 and all(
            before[1] == after[0] for before, after in pairwise(sessions)
        )
        if full:
            emit(
                "tennis-set:" + sessions[0][0].date().isoformat(),
                "megaentrance",
                "ui.notify",
                {
                    "title": "Tennis confirmed",
                    "body": f"{sessions[0][0]:%A}'s set: "
                    + ", ".join(f"{who} {start:%H:%M}" for start, _, who, _ in sessions)
                    + ".",
                },
                "Every session of the day is confirmed by its invitee",
            )
            continue
        for start, _, who, key in sessions:
            emit(
                key,
                "megaentrance",
                "ui.notify",
                {"title": "Tennis confirmed", "body": f"{start:%a %H:%M} confirmed with {who}."},
                "Report the invitation acceptance without inventing a commitment",
            )
