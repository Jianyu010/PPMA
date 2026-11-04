"""The owner's ``take_open`` per app, committed as decisions (ADR-0039 point 7).

``take_open`` is ``true`` (teammate, the default) or ``false`` (delegate). The owner pins it per
app in a space on an owner-only route; each pin is one ``UPDATE_STATE`` decision, so ``explain``
and the ledger show it (invariant 9). Only this module writes ``holding/take_open/``: no default
and no learning ever changes a pinned value (invariant 11). Rule 15 reads it
(``commander.call.SpaceView.take_open``).
"""

from collections.abc import Callable
from datetime import datetime

from ppma.core.asking import Cost
from ppma.core.commander.call import load_take_open
from ppma.core.commander.holding import TAKE_OPEN_DEFAULT, TAKE_OPEN_PREFIX
from ppma.core.commander.tools import load_manifests
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision
from ppma_contracts.holding import HoldingPolicy, TakeOpenSetting

OWNER_TRIGGER = "holding:owner"
"""The trigger of a decision that records the owner's ``take_open``."""


class HoldingPolicies:
    """Reads and pins one space's ``take_open`` per app for the owner."""

    def __init__(self, commit: Commit, *, ids: Callable[[], str]) -> None:
        self._commit = commit
        self._ids = ids

    async def policy(self, space: str) -> HoldingPolicy:
        """Every registered app's ``take_open`` (pinned or the default), and any pinned app."""
        manifests = await load_manifests(self._commit.state)
        records = {
            row.key.removeprefix(TAKE_OPEN_PREFIX): row.value
            for row in await self._commit.state.list(space, prefix=TAKE_OPEN_PREFIX)
        }
        pinned = await load_take_open(self._commit.state, space)
        apps = []
        for app in sorted({*manifests, *pinned}):
            set_at = records.get(app, {}).get("set_at")
            manifest = manifests.get(app)
            apps.append(
                TakeOpenSetting(
                    app=app,
                    take_open=pinned.get(app, TAKE_OPEN_DEFAULT),
                    pinned=app in pinned,
                    set_at=datetime.fromisoformat(set_at) if isinstance(set_at, str) else None,
                    acts_as=manifest.acts_as if manifest is not None else None,
                )
            )
        return HoldingPolicy(space=space, default_take_open=TAKE_OPEN_DEFAULT, apps=apps)

    async def pin(self, space: str, app: str, take_open: bool) -> TakeOpenSetting:
        """Pin ``take_open`` for ``app`` in ``space``."""
        at = self._commit.clock()
        delta = Delta(
            key=f"{TAKE_OPEN_PREFIX}{app}",
            value={"take_open": take_open, "pinned": True, "set_at": at.isoformat()},
        )
        decision_id = self._ids()
        policy = "teammate" if take_open else "delegate"

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=f"the owner set PPMA to {policy} in {app} (take_open={take_open})",
                basis=(BasisRef("owner", f"take_open/{app}"), Cost().basis()),
                deltas=(delta,),
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger=OWNER_TRIGGER)
        manifests = await load_manifests(self._commit.state)
        manifest = manifests.get(app)
        return TakeOpenSetting(
            app=app,
            take_open=take_open,
            pinned=True,
            set_at=at,
            acts_as=manifest.acts_as if manifest is not None else None,
        )
