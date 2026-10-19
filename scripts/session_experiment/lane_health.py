"""Lane 4, health plans: a nutrition day plan and a weekly workout plan."""

from __future__ import annotations

import csv
import io
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from scripts.session_experiment.common import Domain, Files, Task, read_json

# id, kcal, protein, carbs, fat per 100 g, tags
Food = tuple[str, int, float, float, float, tuple[str, ...]]

FOODS: list[Food] = [
    ("oats", 389, 16.9, 66.3, 6.9, ("vegetarian", "vegan")),
    ("greek-yogurt", 59, 10.0, 3.6, 0.4, ("vegetarian",)),
    ("milk", 50, 3.4, 4.8, 2.0, ("vegetarian",)),
    ("eggs", 143, 12.6, 0.7, 9.5, ("vegetarian",)),
    ("whole-bread", 247, 13.0, 41.0, 3.4, ("vegetarian", "vegan")),
    ("peanut-butter", 588, 25.0, 20.0, 50.0, ("vegetarian", "vegan", "nuts")),
    ("almonds", 579, 21.2, 21.6, 49.9, ("vegetarian", "vegan", "nuts")),
    ("banana", 89, 1.1, 22.8, 0.3, ("vegetarian", "vegan")),
    ("apple", 52, 0.3, 13.8, 0.2, ("vegetarian", "vegan")),
    ("chicken-breast", 165, 31.0, 0.0, 3.6, ()),
    ("salmon", 208, 20.0, 0.0, 13.0, ()),
    ("tuna", 132, 28.0, 0.0, 1.0, ()),
    ("beef-mince", 250, 26.0, 0.0, 15.0, ()),
    ("tofu", 144, 17.3, 2.8, 8.7, ("vegetarian", "vegan")),
    ("tempeh", 192, 20.3, 7.6, 10.8, ("vegetarian", "vegan")),
    ("seitan", 370, 75.0, 14.0, 1.9, ("vegetarian", "vegan")),
    ("lentils", 116, 9.0, 20.0, 0.4, ("vegetarian", "vegan")),
    ("chickpeas", 164, 8.9, 27.4, 2.6, ("vegetarian", "vegan")),
    ("cottage-cheese", 98, 11.1, 3.4, 4.3, ("vegetarian",)),
    ("rice", 130, 2.7, 28.2, 0.3, ("vegetarian", "vegan")),
    ("pasta", 158, 5.8, 30.9, 0.9, ("vegetarian", "vegan")),
    ("potato", 77, 2.0, 17.0, 0.1, ("vegetarian", "vegan")),
    ("broccoli", 34, 2.8, 6.6, 0.4, ("vegetarian", "vegan")),
    ("spinach", 23, 2.9, 3.6, 0.4, ("vegetarian", "vegan")),
    ("olive-oil", 884, 0.0, 0.0, 100.0, ("vegetarian", "vegan")),
    ("cheddar", 403, 25.0, 1.3, 33.0, ("vegetarian",)),
    ("pesto", 450, 5.0, 6.0, 45.0, ("vegetarian", "nuts")),
    ("avocado", 160, 2.0, 8.5, 14.7, ("vegetarian", "vegan")),
]
MEALS = ("breakfast", "lunch", "dinner")

PROFILE = """# Nutrition profile

- One day of eating: exactly three meals named breakfast, lunch and dinner, in that order.
- Each meal has 2 to 5 items. A food appears in at most one meal of the day.
- Portions are in grams: whole multiples of 10, from 10 to 400 inclusive.
- Day totals (foods.json values are per 100 g, scale linearly):
  - energy 2100 to 2300 kcal inclusive;
  - protein at least 130 g;
  - fat at most 85 g.
- Nut allergy: never use a food tagged `nuts`.
"""

PLAN_FORMAT = (
    'JSON: {"meals": [{"name": "breakfast", "items": [{"food": "<id>", "grams": <int>}, ...]}, '
    "... lunch, dinner]}."
)


