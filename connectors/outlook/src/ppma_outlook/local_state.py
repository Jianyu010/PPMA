"""The connector's own durable state, in ``outlook_*`` tables inside the SDK's sqlite file.

The runtime owns ``app.db``; the connector keeps its snapshot (what PPMA last heard about), the
items PPMA created (and the command behind each) and whether it imported history yet, all
prefixed ``outlook_`` next to the runtime's own tables. This connector starts fresh (PPMA#411):
there is no earlier install to migrate.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ppma_outlook.store import Event, Task
from ppma_outlook.sync import Snapshot

_STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS outlook_kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS outlook_events ("
    "id TEXT PRIMARY KEY, title TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, "
    "all_day INTEGER NOT NULL, calendar TEXT NOT NULL, calendar_id TEXT NOT NULL, "
    "location TEXT, ppma INTEGER NOT NULL, created_at TEXT)",
    "CREATE TABLE IF NOT EXISTS outlook_tasks ("
    "id TEXT PRIMARY KEY, title TEXT NOT NULL, list_name TEXT NOT NULL, list_id TEXT NOT NULL, "
    "due TEXT, completed INTEGER NOT NULL, completed_at TEXT, ppma INTEGER NOT NULL, "
    "created_at TEXT)",
    "CREATE TABLE IF NOT EXISTS outlook_created_by ("
    "item_id TEXT PRIMARY KEY, command_id TEXT NOT NULL)",
)

_EVENT_COLUMNS = "id, title, start, end, all_day, calendar, calendar_id, location, ppma, created_at"
_TASK_COLUMNS = "id, title, list_name, list_id, due, completed, completed_at, ppma, created_at"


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
        item.calendar_id,
        item.location,
        int(item.ppma),
        _iso(item.created_at),
    )


def _task_row(item: Task) -> tuple[Any, ...]:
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
        calendar_id=row["calendar_id"],
        location=row["location"],
        ppma=bool(row["ppma"]),
        created_at=_dt(row["created_at"]),
    )


def _task(row: sqlite3.Row) -> Task:
    return Task(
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
    row = conn.execute("SELECT value FROM outlook_kv WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row["value"])


def _set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO outlook_kv (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def load_state(conn: sqlite3.Connection) -> State:
    """Read the saved snapshot, ``created_by``, ``imported`` and ``linked_to`` from the tables."""
    events = {
        row["id"]: _event(row) for row in conn.execute("SELECT * FROM outlook_events").fetchall()
    }
    tasks = {
        row["id"]: _task(row) for row in conn.execute("SELECT * FROM outlook_tasks").fetchall()
    }
    created_by = {
        row["item_id"]: row["command_id"]
        for row in conn.execute("SELECT item_id, command_id FROM outlook_created_by").fetchall()
    }
    linked_to = _get(conn, "linked_to")
    return State(
        snapshot=Snapshot(events, tasks),
        created_by=created_by,
        imported=_get(conn, "imported") == "1",
        linked_to=linked_to or None,
    )


def save_state(conn: sqlite3.Connection, state: State) -> None:
    """Write the whole state (snapshot, ``created_by``, ``imported``, ``linked_to``) on ``conn``."""
    conn.execute("DELETE FROM outlook_events")
    conn.executemany(
        f"INSERT INTO outlook_events ({_EVENT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [_event_row(item) for item in state.snapshot.events.values()],
    )
    conn.execute("DELETE FROM outlook_tasks")
    conn.executemany(
        f"INSERT INTO outlook_tasks ({_TASK_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [_task_row(item) for item in state.snapshot.tasks.values()],
    )
    conn.execute("DELETE FROM outlook_created_by")
    conn.executemany(
        "INSERT INTO outlook_created_by (item_id, command_id) VALUES (?, ?)",
        list(state.created_by.items()),
    )
    _set(conn, "imported", "1" if state.imported else "0")
    _set(conn, "linked_to", state.linked_to or "")


def put_event(conn: sqlite3.Connection, item: Event) -> None:
    """Insert or replace one event in the saved snapshot (inside the caller's transaction)."""
    conn.execute(
        f"INSERT OR REPLACE INTO outlook_events ({_EVENT_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        _event_row(item),
    )


def put_task(conn: sqlite3.Connection, item: Task) -> None:
    """Insert or replace one task in the saved snapshot (inside the caller's transaction)."""
    conn.execute(
        f"INSERT OR REPLACE INTO outlook_tasks ({_TASK_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        _task_row(item),
    )


def delete_item(conn: sqlite3.Connection, item_id: str) -> None:
    """Drop an item from both snapshot tables and from ``created_by``."""
    conn.execute("DELETE FROM outlook_events WHERE id = ?", (item_id,))
    conn.execute("DELETE FROM outlook_tasks WHERE id = ?", (item_id,))
    conn.execute("DELETE FROM outlook_created_by WHERE item_id = ?", (item_id,))


def set_created_by(conn: sqlite3.Connection, item_id: str, command_id: str) -> None:
    """Remember which command created an item, so a later edit carries it as its cause."""
    conn.execute(
        "INSERT INTO outlook_created_by (item_id, command_id) VALUES (?, ?) "
        "ON CONFLICT(item_id) DO UPDATE SET command_id = excluded.command_id",
        (item_id, command_id),
    )
