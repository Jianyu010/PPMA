"""Evidence predicates shared by health-suite interpretation and action fixtures."""

from datetime import datetime
from typing import Any


def completed_watch(
    context: dict[str, Any], anomaly: dict[str, Any], reports: list[dict[str, Any]]
) -> bool:
    high = [
        record["value"]
        for record in context["state_records"]
        if record["key"].startswith("commands/")
        and record["value"].get("effect_key") == "watch:" + anomaly["event_id"] + ":high"
    ]
    if not high:
        return False
    until = datetime.fromisoformat(high[-1]["args"]["until"])
    from datetime import timedelta

    start = until - timedelta(days=5)
    return any(
        report["payload"].get("episodes") == 0
        and report["payload"].get("kind") == anomaly["payload"].get("kind")
        and datetime.fromisoformat(report["payload"]["from"]) <= start
        and datetime.fromisoformat(report["payload"]["to"]) >= until
        for report in reports
    )
