"""Owner labels for exact imported events; no event payload can grant itself clearance (#449)."""

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from ppma.core.decisions import Delta
from ppma.core.surface.entry import EventSource
from ppma.storage.ports.read import StateReader
from ppma_contracts.envelope import Message
from ppma_contracts.flow import Sensitivity
from ppma_contracts.standard import IMPORT_ITEM

PREFIX = "owner_import_labels/"


def label_key(import_id: str) -> str:
    return f"{PREFIX}{import_id}"


def fingerprint(message: Message) -> str:
    """Bind the pin to the complete envelope, including file resources and source identity."""
    raw = json.dumps(message.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def label_delta(space: str, messages: Sequence[Message], label: Sensitivity) -> Delta:
    items = tuple(message for message in messages if message.type == IMPORT_ITEM)
    import_id = items[0].correlation_id if items else None
    if not import_id or any(m.space != space or m.correlation_id != import_id for m in items):
        raise ValueError("an owner import label needs same-space items from one import")
    if len({m.id for m in items}) != len(items):
        raise ValueError("import items must have distinct ids")
    return Delta(
        label_key(import_id),
        {
            "sensitivity": label.value,
            "events": {message.id: fingerprint(message) for message in items},
        },
    )


async def source_for(state: StateReader, space: str, message: Message) -> EventSource:
    source = EventSource(app=message.source.app, type=message.type)
    if message.type != IMPORT_ITEM or not message.correlation_id or message.space != space:
        return source
    record = await state.get(space, label_key(message.correlation_id))
    if record is None:
        return source
    events = record.value.get("events")
    if not isinstance(events, dict) or events.get(message.id) != fingerprint(message):
        return source
    try:
        label = Sensitivity(record.value["sensitivity"])
        return EventSource.model_validate(
            {"app": source.app, "type": source.type, "owner_label": label}
        )
    except (ValueError, KeyError, TypeError):
        return source


async def import_label(state: StateReader, space: str, import_id: str) -> Sensitivity | None:
    """The pinned label for owner-facing status/re-import, never read from app payloads."""
    record = await state.get(space, label_key(import_id))
    if record is None:
        return None
    value: Any = record.value.get("sensitivity")
    try:
        return Sensitivity(value)
    except (ValueError, TypeError):
        return None
