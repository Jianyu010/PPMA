"""The owner's write scope per app target, committed as decisions (ADR-0037 Amendment 1).

An app reports the targets its writes could reach outside PPMA's own space (``write_scope/targets/
<app>``); the owner pins each one on or off (``write_scope/allow/<app>/<target>``). Every target is
off until pinned. Each report that changes the list and each pin is one ``UPDATE_STATE`` decision,
so ``explain`` and the ledger show it (invariant 9). Only this module writes these keys, and only
the owner's route pins: no model, default or learning ever changes a pinned value (invariant 11).
"""

from collections.abc import Callable
from datetime import datetime

from ppma.core.asking import Cost
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision
from ppma_contracts.write_scope import (
    AppWriteScope,
    WriteScope,
    WriteTarget,
    WriteTargetInfo,
)

TARGETS_PREFIX = "write_scope/targets/"
"""Per space, ``write_scope/targets/<app>``: the targets the app last reported."""
ALLOW_PREFIX = "write_scope/allow/"
"""Per space, ``write_scope/allow/<app>/<target>``: the owner's pin."""
APP_TRIGGER = "write_scope:app"
OWNER_TRIGGER = "write_scope:owner"


class UnknownTarget(Exception):
    """The owner named a target the app has not reported."""


def _info(raw: object) -> WriteTargetInfo | None:
    try:
        return WriteTargetInfo.model_validate(raw)
    except ValueError:
        return None


class WriteScopes:
    """Reads, records and pins one space's write targets."""

    def __init__(self, commit: Commit, *, ids: Callable[[], str]) -> None:
        self._commit = commit
        self._ids = ids

    async def _reported(self, space: str) -> dict[str, list[WriteTargetInfo]]:
        reported: dict[str, list[WriteTargetInfo]] = {}
        for row in await self._commit.state.list(space, prefix=TARGETS_PREFIX):
            raw = row.value.get("targets")
            items = [info for item in raw if (info := _info(item))] if isinstance(raw, list) else []
            reported[row.key.removeprefix(TARGETS_PREFIX)] = items
        return reported

    async def scope(self, space: str, *, only_app: str | None = None) -> WriteScope:
        """Every app's targets with the owner's pins; ``only_app`` limits it to one app."""
        pins = {
            row.key.removeprefix(ALLOW_PREFIX): row.value
            for row in await self._commit.state.list(space, prefix=ALLOW_PREFIX)
        }
        apps = []
        for app, infos in sorted((await self._reported(space)).items()):
            if only_app is not None and app != only_app:
                continue
            targets = []
            for info in infos:
                pin = pins.get(f"{app}/{info.id}")
                set_at = pin.get("set_at") if pin else None
                targets.append(
                    WriteTarget(
                        **info.model_dump(),
                        allowed=bool(pin and pin.get("allowed")),
                        pinned=pin is not None,
                        set_at=datetime.fromisoformat(set_at) if isinstance(set_at, str) else None,
                    )
                )
            apps.append(AppWriteScope(app=app, targets=targets))
        return WriteScope(space=space, apps=apps)

    async def report(self, space: str, app: str, targets: list[WriteTargetInfo]) -> WriteScope:
        """Record the targets ``app`` can reach; a list that did not change commits nothing."""
        known = (await self._reported(space)).get(app)
        targets = sorted(targets, key=lambda t: t.id)
        if known is None or sorted(known, key=lambda t: t.id) != targets:
            payload = [t.model_dump(mode="json") for t in targets]
            delta = Delta(key=f"{TARGETS_PREFIX}{app}", value={"targets": payload})
            decision_id = self._ids()

            async def build(version: int) -> ActivationDecision:
                return decision(
                    decision_id,
                    rationale=f"{app} reported {len(targets)} targets its writes could reach",
                    basis=(BasisRef("app", f"write_scope/{app}"), Cost().basis()),
                    deltas=(delta,),
                    expected_version=version,
                )

            await self._commit.apply(space, build, trigger=APP_TRIGGER)
        return await self.scope(space, only_app=app)

    async def pin(self, space: str, app: str, target: str, allowed: bool) -> WriteTarget:
        """Pin whether PPMA may change items in ``target`` of ``app``."""
        info = next((t for t in (await self._reported(space)).get(app, []) if t.id == target), None)
        if info is None:
            raise UnknownTarget(f"{app} has not reported a target {target!r}")
        at = self._commit.clock()
        delta = Delta(
            key=f"{ALLOW_PREFIX}{app}/{target}",
            value={"allowed": allowed, "set_at": at.isoformat()},
        )
        decision_id = self._ids()
        state = "allowed" if allowed else "stopped"

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=f"the owner {state} PPMA changing items in {target} of {app}",
                basis=(BasisRef("owner", f"write_scope/{app}/{target}"), Cost().basis()),
                deltas=(delta,),
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger=OWNER_TRIGGER)
        # Answered from what was pinned, not re-read: a report in between cannot turn it into a 404.
        return WriteTarget(**info.model_dump(), allowed=allowed, pinned=True, set_at=at)
