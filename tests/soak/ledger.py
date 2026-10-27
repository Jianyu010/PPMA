"""Reads over ``/_local/ledger`` entries shared by the soak's checks and the scenario invariants.

Pure functions of the rendered tap entries (``runtime/observe/tap.py``): which entries are of a
kind, which events came from an app, which decision each trigger got, and which app events no
decision covers. ``tests/soak/checks.py`` and ``tests/scenarios/invariants.py`` both import them,
so the soak and the scenario runner judge one ledger the same way (spec §7.2, §8.1).
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

Ledger = Sequence[dict[str, Any]]
"""The rendered entries of ``GET /_local/ledger``, in cursor order."""


def of_kind(ledger: Ledger, kind: str) -> list[dict[str, Any]]:
    """The entries of one ``kind`` (``event``, ``command``, ``outcome``, ``decision``, …)."""
    return [entry for entry in ledger if entry.get("kind") == kind]


def app_events(ledger: Ledger) -> list[dict[str, Any]]:
    """Every event an app sent (not PPMA's own)."""
    return [entry for entry in of_kind(ledger, "event") if entry.get("source_app") != "ppma"]


def decided(ledger: Ledger) -> dict[str, list[dict[str, Any]]]:
    """Each trigger ref → the decisions it triggered."""
    by_ref: dict[str, list[dict[str, Any]]] = {}
    for decision in of_kind(ledger, "decision"):
        trigger = decision.get("trigger") or {}
        by_ref.setdefault(str(trigger.get("ref")), []).append(decision)
    return by_ref


def import_cover(ledger: Ledger) -> dict[str, list[str]]:
    """Each event inside an import session → the message ids of its sessions' ``import.finished``.

    The ledger carries no ``correlation_id``, so a session is an app's events between its
    ``import.started`` and the ``import.finished`` with the same ``import_id``. Sessions are keyed
    by ``(app, import_id)``: a finish closes only its own session, and an event recorded while
    several of its app's sessions are open is a member of each (#1509).
    """
    open_sessions: dict[tuple[str, str], list[str]] = {}
    cover: dict[str, list[str]] = {}
    for entry in app_events(ledger):
        app = str(entry.get("source_app"))
        payload = entry.get("payload") or {}
        message_id = str(entry.get("message_id"))
        key = (app, str(payload.get("import_id")))
        if entry.get("type") == "import.started":
            open_sessions.setdefault(key, [])
        elif entry.get("type") == "import.finished" and key in open_sessions:
            for member in open_sessions.pop(key):
                cover.setdefault(member, []).append(message_id)
        else:
            for (session_app, _), members in open_sessions.items():
                if session_app == app:
                    members.append(message_id)
    return cover


def undecided_events(ledger: Ledger) -> list[str]:
    """Every app event with no decision (an imported one through its ``import.finished``)."""
    by_ref = decided(ledger)
    cover = import_cover(ledger)
    missing = []
    for entry in app_events(ledger):
        message_id = str(entry.get("message_id"))
        if message_id in by_ref or any(finish in by_ref for finish in cover.get(message_id, ())):
            continue
        missing.append(f"{entry.get('type')} {message_id} got no decision")
    return missing


def instant(value: Any) -> datetime | None:
    """An ISO instant, or ``None`` when ``value`` is not one."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
