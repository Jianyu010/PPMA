"""Weekly tennis fixture: the user's remembered tennis slot proposes next week's session."""

from datetime import datetime, timedelta
from typing import Any

from ppma.adapters.models._demo_attention import Emitter, Events
from ppma.adapters.models._demo_copy import slot


def weekly_tennis(context: dict[str, Any], emit: Emitter, events: Events) -> None:
    """Pencil in next week's usual tennis once this week's session has been reported.

    No ask and no invite: a tentative PPMA-owned block is reversible, and nothing leaves the
    user's world.
    """
    now = datetime.fromisoformat(context["clock"])
    monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    blocks: dict[str, dict[str, Any]] = {}
    for event in sorted(
        events("calendar.event_added") + events("calendar.event_updated"),
        key=lambda entry: entry["occurred_at"],
    ):
        blocks[event["payload"]["event_id"]] = event["payload"]
    for event in events("calendar.event_removed"):
        blocks.pop(event["payload"]["event_id"], None)
    for item in context["memory"]:
        data = item["claim"]["data"]
        if (
            item["category"] != "pattern"
            or data.get("behaviour") != "tennis"
            or len(item.get("replicas", [])) < 3
        ):
            continue
        played = [
            start
            for event in events("workout.session_recorded")
            if event["payload"].get("kind") == "tennis"
            and monday <= (start := datetime.fromisoformat(event["payload"]["start"])) <= now
            and (start.weekday(), start.hour, start.minute)
            == (data["weekday"], data["hour"], data.get("minute", 0))
        ]
        if not played:
            continue
        start = played[-1] + timedelta(days=7)
        if any(
            "tennis" in block["title"].lower()
            and datetime.fromisoformat(block["start"]).date() == start.date()
            for block in blocks.values()
        ):
            continue
        end = start + timedelta(minutes=int(data.get("minutes", 90)))
        emit(
            "tennis-week:" + start.date().isoformat(),
            "calendar",
            "calendar.add_block",
            {
                "title": "Tennis",
                "start": start.isoformat(),
                "end": end.isoformat(),
                "owner": "ppma",
                "status": "tentative",
                "reminders": [(start - timedelta(minutes=30)).isoformat()],
                "tags": [],
            },
            "The user's usual weekly tennis, played again this week, supports next week's slot",
        )
        emit(
            "tennis-week-notify:" + start.date().isoformat(),
            "megaentrance",
            "ui.notify",
            {
                "title": f"Info: {start:%A}'s tennis pencilled in",
                "body": (
                    f"You played tennis this {start:%A}, as most weeks. I pencilled in "
                    f"{slot(start, end)} next week (tentative); nobody is invited yet."
                ),
            },
            "Tell the user about the reversible proposal; no ask, no invitation",
        )