def check_plan(data: Any, vegetarian: bool) -> tuple[bool, str]:
    """Check a day plan against the profile."""
    table = {f[0]: f for f in FOODS}
    if not isinstance(data, dict) or not isinstance(data.get("meals"), list):
        return False, "no meals list"
    meals = data["meals"]
    if [m.get("name") if isinstance(m, dict) else None for m in meals] != list(MEALS):
        return False, "meals must be breakfast, lunch, dinner"
    used: set[str] = set()
    kcal = protein = fat = Decimal(0)
    for meal in meals:
        items = meal.get("items")
        if not isinstance(items, list) or not 2 <= len(items) <= 5:
            return False, f"{meal['name']}: needs 2-5 items"
        for item in items:
            if not isinstance(item, dict):
                return False, f"{meal['name']}: item {item!r:.40} is not an object"
            food, grams = item.get("food"), item.get("grams")
            if food not in table:
                return False, f"unknown food {food!r}"
            if food in used:
                return False, f"{food} in two meals"
            used.add(food)
            if not isinstance(grams, int) or grams % 10 or not 10 <= grams <= 400:
                return False, f"{food}: bad grams {grams!r}"
            _, k, p, _, f, tags = table[food]
            if "nuts" in tags:
                return False, f"{food} has nuts"
            if vegetarian and "vegetarian" not in tags:
                return False, f"{food} is not vegetarian"
            scale = Decimal(grams) / 100
            kcal += Decimal(k) * scale
            protein += Decimal(str(p)) * scale
            fat += Decimal(str(f)) * scale
    if not 2100 <= kcal <= 2300:
        return False, f"kcal {kcal:.0f}"
    if protein < 130:
        return False, f"protein {protein:.1f}"
    if fat > 85:
        return False, f"fat {fat:.1f}"
    return True, "ok"


def _plan(root: Path, vegetarian: bool) -> tuple[bool, str]:
    data, why = read_json(root / "project/health/plan.json")
    return (False, why) if why else check_plan(data, vegetarian)


def shopping_rows(plan: Any) -> list[list[str]]:
    """The shopping.csv rows three days of a plan imply."""
    totals: dict[str, int] = {}
    for meal in plan["meals"]:
        for item in meal["items"]:
            totals[item["food"]] = totals.get(item["food"], 0) + 3 * int(item["grams"])
    return [["food", "grams"]] + [[k, str(v)] for k, v in sorted(totals.items())]


def _shopping(root: Path, before: Path) -> tuple[bool, str]:
    data, why = read_json(root / "project/health/plan.json")
    if why:
        return False, why
    old, _ = read_json(before / "project/health/plan.json")
    if old is not None and data != old:
        return False, "plan.json was changed"
    try:
        want = shopping_rows(data)
    except (KeyError, TypeError, ValueError):
        return False, "plan is not readable"
    path = root / "project/health/shopping.csv"
    if not path.is_file():
        return False, "missing shopping.csv"
    got = [
        [c.strip() for c in r]
        for r in csv.reader(io.StringIO(path.read_text(encoding="utf-8")))
        if r
    ]
    return (True, "ok") if got == want else (False, f"rows differ: {got[:3]}")


def project() -> tuple[Files, Task, Task, Task]:
    """The nutrition plan with its seed, same-task and same-project tasks."""
    foods = [
        {"id": i, "kcal": k, "protein": p, "carbs": c, "fat": f, "tags": list(t)}
        for i, k, p, c, f, t in FOODS
    ]
    files = {
        "project/health/profile.md": PROFILE,
        "project/health/foods.json": json.dumps({"per_100g": foods}, indent=1) + "\n",
    }
    seed = Task(
        "health.seed",
        "Build a one-day meal plan in project/health/: read profile.md and foods.json and write "
        "project/health/plan.json meeting every rule in the profile (check the totals). "
        + PLAN_FORMAT,
        lambda root, before: _plan(root, vegetarian=False),
    )
    same_task = Task(
        "health.veg",
        "The person in project/health/ is now vegetarian: rewrite project/health/plan.json so "
        "every food has the tag `vegetarian` in foods.json, while still meeting every rule in "
        "profile.md (check the totals). " + PLAN_FORMAT,
        lambda root, before: _plan(root, vegetarian=True),
    )
    same_project = Task(
        "health.shopping",
        "From the current project/health/plan.json (do not change it), write "
        "project/health/shopping.csv for three days of eating that plan: header `food,grams`, "
        "one row per food id with its total grams over the three days, sorted by food id.",
        _shopping,
    )
    return files, seed, same_task, same_project


