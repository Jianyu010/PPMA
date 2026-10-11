"""On-screen wording for the health-suite fixtures: human times and numbers, never raw data."""

from datetime import date, datetime
from typing import Any

DASH = chr(0x2013)  # en dash
TIMES = chr(0xD7)  # multiplication sign


def slot(start: datetime, end: datetime) -> str:
    """``Sat 14:00`` to ``17:00`` joined by an en dash."""
    return f"{start:%a %H:%M}{DASH}{end:%H:%M}"


WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def days(weekdays: list[str]) -> str:
    """``Mon`` en dash ``Sat`` for a consecutive run of days, else ``Mon, Wed``."""
    indexes = sorted(WEEKDAYS.index(day) for day in weekdays)
    names = [WEEKDAYS[index].title() for index in indexes]
    if len(indexes) > 2 and indexes == list(range(indexes[0], indexes[-1] + 1)):
        return names[0] + DASH + names[-1]
    return ", ".join(names)


def goal(type_: str, payload: dict[str, Any]) -> str:
    """A goal as the plan words it: ``70 kg by Dec 31``, ``1,900 kcal/day``, ``run Mon-Sat``."""
    if type_ == "health.goal_set" and payload.get("measure") == "weight_kg":
        by = date.fromisoformat(str(payload["by"]))
        return f"{float(payload['target']):g} kg by {by:%b} {by.day}"
    if type_ == "diet.target_set" and "kcal_per_day" in payload:
        return f"{float(payload['kcal_per_day']):,.0f} kcal/day"
    if type_ == "workout.plan_set":
        parts = []
        for session in payload.get("sessions", []):
            if session.get("weekdays"):
                parts.append(f"{session['kind']} {days(session['weekdays'])}")
            elif session.get("per_week"):
                parts.append(f"{session['kind']} {session['per_week']}{TIMES}/week")
        if parts:
            return ", ".join(parts)
    return type_.split(".")[0] + " goal"
