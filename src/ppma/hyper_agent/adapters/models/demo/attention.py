"""Health attention inference fixtures; a quiet window resolves only on app evidence."""

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

Emitter = Callable[..., None]
Events = Callable[[str], list[dict[str, Any]]]
Results = Callable[..., dict[str, Any] | None]


def attention_actions(
    context: dict[str, Any], emit: Emitter, events: Events, result: Results
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    del result
    now = datetime.fromisoformat(context["clock"])
    anomalies = events("health.anomaly_detected")
    if not anomalies:
        return None, []
    anomaly = anomalies[-1]
    at = datetime.fromisoformat(anomaly["occurred_at"])
    key = "watch:" + anomaly["event_id"]
    from ppma.hyper_agent.adapters.models.demo.watch import completed_watch

    quiet = completed_watch(context, anomaly, events("health.monitoring_completed"))
    if quiet:
        emit(
            key + ":normal",
            "health",
            "health.set_monitoring",
            {"level": "normal"},
            "A completed quiet monitoring window reported by health resolves the watch",
        )
        emit(
            key + ":clear",
            "megaentrance",
            "ui.notify",
            {
                "title": "All clear",
                "body": (
                    "Monitoring back to normal: the health app reports no further episodes "
                    "during the monitoring window. Talk to a doctor if symptoms return."
                ),
                "severity": "info",
            },
            "Resolve on app evidence, while retaining the episode's history",
        )
        from ppma.hyper_agent.adapters.models.demo.training import clear_watch_tags

        clear_watch_tags(emit, events, key)
        return None, []
    wake_items = [
        item
        for item in context["memory"]
        if item["category"] == "pattern" and item["claim"]["data"].get("behaviour") == "wake time"
    ]
    hour = int(wake_items[-1]["claim"]["data"]["hour"]) if wake_items else 7
    wake = at.replace(hour=hour, minute=0, second=0, microsecond=0)
    if wake <= at:
        wake += timedelta(days=1)
    if now < wake:
        return None, []
    deadline = wake + timedelta(hours=3)
    emit(
        key + ":notify",
        "megaentrance",
        "ui.notify",
        {
            "title": "Rhythm watch",
            "body": (
                "Health reported an unusual rhythm pattern overnight. Consider how you feel; "
                "this is a watch, not a diagnosis. If you feel unwell, talk to a doctor."
            ),
            "severity": "warning",
        },
        "Deliver an important non-critical observation at the learned wake hour",
    )
    emit(
        key + ":ask",
        "megaentrance",
        "ui.ask",
        {
            "question": "Feeling OK?",
            "options": ["I'm fine", "Log symptoms", "Talk to a doctor"],
            "allow_free_text": True,
        },
        "Ask the user without treating silence as consent",
        expires=deadline,
    )
    command_records = [
        record["value"]
        for record in context["state_records"]
        if record["key"].startswith("commands/")
    ]
    ask_ids = {
        command["command_id"]
        for command in command_records
        if command.get("effect_key") == key + ":ask"
    }
    ignored = any(
        event.get("causation_id") in ask_ids
        and event["payload"].get("status") == "expired"
        and event["payload"].get("path") == "asked"
        for event in events("command.outcome")
    )
    if ignored:
        emit(
            key + ":high",
            "health",
            "health.set_monitoring",
            {
                "level": "high",
                "until": (deadline + timedelta(days=5)).isoformat(),
            },
            "An ignored question leaves uncertainty; request a bounded monitoring window",
        )

    watching = next(
        (
            item
            for item in context["memory"]
            if item["claim"]["data"].get("event_id") == anomaly["event_id"]
        ),
        None,
    )
    hub = next(
        (
            value
            for value in context["hubs"]
            if watching and any(entry["item_id"] == watching["item_id"] for entry in value["items"])
        ),
        None,
    )
    hub_id = hub["hub_id"] if hub else None
    from ppma.hyper_agent.adapters.models.demo.training import training_actions

    training_timers = training_actions(
        context, emit, events, key, at, deadline + timedelta(days=5), hub
    )
    if not ignored:
        return None, training_timers
    elapsed = max(0, int((now - deadline).total_seconds() // (12 * 3600)))
    review_key = key + f":review:{elapsed}"
    existing = {
        record["value"].get("effect_key")
        for record in context["state_records"]
        if record["key"].startswith("dispatches/")
    }
    timers: list[dict[str, Any]] = []
    until = deadline + timedelta(days=5)
    next_review = deadline + timedelta(hours=12 * (elapsed + 1))
    if next_review <= until:
        timers.append(
            {
                "timer_id": key + ":review",
                "due_at": next_review.isoformat(),
                "hub_id": hub_id,
                "payload": {"purpose": "bounded watch review"},
            }
        )
    dispatch = None
    if review_key not in existing and now <= until:
        vitals = events("health.vitals_recorded")
        resting = [event for event in vitals if event["payload"].get("kind") == "heart_rate"]
        # The app's observations since the episode, plus its latest resting heart rate (once:
        # a heart rate recorded since the episode is already among them).
        since = [
            event
            for event in vitals + events("health.anomaly_detected")
            if datetime.fromisoformat(event["occurred_at"]) >= at
        ]
        data = since + [
            event
            for event in resting[-1:]
            if all(event["event_id"] != seen["event_id"] for seen in since)
        ]
        # The re-check still runs on every timer, but a brief only surfaces when its findings
        # changed: new observations or episodes. A same-finding run records its completion
        # quietly (the watch keeps decaying through those runs); the window ending is the
        # separate all-clear above. Only a successfully reviewed run establishes the prior
        # finding set: a failed, timed-out or rejected review must not make the next run quiet.
        reviewed = [
            record["value"]
            for record in context["state_records"]
            if record["key"].startswith("dispatches/")
            and str(record["value"].get("effect_key", "")).startswith(key + ":review:")
            and record["value"].get("status") == "completed"
        ]
        reviewed_refs = {item["ref"] for record in reviewed for item in record.get("context", [])}
        changed = not reviewed or any(event["event_id"] not in reviewed_refs for event in data)
        dispatch = {
            "title": "Review the health app's recent observations",
            "goal": "Summarize the reported observations without diagnosis",
            "completion_criteria": [
                "Attribute every quantity to an app observation",
                "No diagnosis or external effect",
            ],
            "context": [
                {
                    "ref": "watch",
                    "content": json.dumps({"since": at.isoformat(), "until": now.isoformat()}),
                },
                {"ref": "brief", "content": "deliver" if changed else "quiet"},
                *(
                    {
                        "ref": event["event_id"],
                        "content": json.dumps(
                            {key: event[key] for key in ("type", "occurred_at", "payload")}
                        ),
                    }
                    for event in data
                ),
            ],
            "tool_scope": [],
            "return_to": "megaentrance",
            "effect_key": review_key,
            "hub_id": hub_id,
        }
    timers.extend(training_timers)
    return dispatch, timers
