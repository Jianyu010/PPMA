"""What the connector tells PPMA it can do (docs/contract.md §5).

Strava is read-only for PPMA: the connector senses activities, it never writes them.
One ``strava.activity_recorded`` event per activity, with metrics but no GPS trace and no
heart-rate samples (privacy and size). Every event is labelled ``personal`` for the flow
policy (ADR-0033): fitness data is personal.
"""

from typing import Any

from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl, ToolEffect

APP = "strava"
VERSION = "0.1.0"

_STRING = {"type": "string"}
_TIME = {"type": "string", "format": "date-time"}
_NUMBER = {"type": "number"}
_INT = {"type": "integer"}
_NULLABLE_STRING = {"type": ["string", "null"]}


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    """Return a closed JSON object schema for one event payload."""
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _event(type_: str, description: str, schema: dict[str, Any]) -> EventTypeDecl:
    """Declare one app event under the personal-data flow label."""
    return EventTypeDecl(
        type=f"{APP}.{type_}",
        description=description,
        payload_schema=schema,
        sensitivity=Sensitivity.PERSONAL,
    )


ACTIVITY_TYPES = (
    "Run",
    "Trail Run",
    "Virtual Run",
    "Ride",
    "Virtual Ride",
    "Gravel Ride",
    "Mountain Bike Ride",
    "Swim",
    "Walk",
    "Hike",
    "Workout",
    "Weight Training",
    "Crossfit",
    "Yoga",
    "Other",
)
"""The activity types Strava reports; the connector passes them through as-is."""

MANIFEST = AppManifest(
    app=APP,
    version=VERSION,
    display_name="Strava (read-only)",
    emits=(
        _event(
            "activity_recorded",
            "One Strava activity was recorded; metrics, no GPS trace, no heart-rate samples.",
            _object(
                {
                    "activity_id": _INT,
                    "type": _STRING,
                    "name": _STRING,
                    "distance_m": _NUMBER,
                    "duration_s": _NUMBER,
                    "elevation_m": _NUMBER,
                    "calories": {"type": ["number", "null"]},
                    "start_at": _TIME,
                    "athlete_id": _INT,
                },
                [
                    "activity_id",
                    "type",
                    "name",
                    "distance_m",
                    "duration_s",
                    "elevation_m",
                    "start_at",
                    "athlete_id",
                ],
            ),
        ),
        _event(
            "activities_unavailable",
            "Strava activities could not be read; the reason is typed, never a token or URL.",
            _object(
                {
                    "reason": {"enum": ["token_expired", "rate_limited", "unreachable", "error"]},
                    "detail": {"type": "string", "maxLength": 300},
                },
                ["reason", "detail"],
            ),
        ),
        _event(
            "activities_available",
            "Activities are readable again after an outage.",
            _object(
                {"activities_seen": _INT, "backfill_days": _INT},
                ["activities_seen", "backfill_days"],
            ),
        ),
    ),
    tools=(
        ToolDecl(
            name="strava.recent_activities",
            description="List recent Strava activities with metrics; no GPS, no heart rate.",
            input_schema=_object(
                {"limit": {"type": "integer", "minimum": 1, "maximum": 50}},
                [],
            ),
            output_schema=_object(
                {
                    "activities": {
                        "type": "array",
                        "items": _object(
                            {
                                "activity_id": _INT,
                                "type": _STRING,
                                "name": _STRING,
                                "distance_m": _NUMBER,
                                "duration_s": _NUMBER,
                                "start_at": _TIME,
                            },
                            ["activity_id", "type", "name", "distance_m", "duration_s", "start_at"],
                        ),
                        "maxItems": 50,
                    }
                },
                ["activities"],
            ),
            effect=ToolEffect.NONE,
            reversible=True,
        ),
    ),
)


def manifest() -> AppManifest:
    """Return the read-only Strava sensor manifest."""
    return MANIFEST
