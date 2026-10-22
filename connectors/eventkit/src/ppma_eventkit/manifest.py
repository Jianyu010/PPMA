"""What the connector tells PPMA it can do (docs/contract.md §5).

Sensing covers every calendar and list; tools act only on PPMA's own calendar and list (the
own-space rule, PPMA#402) and, for events, on a calendar the owner switched on in PPMA's Privacy
panel (ADR-0037 Amendment 1, ``writable`` on the event): nothing outward, no invitations.

Every event is labelled ``personal`` for the flow policy (ADR-0033): what is in someone's calendar
may reach another app only once the owner clears that app for personal information.

Thresholds (ADR-0006): creating and moving PPMA's own items runs at 0.5, the confidence an
uncalibrated PPMA emits for every command (``FixedCalibrator``'s default), because those changes
stay in PPMA's own calendar and list and can be undone. Deleting needs 0.7, which PPMA reaches
only once calibration has learned (#180) or ``--calibration`` sets it.
"""

from typing import Any

from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl, ToolEffect

APP = "eventkit"
VERSION = "0.1.0"

_TIME = {"type": "string", "format": "date-time"}
_ID = {"type": "string", "description": "The item's id, as reported in its events."}


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


EVENT_FIELDS: dict[str, Any] = {
    "id": _ID,
    "title": {"type": "string"},
    "start": _TIME,
    "end": _TIME,
    "all_day": {"type": "boolean"},
    "calendar": {"type": "string", "description": "Name of the calendar it is in."},
    "location": {"type": ["string", "null"]},
    "ppma": {"type": "boolean", "description": "True for items in PPMA's own calendar."},
    "calendar_id": {
        "type": "string",
        "description": "Identifier of its calendar: the calendar_id of add_block, usable only "
        "when the event is writable.",
    },
    "writable": {
        "type": "boolean",
        "description": "True when PPMA may move or delete it: it is in PPMA's own calendar, or "
        "the owner switched its calendar on in PPMA's Privacy panel. When false, a change is "
        "refused, so do not plan to move or delete it.",
    },
}
REMINDER_FIELDS: dict[str, Any] = {
    "id": _ID,
    "title": {"type": "string"},
    "list": {"type": "string", "description": "Name of the Reminders list it is in."},
    "due": {"type": ["string", "null"], "format": "date-time"},
    "completed": {"type": "boolean"},
    "ppma": {"type": "boolean", "description": "True for items in PPMA's own list."},
}
_EVENT = _object(EVENT_FIELDS, ["id", "title", "start", "end", "calendar"])
_REMINDER = _object(REMINDER_FIELDS, ["id", "title", "list"])


def _emits(kind: str, schema: dict[str, Any], verbs: dict[str, str]) -> list[EventTypeDecl]:
    return [
        EventTypeDecl(
            type=f"{APP}.{kind}_{verb}",
            description=text,
            payload_schema=schema,
            sensitivity=Sensitivity.PERSONAL,
        )
        for verb, text in verbs.items()
    ]


def _tool(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
    effect: ToolEffect,
    *,
    reversible: bool = True,
    threshold: float = 0.5,
) -> ToolDecl:
    return ToolDecl(
        name=f"{APP}.{name}",
        description=description,
        input_schema=_object(properties, required),
        effect=effect,
        reversible=reversible,
        default_threshold=threshold,
    )


MANIFEST = AppManifest(
    app=APP,
    version=VERSION,
    display_name="Calendar & Reminders (Mac)",
    emits=(
        *_emits(
            "event",
            _EVENT,
            {
                "added": "An event appeared in one of the user's calendars.",
                "changed": "An event's title, time, location or calendar changed.",
                "removed": "An event was deleted.",
            },
        ),
        *_emits(
            "reminder",
            _REMINDER,
            {
                "added": "A reminder appeared in one of the user's lists.",
                "changed": "A reminder's title, due time or list changed.",
                "completed": "A reminder was ticked off.",
                "removed": "A reminder was deleted.",
            },
        ),
    ),
    tools=(
        _tool(
            "add_block",
            "Add an event to the PPMA calendar (or to a calendar the owner allowed).",
            {
                "title": {"type": "string"},
                "start": _TIME,
                "end": _TIME,
                "location": {"type": "string"},
                "calendar_id": {
                    "type": "string",
                    "description": "Only a calendar the owner allowed; omit for the PPMA calendar.",
                },
            },
            ["title", "start", "end"],
            ToolEffect.CREATE,
        ),
        _tool(
            "move_block",
            "Move an event to a new time (writable events only).",
            {"id": _ID, "start": _TIME, "end": _TIME},
            ["id", "start", "end"],
            ToolEffect.UPDATE,
        ),
        _tool(
            "remove_block",
            "Delete an event (writable events only).",
            {"id": _ID},
            ["id"],
            ToolEffect.DELETE,
            reversible=False,
            threshold=0.7,
        ),
        _tool(
            "add_reminder",
            "Add a reminder to the PPMA list; a due time makes it alert, also on the phone.",
            {"title": {"type": "string"}, "due": _TIME},
            ["title"],
            ToolEffect.CREATE,
        ),
        _tool(
            "complete_reminder",
            "Tick off a reminder in the PPMA list.",
            {"id": _ID},
            ["id"],
            ToolEffect.UPDATE,
        ),
        _tool(
            "remove_reminder",
            "Delete a reminder from the PPMA list.",
            {"id": _ID},
            ["id"],
            ToolEffect.DELETE,
            reversible=False,
            threshold=0.7,
        ),
        _tool(
            "find_free_time",
            "Free slots between start and end across all calendars (all-day events ignored).",
            {"start": _TIME, "end": _TIME, "min_minutes": {"type": "integer", "minimum": 1}},
            ["start", "end"],
            ToolEffect.NONE,
            threshold=0.0,
        ),
    ),
)
