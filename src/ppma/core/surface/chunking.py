"""Chunking a batch of events for batch intake (spec §6.5): whole days, never a cut event.

Events are sorted by ``occurred_at`` and packed into chunks under a size target measured on
``render_event`` (the same text the CHUNK block shows) plus each event's inline ``data:``
resources, which travel with the chunk as attachments. Whole UTC days are packed while they fit;
a day is split only when it alone exceeds the target; an event is never cut, so one larger than
the target forms its own chunk.

``resource_value`` is how a prompt shows one envelope resource: as it is, except that an inline
``data:`` URI is named by its media type and size. Its bytes reach the model once, as the
request's attachment; pasted into the text they made every Ingestor prompt as large as the photo's
base64 (#370).
"""

import json
import urllib.parse
from collections.abc import Sequence
from datetime import date
from typing import Any

from ppma.core.surface.entry import JsonValue
from ppma_contracts.envelope import Message, ResourceRef

DEFAULT_TARGET_CHARS = 60_000
"""The default chunk size target, in characters of rendered events (spec §6.5)."""


_DATA_SCHEME = "data:"


def is_data_uri(uri: str) -> bool:
    """Whether ``uri`` is an inline ``data:`` URI."""
    return uri[: len(_DATA_SCHEME)].lower() == _DATA_SCHEME


def _header(uri: str) -> tuple[str, bool, str]:
    """``(media type, base64?, payload)`` of a ``data:`` URI; RFC 2397's default type if none."""
    header, _, payload = uri[len(_DATA_SCHEME) :].partition(",")
    tokens = [token.strip() for token in header.split(";")] if header else []
    is_base64 = bool(tokens) and tokens[-1].lower() == "base64"
    media_type = tokens[0].lower() if tokens and "/" in tokens[0] else "text/plain"
    return media_type, is_base64, payload


def data_media_type(uri: str) -> str:
    """The media type a ``data:`` URI declares (``text/plain`` when it declares none)."""
    return _header(uri)[0]


def data_summary(uri: str, *, attached: bool = True) -> str:
    """``data:<media type> (<n> bytes, attached)`` for an inline ``data:`` URI (RFC 2397).

    ``not attached`` where the ask does not carry the bytes (#601), such as jurisdiction's
    event summary. The caller decides whether bytes travel; the Commander carries its waking
    events' attachments.
    """
    media_type, is_base64, payload = _header(uri)
    if is_base64:
        compact = "".join(payload.split())
        size = len(compact) * 3 // 4 - (len(compact) - len(compact.rstrip("=")))
    else:
        size = len(urllib.parse.unquote_to_bytes(payload))
    return f"data:{media_type} ({size} bytes, {'attached' if attached else 'not attached'})"


def resource_value(resource: ResourceRef, *, attached: bool = True) -> dict[str, JsonValue]:
    """One resource as a prompt shows it: an inline ``data:`` URI by type and size only."""
    value: dict[str, JsonValue] = resource.model_dump(mode="json")
    if is_data_uri(resource.uri):
        value["uri"] = data_summary(resource.uri, attached=attached)
    return value


def _payload_value(payload: dict[str, Any], *, attached: bool = True) -> dict[str, Any]:
    """The payload, with the inline resources a ``user.request`` carries in it named too."""
    items = payload.get("resources")
    if not isinstance(items, list):
        return payload
    shown: list[Any] = []
    for item in items:
        uri = item.get("uri") if isinstance(item, dict) else None
        if isinstance(item, dict) and isinstance(uri, str) and is_data_uri(uri):
            shown.append({**item, "uri": data_summary(uri, attached=attached)})
        else:
            shown.append(item)
    return {**payload, "resources": shown}


def event_body(message: Message, *, attached: bool = True) -> dict[str, JsonValue]:
    """One event as a prompt shows it: id, type, source app, time, payload, resources.

    ``attached`` says whether this ask carries the inline resources' bytes.
    """
    return {
        "id": message.id,
        "type": message.type,
        "source": message.source.app,
        "occurred_at": message.occurred_at.isoformat(),
        "payload": _payload_value(message.payload, attached=attached),
        "resources": [
            resource_value(resource, attached=attached) for resource in message.resources
        ],
    }


def render_event(message: Message, *, attached: bool = True) -> str:
    """One event as the CHUNK block shows it (``event_body`` as one JSON line)."""
    return json.dumps(event_body(message, attached=attached), ensure_ascii=False, default=str)


def _weight(message: Message) -> int:
    """An event's share of a chunk: its rendered line (+1 for the newline) plus its inline
    resources, whose bytes travel with the chunk's ask as attachments (#370)."""
    uris = [resource.uri for resource in message.resources]
    items = message.payload.get("resources")
    if isinstance(items, list):  # a user.request's own resources (``_payload_value``)
        uris += [item["uri"] for item in items if isinstance(item, dict) and "uri" in item]
    inline = sum(len(uri) for uri in uris if isinstance(uri, str) and is_data_uri(uri))
    return len(render_event(message)) + 1 + inline


def _days(messages: Sequence[Message]) -> list[list[tuple[Message, int]]]:
    """Consecutive runs of one UTC day, each event with its rendered size (+1 for the newline)."""
    days: list[list[tuple[Message, int]]] = []
    current_day: date | None = None
    for message in sorted(messages, key=lambda m: (m.occurred_at, m.id)):
        day = message.occurred_at.date()
        if day != current_day:
            days.append([])
            current_day = day
        days[-1].append((message, _weight(message)))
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
