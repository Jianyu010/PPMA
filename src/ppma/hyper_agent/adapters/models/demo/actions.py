"""State-dependent health-suite action fixtures using app-owned query answers."""

from datetime import datetime, timedelta
from typing import Any

from ppma.hyper_agent.adapters.models.demo.copy import drifting


def week_meal_pattern(items: list[dict[str, Any]], now: datetime) -> str | None:
    """The id of this week's over-target-meals pattern, the source the recovery commands cite.

    The pattern's identity carries its week (``context`` = that Monday's date), and memory can hold
    several weeks' patterns: only the current week's is the source of this week's commands.
    """
    week = (now - timedelta(days=now.weekday())).date().isoformat()
    return next(
        (
            str(item["item_id"])
            for item in items
            if item["category"] == "pattern"
            and item["claim"]["data"].get("behaviour") == "over-target meals"
            and str(item["claim"]["data"].get("context", "")) == week
        ),
        None,
    )


def propose(context: dict[str, Any]) -> dict[str, Any]:
    now = datetime.fromisoformat(context["clock"])
    records = context["state_records"]
    issued = [record["value"] for record in records if record["key"].startswith("commands/")]
    seen = {command.get("effect_key") for command in issued}
    items = context["memory"]
    episodes = [item["claim"]["data"] for item in items if "type" in item["claim"]["data"]]
    over_target_pattern = week_meal_pattern(items, now)
    meal_sources = [over_target_pattern] if over_target_pattern else []
    commands: list[dict[str, Any]] = []
    manifests = {manifest["app"] for manifest in context["manifests"]}

    def emit(
        key: str,
        target: str,
        type_: str,
        args: dict[str, Any],
        reason: str,
        *,
        expires: datetime | None = None,
        sources: list[str] | None = None,
    ) -> None:
        if key in seen or target not in manifests:
            return
        relevant = [
            item["item_id"]
            for item in items
            if item["claim"]["data"].get("event_id") and item["claim"]["data"]["event_id"] in key
        ]
        relevant.extend(
            item["item_id"]
            for item in items
            if item["category"] == "pattern"
            and str(item["claim"]["data"].get("context", "")) in key
        )
        if not relevant and context["hubs"]:
            relevant = [entry["item_id"] for entry in context["hubs"][-1]["items"]]
        hub_id = next(
            (
                hub["hub_id"]
                for hub in context["hubs"]
                if any(entry["item_id"] in relevant for entry in hub["items"])
            ),
            None,
        )
        commands.append(
            {
                "effect_key": key,
                "hub_id": hub_id,
                "target": target,
                "type": type_,
                "args": args,
                "rationale": reason,
                "expires_at": expires.isoformat() if expires else None,
                "sources": list(sources) if sources is not None else relevant,
            }
        )

    def events(type_: str) -> list[dict[str, Any]]:
        return [data for data in episodes if data.get("type") == type_]

    def result(type_: str, effect: str | None = None) -> dict[str, Any] | None:
        ids = {
            command["command_id"]
            for command in issued
            if command["type"] == type_ and (effect is None or command.get("effect_key") == effect)
        }
        for data in reversed(events("command.outcome")):
            payload = data["payload"]
            if data.get("causation_id") in ids and payload.get("status") == "executed":
                value = payload.get("result")
                return dict(value) if isinstance(value, dict) else None
        return None

    for event in events("user.request"):
        emit(
            "request:" + event["event_id"],
            "megaentrance",
            "ui.notify",
            {
                "title": "Request received",
                "body": event["payload"]["text"],
                "severity": "info",
            },
            "A user request always surfaces",
        )

    plan = events("workout.plan_set")
    patterns = [
        item
        for item in items
        if item["category"] == "pattern"
        and item["claim"]["data"].get("behaviour") == "morning run"
        and len(item["replicas"]) >= 3
    ]
    if patterns and plan:
        sessions = plan[-1]["payload"]["sessions"]
        running = next((session for session in sessions if session["kind"] == "run"), None)
        if running:
            start = now.replace(
                hour=patterns[-1]["claim"]["data"]["hour"],
                minute=patterns[-1]["claim"]["data"].get("minute", 0),
                second=0,
                microsecond=0,
            )
            minutes = ((int(running["minutes"]) + 14) // 15) * 15
            starts = [
                datetime.fromisoformat(event["payload"]["start"])
                for event in events("workout.session_recorded")
                if event["payload"].get("kind") == "run"
            ]
            offsets = [
                value.hour * 60 + value.minute
                for value in starts
                if abs(value.hour * 60 + value.minute - start.hour * 60 - start.minute) <= 30
            ]
            lead = max(5, ((max(offsets) - min(offsets) + 9) // 5) * 5) if offsets else 15
            # Settled only once two full plan weeks of runs are in; an earlier spread still moves.
            settled = len(offsets) >= 2 * len(running.get("weekdays", []))
            days = {
                "mon": "MO",
                "tue": "TU",
                "wed": "WE",
                "thu": "TH",
                "fri": "FR",
                "sat": "SA",
                "sun": "SU",
            }
            weekdays = [days[day] for day in running.get("weekdays", [])]
            if weekdays and settled:
                emit(
                    "usual-running-plan",
                    "calendar",
                    "calendar.add_block",
                    {
                        "title": "Morning run",
                        "start": start.isoformat(),
                        "end": (start + timedelta(minutes=minutes)).isoformat(),
                        "owner": "ppma",
                        "status": "tentative",
                        "rrule": "FREQ=WEEKLY;BYDAY=" + ",".join(weekdays),
                        "reminders": [(start - timedelta(minutes=lead)).isoformat()],
                        "tags": [],
                    },
                    "Repeated morning runs support the app's reported weekly plan",
                )

    from ppma.hyper_agent.adapters.models.demo.tennis import weekly_tennis

    weekly_tennis(context, emit, events)
    monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    meals = [
        data
        for data in events("diet.meal_logged")
        if data["payload"].get("over_target") is True
        and monday <= datetime.fromisoformat(data["occurred_at"]) <= now
    ]
    week = monday.date().isoformat()
    if len(meals) >= 3:
        emit(
            "energy:" + week,
            "diet",
            "diet.energy_balance",
            {
                "from": monday.isoformat(),
                "to": (now + timedelta(microseconds=1)).isoformat(),
            },
            "Three app-reported over-target meals this week warrant quantifying the gap",
        )
        balance = result("diet.energy_balance", "energy:" + week)
        if balance and balance.get("gap", 0) > 0:
            emit(
                "duration:" + week,
                "workout",
                "workout.estimate_duration",
                {
                    "kcal": balance["gap"],
                    "kind": "run",
                },
                "Ask the workout app to convert its reported energy gap into duration",
            )
            goals = events("health.goal_set")
            if goals:
                goal = goals[-1]["payload"]
                emit(
                    "projection:" + week,
                    "health",
                    "health.project_weight",
                    {
                        "goal_kg": goal["target"],
                        "by": goal["by"],
                    },
                    "Ask the authoritative health app whether the goal remains on track",
                )
            duration = result("workout.estimate_duration", "duration:" + week)
            projection = result("health.project_weight", "projection:" + week)
            if duration and projection and not projection.get("on_track", True):
                emit(
                    "slots:" + week,
                    "calendar",
                    "calendar.find_free_slots",
                    {
                        "from": now.isoformat(),
                        "to": (monday + timedelta(days=7)).isoformat(),
                        "min_minutes": 60,
                    },
                    "Find available time before proposing reversible recovery blocks",
                )
                slots = result("calendar.find_free_slots", "slots:" + week)
                if slots:
                    chosen: list[datetime] = []
                    for slot in slots.get("slots", []):
                        start = datetime.fromisoformat(slot["start"])
                        evening = start.replace(hour=19, minute=0, second=0, microsecond=0)
                        if evening < start or evening + timedelta(hours=1) > datetime.fromisoformat(
                            slot["end"]
                        ):
                            continue
                        if evening.date() in {value.date() for value in chosen}:
                            continue
                        chosen.append(evening)
                        if len(chosen) == 3:
                            break
                    for start in chosen:
                        emit(
                            "recovery:" + start.date().isoformat(),
                            "calendar",
                            "calendar.add_block",
                            {
                                "title": "Recovery run",
                                "start": start.isoformat(),
                                "end": (start + timedelta(hours=1)).isoformat(),
                                "owner": "ppma",
                                "status": "tentative",
                                "reminders": [(start - timedelta(minutes=15)).isoformat()],
                                "tags": [],
                            },
                            "App-owned gap and duration support a reversible recovery suggestion",
                            sources=meal_sources,
                        )
                    if chosen:
                        emit(
                            "meal-notify:" + week,
                            "megaentrance",
                            "ui.notify",
                            {
                                "title": "This week is drifting",
                                "body": drifting(meals, now, balance, duration, len(chosen)),
                                "severity": "info",
                            },
                            "Explain the cross-app plan using the apps' own numbers",
                            sources=meal_sources,
                        )
    from ppma.hyper_agent.adapters.models.demo.attention import attention_actions

    health_dispatch, timers = attention_actions(context, emit, events, result)
    from ppma.hyper_agent.adapters.models.demo.mail import mail_actions

    dispatch = mail_actions(context, emit, events, result, issued)
    return {
        "dispatch": dispatch or health_dispatch,
        "timers": timers,
        "commands": commands,
        "rationale": "Review actual memory, app results and the suite guide",
    }
