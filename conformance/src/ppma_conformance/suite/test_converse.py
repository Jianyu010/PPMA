"""Converse (docs/contract.md §8)."""

from ppma_conformance.client import ConformanceClient
from ppma_conformance.sse import parse_sse
from ppma_contracts.converse import (
    CONVERSE_FRAME_ADAPTER,
    ConverseDone,
    ConverseError,
    ConverseRequest,
)


def test_converse_streams_frames(client: ConformanceClient, space: str) -> None:
    request = ConverseRequest(app="conformance", text="hello")
    with client.converse(space, request) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        frames = []
        for sse in parse_sse(response.iter_lines()):
            frame = CONVERSE_FRAME_ADAPTER.validate_json(sse.data)
            assert sse.event == frame.type
            frames.append(frame)

    assert frames
    last = frames[-1]
    if isinstance(last, ConverseDone):
        assert last.decision_id
    else:
        assert isinstance(last, ConverseError)
