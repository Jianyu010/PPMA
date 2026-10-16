"""The soak's fixed inputs: apps, a light imported history and three parallel operations (#330).

Everything here is a constant, so every night plays the same thing whatever PPMA answers:

- four stand-in apps (``diet``, ``mail``, ``workout``, ``calendar``) with one tool each;
- a light history, one import session per app (``import.started``, a few of the app's own
  events with the import's ``correlation_id``, ``import.finished``), dated the week before;
- three independent operations, posted in parallel at the same instant: a meal photo uploaded in
  diet (the image travels in the envelope's ``resources`` as a ``data:`` URI), a mail asking Sam
  for tennis on Saturday, and a logged 3-hour run;
- the clock moves: to the operations' instant, then on to Saturday evening, so timers, plan steps
  and command expiries come due.

Message ids and times are fixed, and the demo profile allocates sequential ids, so a recorded
night can be replayed locally with the exact key (``--inference replay``).
"""

import base64
import struct
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ppma_contracts.envelope import Kind, Message, ResourceRef, Source
from ppma_contracts.manifest import AppManifest, ToolDecl

SPACE = "demo"
APPS = ("diet", "mail", "workout", "calendar")
OPERATIONS_AT = "2026-10-13T12:30:00+00:00"
"""The operations' instant: the epoch day (a Tuesday); the demo clock starts at 06:00."""
CLOCK_MOVES = (OPERATIONS_AT, "2026-10-17T20:00:00+00:00")
"""Where the driver moves the clock: before the operations, then to Saturday evening."""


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


@dataclass(frozen=True)
class Import:
    """One app's history import: the session's messages in posting order."""

    app: str
    import_id: str
    messages: tuple[Message, ...]


def _import(app: str, first: int, items: tuple[tuple[str, dict[str, Any], str], ...]) -> Import:
    import_id = _id(first)
    started = _message(
        first,
        app,
        "import.started",
        {"import_id": import_id, "source": f"{app} history", "expected": len(items)},
        "2026-10-13T06:00:00+00:00",
        correlation_id=import_id,
    )
    body = tuple(
        _message(first + 1 + i, app, type_, payload, at, correlation_id=import_id)
        for i, (type_, payload, at) in enumerate(items)
    )
    finished = _message(
        first + 1 + len(items),
        app,
        "import.finished",
        {"import_id": import_id, "count": len(items)},
        "2026-10-13T06:00:00+00:00",
        correlation_id=import_id,
    )
    return Import(app, import_id, (started, *body, finished))


HISTORY: tuple[Import, ...] = (
    _import(
        "diet",
        100,
        (
            (
                "diet.target_set",
                {"daily_target_kcal": 2400, "protein_g": 140},
                "2026-10-05T08:00:00+00:00",
            ),
            (
                "diet.meal_logged",
                {"meal": "dinner", "kcal": 850, "items": ["salmon", "rice", "salad"]},
                "2026-10-12T19:00:00+00:00",
            ),
        ),
    ),
    _import(
        "mail",
        200,
        (
            (
                "mail.message_received",
                {
                    "from": "Sam Lee <sam@example.com>",
                    "subject": "Tennis again soon?",
                    "body": "That was fun last week. Let's play again, Saturdays work best for me.",
                },
                "2026-10-08T18:20:00+00:00",
            ),
        ),
    ),
    _import(
        "workout",
        300,
        (
            (
                "workout.plan_set",
                {"goal": "marathon", "race_date": "2026-11-22", "long_run_day": "Tuesday"},
                "2026-10-01T07:00:00+00:00",
            ),
            (
                "workout.session_logged",
                {"activity": "run", "duration_min": 150, "distance_km": 25.0},
                "2026-10-06T09:30:00+00:00",
            ),
        ),
    ),
)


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

PHOTO = _message(
    400,
    "diet",
    "diet.photo_uploaded",
    {"meal": "lunch", "caption": "Lunch at the canteen"},
    OPERATIONS_AT,
    resources=(
        ResourceRef(
            uri="data:image/png;base64," + base64.b64encode(MEAL_PHOTO).decode("ascii"),
            mime_type="image/png",
            title="lunch.png",
        ),
    ),
)
TENNIS_MAIL = _message(
    401,
    "mail",
    "mail.message_sent",
    {
        "to": "Sam Lee <sam@example.com>",
        "subject": "Tennis on Saturday?",
        "body": "Hi Sam, are you up for tennis this Saturday at 10:00 at the club? Two hours?",
    },
    OPERATIONS_AT,
)
LONG_RUN = _message(
    402,
    "workout",
    "workout.session_logged",
    {"activity": "run", "duration_min": 180, "distance_km": 30.5, "avg_hr": 151},
    OPERATIONS_AT,
)
OPERATIONS: tuple[Message, ...] = (PHOTO, TENNIS_MAIL, LONG_RUN)
"""Independent of each other: the driver posts all three at once, one per app."""
