"""The soak's fixed inputs: apps, a prepared history as files and three parallel operations (#330).

Everything here is a constant, so every night plays the same thing whatever PPMA answers:

- four stand-in apps (``diet``, ``mail``, ``workout``, ``calendar``) with one tool each;
- a light history as three JSON exports (``HISTORY_FILES``: diet, mail, workout), imported
  through the same route the PPMA app uses (``POST /_local/imports``): one import session of the
  ``files`` app;
- three independent operations, posted in parallel: a lunch logged in diet (the app's record,
  kcal and items, with the meal photo in the envelope's ``resources`` as a ``data:`` URI: the app
  digests the photo, PPMA looks at it only to say what is in it, #370), a mail asking Sam for
  tennis on Saturday, and a logged 3-hour run. They happen *now* (``operations(now)``): the night
  runs on the default path's wall clock, with no clock moves (ADR-0031).

Message ids are fixed; each night runs on a fresh data directory, so they never collide.
"""

import base64
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ppma_contracts.envelope import Kind, Message, ResourceRef, Source
from ppma_contracts.manifest import AppManifest, ToolDecl

SPACE = "me"
"""The PPMA app's space (``ppma.api.local.LOCAL_SPACE``), where the import route posts."""
APPS = ("diet", "mail", "workout", "calendar")


def _at(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(UTC)


def _id(n: int) -> str:
    """A fixed, valid ULID: ``01J`` and the number, zero-padded to 26 characters."""
    return f"01J{n:023d}"


def _message(
    n: int,
    app: str,
    type_: str,
    payload: dict[str, Any],
    at: str,
    *,
    correlation_id: str | None = None,
    resources: tuple[ResourceRef, ...] = (),
) -> Message:
    return Message(
        id=_id(n),
        kind=Kind.EVENT,
        type=type_,
        space=SPACE,
        source=Source(app=app, app_version="1.0.0"),
        occurred_at=_at(at),
        correlation_id=correlation_id,
        payload=payload,
        resources=list(resources),
    )


def _tool(name: str, description: str, properties: dict[str, Any]) -> ToolDecl:
    return ToolDecl(
        name=name,
        description=description,
        input_schema={"type": "object", "properties": properties},
        effect="create",
        reversible=True,
    )


MANIFESTS: tuple[AppManifest, ...] = (
    AppManifest(
        app="diet",
        version="1.0.0",
        display_name="Diet",
        tools=(
            _tool(
                "diet.suggest_meal",
                "Suggest the next meal within the day's remaining energy budget.",
                {"meal": {"type": "string"}, "max_kcal": {"type": "integer"}},
            ),
        ),
    ),
    AppManifest(
        app="mail",
        version="1.0.0",
        display_name="Mail",
        tools=(
            _tool(
                "mail.create_draft",
                "Create a mail draft for the user to review and send.",
                {
                    "to": {"type": "string"},
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                },
            ),
        ),
    ),
    AppManifest(
        app="workout",
        version="1.0.0",
        display_name="Workout",
        tools=(
            _tool(
                "workout.plan_session",
                "Plan a training session (or a rest day) on a given date.",
                {"date": {"type": "string"}, "kind": {"type": "string"}},
            ),
        ),
    ),
    AppManifest(
        app="calendar",
        version="1.0.0",
        display_name="Calendar",
        tools=(
            _tool(
                "calendar.add_block",
                "Add a block to the user's calendar.",
                {
                    "title": {"type": "string"},
                    "start": {"type": "string", "format": "date-time"},
                    "end": {"type": "string", "format": "date-time"},
                },
            ),
        ),
    ),
)


def _export(app: str, items: tuple[tuple[str, dict[str, Any], str], ...]) -> bytes:
    """One app's history export: its records as JSON, the way a user would download them."""
    records = [{"type": type_, "at": at, **payload} for type_, payload, at in items]
    return json.dumps({"export": f"{app} history", "records": records}, indent=2).encode()


HISTORY_FILES: tuple[tuple[str, str, bytes], ...] = (
    (
        "diet-history.json",
        "application/json",
        _export(
            "diet",
            (
                ("target_set", {"daily_target_kcal": 2400, "protein_g": 140}, "2026-10-05T08:00Z"),
                (
                    "meal_logged",
                    {"meal": "dinner", "kcal": 850, "items": ["salmon", "rice", "salad"]},
                    "2026-10-12T19:00Z",
                ),
            ),
        ),
    ),
    (
        "mail-history.json",
        "application/json",
        _export(
            "mail",
            (
                (
                    "message_received",
                    {
                        "from": "Sam Lee <sam@example.com>",
                        "subject": "Tennis again soon?",
                        "body": "That was fun last week. Let's play again, Saturdays work best.",
                    },
                    "2026-10-08T18:20Z",
                ),
            ),
        ),
    ),
    (
        "workout-history.json",
        "application/json",
        _export(
            "workout",
            (
                (
                    "plan_set",
                    {"goal": "marathon", "race_date": "2026-11-22", "long_run_day": "Tuesday"},
                    "2026-10-01T07:00Z",
                ),
                (
                    "session_logged",
                    {"activity": "run", "duration_min": 150, "distance_km": 25.0},
                    "2026-10-06T09:30Z",
                ),
            ),
        ),
    ),
)
"""The prepared history: one upload of three files, one import session."""


MEAL_PHOTO = (Path(__file__).parent / "lunch.jpg").read_bytes()
"""The lunch the diet app logged: a real meal photo, so a night shows whether the model looked.

``chicken_avocado_salad.jpg`` of the retired ppma-health-suite's ``data/test-photos`` ("A vibrant
salad served on a dark blue plate", Fatima, wordpress.org/photos, CC0 1.0), resized to 512 px,
metadata removed.
"""


def operations(now: datetime) -> tuple[Message, ...]:
    """The three operations at ``now``: independent of each other, posted at once, one per app."""
    at = now.isoformat()
    meal = _message(
        400,
        "diet",
        "diet.meal_logged",
        {
            "meal": "lunch",
            "kcal": 620,
            "items": ["grilled chicken", "avocado", "lettuce", "tomato"],
            "caption": "Lunch at the canteen",
        },
        at,
        resources=(
            ResourceRef(
                uri="data:image/jpeg;base64," + base64.b64encode(MEAL_PHOTO).decode("ascii"),
                mime_type="image/jpeg",
                title="lunch.jpg",
            ),
        ),
    )
    tennis_mail = _message(
        401,
        "mail",
        "mail.message_sent",
        {
            "to": "Sam Lee <sam@example.com>",
            "subject": "Tennis on Saturday?",
            "body": "Hi Sam, are you up for tennis this Saturday at 10:00 at the club? Two hours?",
        },
        at,
    )
    long_run = _message(
        402,
        "workout",
        "workout.session_logged",
        {"activity": "run", "duration_min": 180, "distance_km": 30.5, "avg_hr": 151},
        at,
    )
    return (meal, tennis_mail, long_run)
