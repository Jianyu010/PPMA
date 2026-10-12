"""Unreviewed surface changes, each attributed to the event or action timer that caused it.

Intake (and a due hub action timer) appends one entry per surface change it commits; the action
phase reviews the entries its ``SurfaceChangedTrigger`` names and removes them in the same commit.
A later intake therefore cannot re-attribute an earlier change, and a change the action cursor has
already passed is still reviewed for its own cause (ADR-0019 §3).
"""

from collections.abc import Mapping, Sequence
from typing import Any

from ppma.epistemic.decisions import Delta
from ppma.persistence.read import StateReader
from ppma_contracts.envelope import Message

PENDING_KEY = "surface/pending"

Entry = dict[str, Any]


async def pending_entries(state: StateReader, space: str) -> list[Entry]:
    """The committed unreviewed entries for ``space``, oldest first."""
    record = await state.get(space, PENDING_KEY)
    return [dict(entry) for entry in record.value.get("entries", [])] if record else []


def event_cause(message: Message) -> Entry:
    """The action trigger context for a surface change caused by ``message``."""
    return {"type": message.type, "source_app": message.source.app, "event_id": message.id}


def appended(
    entries: Sequence[Entry], cause_id: str, cause: Mapping[str, Any], diff: Sequence[str]
) -> Delta:
    """``entries`` plus one unreviewed change, merged with an existing entry for the same cause."""
    kept = [entry for entry in entries if entry["cause_id"] != cause_id]
    prior = next((entry for entry in entries if entry["cause_id"] == cause_id), None)
    keys = list(dict.fromkeys([*(prior["diff"] if prior else []), *diff]))
    return Delta(
        PENDING_KEY,
        {"entries": [*kept, {"cause_id": cause_id, "cause": dict(cause), "diff": keys}]},
    )


def take(entries: Sequence[Entry], causes: Sequence[str]) -> tuple[list[Entry], Delta | None]:
    """Select the entries named by ``causes`` (all when empty) and the delta that removes them."""
    selected = [entry for entry in entries if not causes or entry["cause_id"] in causes]
    if not selected:
        return [], None
    remaining = [entry for entry in entries if entry not in selected]
    return selected, Delta(PENDING_KEY, {"entries": remaining} if remaining else None)
