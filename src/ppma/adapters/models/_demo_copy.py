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


def ordinal(number: int) -> str:
    """``1st``, ``2nd``, ``3rd``, ``4th``, ``11th``."""
    suffix = (
        "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    )
    return f"{number}{suffix}"


def running_time(minutes: float) -> str:
    """``74 min`` under 90 minutes, else hours to the half hour (``3 h``)."""
    if minutes < 90:
        return f"{round(minutes)} min"
    return f"{round(minutes / 30) / 2:g} h"


def drifting(
    meals: list[dict[str, Any]],
    now: datetime,
    balance: dict[str, Any],
    duration: dict[str, Any],
    runs: int,
) -> str:
    """The plan's lunch notice, with the apps' own numbers."""
    latest = max(meals, key=lambda meal: meal["occurred_at"])
    at = datetime.fromisoformat(latest["occurred_at"])
    when = "Today" if at.date() == now.date() else at.strftime("%A")
    meal = latest["payload"].get("meal", "meal")
    plural = "run" if runs == 1 else "runs"
    return (
        f"{when}'s {meal} is your {ordinal(len(meals))} over-budget meal; "
        f"you're ~{float(balance['gap']):,.0f} kcal behind, "
        f"about {running_time(float(duration['minutes']))} of running. "
        f"I pencilled in {runs} evening {plural}."
    )
