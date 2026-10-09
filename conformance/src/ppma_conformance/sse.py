"""Minimal Server-Sent Events parser (docs/contract.md §8).

Parses the ``text/event-stream`` wire format: ``field: value`` lines, multi-line ``data:``
fields (joined with ``\\n``), ``:`` comment lines, and blank-line dispatch. Pure — it operates on
an iterable of lines, so it is unit-tested against canned text with no network.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class SseEvent:
    """One dispatched SSE event: the ``id``, ``event`` and ``data`` fields."""

    id: str | None
    event: str | None
    data: str


def parse_sse(lines: Iterable[str]) -> Iterator[SseEvent]:
    """Yield :class:`SseEvent` objects from an iterable of SSE lines.

    A blank line dispatches the buffered event and resets all fields, but only if the block held
    at least one ``data:`` field; a control-only block (``retry:``, a lone ``id:``/``event:``) is
    dropped, never emitted. ``data:`` lines are joined with ``\\n``; ``id:`` and ``event:`` set
    their fields; comment lines (``:``) and unknown fields are ignored. A trailing partial event
    that has data but no final blank line is flushed when input ends, so a final ``converse.done``
    frame is never dropped.
    """
    event_id: str | None = None
    event: str | None = None
    data_lines: list[str] = []
    has_data = False

    for raw in lines:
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
