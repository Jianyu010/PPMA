"""Shared stream-reading helpers for the conformance suite tests."""

from collections.abc import Iterator
from contextlib import contextmanager

import httpx

from ppma_conformance.client import ConformanceClient
from ppma_conformance.sse import SseEvent, parse_sse
from ppma_contracts.envelope import Message


def _iter_messages(response: httpx.Response) -> Iterator[tuple[SseEvent, Message]]:
    for sse in parse_sse(response.iter_lines()):
        yield sse, Message.model_validate_json(sse.data)


@contextmanager
def stream_messages(
    client: ConformanceClient,
    space: str,
    *,
    app: str,
    last_event_id: str | None = None,
) -> Iterator[Iterator[tuple[SseEvent, Message]]]:
    """Yield parsed ``(sse, Message)`` pairs from ``/stream`` for ``app``.

    The response is raised-for-status inside the context and closed when the caller's ``with``
    block exits.
    """
    with client.stream(space, app=app, last_event_id=last_event_id) as response:
        response.raise_for_status()
        yield _iter_messages(response)
