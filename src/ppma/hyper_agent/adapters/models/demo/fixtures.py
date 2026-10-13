"""Expose readable semantic request fields to suite-authored replay selectors."""

import json
from datetime import datetime, timedelta
from typing import Any

from ppma.hyper_agent.adapters.replay.fixtures import fixture_request


def semantic_key(task: str, content: str, *, epoch: datetime | None = None, **extra: Any) -> str:
    """Preserve original context and expose commonly authored derived input fields."""
    context = json.loads(content)
    if not isinstance(context, dict):
        context = {"content": context}
    event = context.get("event")
    if event is None and "source" in context and "type" in context:
        event = context
    trigger = context.get("trigger", {"kind": "surface"})
    if event:
        trigger = {"type": event["type"], "source_app": event["source"]["app"]}
    inputs = {**context, **extra}
    if "clock" in context:
        now = datetime.fromisoformat(context["clock"])
        monday = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        meals = [
            item["claim"]["data"]
            for item in context.get("memory", [])
            if item["claim"]["data"].get("type") == "diet.meal_logged"
        ]
        inputs["over_target_count_this_week"] = sum(
            data["payload"].get("over_target") is True
            and monday <= datetime.fromisoformat(data["occurred_at"]) <= now
            for data in meals
        )
        inputs["goals"] = {
            item["claim"]["data"]["source"]: item["claim"]["data"]["payload"]
            for item in context.get("memory", [])
            if item["category"] == "goal"
        }
    return fixture_request(task=task, trigger=trigger, inputs=inputs, epoch=epoch)
