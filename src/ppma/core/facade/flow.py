"""The owner's flow-policy settings, committed as decisions (ADR-0033 decisions 4, 5).

The owner's routes read a space's flow policy and pin a clearance or an event type's label.
Each change is one ``UPDATE_STATE`` decision in the space, so ``explain`` and the ledger show
who changed what (invariant 9); setting a clearance also answers that pair's pending flow. Only
these methods write ``flow/clearances/`` and ``flow/labels/``: learning never does (invariant
11's rule).

Clearing a pair to ``full`` — or to ``limited``, which lets commands through with their values
removed (ADR-0033 decision 9) — that PPMA held commands for (pending, or ``deny`` before) also
commits a ``flow_cleared`` wake record in the same decision, so the Commander decides again on
what it held (#437). The owner's route calls the Core outside ``handle``, so the Runtime queues
that wake (``Runtime.wake_due``). ``deny`` and ``ask`` never wake.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from ppma.core.asking import Cost
from ppma.core.commander.wakes import FLOW_CLEARED, wake_key
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision
from ppma.core.flow import state as flow_state
from ppma.core.flow.import_labels import label_delta as import_label_delta
from ppma_contracts.envelope import Message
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

FLOW_REF_PREFIX = "flow:"
"""Prefix of the wake ref naming the cleared pair (``flow:<label>/<target>``)."""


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
        """Pin ``(label, target)`` to ``level`` (``ask`` unpins); the pair is no longer pending.

        ``full`` or ``limited`` on a pair that held commands (pending, denied before, or limited
        before) wakes the Commander. A pair already at the level that is being set again does
        not: the owner answered the same thing, and nothing new may issue.
        """
        at = self._commit.clock()
        deltas = flow_state.clearance_deltas(label.value, target, level.value, at=at)

        async def wake(decision_id: str) -> tuple[Delta, ...]:
            if level.value not in (flow_state.FULL, flow_state.LIMITED):
                return ()
            current = await flow_state.load(self._commit.state, space)
            pair = (label.value, target)
            before = current.level(*pair)
            held = current.pending.get(pair)
            if before in (flow_state.FULL, level.value) or (
                held is None and before not in (flow_state.DENY, flow_state.LIMITED)
            ):
                # Nothing waited on this pair — no pending record, no denial and no limited
                # form that might have held a command whole (ADR-0033 decision 9, #446 F2).
                return ()
            return (
                _wake_delta(
                    decision_id, label.value, target, before, held, at=at, level=level.value
                ),
            )

        await self._record(
            space,
            deltas,
            rationale=f"the owner set {label.value} → {target} to {level.value}",
            ref=f"{label.value}/{target}",
            extra=wake,
        )
        return Clearance(label=label, target=target, level=level, set_at=at)

    async def label_import(
        self, space: str, messages: Sequence[Message], sensitivity: Sensitivity
    ) -> None:
        """Commit the owner's label before the exact import items reach intake."""
        delta = import_label_delta(space, messages, sensitivity)

        async def verify(decision_id: str) -> tuple[Delta, ...]:
            before = await self._commit.state.get(space, delta.key)
            if before is not None and before.value != delta.value:
                raise ValueError("an import owner label cannot be replaced")
            return ()

        await self._record(
            space,
            (delta,),
            rationale=f"the owner labelled this import {sensitivity.value}",
            ref=delta.key,
            extra=verify,
        )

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
        self,
        space: str,
        deltas: tuple[Any, ...],
        *,
        rationale: str,
        ref: str,
        extra: Callable[[str], Awaitable[tuple[Delta, ...]]] | None = None,
    ) -> None:
        decision_id = self._ids()

        async def build(version: int) -> ActivationDecision:
            # Read inside the attempt: a concurrent hold may have added a pending record.
            woke = await extra(decision_id) if extra is not None else ()
            return decision(
                decision_id,
                rationale=rationale,
                basis=(BasisRef("owner", ref), Cost().basis()),
                deltas=(*deltas, *woke),
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger=OWNER_TRIGGER)


def _wake_delta(
    decision_id: str,
    label: str,
    target: str,
    before: str,
    held: Mapping[str, Any] | None,
    *,
    at: datetime,
    level: str,
) -> Delta:
    """The ``flow_cleared`` wake record: the pair, what the owner answered before, and what was
    held (the pending record's count and example command type, when there was one)."""
    was = {
        flow_state.DENY: "denied",
        flow_state.LIMITED: "times and titles only",
    }.get(before, "undecided")
    if level == flow_state.LIMITED:
        answer = f"limited {label} for {target} to times and generic titles (was {was})"
        closing = (
            "Work withheld for this flow (core rule 13) may be issued now, with its values removed."
        )
    else:
        answer = f"cleared {label} for {target} (was {was})"
        closing = "Work withheld for this flow (core rule 13) may be issued now."
    text = f"the owner {answer}"
    if held is not None:
        count = held.get("held")
        example = held.get("example")
        if isinstance(count, int) and isinstance(example, str):
            text = f"{text}; {count} command(s) were held for it, e.g. {example}"
    text = f"{text}. {closing}"
    return Delta(
        key=wake_key(decision_id),
        value={
            "kinds": [FLOW_CLEARED],
            "refs": [f"{FLOW_REF_PREFIX}{label}/{target}"],
            "at": at.isoformat(),
            "text": text,
        },
    )