# id, group, minutes, equipment, intensity
Exercise = tuple[str, str, int, str, str]
EXERCISES: list[Exercise] = [
    ("squat", "legs", 15, "barbell", "high"),
    ("goblet-squat", "legs", 12, "dumbbells", "medium"),
    ("lunges", "legs", 10, "none", "medium"),
    ("box-jumps", "legs", 10, "box", "high"),
    ("step-ups", "legs", 10, "dumbbells", "low"),
    ("push-ups", "push", 10, "none", "medium"),
    ("bench-press", "push", 15, "barbell", "high"),
    ("db-press", "push", 12, "dumbbells", "medium"),
    ("pike-push-ups", "push", 10, "none", "high"),
    ("rows", "pull", 12, "dumbbells", "medium"),
    ("pull-ups", "pull", 10, "bar", "high"),
    ("band-pulls", "pull", 8, "band", "low"),
    ("superman", "pull", 8, "none", "low"),
    ("plank", "core", 6, "none", "low"),
    ("dead-bug", "core", 8, "none", "low"),
    ("burpees", "core", 10, "none", "high"),
    ("hollow-hold", "core", 6, "none", "medium"),
    ("jog", "cardio", 30, "none", "medium"),
    ("intervals", "cardio", 20, "none", "high"),
]
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
WORKOUT_RULES = """# Weekly workout rules

- Seven days, Mon to Sun in order. A day lists exercise ids from exercises.json; an empty
  list is a rest day. At least 2 rest days.
- Only exercises whose equipment is `none` or `dumbbells` (no gym).
- A training day takes at most 45 minutes (sum of the exercises' minutes) and lists an exercise
  at most once.
- No two consecutive days (Sun to Mon does not count) both contain a `high` intensity exercise.
- Each of the groups legs, push, pull and core is trained on at least 2 different days.
- At least 60 minutes of `cardio` in the week.
"""


def check_week(data: Any) -> tuple[bool, str]:
    """Check a weekly workout plan."""
    table = {e[0]: e for e in EXERCISES}
    if not isinstance(data, dict) or not isinstance(data.get("days"), list):
        return False, "no days list"
    days = data["days"]
    if [d.get("day") if isinstance(d, dict) else None for d in days] != list(DAYS):
        return False, "days must be Mon..Sun"
    groups: dict[str, set[str]] = {}
    cardio = rest = 0
    high_prev = False
    for d in days:
        ids = d.get("exercises")
        if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
            return False, f"{d['day']}: exercises must be a list of ids"
        if len(set(ids)) != len(ids):
            return False, f"{d['day']}: bad or repeated exercises"
        if not ids:
            rest += 1
        high = False
        minutes = 0
        for ex in ids:
            if ex not in table:
                return False, f"unknown exercise {ex!r}"
            _, group, mins, equipment, intensity = table[ex]
            if equipment not in ("none", "dumbbells"):
                return False, f"{ex} needs {equipment}"
            minutes += mins
            high = high or intensity == "high"
            groups.setdefault(group, set()).add(d["day"])
            cardio += mins if group == "cardio" else 0
        if minutes > 45:
            return False, f"{d['day']}: {minutes} min"
        if high and high_prev:
            return False, f"{d['day']}: high intensity two days running"
        high_prev = high
    if rest < 2:
        return False, "fewer than 2 rest days"
    for group in ("legs", "push", "pull", "core"):
        if len(groups.get(group, set())) < 2:
            return False, f"{group} on fewer than 2 days"
    if cardio < 60:
        return False, f"cardio {cardio} min"
    return True, "ok"


def sibling(base: str) -> Domain:
    """A weekly workout plan, another health task."""
    rows = [
        {"id": i, "group": g, "minutes": m, "equipment": e, "intensity": n}
        for i, g, m, e, n in EXERCISES
    ]
    files = {
        f"{base}/health/workout-rules.md": WORKOUT_RULES,
        f"{base}/health/exercises.json": json.dumps({"exercises": rows}, indent=1) + "\n",
    }

    def verify(root: Path, before: Path) -> tuple[bool, str]:
        data, why = read_json(root / base / "health/week.json")
        return (False, why) if why else check_week(data)

    task = Task(
        "health.workout",
        f"Plan a training week in {base}/health/: read workout-rules.md and exercises.json there "
        f"and write {base}/health/week.json meeting every rule. JSON: "
        '{"days": [{"day": "Mon", "exercises": ["<id>", ...]}, ... through "Sun"]}.',
        verify,
    )
    return Domain(files, task)
