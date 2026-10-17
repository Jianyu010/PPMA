"""The backup port: one copy of the data directory, kept current (#461, ADR-0035 §2).

Storage owns the SQLite file and the file store, so Storage makes the copy; the Runtime only
says when (``runtime.timers.backup``). A copy is a read of the stores: it changes no state and
goes nowhere near ``core.commit``.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

BackupOutcome = Literal["ok", "failed"]


@dataclass(frozen=True, slots=True)
class BackupReport:
    """What one backup run did: ``ok`` with the copy it made, or ``failed`` with why.

    A failed run leaves the copy that was current before it untouched.
    """

    at: datetime
    outcome: BackupOutcome
    copy: str | None = None
    ppma_version: str | None = None
    error: str | None = None


class BackupJob(Protocol):
    """A backup location the Runtime runs on a timer."""

    async def current(self) -> BackupReport | None:
        """The copy that is current there now (``None``: no copy yet), for status after a start."""
        ...

    async def run_if_due(self) -> BackupReport | None:
        """Make a new copy if anything was committed since the current one, and drop a
        pre-upgrade copy whose time is up; ``None`` when there was nothing to copy."""
        ...
