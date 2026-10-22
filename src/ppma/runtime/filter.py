"""Intake filter: hold back app events PPMA set a filter on, before any model call (ADR-0042).

An app event routed to the background lane is screened here first. When one of the space's
active filters matches its patterns (``core.filters.patterns_of``: model-free, from the app, the
type, the sender, list, labels, repo or kind), the Core records the hold (a decision naming the
filter, and the filter's held tally) and the event is not queued: the gate never sees it. One
match in ``PROBE_EVERY`` is the filter's probe and is queued as usual, so the gate keeps testing
the filter. A filter the user set is consulted first and has no probe.

The filters themselves are the Core's: the Commander installs and lifts them from what PPMA
knows and the gate has said, never from a preset. The Runtime only reads and applies them.
"""

from collections.abc import Sequence
from typing import Protocol

from ppma.core.filters import HoldResult, IntakeFilter, filterable, patterns_of
from ppma.core.triggers import BACKGROUND
from ppma_contracts.envelope import Message


class FilterCore(Protocol):
    """What the intake filter needs from the Core."""

    async def intake_filters(self, space: str) -> Sequence[IntakeFilter]: ...

    async def hold(self, space: str, seq: int, message: Message, filter_id: str) -> HoldResult: ...


class IntakeFilters:
    """Screens routed app events against the space's active intake filters."""

    def __init__(self, core: FilterCore) -> None:
        self._core = core

    async def screen(self, space: str, seq: int, message: Message, lane: str | None) -> bool:
        """``True`` when ``message`` is held back (not to be queued). Only an app event the
        router sent to the background lane is ever screened."""
        if lane != BACKGROUND.name or not filterable(message):
            return False
        active = await self._core.intake_filters(space)
        if not active:
            return False
        patterns = patterns_of(message)
        # A user's filter first: it has no probe, so a learned filter's probe never lets through
        # what the user asked not to hear about (ADR-0042 Amendment 1).
        for item in sorted(active, key=lambda item: not item.pinned):
            if not item.matches(patterns):
                continue
            result = await self._core.hold(space, seq, message, item.filter_id)
            if result != "gone":
                # A probe goes to the gate: holding it under another filter would leave this
                # filter untested. Only a filter lifted under us hands the event on.
                return result == "held"
        return False
