"""A minimal clock seam so command deadlines are testable without real time.

The runtime never reads the wall clock directly: it reads ``clock.now()``. Production uses
``SystemClock``; tests (and apps simulating the demo clock) use ``ManualClock``.
"""

from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    """A source of timezone-aware UTC instants."""

    def now(self) -> datetime:
        """Return the current time as a timezone-aware UTC datetime."""
        ...


class SystemClock:
    """The real clock (``datetime.now(UTC)``)."""

    def now(self) -> datetime:
        """Return the current instant in UTC."""
        return datetime.now(UTC)


class ManualClock:
    """A settable clock for tests and simulations; starts at ``start`` or now."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime.now(UTC)

    def now(self) -> datetime:
        """Return the instant this clock currently stands at."""
        return self._now

    def set(self, when: datetime) -> None:
        """Move the clock to ``when`` (a timezone-aware datetime)."""
        self._now = when

    def advance(self, delta: timedelta) -> None:
        """Advance the clock by ``delta``."""
        self._now += delta
