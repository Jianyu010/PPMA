"""Health-suite interpretation fixtures; quantities remain the app's reported values."""

from datetime import datetime, timedelta
from typing import Any


def interpret(context: dict[str, Any]) -> dict[str, Any]:
    event = context["event"]
    source, type_, payload = event["source"]["app"], event["type"], event["payload"]
    at, event_id = event["occurred_at"], event["id"]
    operations: list[dict[str, Any]] = []

    def observe(
        category: str,
        text: str,
        data: dict[str, Any],
        *,
        origin: str = "app_fact",
        assertion: bool = False,
        always_surface: bool = False,
    ) -> None:
        operations.append(
            {
                "op": "observe",
                "provenance": {"at": at},
                "observation": {
                    "category": category,
                    "claim": {"text": text, "data": data},
                    "source": {"app": source, "event_id": event_id},
                    "observed_at": at,
                    "origin": origin,
                    "assertion": assertion,
                    "always_surface": always_surface,
                },
            }
        )

    data = {
        "source": source,
        "occurrence_id": event_id,
        "type": type_,
        "payload": payload,
        "occurred_at": at,
        "event_id": event_id,
        "causation_id": event.get("causation_id"),
    }
    if type_ in {"health.goal_set", "diet.target_set", "workout.plan_set"}:
        identifier = payload.get("goal_id") or payload.get("target_id") or payload.get("plan_id")
        from ppma.hyper_agent.adapters.models.demo.copy import goal

        observe("goal", goal(type_, payload), {**data, "owner": "user", "goal_id": identifier})
    elif type_ == "mail.received" and (
        payload.get("invite")
        or "tennis" in payload.get("subject", "").lower()
        or "confirmed" in payload.get("body", "").lower()
    ):
        # A qualifying mail is admitted as an episode to trigger the mail/action logic, but its
        # raw text stays out of about_me (PPMA#85; architecture review tracked in #122).
        observe(
            "episode",
            payload.get("subject", "Mail") + ": " + payload.get("body", ""),
            data,
            always_surface=True,
        )
    elif type_ == "health.anomaly_detected":
        observe(
            "fact",
            "Watching an unusual heart-rhythm pattern reported by health",
            {
                **data,
                "subject": "user",
                "predicate": payload["kind"],
                "scope": event_id,
            },
        )
    elif type_ == "user.correction":
        structured = payload.get("structured") or {}
        observe(
            "preference",
            payload["text"],
            {
                **data,
                "person": "user",
                "dimension": structured.get("rule", payload["text"]),
                "context": structured.get("app", source),
            },
            origin="user",
            assertion=True,
        )
    else:
        observe("episode", f"{type_}: {payload}", data)

    if type_ == "diet.meal_logged" and payload.get("over_target") is True:
        instant = datetime.fromisoformat(at)
        monday = (instant - timedelta(days=instant.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        prior = [
            item["claim"]["data"]
            for item in context["memory"]
            if item["category"] == "episode"
            and item["claim"]["data"].get("type") == "diet.meal_logged"
            and item["claim"]["data"]["payload"].get("over_target") is True
            and monday <= datetime.fromisoformat(item["claim"]["data"]["occurred_at"]) <= instant
        ]
        if len(prior) >= 2:
            observe(
                "pattern",
                "Repeated app-reported over-target meals this week",
                {
                    "subject": "user",
                    "behaviour": "over-target meals",
                    "context": monday.date().isoformat(),
                },
                origin="inferred",
            )
    if type_ == "workout.session_recorded" and payload.get("kind") == "run":
        start = payload.get("start", "")
        if "T07:" in start or "T06:5" in start:
            observe(
                "pattern",
                "Runs around 07:00",
                {
                    "subject": "user",
                    "behaviour": "morning run",
                    "context": "usual",
                    "hour": 7,
                    "minute": 0,
                },
                origin="inferred",
            )
    if (
        type_ == "workout.session_recorded"
        and payload.get("kind") == "tennis"
        and {"start", "end"} <= payload.keys()
    ):
        start, end = (datetime.fromisoformat(payload[field]) for field in ("start", "end"))
        observe(
            "pattern",
            f"Plays tennis on {start:%A}s at {start:%H:%M}",
            {
                "subject": "user",
                "behaviour": "tennis",
                "context": f"{start:%a %H:%M}",
                "weekday": start.weekday(),
                "hour": start.hour,
                "minute": start.minute,
                "minutes": int((end - start).total_seconds() // 60),
            },
            origin="inferred",
        )
    if type_ == "workout.session_recorded" and payload.get("partner"):
        partner = payload["partner"]
        observe(
            "relation",
            f"Usually plays tennis with {partner}",
            {
                "subject": "user",
                "relation": "tennis partner",
                "object": partner,
            },
            origin="inferred",
        )
    if type_ == "health.vitals_recorded" and payload.get("kind") == "sleep":
        for sample in payload.get("values", []):
            measured = sample.get("measured_at", "")
            if "T07:0" in measured or "T06:5" in measured:
                observe(
                    "pattern",
                    "Usually wakes around 07:00",
                    {
                        "subject": "user",
                        "behaviour": "wake time",
                        "context": "usual",
                        "hour": 7,
                    },
                    origin="inferred",
                )
                break
    if type_ == "health.monitoring_completed" and payload.get("episodes") == 0:
        for item in context["memory"]:
            claim = item["claim"]["data"]
            from ppma.hyper_agent.adapters.models.demo.watch import completed_watch

            if (
                claim.get("type") == "health.anomaly_detected"
                and item["lifecycle"] == "active"
                and completed_watch(context, claim, [{"payload": payload}])
            ):
                operations.append(
                    {
                        "op": "resolve",
                        "item_id": item["item_id"],
                        "reason": "The health app reports a completed quiet monitoring window",
                        "evidence": [event_id],
                        "provenance": {"at": at},
                    }
                )
    plan: dict[str, Any] = {
        "operations": operations,
        "rationale": "Interpret the app's reported facts",
    }
    if type_ == "health.anomaly_detected":
        instant = datetime.fromisoformat(at)
        wake_patterns = [
            item
            for item in context["memory"]
            if item["category"] == "pattern"
            and item["claim"]["data"].get("behaviour") == "wake time"
        ]
        hour = int(wake_patterns[-1]["claim"]["data"]["hour"]) if wake_patterns else 7
        wake = instant.replace(hour=hour, minute=0, second=0, microsecond=0)
        if wake <= instant:
            wake += timedelta(days=1)
        plan["attention"] = {"importance": 1.0, "hold_until": wake.isoformat()}
    active_watch = {
        item["item_id"]
        for item in context["memory"]
        if item["claim"]["data"].get("type") == "health.anomaly_detected"
        and item["lifecycle"] == "active"
    }
    if source in {"workout", "health"} and active_watch:
        plan["review_hubs"] = [
            hub["hub_id"]
            for hub in context["hubs"]
            if any(entry["item_id"] in active_watch for entry in hub["items"])
        ]
    return plan
