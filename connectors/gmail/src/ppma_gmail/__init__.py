"""Gmail's read-only connector; no Calendar imports or mailbox write capability."""

from typing import Any

from ppma_bridge.connector_specs import ConnectorDefinition, Sensor
from ppma_bridge.google.auth import GMAIL_SCOPE
from ppma_bridge.google.http import GoogleHTTP
from ppma_bridge.sdk import AppRuntime

from ppma_gmail.api import WINDOW_DAYS, GmailAPI
from ppma_gmail.connector import GmailConnector
from ppma_gmail.models import manifest


def _build(runtime: AppRuntime, http: GoogleHTTP, options: dict[str, Any]) -> Sensor:
    if set(options) - {"window_days"}:
        raise ValueError("Gmail has no write or cross-account options")
    days = options.get("window_days", WINDOW_DAYS)
    if type(days) is not int or not 1 <= days <= 3650:
        raise ValueError("window_days must be a whole number of days from 1 to 3650")
    return GmailConnector(runtime, GmailAPI(http, window_days=days))


def definition() -> ConnectorDefinition:
    """Loaded by the generic host through the installed distribution entry point."""
    return ConnectorDefinition(
        manifest, GMAIL_SCOPE, "/gmail/v1", "https://gmail.googleapis.com/gmail/v1", _build
    )
