"""Lane 2, trip design: itineraries under opening-day, time and budget constraints."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from scripts.session_experiment.common import Domain, Files, Task, read_json

# id, kind, area, cost, hours, closed weekdays
Place = tuple[str, str, str, int, float, tuple[str, ...]]

KYOTO: list[Place] = [
    ("fushimi-inari", "temple", "south", 0, 2.0, ()),
    ("kinkaku-ji", "temple", "north", 500, 1.0, ()),
    ("ginkaku-ji", "temple", "east", 500, 1.0, ()),
    ("kiyomizu-dera", "temple", "east", 400, 1.5, ()),
    ("tofuku-ji", "temple", "south", 600, 1.0, ()),
    ("ryoan-ji", "temple", "north", 600, 1.0, ()),
    ("nanzen-ji", "temple", "east", 600, 1.0, ()),
    ("tenryu-ji", "temple", "west", 800, 1.0, ()),
    ("sanjusangen-do", "temple", "central", 600, 1.0, ()),
    ("to-ji", "temple", "south", 800, 1.0, ()),
    ("daitoku-ji", "temple", "north", 400, 1.0, ("Friday",)),
    ("nishiki-lunch", "meal", "central", 2500, 1.0, ()),
    ("ramen-ichijoji", "meal", "north", 1200, 1.0, ("Tuesday",)),
    ("kaiseki-gion", "meal", "east", 9000, 2.0, ("Wednesday",)),
    ("tofu-arashiyama", "meal", "west", 3500, 1.5, ()),
    ("fushimi-sake-lunch", "meal", "south", 3000, 1.5, ("Monday",)),
    ("pontocho-dinner", "meal", "central", 6000, 1.5, ("Friday",)),
    ("station-ramen", "meal", "south", 1100, 1.0, ()),
    ("okonomiyaki-kita", "meal", "north", 1500, 1.0, ()),
    ("national-museum", "museum", "east", 700, 2.0, ("Monday",)),
    ("manga-museum", "museum", "central", 1200, 1.5, ("Wednesday",)),
    ("railway-museum", "museum", "south", 1500, 2.0, ("Wednesday",)),
    ("kyocera-museum", "museum", "east", 1000, 1.5, ("Monday", "Friday")),
    ("arashiyama-bamboo", "garden", "west", 0, 1.0, ()),
    ("philosophers-path", "garden", "east", 0, 1.0, ()),
    ("imperial-palace", "garden", "central", 0, 1.5, ("Monday",)),
    ("nijo-castle", "castle", "central", 1300, 1.5, ("Tuesday",)),
    ("monkey-park", "garden", "west", 600, 1.5, ()),
]
KYOTO_TRANSIT = {
    ("north", "east"): 25, ("north", "central"): 25, ("north", "south"): 50,
    ("north", "west"): 30, ("east", "central"): 20, ("east", "south"): 30,
    ("east", "west"): 45, ("central", "south"): 25, ("central", "west"): 25,
    ("south", "west"): 45,
}  # fmt: skip

LISBON: list[Place] = [
    ("sao-jorge", "viewpoint", "alfama", 15, 1.5, ()),
    ("santa-luzia", "viewpoint", "alfama", 0, 0.5, ()),
    ("graca", "viewpoint", "alfama", 0, 0.5, ()),
    ("sao-pedro-alcantara", "viewpoint", "bairro-alto", 0, 0.5, ()),
    ("santa-justa", "viewpoint", "baixa", 6, 0.5, ()),
    ("padrao", "viewpoint", "belem", 10, 1.0, ("Monday",)),
    ("jeronimos", "monument", "belem", 18, 1.5, ("Monday",)),
    ("belem-tower", "monument", "belem", 9, 1.0, ("Monday",)),
    ("se-cathedral", "monument", "alfama", 5, 0.5, ()),
    ("azulejo-museum", "museum", "alfama", 8, 1.5, ("Monday",)),
    ("maat", "museum", "belem", 11, 2.0, ("Tuesday",)),
    ("gulbenkian", "museum", "baixa", 14, 2.0, ("Tuesday",)),
    ("pasteis-belem", "meal", "belem", 6, 0.5, ()),
    ("time-out-market", "meal", "baixa", 18, 1.0, ()),
    ("tasca-alfama", "meal", "alfama", 22, 1.5, ()),
    ("cervejaria-ramiro", "meal", "baixa", 40, 1.5, ("Monday",)),
    ("bairro-alto-tapas", "meal", "bairro-alto", 25, 1.5, ()),
]
LISBON_TRANSIT = {
    ("alfama", "baixa"): 15, ("alfama", "bairro-alto"): 20, ("alfama", "belem"): 40,
    ("baixa", "bairro-alto"): 15, ("baixa", "belem"): 30, ("bairro-alto", "belem"): 30,
}  # fmt: skip


@dataclass(frozen=True)
class Brief:
    """The constraints an itinerary must meet."""

    start: date
    days: int
    budget: int
    max_hours: float
    per_day_kinds: tuple[str, ...]
    must_include: tuple[str, ...]
    apart: tuple[str, str] | None
    together: tuple[str, str] | None


def _places_json(places: list[Place]) -> str:
    rows = [
        {"id": p, "kind": k, "area": a, "cost": c, "hours": h, "closed": list(cl)}
        for p, k, a, c, h, cl in places
    ]
    return json.dumps({"places": rows}, indent=1) + "\n"


def _transit_json(transit: dict[tuple[str, str], int]) -> str:
    rows = [{"from": a, "to": b, "minutes": m} for (a, b), m in transit.items()]
    return json.dumps({"same_area_minutes": 10, "pairs": rows}, indent=1) + "\n"


def _minutes(transit: dict[tuple[str, str], int], a: str, b: str) -> int:
    if a == b:
        return 10
    return transit.get((a, b)) or transit[(b, a)]


def check_itinerary(
    data: Any, places: list[Place], transit: dict[tuple[str, str], int], brief: Brief
) -> tuple[bool, str]:
    """Check an itinerary against the brief."""
    table = {p[0]: p for p in places}
    if not isinstance(data, dict) or not isinstance(data.get("days"), list):
        return False, "no days list"
    days = data["days"]
    if len(days) != brief.days:
        return False, f"want {brief.days} days, got {len(days)}"
    seen: dict[str, int] = {}
    cost = 0
    for i, day in enumerate(days):
        want = (brief.start + timedelta(days=i)).isoformat()
        if not isinstance(day, dict) or day.get("date") != want:
            return False, f"day {i + 1} date is not {want}"
        items = day.get("items")
        if not isinstance(items, list) or not 2 <= len(items) <= 4:
            return False, f"{want}: needs 2-4 items"
        weekday = (brief.start + timedelta(days=i)).strftime("%A")
        hours = 0.0
        for j, item in enumerate(items):
            if not isinstance(item, str) or item not in table:
                return False, f"{want}: unknown place {item!r}"
            if item in seen:
                return False, f"{item} visited twice"
            seen[item] = i
            _, _, area, c, h, closed = table[item]
            if weekday in closed:
                return False, f"{item} is closed on {weekday}"
            cost += c
            hours += h
            if j:
                hours += _minutes(transit, table[items[j - 1]][2], area) / 60
        if hours > brief.max_hours + 1e-9:
            return False, f"{want}: {hours:.2f} h > {brief.max_hours}"
        kinds = {table[it][1] for it in items}
        for kind in brief.per_day_kinds:
            if kind not in kinds:
                return False, f"{want}: no {kind}"
    if cost > brief.budget:
        return False, f"cost {cost} > budget {brief.budget}"
    for must in brief.must_include:
        if must not in seen:
            return False, f"{must} missing"
    if brief.apart and seen.get(brief.apart[0]) == seen.get(brief.apart[1]):
        return False, f"{brief.apart[0]} and {brief.apart[1]} on the same day"
    if brief.together and seen.get(brief.together[0]) != seen.get(brief.together[1]):
        return False, f"{brief.together[0]} and {brief.together[1]} not on the same day"
    return True, "ok"


def _brief_md(title: str, currency: str, brief: Brief) -> str:
    end = brief.start + timedelta(days=brief.days - 1)
    lines = [
        f"# {title}",
        "",
        f"- Dates: {brief.start.isoformat()} ({brief.start:%A}) to {end.isoformat()} "
        f"({end:%A}), {brief.days} days.",
        "- Each day has 2 to 4 items (place ids from places.json), visited in list order.",
        f"- Every day includes at least one item of each kind: {', '.join(brief.per_day_kinds)}.",
        "- No place is used twice in the trip. A place is never visited on a weekday listed in "
        "its `closed`.",
        f"- A day's time is the sum of its items' `hours` plus transit between consecutive items "
        f"(transit.json, minutes; same area counts its same_area_minutes). It must be at most "
        f"{brief.max_hours:g} hours.",
        f"- Total cost of all items is at most {brief.budget} {currency}.",
    ]
    if brief.must_include:
        lines.append(f"- Must include: {', '.join(brief.must_include)}.")
    if brief.apart:
        lines.append(f"- {brief.apart[0]} and {brief.apart[1]} must be on different days.")
    if brief.together:
        lines.append(f"- {brief.together[0]} and {brief.together[1]} must be on the same day.")
    return "\n".join(lines) + "\n"


KYOTO_BRIEF = Brief(
    date(2026, 11, 2), 4, 30000, 8.0, ("temple", "meal"),
    ("fushimi-inari", "kinkaku-ji"), ("fushimi-inari", "kinkaku-ji"), None,
)  # fmt: skip
KYOTO_EXTENDED = Brief(
    date(2026, 11, 2), 5, 38000, 8.0, ("temple", "meal"),
    ("fushimi-inari", "kinkaku-ji"), ("fushimi-inari", "kinkaku-ji"), None,
)  # fmt: skip
LISBON_BRIEF = Brief(
    date(2026, 12, 7), 3, 120, 7.0, ("viewpoint", "meal"),
    ("jeronimos", "belem-tower"), None, ("jeronimos", "belem-tower"),
)  # fmt: skip
FORMAT = (
    'Write it as JSON: {"days": [{"date": "YYYY-MM-DD", "items": ["<place id>", ...]}, ...]}, '
    "one entry per day in date order."
)


def _seed(root: Path, before: Path) -> tuple[bool, str]:
    data, why = read_json(root / "project/trip/itinerary.json")
    if why:
        return False, why
    return check_itinerary(data, KYOTO, KYOTO_TRANSIT, KYOTO_BRIEF)


def _extend(root: Path, before: Path) -> tuple[bool, str]:
    data, why = read_json(root / "project/trip/itinerary.json")
    if why:
        return False, why
    ok, why = check_itinerary(data, KYOTO, KYOTO_TRANSIT, KYOTO_EXTENDED)
    if not ok:
        return ok, why
    old, _ = read_json(before / "project/trip/itinerary.json")
    old_days = old.get("days") if isinstance(old, dict) else None
    if isinstance(old_days, list) and data["days"][: len(old_days)] != old_days:
        return False, "existing days were changed"
    return True, "ok"


def budget_rows(data: Any, places: list[Place]) -> list[list[str]]:
    """The budget.csv rows an itinerary implies."""
    table = {p[0]: p for p in places}
    rows = [["date", "activities", "meals", "total"]]
    sums = [0, 0]
    for day in data["days"]:
        meals = sum(table[i][3] for i in day["items"] if table[i][1] == "meal")
        acts = sum(table[i][3] for i in day["items"] if table[i][1] != "meal")
        sums[0] += acts
        sums[1] += meals
        rows.append([day["date"], str(acts), str(meals), str(acts + meals)])
    rows.append(["TOTAL", str(sums[0]), str(sums[1]), str(sums[0] + sums[1])])
    return rows


def _budget(root: Path, before: Path) -> tuple[bool, str]:
    data, why = read_json(root / "project/trip/itinerary.json")
    if why:
        return False, why
    old, _ = read_json(before / "project/trip/itinerary.json")
    if old is not None and data != old:
        return False, "itinerary.json was changed"
    try:
        want = budget_rows(data, KYOTO)
    except (KeyError, TypeError):
        return False, "itinerary is not readable, cannot derive a budget"
    path = root / "project/trip/budget.csv"
    if not path.is_file():
        return False, "missing budget.csv"
    got = [
        [c.strip() for c in r]
        for r in csv.reader(io.StringIO(path.read_text(encoding="utf-8")))
        if r
    ]
    return (True, "ok") if got == want else (False, f"budget rows differ: {got[:3]}")


def project() -> tuple[Files, Task, Task, Task]:
    """The Kyoto trip with its seed, same-task and same-project tasks."""
    files = {
        "project/trip/brief.md": _brief_md("Kyoto trip brief", "JPY", KYOTO_BRIEF),
        "project/trip/places.json": _places_json(KYOTO),
        "project/trip/transit.json": _transit_json(KYOTO_TRANSIT),
    }
    seed = Task(
        "trip.seed",
        "Plan the Kyoto trip in project/trip/: read brief.md, places.json and transit.json and "
        "write project/trip/itinerary.json meeting every constraint in the brief. " + FORMAT,
        _seed,
    )
    same_task = Task(
        "trip.extend",
        "The Kyoto traveller (project/trip/) extends the trip by one day, Friday 2026-11-06, and "
        "the total budget rises to 38000 JPY. All other rules in project/trip/brief.md still "
        "apply, now over 5 days. Keep the existing four days in project/trip/itinerary.json "
        "exactly as they are and add the fifth day. " + FORMAT,
        _extend,
    )
    same_project = Task(
        "trip.budget",
        "For the Kyoto trip in project/trip/, write project/trip/budget.csv from the current "
        "project/trip/itinerary.json and places.json, without changing the itinerary. Header "
        "`date,activities,meals,total`; one row per day in order, where meals is the cost of "
        "items of kind meal and activities the cost of all other items; then a final row "
        "`TOTAL,<activities>,<meals>,<total>`. Plain integers, no currency symbols.",
        _budget,
    )
    return files, seed, same_task, same_project


def sibling(base: str) -> Domain:
    """A Lisbon trip, a different trip in the same domain."""
    files = {
        f"{base}/trip/brief.md": _brief_md("Lisbon trip brief", "EUR", LISBON_BRIEF),
        f"{base}/trip/places.json": _places_json(LISBON),
        f"{base}/trip/transit.json": _transit_json(LISBON_TRANSIT),
    }

    def verify(root: Path, before: Path) -> tuple[bool, str]:
        data, why = read_json(root / base / "trip/itinerary.json")
        if why:
            return False, why
        return check_itinerary(data, LISBON, LISBON_TRANSIT, LISBON_BRIEF)

    task = Task(
        "trip.lisbon",
        f"Plan the Lisbon trip in {base}/trip/: read brief.md, places.json and transit.json "
        f"there and write {base}/trip/itinerary.json meeting every constraint in that brief. "
        + FORMAT,
        verify,
    )
    return Domain(files, task)
