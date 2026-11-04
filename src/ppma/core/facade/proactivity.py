"""The owner's proactivity dial, committed as decisions (#820; ``core.proactivity``).

Each change is one ``UPDATE_STATE`` decision in the space, so ``explain`` and the ledger show
when the owner moved the dial (invariant 9). Only this module writes ``settings/proactivity``:
nothing learned ever moves it (invariant 11). ``get`` also counts what PPMA did in the last week,
so the PPMA app can show what the dial changes.
"""

from collections.abc import Callable
from typing import Any

from ppma.core import proactivity
from ppma.core.asking import Cost
from ppma.core.decisions import ActivationDecision, BasisRef
from ppma.core.facade.commits import Commit, decision

OWNER_TRIGGER = "proactivity:owner"
"""The trigger of a decision that records the owner's proactivity."""


class Proactivity:
    """Reads and pins one space's proactivity for the owner."""

    def __init__(self, commit: Commit, *, ids: Callable[[], str]) -> None:
        self._commit = commit
        self._ids = ids

    async def get(self, space: str) -> dict[str, Any]:
        """The level, every stop, and the last week's counts."""
        state = self._commit.state
        record = await state.get(space, proactivity.PROACTIVITY_KEY)
        found, set_at = proactivity.read(record.value if record is not None else None)
        activity = proactivity.counts(
            (row.value for row in await state.list(space, prefix="commands/")),
            (row.value for row in await state.list(space, prefix="dispatches/")),
            (row.value for row in await state.list(space, prefix=proactivity.HELD_PREFIX)),
            self._commit.clock(),
        )
        return proactivity.as_json(found, set_at, activity)

    async def pin(self, space: str, value: float) -> dict[str, Any]:
        """Set the dial to the stop nearest ``value``; ``ValueError`` outside ``[0, 1]``."""
        found = proactivity.level(value)
        delta = proactivity.setting_delta(found, at=self._commit.clock())
        decision_id = self._ids()

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=f"the owner set proactivity to {found.name} ({found.value})",
                basis=(BasisRef("owner", f"proactivity:{found.name}"), Cost().basis()),
                deltas=(delta,),
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger=OWNER_TRIGGER)
        return await self.get(space)
