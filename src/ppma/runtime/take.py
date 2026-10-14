"""A resumable demo take directory: its SQLite store and its saved clock (PPMA#227).

Only the ``demo`` profile with ``--take-dir DIR`` uses one. The directory holds ``take.sqlite`` (the
ledger and authoritative state) and ``clock.json`` (the demo clock's last position). ``clock.json``
is runtime bookkeeping owned by the demo clock, written after every clock move; it is never
epistemic state (AGENTS.md invariant 3) and the Epistemic Core never sees it.

A fresh take refuses a directory that already holds a store, so it never silently reuses old state;
``--resume`` opens the existing one and starts the clock where ``clock.json`` left it. The demo
``POST /_demo/reset`` clears the directory before it builds a fresh take, keeping the same path.
"""

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

STORE_FILE = "take.sqlite"
"""The durable ledger and state of one take."""

CLOCK_FILE = "clock.json"
"""The demo clock's last position: ``{"now": "<ISO UTC>"}``."""


class TakeError(ValueError):
    """A take directory cannot be prepared (not empty, or missing the files ``--resume`` needs)."""


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise TakeError("clock.json 'now' must be timezone-aware")
    return value.astimezone(UTC)


class TakeDirectory:
    """Own the take's directory: prepare it for a fresh/resumed take and persist the clock."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.store = path / STORE_FILE
        self.clock_file = path / CLOCK_FILE

    def prepare(self, *, resume: bool) -> datetime | None:
        """Ready the directory; return the saved clock instant when resuming.

        A fresh take refuses an existing store; ``--resume`` requires both the store and the saved
        clock and returns the clock's ``now``.
        """
        self.path.mkdir(parents=True, exist_ok=True)
        if resume:
            if not self.store.exists():
                raise TakeError(f"cannot resume: {self.store} is missing")
            if not self.clock_file.exists():
                raise TakeError(f"cannot resume: {self.clock_file} is missing")
            return self.read_clock()
        if self.store.exists():
            raise TakeError(f"take dir not empty; use --resume or a new dir ({self.store} exists)")
        return None

    def read_clock(self) -> datetime:
        """The saved clock instant from ``clock.json``."""
        try:
            document = json.loads(self.clock_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise TakeError(f"cannot read {self.clock_file}: {exc}") from exc
        return _aware(datetime.fromisoformat(str(document["now"])))

    def write_clock(self, now: datetime) -> None:
        """Atomically write ``{"now": "<ISO UTC>"}`` to ``clock.json``."""
        payload = json.dumps({"now": _aware(now).isoformat()})
        temporary = self.clock_file.with_name(f"{self.clock_file.name}.tmp")
        temporary.write_text(payload, encoding="utf-8")
        os.replace(temporary, self.clock_file)

    def clear(self) -> None:
        """Remove the store and everything the sandbox held, so the next take starts fresh."""
        if not self.path.exists():
            return
        for entry in self.path.iterdir():
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
