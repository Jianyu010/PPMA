"""Training-watch fixtures use actual blocks, sessions and decaying hub importance."""

from datetime import datetime, timedelta
from typing import Any

from ppma.hyper_agent.adapters.models.demo.attention import Emitter, Events

FRESH = timedelta(hours=1)
"""A pre-training note is stale once its own hour has passed (a ``ui.notify``'s lifetime)."""


def training_actions(
    context: dict[str, Any],
    emit: Emitter,
    events: Events,
    key: str,
    since: datetime,
    until: datetime,
    hub: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    now = datetime.fromisoformat(context["clock"])
    blocks = {}
    for event in sorted(
        events("calendar.event_added") + events("calendar.event_updated"),
        key=lambda event: event["occurred_at"],
    ):
        blocks[event["payload"]["event_id"]] = event["payload"]
    for event in events("calendar.event_removed"):
        blocks.pop(event["payload"]["event_id"], None)
    sessions: list[tuple[str, datetime, str]] = []
    for block in blocks.values():
        if block["owner"] != "ppma" or not any(
            word in block["title"].lower() for word in ["run", "tennis", "training"]
        ):
            continue
        if not block.get("rrule") and datetime.fromisoformat(block["start"]) < now:
            continue  # the watch carries only upcoming training
        tags = sorted(set(block.get("tags", [])) | {"watch"})
        emit(
            key + ":tag:" + block["event_id"],
            "calendar",
            "calendar.update_block",
            {"event_id": block["event_id"], "tags": tags},
            "Carry the watch as a training tag; preserve the block and its status",
        )
        start = datetime.fromisoformat(block["start"])
        if block.get("rrule"):
            days = block["rrule"].split("BYDAY=")[-1].split(";")[0].split(",")
            for offset in range(7):
                date = now + timedelta(days=offset)
                if ["MO", "TU", "WE", "TH", "FR", "SA", "SU"][date.weekday()] in days:
                    occurrence = date.replace(
                        hour=start.hour, minute=start.minute, second=0, microsecond=0
                    )
                    sessions.append((block["event_id"], occurrence, "run"))
        else:
            sessions.append(
                (
                    block["event_id"],
                    start,
                    "tennis" if "tennis" in block["title"].lower() else "run",
                )
            )
    for event in events("workout.session_recorded"):
        start = datetime.fromisoformat(event["payload"]["start"])
        if now <= start <= until and event["payload"]["kind"] in {"run", "tennis"}:
            sessions.append((event["event_id"], start, event["payload"]["kind"]))
    # A pre-training timer reacts at its own due time, not when its pass is processed.
    fired = {
        record["value"]["timer_id"]: datetime.fromisoformat(record["value"]["fired_at"])
        for record in context["state_records"]
        if record["key"].startswith("scheduler/timers/")
        and record["value"].get("status") == "completed"
        and record["value"].get("fired_at")
    }
    timers = []
    used = set()
    for _identifier, start, sport in sessions:
        due = start - timedelta(minutes=30)
        if not since <= due <= until:
            continue
        effect = key + ":training:" + start.isoformat()
        if effect in used:
            continue
        used.add(effect)
        at = fired.get(effect)
        if at is None and due > now:
            timers.append(
                {
                    "timer_id": effect,
                    "due_at": due.isoformat(),
                    "hub_id": hub["hub_id"] if hub else None,
                    "payload": {"purpose": "pre-training review"},
                }
            )
        elif at is not None and at <= start and now < at + FRESH:
            importance = (
                float(hub["i0"])
                * 2 ** (-(at - datetime.fromisoformat(hub["t0"])).total_seconds() / (36 * 3600))
                if hub
                else 0
            )
            severity = "warning" if importance >= 0.4 else "info"
            body = (
                "Consider an easy run; stop and talk to a doctor if you feel unwell."
                if sport == "run"
                else "Consider rally pace; stop if dizzy, and talk to a doctor if it persists."
            )
            quiet = (at - since).days  # the watch starts at the reported episode
            if severity == "info" and quiet >= 3:
                body = f"Rhythm normal {quiet} days, watching quietly. " + body
            emit(
                effect,
                "megaentrance",
                "ui.notify",
                {"title": "Training watch", "body": body, "severity": severity},
                "Adapt a pre-training suggestion to decaying attention; do not cancel training",
            )
    return timers


def clear_watch_tags(emit: Emitter, events: Events, key: str) -> None:
    """Remove only the watch tag on currently existing PPMA blocks."""
    blocks = {}
    for event in sorted(
        events("calendar.event_added") + events("calendar.event_updated"),
        key=lambda event: event["occurred_at"],
    ):
        blocks[event["payload"]["event_id"]] = event["payload"]
    for event in events("calendar.event_removed"):
        blocks.pop(event["payload"]["event_id"], None)
    for block in blocks.values():
        if block["owner"] == "ppma" and "watch" in block.get("tags", []):
            emit(
                key + ":untag:" + block["event_id"],
                "calendar",
                "calendar.update_block",
                {
                    "event_id": block["event_id"],
                    "tags": [tag for tag in block["tags"] if tag != "watch"],
                },
                "The completed quiet watch removes its tag while preserving training",
            )
