"""Commit-observation vocabulary: what a reader of the sole commit path sees (PPMA#54).

Read-side only. ``epistemic.commit`` produces these values on every new ledger append and every
state commit; an observer (the demo ledger tap) renders diagnostic records from them and must never
write authoritative state. Kept separate from ``persistence.write`` so no observer needs a write
port (AGENTS.md invariant 3): the vocabulary uses ``ppma.storage.ports.read`` types only.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from ppma.storage.ports.read import JsonObject, LedgerEntry


@dataclass(frozen=True, slots=True)
class StateChangeObserved:
    """One key written by a commit. ``value`` of ``None`` means the key was removed."""

    key: str
    value: JsonObject | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class StateObserved:
    """One atomic state commit: its version, the decision behind it, and the keys it changed."""

    space: str
    version: int
    decision_id: str | None
    changes: tuple[StateChangeObserved, ...]
    command_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LedgerObserved:
    """One newly appended ledger entry (a duplicate append is never observed)."""

    entry: LedgerEntry


Observation = StateObserved | LedgerObserved
"""Everything an observer of the commit path is told about."""

Observer = Callable[[Observation], None]
"""A commit-path observer. Synchronous and must not write authoritative state (diagnostic only)."""


def observed_changes(
    changes: Sequence[tuple[str, JsonObject | None]], at: datetime
) -> tuple[StateChangeObserved, ...]:
    """Build the observation for a commit's ``(key, value)`` changes stamped at ``at``."""
    return tuple(StateChangeObserved(key=key, value=value, updated_at=at) for key, value in changes)
