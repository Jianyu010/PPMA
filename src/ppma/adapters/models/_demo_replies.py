"""Tennis reply fixtures bind confirmations and replacement asks to accepted invite scopes."""

import json
from datetime import datetime, timedelta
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
    for event in events("mail.received"):
        payload = event["payload"]
        if "tennis" not in payload.get("subject", "").lower():
            continue
        name = payload.get("from", "").split("@")[0].lower()
        scope = next(
            (
                scope
                for scope in reversed(scopes)
                if any(address.split("@")[0].lower() == name for address in scope["recipients"])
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
        key = "reply:" + event["event_id"]
        if any(word in body for word in ["can't", "cannot", "sorry", "decline"]):
            emit(
                key + ":replace",
                "megaentrance",
                "ui.ask",
                {
                    "question": f"{name.title()} can't make it. Name a replacement for tennis "
                    f"from {half_start.isoformat()} to {half_end.isoformat()}.",
                    "options": sorted(
                        {
                            item["claim"]["data"]["object"]
                            for item in context.get("memory", [])
                            if item["category"] == "relation"
                            and item["claim"]["data"].get("relation") == "tennis partner"
                            and item["claim"]["data"]["object"].lower()
                            not in {
                                address.split("@")[0].lower() for address in scope["recipients"]
                            }
                        }
                    ),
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
            emit(
                key + ":notify",
                "megaentrance",
                "ui.notify",
                {
                    "title": "Tennis confirmed",
                    "body": f"{half_start:%a %H:%M} confirmed with {name.title()}.",
                },
                "Report the invitation acceptance without inventing a commitment",
            )
