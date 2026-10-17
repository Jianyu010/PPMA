"""The backup timer: every ``interval`` seconds, back up if anything was committed (#461).

The Runtime starts it after recovery and stops it before the stores close. Storage makes the
copy (the ``BackupJob`` port); this only says when and keeps the last result for
``/_local/status``. A run in progress is never cut off by ``stop``: it finishes (a backup takes
seconds), so a server shutting down never leaves a half-written copy behind it.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ppma.storage.ports.backup import BackupJob, BackupReport

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL = 300.0
"""Seconds between two checks for something new to back up (about every 5 minutes)."""


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


class BackupTimer:
    """Runs a ``BackupJob`` every ``interval`` wall seconds; see the module docstring."""

    def __init__(
        self, job: BackupJob, *, interval: float = DEFAULT_INTERVAL, location: Path | None = None
    ) -> None:
        if interval <= 0:
            raise ValueError("the backup interval must be positive")
        self._job = job
        self._interval = interval
        self._location = location
        self._loop_task: asyncio.Task[None] | None = None
        self._running: asyncio.Task[BackupReport | None] | None = None
        self._last: BackupReport | None = None
        self._last_ok: BackupReport | None = None
        self._one_at_a_time = asyncio.Lock()

    def start(self) -> None:
        if self._loop_task is None:
            self._loop_task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        task, self._loop_task = self._loop_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self._running is not None:
            with contextlib.suppress(Exception):
                await self._running

    async def tick(self) -> BackupReport | None:
        """One run now, after any run in progress; its report (``None``: nothing new to copy).
        Never raises."""
        async with self._one_at_a_time:
            running = asyncio.ensure_future(self._settled(self._job.run_if_due()))
            self._running = running
            # Shielded: a run ``stop`` cancels the loop under still finishes and is recorded.
            return await asyncio.shield(running)

    async def _settled(self, run: Awaitable[BackupReport | None]) -> BackupReport | None:
        try:
            report = await run
        except Exception as exc:
            logger.warning("backup failed; the previous copy stands", exc_info=True)
            report = BackupReport(at=_now(), outcome="failed", error=f"{type(exc).__name__}: {exc}")
        self._record(report)
        return report

    def snapshot(self) -> dict[str, Any]:
        """The last run and the last good copy, for ``/_local/status``."""
        return {
            "location": str(self._location) if self._location is not None else None,
            "interval_s": self._interval,
            "last": _report(self._last),
            "last_ok_at": _iso(self._last_ok.at) if self._last_ok is not None else None,
        }

    async def _loop(self) -> None:
        try:
            self._record(await self._job.current())
        except Exception:
            logger.warning("could not read the current backup", exc_info=True)
        while True:
            await asyncio.sleep(self._interval)
            await self.tick()

    def _record(self, report: BackupReport | None) -> None:
        if report is None:
            return
        self._last = report
        if report.outcome == "ok":
            self._last_ok = report
        else:
            logger.warning("backup failed; the previous copy stands: %s", report.error)


def _report(report: BackupReport | None) -> dict[str, Any] | None:
    if report is None:
        return None
    return {**asdict(report), "at": report.at.isoformat()}


def _now() -> datetime:
    return datetime.now(UTC)
