"""Google Calendar connector: its own facts, sync state and tools."""

from typing import Any

from ppma_bridge.connector_specs import ConnectorDefinition, Sensor
from ppma_bridge.google.auth import CALENDAR_SCOPE
from ppma_bridge.google.http import GoogleHTTP
from ppma_bridge.sdk import AppRuntime

from ppma_gcal.api import CalendarAPI
from ppma_gcal.connector import CalendarConnector
from ppma_gcal.models import manifest


def _build(runtime: AppRuntime, http: GoogleHTTP, options: dict[str, Any]) -> Sensor:
    calendar_id = options.get("calendar_id", "primary")
    if not isinstance(calendar_id, str):
        raise ValueError("calendar_id must be a string")
    return CalendarConnector(runtime, CalendarAPI(http, calendar_id))


def definition() -> ConnectorDefinition:
    """Installed entry point; the generic host does not depend on this package."""
    return ConnectorDefinition(
        manifest, CALENDAR_SCOPE, "/calendar/v3", "https://www.googleapis.com/calendar/v3", _build
    )


__all__ = ["CalendarConnector"]
