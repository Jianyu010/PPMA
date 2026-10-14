"""Translate pure surface reductions into proposed state and timer deltas."""

from collections.abc import Callable, Sequence
from typing import Literal
from datetime import timedelta
from typing import Any

from ppma.core.decisions import Delta
from ppma.core.memory.hub import Hub, SpawnPolicy, SurfacePolicies
from ppma.core.memory.support import ViewDelta
from ppma.core.memory.surface import maintain_surface
from ppma.core.memory.surface_types import (
    AttentionSignal,
    CommandSettled,
    ItemDeltaChange,
    SurfaceChange,
)
from ppma.core.memory.types import Origin
from ppma.core.records import statement_delta
from ppma_contracts.envelope import Message
from ppma_contracts.memory import ABOUT_ME, StatementOrigin


def _statement_origin(origin: Origin) -> StatementOrigin | Literal["app"]:
    """Keep verified app provenance internally, without expanding the v0 wire enum.

    The public memory-view renderer maps the private ``app`` marker to ``inferred`` until
    the contract is versioned. The demo tap still shows the authoritative ``app`` source.
    """
    if origin is Origin.USER:
        return StatementOrigin.USER
    if origin is Origin.APP:
        return "app"
    return StatementOrigin.INFERRED


def surface_deltas(
    values: Sequence[dict[str, Any]],
    changes: Sequence[ViewDelta],
    message: Message,
    decision_id: str,
    ids: Callable[[], str],
    command_hub: str | None = None,
) -> list[Delta]:
    """Maintain pointers and lifecycle; do not reinterpret any item's claim.

    ``command_hub`` is the hub recorded on the command an outcome settles. PPMA's own expiry may
    already have unlinked an ask, yet the app's later ``expired``/``asked`` still bumps that hub.
    """
    del decision_id
    hubs = tuple(Hub.model_validate(value) for value in values)
    events: list[SurfaceChange] = [ItemDeltaChange(delta=change) for change in changes]
    if message.type == "command.outcome" and message.causation_id:
        status = str(message.payload["status"])
        if status == "expired" and message.payload.get("path") == "asked":
            # The command must remain linked until its attention effect has been applied.
            events.append(
                AttentionSignal(
                    command_id=message.causation_id, effect="ignored", hub_id=command_hub
                )
            )
        elif status == "dismissed":
            events.append(
                AttentionSignal(
                    command_id=message.causation_id, effect="dismissed", hub_id=command_hub
                )
            )
        events.append(CommandSettled(command_id=message.causation_id, status=status))
    reduced = maintain_surface(
        hubs,
        events,
        at=message.occurred_at,
        ids=ids,
        policies=SurfacePolicies(spawn=SpawnPolicy(min_priority=0.35)),
    )
    prior = {hub.hub_id: hub for hub in hubs}
    deltas = [
        Delta(f"surface/hubs/{hub.hub_id}", hub.model_dump(mode="json"))
        for hub in reduced.hubs
        if prior.get(hub.hub_id) != hub
    ]
    for intent in reduced.timer_intents:
        timer_id = f"surface:{intent.hub_id}:{intent.kind}"
        deltas.append(
            Delta(
                f"scheduler/timers/{timer_id}",
                {
                    "timer_id": timer_id,
                    "due_at": (intent.crossing_at + timedelta(microseconds=1)).isoformat(),
                    "status": "pending",
                    "payload": {
                        "kind": "surface_crossing",
                        "hub_id": intent.hub_id,
                        "generation": intent.generation,
                        "crossing": intent.kind.value,
                    },
                },
            )
        )
    for change in changes:
        if change.category == "episode":
            continue
        if change.op == "retired":
            deltas.append(Delta(f"memory/{ABOUT_ME}/statements/{change.item_id}", None))
        else:
            deltas.append(
                statement_delta(
                    ABOUT_ME,
                    change.item_id,
                    text=change.text,
                    confidence=change.confidence,
                    origin=_statement_origin(change.origin),
                )
            )
    # Several item changes can refer to the same resulting timer. A transaction has one value/key.
    return list({delta.key: delta for delta in deltas}.values())
