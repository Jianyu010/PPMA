"""The owner's timezone setting, committed as decisions (#668; ``core.user_zone``).

The PPMA app reports the zone it detects on every load (``detect``), and the owner may pin one
(``pin``). Each change is one ``UPDATE_STATE`` decision in the space, so ``explain`` and the
ledger show when and how the zone changed (invariant 9); a detection that changes nothing
commits nothing. Detection never touches the pinned zone (invariant 11's rule).
"""

import asyncio
from collections.abc import Awaitable, Callable

from ppma.core.asking import Cost
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision
from ppma.core.user_zone import (
    TIMEZONE_KEY,
    UserZone,
    detected_delta,
    pinned_delta,
    read,
    zone,
)

OWNER_TRIGGER = "timezone:owner"
"""The trigger of a decision that records the owner's (or the app's) timezone setting."""


class Zones:
    """Reads and writes one space's timezone setting."""

    def __init__(self, commit: Commit, *, ids: Callable[[], str], default: str) -> None:
        self._commit = commit
        self._ids = ids
        self._default = default
        # Only these methods write the record: one lock per space keeps "already held?" and the
        # commit together, so two loads reporting one zone commit one decision, not an empty one.
        self._locks: dict[str, asyncio.Lock] = {}

    async def get(self, space: str) -> UserZone:
        """The space's setting, resolved (pinned, else detected, else the host's zone)."""
        record = await self._commit.state.get(space, TIMEZONE_KEY)
        return read(record.value if record is not None else None, self._default)

    async def detect(self, space: str, name: str) -> UserZone:
        """Record ``name`` as the zone the app detected; ``ValueError`` for an unknown zone."""

        async def delta() -> tuple[Delta, ...]:
            record = await self._commit.state.get(space, TIMEZONE_KEY)
            found = detected_delta(
                record.value if record is not None else None, name, at=self._commit.clock()
            )
            return () if found is None else (found,)

        async with self._lock(space):
            if await delta():
                await self._record(space, delta, f"the PPMA app detected the timezone {name}", name)
            return await self.get(space)

    async def pin(self, space: str, name: str | None) -> UserZone:
        """Pin ``name`` (``None``: unpin, the detected zone applies again)."""

        async def delta() -> tuple[Delta, ...]:
            record = await self._commit.state.get(space, TIMEZONE_KEY)
            value = record.value if record is not None else None
            return (pinned_delta(value, name, at=self._commit.clock()),)

        if name is not None:
            zone(name)  # an unknown zone fails before anything is committed
        what = f"pinned the timezone {name}" if name else "unpinned the timezone"
        async with self._lock(space):
            await self._record(space, delta, f"the owner {what}", name or "automatic")
            return await self.get(space)

    def _lock(self, space: str) -> asyncio.Lock:
        return self._locks.setdefault(space, asyncio.Lock())

    async def _record(
        self,
        space: str,
        deltas: Callable[[], Awaitable[tuple[Delta, ...]]],
        rationale: str,
        ref: str,
    ) -> None:
        decision_id = self._ids()

        async def build(version: int) -> ActivationDecision:
            # Read inside the attempt: a concurrent change may have moved the record.
            found = await deltas()
            return decision(
                decision_id,
                rationale=rationale,
                basis=(BasisRef("owner", f"timezone:{ref}"), Cost().basis()),
                deltas=found,
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger=OWNER_TRIGGER)
