"""What the connector must remember across restarts, in one private JSON file.

Without it a restart would report every item as new. It holds the last snapshot PPMA heard, which
items PPMA created (and with which command), whether history was imported, the command-stream
cursor, the messages not yet accepted by PPMA (the outbox), and each handled command's outcome,
so a redelivered command is never executed twice.
"""

import json
import os
import secrets
from contextlib import suppress
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any

from ppma_eventkit.store import Event, Reminder
from ppma_eventkit.sync import Snapshot

MAX_OUTCOMES = 500
"""Handled commands remembered for redelivery; older ones have long expired."""


def _dump(item: Event | Reminder) -> dict[str, Any]:
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in asdict(item).items()}


def _load[T: (Event, Reminder)](kind: type[T], raw: dict[str, Any]) -> T:
    times = {f.name for f in fields(kind) if "datetime" in str(f.type)}
    values: dict[str, Any] = {
        k: datetime.fromisoformat(v) if k in times and v is not None else v for k, v in raw.items()
    }
    return kind(**values)


@dataclass
class State:
    """The connector's durable memory."""

    snapshot: Snapshot = field(default_factory=Snapshot)
    created_by: dict[str, str] = field(default_factory=dict)
    imported: bool = False
    linked_to: str | None = None
    cursor: str | None = None
    outbox: list[dict[str, Any]] = field(default_factory=list)
    outcomes: dict[str, dict[str, Any]] = field(default_factory=dict)

    def remember_outcome(self, command_id: str, message: dict[str, Any]) -> None:
        """Keep a command's outcome message, dropping the oldest past ``MAX_OUTCOMES``."""
        self.outcomes[command_id] = message
        while len(self.outcomes) > MAX_OUTCOMES:
            del self.outcomes[next(iter(self.outcomes))]

    def to_json(self) -> dict[str, Any]:
        return {
            "events": [_dump(e) for e in self.snapshot.events.values()],
            "reminders": [_dump(r) for r in self.snapshot.reminders.values()],
            "created_by": self.created_by,
            "imported": self.imported,
            "linked_to": self.linked_to,
            "cursor": self.cursor,
            "outbox": self.outbox,
            "outcomes": self.outcomes,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "State":
        events = [_load(Event, item) for item in raw.get("events", [])]
        reminders = [_load(Reminder, item) for item in raw.get("reminders", [])]
        return cls(
            snapshot=Snapshot({e.id: e for e in events}, {r.id: r for r in reminders}),
            created_by=dict(raw.get("created_by", {})),
            imported=bool(raw.get("imported", False)),
            linked_to=raw.get("linked_to"),
            cursor=raw.get("cursor"),
            outbox=list(raw.get("outbox", [])),
            outcomes=dict(raw.get("outcomes", {})),
        )


def write_private(path: Path, body: dict[str, Any]) -> None:
    """Atomically write ``body`` as JSON readable only by this user (0600)."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(body, stream)
        temp.replace(path)
    finally:
        with suppress(FileNotFoundError):
            temp.unlink()


class StateFile:
    """Load and save :class:`State` at one path."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> State:
        if not self.path.exists():
            return State()
        return State.from_json(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self, state: State) -> None:
        write_private(self.path, state.to_json())
