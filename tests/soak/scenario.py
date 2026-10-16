"""The soak's fixed inputs: apps, a prepared history as files and three parallel operations (#330).

Everything here is a constant, so every night plays the same thing whatever PPMA answers:

- four stand-in apps (``diet``, ``mail``, ``workout``, ``calendar``) with one tool each;
- a light history as three JSON exports (``HISTORY_FILES``: diet, mail, workout), imported
  through the same route the PPMA app uses (``POST /_local/imports``): one import session of the
  ``files`` app;
- three independent operations, posted in parallel: a meal photo uploaded in diet (the image
  travels in the envelope's ``resources`` as a ``data:`` URI), a mail asking Sam for tennis on
  Saturday, and a logged 3-hour run. They happen *now* (``operations(now)``): the night runs on
  the default path's wall clock, with no clock moves (ADR-0031).

Message ids are fixed; each night runs on a fresh data directory, so they never collide.
"""

import base64
import json
import struct
import zlib
from datetime import UTC, datetime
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


def _png(width: int, height: int, pixel: Any) -> bytes:
    """A minimal RGB PNG (stdlib only); ``pixel(x, y)`` returns an ``(r, g, b)`` tuple."""
    rows = b"".join(
        b"\x00" + b"".join(bytes(pixel(x, y)) for x in range(width)) for y in range(height)
    )

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )


def _plate(x: int, y: int) -> tuple[int, int, int]:
    """A drawn plate: pasta (yellow), a steak (brown) and salad (green) on a white plate."""
    dx, dy = x - 64, y - 64
    if dx * dx + dy * dy > 56 * 56:
        return (90, 60, 40)  # the table
    if (x - 50) ** 2 + (y - 50) ** 2 < 20 * 20:
        return (235, 200, 90)
    if (x - 82) ** 2 + (y - 60) ** 2 < 16 * 16:
        return (120, 60, 30)
    if (x - 60) ** 2 + (y - 88) ** 2 < 15 * 15:
        return (70, 150, 60)
    return (245, 245, 245)


MEAL_PHOTO = _png(128, 128, _plate)
"""A synthetic meal photo: the soak checks that PPMA handles an image, not what it recognises."""


def operations(now: datetime) -> tuple[Message, ...]:
    """The three operations at ``now``: independent of each other, posted at once, one per app."""
    at = now.isoformat()
    photo = _message(
        400,
        "diet",
        "diet.photo_uploaded",
        {"meal": "lunch", "caption": "Lunch at the canteen"},
        at,
        resources=(
            ResourceRef(
                uri="data:image/png;base64," + base64.b64encode(MEAL_PHOTO).decode("ascii"),
                mime_type="image/png",
                title="lunch.png",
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
    return (photo, tennis_mail, long_run)
