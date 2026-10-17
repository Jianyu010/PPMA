"""A fake PPMA (HTTP transport) and a fixed clock, so connector tests run offline."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_eventkit.client import ContractClient

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)


class FakePpma:
    """Records what the connector posts; serves queued stream frames once."""

    def __init__(self) -> None:
        self.posted: list[dict[str, Any]] = []
        self.batch_sizes: list[int] = []
        self.attempted: list[str] = []
        self.fail_posts = 0
        self.manifests: list[dict[str, Any]] = []
        self.frames: list[str] = []
        self.stream_headers: list[dict[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "PUT" and path.endswith("/manifest"):
            body = json.loads(request.content)
            self.manifests.append(body)
            return httpx.Response(
                200,
                json={
                    "app": body["app"],
                    "version": body["version"],
                    "registered_at": NOW.isoformat(),
                },
            )
        if request.method == "POST" and path.endswith("/messages"):
            messages = json.loads(request.content)["messages"]
            self.attempted.extend(m["id"] for m in messages)
            if self.fail_posts:
                self.fail_posts -= 1
                return httpx.Response(503)
            self.batch_sizes.append(len(messages))
            self.posted.extend(messages)
            return httpx.Response(200, json={"accepted": [m["id"] for m in messages]})
        if request.method == "GET" and path.endswith("/stream"):
            self.stream_headers.append(dict(request.headers))
            body = "".join(self.frames)
            self.frames = []
            return httpx.Response(
                200, text=": hb\n\n" + body, headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(404)

    def client(self) -> ContractClient:
        return ContractClient(
            "http://127.0.0.1:8765",
            "app-token",
            space="me",
            app="eventkit",
            transport=httpx.MockTransport(self.handler),
        )

    def types(self) -> list[str]:
        return [m["type"] for m in self.posted]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def ppma() -> FakePpma:
    return FakePpma()


def _command(
    tool: str,
    payload: dict[str, Any],
    *,
    confidence: float = 0.9,
    expires_in: timedelta = timedelta(hours=1),
) -> Message:
    """A PPMA command for the connector, issued at ``NOW``."""
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=f"eventkit.{tool}",
        space="me",
        source=Source(app="ppma", app_version="0.0.0"),
        target="eventkit",
        occurred_at=NOW,
        payload=payload,
        confidence=confidence,
        rationale="test",
        decision_id=new_ulid(),
        expires_at=NOW + expires_in,
    )


@pytest.fixture
def command() -> Callable[..., Message]:
    """Build a PPMA command for the connector, issued at ``NOW``."""
    return _command
