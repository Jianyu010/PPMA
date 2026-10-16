"""Chunking a batch of events for batch intake (spec §6.5): whole days, never a cut event.

Events are sorted by ``occurred_at`` and packed into chunks under a size target measured on
``render_event`` (the same text the CHUNK block shows). Whole UTC days are packed while they fit;
a day is split only when it alone exceeds the target; an event is never cut, so one larger than
the target forms its own chunk.
"""

import json
from collections.abc import Sequence
from datetime import date

from ppma_contracts.envelope import Message

DEFAULT_TARGET_CHARS = 60_000
"""The default chunk size target, in characters of rendered events (spec §6.5)."""


def render_event(message: Message) -> str:
    """One event as the CHUNK block shows it: id, type, source app, time, payload, resources."""
    body = {
        "id": message.id,
        "type": message.type,
        "source": message.source.app,
        "occurred_at": message.occurred_at.isoformat(),
        "payload": message.payload,
        "resources": [resource.model_dump(mode="json") for resource in message.resources],
    }
    return json.dumps(body, ensure_ascii=False, default=str)


def _days(messages: Sequence[Message]) -> list[list[tuple[Message, int]]]:
    """Consecutive runs of one UTC day, each event with its rendered size (+1 for the newline)."""
    days: list[list[tuple[Message, int]]] = []
    current_day: date | None = None
    for message in sorted(messages, key=lambda m: (m.occurred_at, m.id)):
        day = message.occurred_at.date()
        if day != current_day:
            days.append([])
            current_day = day
        days[-1].append((message, len(render_event(message)) + 1))
    return days


def chunk(
    messages: Sequence[Message], *, target_chars: int = DEFAULT_TARGET_CHARS
) -> list[list[Message]]:
    """Pack ``messages`` (any order) into time-ordered chunks under ``target_chars`` each."""
    chunks: list[list[Message]] = []
    current: list[Message] = []
    size = 0

    def flush() -> None:
        nonlocal current, size
        if current:
            chunks.append(current)
        current, size = [], 0

    for day in _days(messages):
        day_size = sum(item_size for _, item_size in day)
        if day_size <= target_chars:
            if current and size + day_size > target_chars:
                flush()
            current.extend(message for message, _ in day)
            size += day_size
            continue
        for message, item_size in day:  # the day alone exceeds the target: split it
            if current and size + item_size > target_chars:
                flush()
            current.append(message)
            size += item_size
    flush()
    return chunks
