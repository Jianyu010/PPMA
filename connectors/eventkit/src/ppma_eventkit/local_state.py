"""The connector's own durable state, in ``eventkit_*`` tables inside the SDK's sqlite file.

The runtime owns ``app.db``; the connector keeps its snapshot (what PPMA last heard about), the
items PPMA created (and the command behind each) and whether it imported history yet, all
prefixed ``eventkit_`` next to the runtime's own tables. An earlier install kept the same state in
a private ``state.json``; :func:`migrate` moves it into the tables once, so a live link survives
the change (PPMA#549).
"""

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ppma_bridge.sdk.pairing import Connection

from ppma_eventkit.store import Event, Reminder
from ppma_eventkit.sync import Snapshot

_STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS eventkit_kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS eventkit_events ("
    "id TEXT PRIMARY KEY, title TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, "
    "all_day INTEGER NOT NULL, calendar TEXT NOT NULL, location TEXT, ppma INTEGER NOT NULL, "
    "created_at TEXT)",
    "CREATE TABLE IF NOT EXISTS eventkit_reminders ("
    "id TEXT PRIMARY KEY, title TEXT NOT NULL, list_name TEXT NOT NULL, list_id TEXT NOT NULL, "
    "due TEXT, completed INTEGER NOT NULL, completed_at TEXT, ppma INTEGER NOT NULL, "
    "created_at TEXT)",
    "CREATE TABLE IF NOT EXISTS eventkit_created_by ("
    "item_id TEXT PRIMARY KEY, command_id TEXT NOT NULL)",
)

_EVENT_COLUMNS = "id, title, start, end, all_day, calendar, location, ppma, created_at"
_REMINDER_COLUMNS = "id, title, list_name, list_id, due, completed, completed_at, ppma, created_at"


@dataclass
class State:
    """What the connector must remember across restarts."""

    snapshot: Snapshot = field(default_factory=Snapshot)
    created_by: dict[str, str] = field(default_factory=dict)
    imported: bool = False
    linked_to: str | None = None
    writes: int = 0
    """How many command effects were adopted in this process (not saved): a poll that read the
    store before one landed must not overwrite it with its older snapshot."""


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _dt(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _event_row(item: Event) -> tuple[Any, ...]:
    return (
        item.id,
        item.title,
        _iso(item.start),
        _iso(item.end),
        int(item.all_day),
        item.calendar,
        item.location,
        int(item.ppma),
        _iso(item.created_at),
    )


def _reminder_row(item: Reminder) -> tuple[Any, ...]:
    return (
        item.id,
        item.title,
        item.list,
        item.list_id,
        _iso(item.due),
        int(item.completed),
        _iso(item.completed_at),
        int(item.ppma),
        _iso(item.created_at),
    )


def _event(row: sqlite3.Row) -> Event:
    return Event(
        id=row["id"],
        title=row["title"],
        start=datetime.fromisoformat(row["start"]),
        end=datetime.fromisoformat(row["end"]),
        all_day=bool(row["all_day"]),
        calendar=row["calendar"],
        location=row["location"],
        ppma=bool(row["ppma"]),
        created_at=_dt(row["created_at"]),
    )


def _reminder(row: sqlite3.Row) -> Reminder:
    return Reminder(
        id=row["id"],
        title=row["title"],
        list=row["list_name"],
        list_id=row["list_id"],
        due=_dt(row["due"]),
        completed=bool(row["completed"]),
        completed_at=_dt(row["completed_at"]),
        ppma=bool(row["ppma"]),
        created_at=_dt(row["created_at"]),
    )


def prepare(conn: sqlite3.Connection) -> None:
    """Create the connector's tables if they do not exist (inside the caller's transaction)."""
    for statement in _STATEMENTS:
        conn.execute(statement)


def _get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM eventkit_kv WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row["value"])


