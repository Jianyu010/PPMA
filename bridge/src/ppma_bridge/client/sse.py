"""Minimal asynchronous Server-Sent Events parser (docs/contract.md §8).

Parses the ``text/event-stream`` wire format used by ``/stream``: ``field: value`` lines,
multi-line ``data:`` fields (joined with ``\\n``), ``:`` comment lines (heartbeats), and
blank-line dispatch. Pure over an async iterable of lines, so it is unit-tested against canned
text with no network.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass


@dataclass(frozen=True)
class SseEvent:
    """One dispatched SSE event: the ``id``, ``event`` and ``data`` fields."""

    id: str | None
    event: str | None
    data: str


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[SseEvent]:
    """Yield :class:`SseEvent` objects from an async iterable of SSE lines.

    A blank line dispatches the buffered event and resets all fields, but only if the block held
    at least one ``data:`` field; a control-only block (``retry:``, a lone ``id:``/``event:``) is
    dropped, never emitted. ``data:`` lines are joined with ``\\n``; ``id:`` and ``event:`` set
    their fields; comment lines (``:``) and unknown fields are ignored. A trailing partial event
    that has data but no final blank line is flushed when input ends.
    """
    event_id: str | None = None
    event: str | None = None
    data_lines: list[str] = []
    has_data = False

    async for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            if has_data:
                yield SseEvent(id=event_id, event=event, data="\n".join(data_lines))
            event_id, event, data_lines, has_data = None, None, [], False
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "id":
            event_id = value
        elif field == "event":
            event = value
        elif field == "data":
            data_lines.append(value)
            has_data = True

    if has_data:
        yield SseEvent(id=event_id, event=event, data="\n".join(data_lines))
