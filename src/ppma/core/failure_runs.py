"""Runs of identical failures, so the ledger is not one ``ppma.trigger_failed`` per trigger (#955).

A refused or failed trigger is still its own explainable decision (PPMA#109): this module only
decides which of them also append a ledger event. Failures with the same space and reason form
a run, which ends once ``IDLE`` passes with no repeat. A run reports its 1st, 10th, 100th, …
failure, so a backlog of thousands of refusals is a handful of events whose ``repeats`` say how
large the run has grown. Runs live in memory: a restart starts a new run, at the cost of one
extra event.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

IDLE = timedelta(minutes=30)
"""How long a run waits for a repeat before the next failure starts a new run."""

KEPT = 256
"""Past this many runs, the table is cut to half of it, idle and then stalest runs first (a
reason may carry an id, so keys vary). Cutting to half keeps the cost per failure constant."""


@dataclass
class Run:
    """One run of identical failures."""

    since: datetime
    last: datetime
    count: int


def _reported(count: int) -> bool:
    """Whether a run's ``count``-th failure is reported: 1, 10, 100, 1000, …"""
    while count % 10 == 0:
        count //= 10
    return count == 1


class FailureRuns:
    """The open runs, keyed by space and reason."""

    def __init__(self) -> None:
        self._runs: dict[tuple[str, str], Run] = {}

    def note(self, space: str, reason: str, at: datetime) -> int | None:
        """Count one failure; the run's size when it is reported, else ``None``."""
        key = (space, reason)
        if len(self._runs) > KEPT:
            live = sorted(
                ((k, r) for k, r in self._runs.items() if at - r.last <= IDLE),
                key=lambda item: item[1].last,
            )
            self._runs = dict(live[-(KEPT // 2) :])
        run = self._runs.get(key)
        if run is None or at - run.last > IDLE:
            run = self._runs[key] = Run(since=at, last=at, count=0)
        run.count += 1
        run.last = max(run.last, at)
        return run.count if _reported(run.count) else None

    def undo(self, space: str, reason: str) -> None:
        """Take back the last ``note`` (its event could not be appended), so it reports again."""
        run = self._runs.get((space, reason))
        if run is not None and run.count > 0:
            run.count -= 1

    def since(self, space: str, reason: str) -> datetime | None:
        """When the open run for ``reason`` began, if one is open."""
        run = self._runs.get((space, reason))
        return run.since if run is not None else None
