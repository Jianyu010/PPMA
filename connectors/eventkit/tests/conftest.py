"""A fake PPMA (HTTP transport), a fake asker and a fixed clock, so tests run offline."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk.dialogs import NoAnswer

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)


class FakeAsker:
    """An asker that returns scripted answers and records what it was shown."""

    def __init__(self, answers: list[str | NoAnswer | None] | None = None) -> None:
        self.answers = list(answers or [])
        self.asked: list[tuple[str, str, list[str], float]] = []
        self.notifications: list[tuple[str, str, str]] = []
        self.refs: list[Any] = []

    async def notify(
        self, title: str, body: str, *, kind: str = "update", app: Any = None, ref: Any = None
    ) -> None:
        self.notifications.append((title, body, kind))
        self.refs.append(ref)

    async def choose(
        self, heading: str, prompt: str, choices: Any, timeout_s: float, **_: Any
    ) -> str | None:
        self.asked.append((heading, prompt, [c.label for c in choices], timeout_s))
        return self._next()

    async def text(self, heading: str, prompt: str, timeout_s: float, **_: Any) -> str | None:
        return self._next()

    async def pick(
        self, heading: str, prompt: str, choices: Any, timeout_s: float, **_: Any
    ) -> str | None:
        return self._next()

    def _next(self) -> str | None:
        """The next scripted answer; nothing scripted is a dialog nobody answered."""
        answer = self.answers.pop(0) if self.answers else NoAnswer("nothing scripted")
        if isinstance(answer, NoAnswer):
            raise answer
        return answer


class FakePpma:
    """Records what the connector posts; serves queued stream frames once."""

    def __init__(self) -> None:
        self.posted: list[dict[str, Any]] = []
        self.batch_sizes: list[int] = []
        self.attempted: list[str] = []
        self.fail_posts = 0
        self.manifests: list[dict[str, Any]] = []
        self.stream_body = b""
        self.stream_headers: list[dict[str, str]] = []
        self.reported_targets: list[dict[str, Any]] = []
        self.switched_on: set[str] = set()
        """Calendars the (fake) owner switched on in PPMA's Privacy panel."""
        self.scope_down = False

    def _scope(self) -> httpx.Response:
        targets = [{**t, "allowed": t["id"] in self.switched_on} for t in self.reported_targets]
        return httpx.Response(
            200, json={"space": "me", "apps": [{"app": "eventkit", "targets": targets}]}
        )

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
        if "/write-scope" in path:
            if self.scope_down:
                return httpx.Response(503)
            if request.method == "PUT":
                self.reported_targets = json.loads(request.content)["targets"]
            return self._scope()
        if request.method == "POST" and path.endswith("/messages"):
            messages = json.loads(request.content)["messages"]
            self.attempted.extend(m["id"] for m in messages)
            if self.fail_posts:
                self.fail_posts -= 1
                return httpx.Response(503)
            self.batch_sizes.append(len(messages))
            self.posted.extend(messages)
            return httpx.Response(202, json={"accepted": [m["id"] for m in messages]})
        if request.method == "GET" and path.endswith("/stream"):
            self.stream_headers.append(dict(request.headers))
            body, self.stream_body = self._app_stream(request.url.params.get("app")), b""
            return httpx.Response(
                200, content=b": hb\n\n" + body, headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(404)

    def _app_stream(self, app: str | None) -> bytes:
        """The queued frames one app's stream serves, like PPMA itself (contract §8): only that
        app's commands go on it; events and unreadable frames pass through untouched."""
        kept: list[bytes] = []
        for block in self.stream_body.split(b"\n\n"):
            data = next(
                (line[6:] for line in block.split(b"\n") if line.startswith(b"data: ")), None
            )
            if data is None:
                continue
            try:
                message = json.loads(data)
            except ValueError:
                kept.append(block)  # unreadable: the SDK client skips it itself (#550)
                continue
            if message.get("kind") == Kind.COMMAND.value and message.get("target") not in (
                None,
                app,
            ):
                continue
            kept.append(block)
        return b"\n\n".join(kept)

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
