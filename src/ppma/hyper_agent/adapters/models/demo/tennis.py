"""Weekly tennis fixture: the user's remembered tennis slot proposes next week's session.

Also the remembered partners: who played the user, ranked from the session history.
"""

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any

from ppma.hyper_agent.adapters.models.demo.attention import Emitter, Events
from ppma.hyper_agent.adapters.models.demo.copy import slot

_SEASONS = ("winter", "spring", "summer", "autumn")


def partners(
    events: Events, now: datetime, *, exclude: Iterable[str] = ()
) -> list[tuple[str, datetime]]:
    """Who played the user (sessions up to ``now``), with the last game against each.

    Ranked by games played, then by the longest-standing partner (earliest first game), so a
    regular comes before a one-off and an old one-off before a new one.
    """
    skip = {name.lower() for name in exclude}
    games: dict[str, list[datetime]] = {}
    for event in events("workout.session_recorded"):
        payload = event["payload"]
        partner = payload.get("partner")
        start = datetime.fromisoformat(payload["start"])
        if (
            payload.get("kind") == "tennis"
            and partner
            and start <= now
            and partner.lower() not in skip
        ):
            games.setdefault(partner, []).append(start)
    ranked = sorted(games, key=lambda name: (-len(games[name]), min(games[name]), name))
    return [(name, max(games[name])) for name in ranked]


def played_line(last_games: Sequence[datetime], now: datetime) -> str:
    """``both played you this autumn`` when every last game falls in the current season."""
    season = _SEASONS[now.month % 12 // 3]
    recent = all(
        _SEASONS[at.month % 12 // 3] == season and now - at < timedelta(days=92)
        for at in last_games
    )
    who = {1: "", 2: "both "}.get(len(last_games), "all ")
    return f"{who}played you " + (f"this {season}" if recent else "before")


def weekly_tennis(context: dict[str, Any], emit: Emitter, events: Events) -> None:
    """Pencil in next week's usual tennis once this week's session has been reported.

    No ask and no invite: a tentative PPMA-owned block is reversible, and nothing leaves the
    user's world. Only the review of a reported session proposes (S2 ``weekend``); a later timer
    review never does, and a week already past at decision time is never booked.
    """
    if context.get("trigger", {}).get("type") != "workout.session_recorded":
        return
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
        if start <= now:
            continue
        if any(
            "tennis" in block["title"].lower()
            and datetime.fromisoformat(block["start"]).date() == start.date()
            for block in blocks.values()
        ):
            continue
        end = start + timedelta(minutes=int(data.get("minutes", 90)))
        sources = [item["item_id"]]
        sources.extend(
            relation["item_id"]
            for relation in context["memory"]
            if relation["category"] == "relation"
            and relation["claim"]["data"].get("relation") == "tennis partner"
        )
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
            sources=sources,
        )
        emit(
            "tennis-week-notify:" + start.date().isoformat(),
            "megaentrance",
            "ui.notify",
            {
                "title": f"{start:%A}'s tennis pencilled in",
                "body": (
                    f"You played tennis this {start:%A}, as most weeks. I pencilled in "
                    f"{slot(start, end)} next week (tentative); nobody is invited yet."
                ),
                "severity": "info",
            },
            "Tell the user about the reversible proposal; no ask, no invitation",
            sources=sources,
        )
