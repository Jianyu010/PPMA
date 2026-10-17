"""The owner's flow-policy settings, committed as decisions (ADR-0033 decisions 4, 5).

The owner's routes read a space's flow policy and pin a clearance or an event type's label.
Each change is one ``UPDATE_STATE`` decision in the space, so ``explain`` and the ledger show
who changed what (invariant 9); setting a clearance also answers that pair's pending flow. Only
these methods write ``flow/clearances/`` and ``flow/labels/``: learning never does (invariant
11's rule).
"""

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from ppma.core.decisions import ActivationDecision, BasisRef
from ppma.core.facade.commits import Commit, decision
from ppma.core.flow import state as flow_state
from ppma_contracts.flow import (
    Clearance,
    ClearanceLevel,
    FlowPolicy,
    LabelSetting,
    PendingFlow,
    Sensitivity,
)

OWNER_TRIGGER = "flow:owner"
"""The trigger of a decision that records the owner's flow setting."""


def _time(value: Any, fallback: datetime) -> datetime:
    return datetime.fromisoformat(value) if isinstance(value, str) else fallback


def _model(value: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """A stored record as a contract model's fields (times parsed)."""
    return {key: _time(item, now) if key.endswith("_at") else item for key, item in value.items()}


class Flows:
    """Reads and writes one space's flow policy for the owner."""

    def __init__(self, commit: Commit, *, ids: Callable[[], str]) -> None:
        self._commit = commit
        self._ids = ids

    async def policy(self, space: str) -> FlowPolicy:
        """The space's clearances, the owner's labels and the pending flows, sorted."""
        current = await flow_state.load(self._commit.state, space)
        now = self._commit.clock()
        return FlowPolicy(
            space=space,
            clearances=[
                Clearance.model_validate(_model(value, now))
                for _, value in sorted(current.clearances.items())
            ],
            labels=[
                LabelSetting.model_validate(_model(value, now))
                for _, value in sorted(current.labels.items())
            ],
            pending=[
                PendingFlow.model_validate(_model(value, now))
                for _, value in sorted(current.pending.items())
            ],
        )

    async def set_clearance(
        self, space: str, label: Sensitivity, target: str, level: ClearanceLevel
    ) -> Clearance:
        """Pin ``(label, target)`` to ``level`` (``ask`` unpins); the pair is no longer pending."""
        at = self._commit.clock()
        deltas = flow_state.clearance_deltas(label.value, target, level.value, at=at)
        await self._record(
            space,
            deltas,
            rationale=f"the owner set {label.value} → {target} to {level.value}",
            ref=f"{label.value}/{target}",
        )
        return Clearance(label=label, target=target, level=level, set_at=at)

    async def set_label(
        self, space: str, event_type: str, sensitivity: Sensitivity
    ) -> LabelSetting:
        """Set the label ``event_type`` carries in ``space``; it wins over the manifest."""
        at = self._commit.clock()
        delta = flow_state.label_delta(event_type, sensitivity.value, at=at)
        await self._record(
            space,
            (delta,),
            rationale=f"the owner labelled {event_type} {sensitivity.value}",
            ref=event_type,
        )
        return LabelSetting(type=event_type, sensitivity=sensitivity, set_at=at)

    async def _record(
        self, space: str, deltas: tuple[Any, ...], *, rationale: str, ref: str
    ) -> None:
        decision_id = self._ids()

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=rationale,
                basis=(BasisRef("owner", ref),),
                deltas=deltas,
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger=OWNER_TRIGGER)