def _set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO eventkit_kv (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def load_state(conn: sqlite3.Connection) -> State:
    """Read the saved snapshot, ``created_by``, ``imported`` and ``linked_to`` from the tables."""
    events = {
        row["id"]: _event(row) for row in conn.execute("SELECT * FROM eventkit_events").fetchall()
    }
    reminders = {
        row["id"]: _reminder(row)
        for row in conn.execute("SELECT * FROM eventkit_reminders").fetchall()
    }
    created_by = {
        row["item_id"]: row["command_id"]
        for row in conn.execute("SELECT item_id, command_id FROM eventkit_created_by").fetchall()
    }
    linked_to = _get(conn, "linked_to")
    return State(
        snapshot=Snapshot(events, reminders),
        created_by=created_by,
        imported=_get(conn, "imported") == "1",
        linked_to=linked_to or None,
    )


def save_state(conn: sqlite3.Connection, state: State) -> None:
    """Write the whole state (snapshot, ``created_by``, ``imported``, ``linked_to``) on ``conn``."""
    conn.execute("DELETE FROM eventkit_events")
    conn.executemany(
        f"INSERT INTO eventkit_events ({_EVENT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [_event_row(item) for item in state.snapshot.events.values()],
    )
    conn.execute("DELETE FROM eventkit_reminders")
    conn.executemany(
        f"INSERT INTO eventkit_reminders ({_REMINDER_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [_reminder_row(item) for item in state.snapshot.reminders.values()],
    )
    conn.execute("DELETE FROM eventkit_created_by")
    conn.executemany(
        "INSERT INTO eventkit_created_by (item_id, command_id) VALUES (?, ?)",
        list(state.created_by.items()),
    )
    _set(conn, "imported", "1" if state.imported else "0")
    _set(conn, "linked_to", state.linked_to or "")


def put_event(conn: sqlite3.Connection, item: Event) -> None:
    """Insert or replace one event in the saved snapshot (inside the caller's transaction)."""
    conn.execute(
        f"INSERT OR REPLACE INTO eventkit_events ({_EVENT_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        _event_row(item),
    )


def put_reminder(conn: sqlite3.Connection, item: Reminder) -> None:
    """Insert or replace one reminder in the saved snapshot (inside the caller's transaction)."""
    conn.execute(
        f"INSERT OR REPLACE INTO eventkit_reminders ({_REMINDER_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        _reminder_row(item),
    )


def delete_item(conn: sqlite3.Connection, item_id: str) -> None:
    """Drop an item from both snapshot tables and from ``created_by``."""
    conn.execute("DELETE FROM eventkit_events WHERE id = ?", (item_id,))
    conn.execute("DELETE FROM eventkit_reminders WHERE id = ?", (item_id,))
    conn.execute("DELETE FROM eventkit_created_by WHERE item_id = ?", (item_id,))


def set_created_by(conn: sqlite3.Connection, item_id: str, command_id: str) -> None:
    """Remember which command created an item, so a later edit carries it as its cause."""
    conn.execute(
        "INSERT INTO eventkit_created_by (item_id, command_id) VALUES (?, ?) "
        "ON CONFLICT(item_id) DO UPDATE SET command_id = excluded.command_id",
        (item_id, command_id),
    )


def _event_from_json(raw: dict[str, Any]) -> Event:
    return Event(
        id=raw["id"],
        title=raw["title"],
        start=datetime.fromisoformat(raw["start"]),
        end=datetime.fromisoformat(raw["end"]),
        all_day=bool(raw["all_day"]),
        calendar=raw["calendar"],
        location=raw.get("location"),
        ppma=bool(raw.get("ppma", False)),
        created_at=_dt(raw.get("created_at")),
    )


def _reminder_from_json(raw: dict[str, Any]) -> Reminder:
    return Reminder(
        id=raw["id"],
        title=raw["title"],
        list=raw["list"],
        list_id=raw.get("list_id", ""),
        due=_dt(raw.get("due")),
        completed=bool(raw.get("completed", False)),
        completed_at=_dt(raw.get("completed_at")),
        ppma=bool(raw.get("ppma", False)),
        created_at=_dt(raw.get("created_at")),
    )


def _migrate_connection(data_dir: Path) -> None:
    """Rename an earlier install's ``connection.json`` to the SDK's name, when it validates."""
    old = data_dir / "connection.json"
    if not old.exists():
        return
    try:
        Connection.model_validate_json(old.read_text(encoding="utf-8"))
    except ValueError:
        return
    target = data_dir / "ppma-connection.json"
    if target.exists():
        old.unlink()
    else:
        old.rename(target)


@dataclass
class Legacy:
    """What an earlier install's ``state.json`` still owes PPMA, for the caller to carry over."""

    outbox: list[dict[str, Any]]
    """Messages PPMA had not acknowledged: queued again with their own ids (PPMA dedupes)."""
    outcomes: list[dict[str, Any]]
    """Outcomes of commands the earlier install ran: recorded as handled, so a redelivered
    command gets its outcome again instead of running twice."""


def migrate(data_dir: Path, conn: sqlite3.Connection) -> Legacy | None:
    """Create the tables and move an earlier install's ``state.json`` into them.

    Returns what the old state still owes (:class:`Legacy`), or ``None`` without a
    ``state.json``. The file is left in place: the caller renames it with :func:`finish_migration`
    only after the transaction committed, so a crash in between migrates it again (same rows,
    same message ids) instead of losing it. The old stream cursor is dropped: the SDK opens a
    fresh stream, and the carried-over outcomes keep a redelivered command from running twice.
    """
    prepare(conn)
    legacy: Legacy | None = None
    state_file = data_dir / "state.json"
    if state_file.exists():
        raw: dict[str, Any] = json.loads(state_file.read_text(encoding="utf-8"))
        events = [_event_from_json(item) for item in raw.get("events", [])]
        reminders = [_reminder_from_json(item) for item in raw.get("reminders", [])]
        save_state(
            conn,
            State(
                snapshot=Snapshot({e.id: e for e in events}, {r.id: r for r in reminders}),
                created_by=dict(raw.get("created_by", {})),
                imported=bool(raw.get("imported", False)),
                linked_to=raw.get("linked_to"),
            ),
        )
        outcomes = raw.get("outcomes", {})
        legacy = Legacy(
            outbox=[item for item in raw.get("outbox", []) if isinstance(item, dict)],
            outcomes=[item for item in outcomes.values() if isinstance(item, dict)]
            if isinstance(outcomes, dict)
            else [],
        )
    _migrate_connection(data_dir)
    return legacy


def finish_migration(data_dir: Path) -> None:
    """Rename a migrated ``state.json`` once its rows are committed (see :func:`migrate`)."""
    state_file = data_dir / "state.json"
    if state_file.exists():
        state_file.rename(state_file.with_name("state.json.migrated"))
