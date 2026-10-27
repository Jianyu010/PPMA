"""The flow policy as space state: clearances, the owner's labels, pending flows (ADR-0033).

Three record families in each space, all under ``flow/``:

- ``flow/clearances/<label>/<target>``: the owner's pinned answer for one pair (``full``,
  ``deny``, ``limited``; ``ask`` is the absence of a record);
- ``flow/labels/<event type>``: the owner's label for an event type, which wins over manifests;
- ``flow/pending/<label>/<target>``: a pair PPMA held commands for while the owner had not
  decided.

Only the owner's routes write the first two (invariant 11's rule: learning never does); the
Commander writes pending records in the decision that held the command. Reads only here, plus
the deltas the writers commit.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ppma.core.decisions import Delta
from ppma.storage.ports.read import StateReader, StateRecord

FLOW_PREFIX = "flow/"
CLEARANCES_PREFIX = "flow/clearances/"
LABELS_PREFIX = "flow/labels/"
PENDING_PREFIX = "flow/pending/"

FULL = "full"
DENY = "deny"
LIMITED = "limited"
ASK = "ask"


def clearance_key(label: str, target: str) -> str:
    """``flow/clearances/<label>/<target>``."""
    return f"{CLEARANCES_PREFIX}{label}/{target}"


def label_key(event_type: str) -> str:
    """``flow/labels/<event type>``."""
    return f"{LABELS_PREFIX}{event_type}"


def pending_key(label: str, target: str) -> str:
    """``flow/pending/<label>/<target>``."""
    return f"{PENDING_PREFIX}{label}/{target}"


@dataclass(frozen=True, slots=True)
class FlowState:
    """One space's flow records, parsed."""

    clearances: Mapping[tuple[str, str], Mapping[str, Any]] = field(default_factory=dict)
    labels: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    pending: Mapping[tuple[str, str], Mapping[str, Any]] = field(default_factory=dict)

    def level(self, label: str, target: str) -> str:
        """The owner's answer for ``(label, target)``: ``full``, ``deny``, ``limited`` or
        ``ask`` (also the fallback for a value this build does not know)."""
        record = self.clearances.get((label, target))
        level = record.get("level") if record is not None else None
        return level if level in (FULL, DENY, LIMITED) else ASK

    def owner_labels(self) -> dict[str, str]:
        """Event type → the label the owner set for it."""
        return {
            event_type: str(value["sensitivity"])
            for event_type, value in self.labels.items()
            if isinstance(value.get("sensitivity"), str)
        }


def parse(records: Iterable[StateRecord]) -> FlowState:
    """The flow state among ``records`` (a ``flow/`` listing); malformed keys are skipped."""
    clearances: dict[tuple[str, str], Mapping[str, Any]] = {}
    labels: dict[str, Mapping[str, Any]] = {}
    pending: dict[tuple[str, str], Mapping[str, Any]] = {}
    for record in records:
        if record.key.startswith(CLEARANCES_PREFIX):
            pair = _pair(record.key.removeprefix(CLEARANCES_PREFIX))
            if pair is not None:
                clearances[pair] = record.value
        elif record.key.startswith(PENDING_PREFIX):
            pair = _pair(record.key.removeprefix(PENDING_PREFIX))
            if pair is not None:
                pending[pair] = record.value
        elif record.key.startswith(LABELS_PREFIX):
            labels[record.key.removeprefix(LABELS_PREFIX)] = record.value
    return FlowState(clearances=clearances, labels=labels, pending=pending)


def _pair(rest: str) -> tuple[str, str] | None:
    label, slash, target = rest.partition("/")
    return (label, target) if slash and label and target else None


async def load(state: StateReader, space: str) -> FlowState:
    """Read ``space``'s flow records."""
    return parse(await state.list(space, prefix=FLOW_PREFIX))


async def versions(state: StateReader, space: str) -> dict[str, int]:
    """The version of every clearance and owner label of ``space``: what a decision checked its
    commands against, re-read before it commits (pending records are not rules)."""
    found: dict[str, int] = {}
    for prefix in (CLEARANCES_PREFIX, LABELS_PREFIX):
        for record in await state.list(space, prefix=prefix):
            found[record.key] = record.version
    return found


def clearance_deltas(label: str, target: str, level: str, *, at: datetime) -> tuple[Delta, ...]:
    """Pin ``(label, target)`` to ``level``; ``ask`` removes the pin. Either way the pair is no
    longer pending: ``full``, ``limited`` and ``deny`` answer it, ``ask`` starts it over."""
    pin = (
        Delta(key=clearance_key(label, target), value=None)
        if level == ASK
        else Delta(
            key=clearance_key(label, target),
            value={"label": label, "target": target, "level": level, "set_at": at.isoformat()},
        )
    )
    return (pin, Delta(key=pending_key(label, target), value=None))


def label_delta(event_type: str, sensitivity: str, *, at: datetime) -> Delta:
    """The owner's label for ``event_type``."""
    return Delta(
        key=label_key(event_type),
        value={"type": event_type, "sensitivity": sensitivity, "set_at": at.isoformat()},
    )


def pending_deltas(
    held: Iterable[tuple[str, str, str]], current: FlowState, *, at: datetime
) -> tuple[Delta, ...]:
    """Pending records for the ``(label, target, command type)`` holds of one decision.

    A pair held twice in the decision counts twice; the first time it was ever held is kept.
    """
    counts: dict[tuple[str, str], tuple[int, str]] = {}
    for label, target, example in held:
        seen, _ = counts.get((label, target), (0, example))
        counts[(label, target)] = (seen + 1, example)
    deltas: list[Delta] = []
    for (label, target), (count, example) in counts.items():
        before = current.pending.get((label, target), {})
        first = before.get("first_held_at")
        previous = before.get("held")
        deltas.append(
            Delta(
                key=pending_key(label, target),
                value={
                    "label": label,
                    "target": target,
                    "first_held_at": first if isinstance(first, str) else at.isoformat(),
                    "last_held_at": at.isoformat(),
                    "held": (previous if isinstance(previous, int) else 0) + count,
                    "example": example,
                },
            )
        )
    return tuple(deltas)
